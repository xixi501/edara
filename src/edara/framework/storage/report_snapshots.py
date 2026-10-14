"""Freeze a target-scoped scientific view, including inconvenient history."""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from ..domain.contracts import FrameworkError
from ..domain.proposal import ArtifactRead
from ..domain.reporting import ReportBasis, ReportDisclosure, ReportSnapshot
from ..domain.science import DocumentRevision, Source
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .workspace import dump

MANIFEST_KINDS = {"manifest", "study_manifest"}


def get_snapshot(repo, db, identity):
    row = db.execute("SELECT data FROM report_snapshots WHERE run_id=? AND snapshot_id=?", (repo.run_id, identity)).fetchone()
    if row is None:
        raise FrameworkError("unauthorized", "Report snapshot belongs to another run")
    envelope = json.loads(row[0])
    value = repo.blobs.get(ScopedBlob.model_validate(envelope["content"]))
    if value != envelope["snapshot"]:
        raise FrameworkError("corrupt_state", "Report snapshot differs from its immutable blob")
    snapshot = ReportSnapshot.model_validate(value)
    if snapshot.run_id != repo.run_id or snapshot.snapshot_id != identity:
        raise FrameworkError("corrupt_state", "Report snapshot identity differs")
    return snapshot


def target_records(repo, db, target_id):
    return [repo._any_artifact(db, row[0]) for row in db.execute(
        "SELECT artifact_id FROM proposal_artifacts WHERE run_id=? AND json_extract(data,'$.target_id')=? ORDER BY rowid",
        (repo.run_id, target_id))]


def scope_fingerprint(repo, db, target_id):
    records = target_records(repo, db, target_id)
    sources = [tuple(row) for row in db.execute(
        "SELECT s.source_id,s.data,h.document_id FROM source_targets t JOIN sources s USING(run_id,source_id) "
        "LEFT JOIN document_heads h USING(run_id,source_id) WHERE t.run_id=? AND t.target_id=? ORDER BY s.source_id",
        (repo.run_id, target_id))]
    from ..domain.reporting import REPORT_KINDS
    failures = [(r["task_id"], r["code"], r["message"]) for r in db.execute(
        "SELECT f.*,t.data FROM failures f JOIN tasks t USING(run_id,task_id) WHERE f.run_id=? ORDER BY f.task_id",
        (repo.run_id,)) if json.loads(r["data"])["target_id"] == target_id
        and json.loads(r["data"])["work_kind"] not in REPORT_KINDS | {"external_evaluation"}]
    return digest({"problem": repo._goal(db, target_id)["problem"],
        "artifacts": [(r["artifact_id"], r["content_hash"], r["current"]) for r in records if r["kind"] not in MANIFEST_KINDS],
        "evidence": repo._evidence_view(db, target_id).model_dump(mode="json"),
        "sources": sources, "failures": failures})


def snapshot_current(repo, db, snapshot):
    return snapshot.run_id == repo.run_id and all(
        scope_fingerprint(repo, db, target) == expected for target, expected in snapshot.view_fingerprints.items())


