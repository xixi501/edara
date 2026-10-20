"""Immutable proposal identities, actual reads and dependency invalidations."""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError
from ..domain.proposal import ArtifactRead, EvidenceView, PROPOSAL_KINDS
from ..domain.workspace import ScopedBlob
from .run_repository import dump
from .science_sources import digest


class ProposalFacts:
    def _goal(self, db, target_id):
        row = db.execute("SELECT data FROM proposal_goals WHERE run_id=? AND target_id=?",
                         (self.run_id, target_id)).fetchone()
        if row is None:
            raise FrameworkError("unauthorized", "Proposal goal is outside this run")
        return json.loads(row[0])

    def _proposal_record(self, db, identity):
        row = db.execute("SELECT data FROM proposal_artifacts WHERE run_id=? AND artifact_id=?",
                         (self.run_id, identity)).fetchone()
        if row is None:
            raise FrameworkError("unauthorized", "Proposal version is outside this run")
        record = json.loads(row[0])
        if self.blobs.get(ScopedBlob.model_validate(record["content"])) != record["data"]:
            raise FrameworkError("corrupt_state", "Proposal content differs from its immutable blob")
        return record

    def _is_proposal(self, db, identity):
        return db.execute("SELECT 1 FROM proposal_artifacts WHERE run_id=? AND artifact_id=?",
                          (self.run_id, identity)).fetchone() is not None

    def _any_artifact(self, db, identity):
        if self._is_proposal(db, identity):
            result = self._proposal_record(db, identity)
            result["current"] = self._proposal_current(db, result)
            return result
        result = self._artifact(db, identity)
        result["current"] = self._artifact_current(db, result)
        result["content_hash"] = digest(result["data"])
        return result

    def _evidence_view(self, db, target_id, atom_ids=()):
        artifacts = self._target_artifacts(db, target_id)
        relevant = set(atom_ids)
        if relevant:
            conditions = {c for a in artifacts if a["artifact_id"] in relevant
                          for c in a["data"].get("conditions", ())}
            # Source identity also matches a newly extracted version of an atom.
            docs = {r["document_id"] for a in artifacts if a["artifact_id"] in relevant
                    for r in a.get("dependencies", ())}
            sources = {r[0] for d in docs for r in db.execute(
                "SELECT source_id FROM documents WHERE run_id=? AND document_id=?", (self.run_id, d))}
            relevant.update(a["artifact_id"] for a in artifacts if a["kind"] == "atom" and any(
                db.execute("SELECT 1 FROM documents WHERE run_id=? AND document_id=? AND source_id IN (" +
                           ",".join("?" for _ in sources) + ")", (self.run_id, r["document_id"], *sources)).fetchone()
                for r in a.get("dependencies", ())) if sources)
            # A new paper can address the same explicit condition without
            # reusing a prior paper's atom ID. Match the declared condition
            # scope, never title similarity or a global question revision.
            relations = [a for a in artifacts if a["kind"] == "relation" and (
                a["data"]["atom_id"] in relevant or conditions.intersection(a["data"].get("conditions", ())))]
            relevant.update(a["data"]["atom_id"] for a in relations)
            relevant.update(a["data"]["statement_id"] for a in relations)
            relevant.update(a["artifact_id"] for a in relations)
            artifacts = [a for a in artifacts if a["artifact_id"] in relevant]
        artifacts = [a for a in artifacts if a["kind"] in {"atom", "statement", "relation"}
                     and self._artifact_current(db, a)]
        accepted = tuple(sorted(a["artifact_id"] for a in artifacts if self._artifact_usable(db, a)))
        pending = tuple(sorted(a["artifact_id"] for a in artifacts if a["review_status"] == "not_reviewed"))
        counter = tuple(sorted(a["artifact_id"] for a in artifacts if a["kind"] == "relation"
                               and a["data"]["relation"] in {"contradicts", "bounds"}))
        gaps = tuple(sorted(g.gap_id for g in self._gaps(db, target_id)
                            if g.status == "open" and (not relevant or set(g.affected_ids) & relevant)))
        fingerprint = digest([(a["artifact_id"], a["review_status"], a["review_ids"])
                              for a in sorted(artifacts, key=lambda x: x["artifact_id"])] + [list(gaps)])
        return EvidenceView(artifact_ids=accepted, pending_ids=pending,
                            counterevidence_ids=counter, gap_ids=gaps, fingerprint=fingerprint)

    def _proposal_current(self, db, record, visited=None, cache=None):
        identity = record["artifact_id"]
        cache = {} if cache is None else cache
        if identity in cache:
            return cache[identity]
        if db.execute("SELECT 1 FROM proposal_invalidations WHERE run_id=? AND artifact_id=?",
                      (self.run_id, identity)).fetchone():
            return False
        head = db.execute("SELECT artifact_id FROM proposal_heads WHERE run_id=? AND family_id=?",
                          (self.run_id, record["family_id"])).fetchone()
        if head is None or head[0] != identity:
            return False
        if not self._reads_current(db, record.get("source_reads", ())):
            return False
        if record["kind"] in {"assessment", "assessment_challenge"}:
            from .material_coverage import scoped_source_state
            if not scoped_source_state(self, db, record)["current"]:
                return False
        visited = set() if visited is None else set(visited)
        if identity in visited:
            raise FrameworkError("corrupt_state", "Proposal dependencies contain a cycle")
        visited.add(identity)
        for edge in db.execute("SELECT * FROM proposal_dependencies WHERE run_id=? AND artifact_id=?",
                               (self.run_id, identity)):
            if edge["kind"] == "artifact":
                if self._is_proposal(db, edge["dependency_id"]):
                    dependency = self._proposal_record(db, edge["dependency_id"])
                    if not self._proposal_current(db, dependency, visited, cache): return False
                else:
                    dependency = self._artifact(db, edge["dependency_id"])
                    if not self._artifact_current(db, dependency): return False
                    if digest(dependency["data"]) != edge["fingerprint"]: return False
            elif edge["kind"] == "evidence_projection":
                view = self._evidence_view(db, record["target_id"], record.get("projection_atoms", ()))
                if view.fingerprint != edge["fingerprint"]: return False
            elif edge["kind"] == "problem":
                if digest(self._goal(db, record["target_id"])["problem"]) != edge["fingerprint"]: return False
        cache[identity] = True
        return True

    def _invalidate(self, db, identity, cause_id, reason):
        pending, seen = [identity], set()
        while pending:
            current = pending.pop()
            if current in seen: continue
            seen.add(current)
            if db.execute("SELECT 1 FROM proposal_invalidations WHERE run_id=? AND artifact_id=?",
                          (self.run_id, current)).fetchone():
                continue
            if self._is_proposal(db, current):
                db.execute("INSERT OR IGNORE INTO proposal_invalidations VALUES (?,?,?,?)",
                           (self.run_id, current, cause_id, reason))
            pending.extend(r[0] for r in db.execute(
                "SELECT artifact_id FROM proposal_dependencies WHERE run_id=? AND dependency_id=? AND kind='artifact'",
                (self.run_id, current)))
        return seen

    def _refresh_proposal_invalidations(self, db, cause_id):
        for row in db.execute("SELECT data FROM proposal_artifacts WHERE run_id=? ORDER BY rowid", (self.run_id,)).fetchall():
            record = json.loads(row[0])
            if db.execute("SELECT 1 FROM proposal_invalidations WHERE run_id=? AND artifact_id=?",
                          (self.run_id, record["artifact_id"])).fetchone():
                continue
            if not self._proposal_current(db, record):
                self._invalidate(db, record["artifact_id"], cause_id, "An actual dependency or relevant evidence projection changed")

    def _put_proposal(self, db, task, kind, data, *, dependencies=(), reads=(), bound_materials=(),
                      projection_atoms=None, subject_id=None, family_id=None, challenge_of=None,
                      challenge_binding=None):
        subject = subject_id or task.subject_id or task.target_id
        family = family_id or f"{task.target_id}:{subject}:{kind}"
        version = db.execute("SELECT COALESCE(MAX(version),0)+1 FROM proposal_artifacts WHERE run_id=? AND family_id=?",
                             (self.run_id, family)).fetchone()[0]
        identity = "proposal-" + digest([self.run_id, task.task_id, family, version])[:24]
        content = self.blobs.put(data)
        record = {"artifact_id": identity, "family_id": family, "version": version, "kind": kind,
            "task_id": task.task_id, "target_id": task.target_id, "subject_id": subject,
            "data": data, "content": content.model_dump(mode="json"), "content_hash": content.sha256,
            "bound_materials": list(bound_materials), "source_reads": [r.model_dump(mode="json") for r in reads],
            "projection_atoms": list(projection_atoms or ()), "rules_version": "proposal-rules/v1"}
        if challenge_of:
            record.update(challenge_of=challenge_of, challenge_binding=challenge_binding)
        old = db.execute("SELECT artifact_id FROM proposal_heads WHERE run_id=? AND family_id=?", (self.run_id, family)).fetchone()
        db.execute("INSERT INTO proposal_artifacts VALUES (?,?,?,?,?,?,?,?,?)",
                   (self.run_id, identity, family, version, task.task_id, subject, kind, content.sha256, dump(record)))
        db.execute("INSERT INTO proposal_heads VALUES (?,?,?) ON CONFLICT(run_id,family_id) DO UPDATE SET artifact_id=excluded.artifact_id",
                   (self.run_id, family, identity))
        for dep in dict.fromkeys(dependencies):
            ref = self._any_artifact(db, dep)
            db.execute("INSERT INTO proposal_dependencies VALUES (?,?,?,?,?)",
                       (self.run_id, identity, dep, "artifact", ref["content_hash"]))
        if kind != "problem_anchor":
            db.execute("INSERT INTO proposal_dependencies VALUES (?,?,?,?,?)", (self.run_id, identity,
                task.target_id, "problem", digest(self._goal(db, task.target_id)["problem"])))
        if projection_atoms is not None:
            db.execute("INSERT INTO proposal_dependencies VALUES (?,?,?,?,?)", (self.run_id, identity,
                task.target_id, "evidence_projection", self._evidence_view(db, task.target_id, projection_atoms).fingerprint))
        if old:
            self._invalidate(db, old[0], identity, "A new immutable version supersedes this dependency")
        return identity

    def _proposal_reads(self, db, task_id):
        return tuple(ArtifactRead.model_validate_json(r[0]) for r in db.execute(
            "SELECT data FROM proposal_reads WHERE run_id=? AND task_id=? ORDER BY artifact_id", (self.run_id, task_id)))

    def proposal_reads(self, task_id):
        with self.workspace.connection() as db:
            self._task(db, task_id)
            return self._proposal_reads(db, task_id)

    def _authorize_artifact_read(self, db, task, identity):
        package = self._package(db, task)
        if "read_artifact" not in task.allowed_capabilities or identity not in package.artifact_ids:
            raise FrameworkError("unauthorized", "Artifact is outside task authorization")
        return self._any_artifact(db, identity)

    def _read_artifact(self, db, task, identity):
        record = self._authorize_artifact_read(db, task, identity)
        reading = ArtifactRead(artifact_id=identity, content_hash=record["content_hash"], kind=record["kind"])
        db.execute("INSERT OR IGNORE INTO proposal_reads VALUES (?,?,?,?)",
                   (self.run_id, task.task_id, identity, dump(reading)))
        return record

    def read_artifact(self, task, artifact_id):
        with self.workspace.transaction() as db:
            return self._read_artifact(db, task, artifact_id)

    def artifacts(self, task):
        if task.work_kind not in PROPOSAL_KINDS:
            return super().artifacts(task)
        with self.workspace.transaction() as db:
            return [self._read_artifact(db, task, key) for key in self._package(db, task).artifact_ids]