def freeze_report_inputs(repo, db, target_ids):
    target_ids = tuple(sorted(set(target_ids)))
    if not target_ids:
        raise FrameworkError("report_scope", "A report needs explicit research targets")
    fingerprints = {target: scope_fingerprint(repo, db, target) for target in target_ids}
    identity = "snapshot-" + digest([repo.run_id, fingerprints])[:24]
    old = db.execute("SELECT data FROM report_snapshots WHERE run_id=? AND snapshot_id=?", (repo.run_id, identity)).fetchone()
    if old:
        return get_snapshot(repo, db, identity)
    basis, disclosures, dependencies, manifests, scientific_states = {}, {}, {}, [], {}

    def add(target, kind, object_id, data, content_hash=None, suffix=""):
        key = kind[0] + "-" + digest([target, kind, object_id, suffix])[:12]
        record = ReportBasis(key=key, kind=kind, target_id=target, object_id=object_id,
            content_hash=content_hash or digest(data), data=data)
        if key in basis and basis[key] != record:
            raise FrameworkError("identity_conflict", "Report basis identity collided")
        basis[key] = record

    def disclose(target, kind, ids, text):
        key = "d-" + digest([target, kind, ids, text])[:12]
        disclosures[key] = ReportDisclosure(key=key, target_id=target, kind=kind, object_ids=tuple(ids), text=text)

    for target in target_ids:
        records = target_records(repo, db, target)
        indexed = {r["artifact_id"]: r for r in records}
        current = [r for r in records if r["current"]]
        heads = {r["kind"]: r for r in current}
        proposal = heads.get("manifest")
        goal = repo._goal(db, target)
        selected = heads.get("selection", {}).get("data", {}).get("candidate_id")
        status = proposal["data"]["status"] if proposal else "stopped_without_proposal"
        if proposal: manifests.append(proposal["artifact_id"])
        if "study_manifest" in heads: manifests.append(heads["study_manifest"]["artifact_id"])
        outputs = [r for r in records if r["kind"] == "experiment_result"]
        scientific_states[target] = {"proposal_status": status,
            "experiment_status": "not_run" if not outputs else "executed",
            "result_branches": [], "open_findings": [], "open_gap_ids": [g.gap_id for g in repo._gaps(db, target) if g.status == "open"]}
        add(target, "fact", target + ":problem", {"text": goal["problem"]["question"], "problem": goal["problem"], "status": status})
        if not proposal:
            disclose(target, "stopped", (), "No current legal Proposal was available at this report snapshot.")
        if not outputs:
            disclose(target, "not_run", (), "Scientific experiments have not been run; planned validation is not an observed result.")
        for gap in repo._gaps(db, target):
            if gap.status == "open": disclose(target, "open_issue", (gap.gap_id,), gap.description)
        chosen_ids = {value for key, value in (proposal["data"].items() if proposal else ())
                      if key.endswith("_id") and isinstance(value, str)}
        chosen_kinds = {"problem_anchor", "selection", "comparison", "method", "plan", "review"}
        for record in current:
            if record["artifact_id"] in chosen_ids or record["kind"] in chosen_kinds or record["artifact_id"] == selected:
                dependencies[record["artifact_id"]] = ArtifactRead(artifact_id=record["artifact_id"], content_hash=record["content_hash"], kind=record["kind"])
                add(target, "artifact", record["artifact_id"], {"kind": record["kind"], "content": record["data"], "current": True}, record["content_hash"])
        if hasattr(repo, "_study_goal"):
            from .study_delivery import open_findings
            scientific_states[target]["open_findings"] = list(open_findings(repo, db, target))
        elif proposal:
            scientific_states[target]["open_findings"] = list(proposal["data"].get("open_findings", ()))
        for record in records:
            if record["kind"] == "result_informed_analysis":
                disclose(target, "exploratory", (record["artifact_id"],), "This analysis definition was chosen after observing recorded results; it is result-informed.")
            if record["kind"] in {"implementation_review", "result_review", "review"}:
                for finding in record["data"].get("findings", ()):
                    still_open = finding["key"] in scientific_states[target]["open_findings"]
                    text = finding.get("reason") or finding.get("required_change") or finding["key"]
                    disclose(target, "open_issue" if still_open else "failure", (record["artifact_id"],),
                        ("Open finding: " if still_open else "Historical finding, preserved separately from current open issues: ") + text)
        for row in db.execute("SELECT f.*,t.data FROM failures f JOIN tasks t USING(run_id,task_id) WHERE f.run_id=?", (repo.run_id,)):
            task = json.loads(row["data"])
            if task["target_id"] == target and task["work_kind"] not in {"write_report", "review_report", "revise_report", "external_evaluation"}:
                disclose(target, "failure", (row["task_id"],), f"Preserved task failure: {row['code']}: {row['message']}")

        # Read exact source revisions and every original location used by the view.
        science = repo._target_artifacts(db, target)
        wanted = {span for item in science for span in repo._artifact_spans(db, item["artifact_id"])}
        for row in db.execute("SELECT data FROM documents WHERE run_id=? ORDER BY document_id", (repo.run_id,)):
            document = DocumentRevision.model_validate_json(row[0])
            if not db.execute("SELECT 1 FROM source_targets WHERE run_id=? AND source_id=? AND target_id=?", (repo.run_id, document.source_id, target)).fetchone():
                continue
            selected_spans = [span for span in document.spans if span.span_id in wanted]
            if not selected_spans: continue
            source_row = db.execute("SELECT data FROM source_revisions WHERE run_id=? AND source_id=? AND revision=?",
                (repo.run_id, document.source_id, document.source_revision)).fetchone()
            if source_row is None: raise FrameworkError("corrupt_state", "Document source revision is missing")
            source = Source.model_validate_json(source_row[0])
            metadata = {**source.candidates[0].model_dump(mode="json"), "source_id": source.source_id}
            text = repo.blobs.get(document.text)
            for span in selected_spans:
                body = text[span.start:span.end]
                if hashlib.sha256(body.encode()).hexdigest() != span.text_sha256:
                    raise FrameworkError("corrupt_state", "Report source text differs from its exact span")
                items = [item for item in science if span.span_id in repo._artifact_spans(db, item["artifact_id"])]
                reviews = [json.loads(r[0]) for item in items for r in db.execute(
                    "SELECT data FROM science_reviews WHERE run_id=? AND artifact_id=? ORDER BY rowid", (repo.run_id, item["artifact_id"]))]
                add(target, "span", span.span_id, {"source": metadata, "text": body, "document_id": document.document_id,
                    "span_id": span.span_id, "page": span.page, "ref": span.model_dump(mode="json"), "review": reviews,
                    "ocr": span.origin in {"ocr", "mixed"}, "uncertain": span.uncertain,
                    "conditions": sorted({c for item in items for c in item["data"].get("conditions", ())}),
                    "context": [{"ref": neighbor.model_dump(mode="json"), "text": text[neighbor.start:neighbor.end]}
                        for neighbor in document.spans if neighbor.key in span.context_keys and neighbor.span_id != span.span_id]}, span.text_sha256)

        # Each calculation is checked through its own result/spec/verification chain.
        for output in outputs:
            result_id = output["artifact_id"]
            reviews = [r for r in records if r["kind"] == "result_review" and r["data"]["result_id"] == result_id]
            result_state = {"result_id": result_id, "execution_status": output["data"]["execution_status"], "reviews": []}
            scientific_states[target]["result_branches"].append(result_state)
            if not reviews:
                disclose(target, "unknown", (result_id,), "This experimental result has no completed independent result review.")
            if output["data"]["execution_status"] != "succeeded":
                disclose(target, "failure", (result_id,), "Experimental execution did not succeed; this is not scientific counterevidence.")
            for review in reviews:
                data = review["data"]
                repo._check_calculation_binding(db, result_id, data["analysis_id"], data["verification_id"])
                analysis, verification = indexed[data["analysis_id"]], indexed[data["verification_id"]]
                specification_id = repo._analysis_spec_binding(db, analysis["artifact_id"])
                specification = indexed[specification_id]["data"]
                calculation = analysis["data"]
                result_state["reviews"].append({"review_id": review["artifact_id"], "verdict": data["verdict"],
                    "scientific_observation": data["scientific_observation"], "analysis_id": analysis["artifact_id"],
                    "analysis_spec_id": specification_id, "verification_status": verification["data"]["status"]})
                if data["scientific_observation"] == "negative":
                    disclose(target, "negative", (result_id, review["artifact_id"]), "A negative scientific observation was recorded and remains part of this study's history.")
                if data["scientific_observation"] in {"inconclusive", "not_assessable"} or data["verdict"] != "accepted":
                    disclose(target, "unknown", (result_id, review["artifact_id"]), "This result is inconclusive, not assessable, or lacks scientific acceptance.")
                for item in (output, analysis, verification, review, indexed[specification_id]):
                    dependencies[item["artifact_id"]] = ArtifactRead(artifact_id=item["artifact_id"], content_hash=item["content_hash"], kind=item["kind"])
                add(target, "artifact", review["artifact_id"], {"kind": "result_review", "content": data,
                    "current": review["current"]}, review["content_hash"])
                quantities = {"n": calculation["n"]}
                if calculation.get("estimate") is not None: quantities["estimate"] = calculation["estimate"]
                if calculation.get("interval") is not None:
                    quantities.update(interval_lower=calculation["interval"][0], interval_upper=calculation["interval"][1])
                entries = [(key, None, value) for key, value in quantities.items()]
                entries.extend((key, unit["unit_id"], unit[key]) for unit in calculation["units"]
                               for key in ("baseline", "candidate", "improvement"))
                for key, unit_id, value in entries:
                    add(target, "quantity", analysis["artifact_id"], {"value": value, "unit": "independent_units" if key == "n" else specification["value_unit"] + "^2",
                        "key": key, "unit_id": unit_id, "metric": specification["metric"], "direction": specification["direction"],
                        "groups": {"baseline": specification["baseline_group"], "candidate": specification["candidate_group"]},
                        "independent_unit": specification["independent_unit"], "n": calculation["n"],
                        "aggregation": specification["aggregation"], "confidence": specification["confidence"],
                        "interval_method": specification["interval_method"], "analysis_id": analysis["artifact_id"],
                        "result_id": result_id, "analysis_spec_id": specification_id, "verification_id": verification["artifact_id"],
                        "verification_status": verification["data"]["status"], "scientific_observation": calculation["scientific_observation"]},
                        analysis["content_hash"], suffix=key if unit_id is None else key + ":" + unit_id)
    snapshot = ReportSnapshot(run_id=repo.run_id, snapshot_id=identity, target_ids=target_ids,
        manifest_ids=tuple(manifests), source_version=repo._info(db)["source_version"],
        basis=tuple(basis.values()), disclosures=tuple(disclosures.values()), scientific_states=scientific_states,
        dependencies=tuple(dependencies.values()), view_fingerprints=fingerprints,
        as_of=datetime.fromtimestamp(repo.workspace.clock(), timezone.utc).isoformat())
    content = repo.blobs.put(snapshot.model_dump(mode="json"))
    db.execute("INSERT INTO report_snapshots VALUES (?,?,?)", (repo.run_id, identity,
        dump({"snapshot": snapshot.model_dump(mode="json"), "content": content.model_dump(mode="json")})))
    return snapshot
