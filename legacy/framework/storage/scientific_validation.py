"""One explicit scientific validation scope inside existing lineage metadata.

This is an activation boundary, not a recovery or scientific acceptance system.
Original operations, correction grants and research identities remain unchanged.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.live import LiveRunConfig, ScientificValidation
from ..domain.science import EvidenceGap
from .science_sources import digest
from .run_repository import dump


INTENT = "research-gates-from-original-materials/v1"
INDEPENDENT_INTENT = "independent-research-from-user-input/v1"


def configuration(repo, db, target_id="method"):
    row = db.execute("SELECT data FROM questions WHERE run_id=? AND target_id=?",
                     (repo.run_id, target_id)).fetchone()
    value = json.loads(row[0]).get("scientific_validation") if row else None
    return ScientificValidation.model_validate(value).model_dump(mode="json") if value else None


def run_scope(db, run_id, target_id="method"):
    row = db.execute("SELECT data FROM questions WHERE run_id=? AND target_id=?", (run_id, target_id)).fetchone()
    value = (json.loads(row[0]).get("scientific_validation") or {}) if row else {}
    return value.get("validation_scope")


def expected_scope(repo, db, origin_run_id):
    from .proposal_repository import ProposalRepository
    origin = ProposalRepository(repo.workspace, origin_run_id, verify=False)
    goal = origin._goal(db, "method")
    documents = [{"source_id": doc.source_id, "source_revision": doc.source_revision,
        "raw_sha256": doc.raw.sha256, "text_sha256": doc.text.sha256,
        "parser": doc.parser.model_dump(mode="json")}
        for doc in origin._target_documents(db, "method")]
    if not documents:
        raise FrameworkError("invalid_continuation_changes", "Materials validation requires original parsed sources")
    return "scientific-validation:" + digest([INTENT, origin_run_id, goal["lineage_id"],
        goal["problem"], sorted(documents, key=lambda value: value["source_id"])])


def _record(db, scope):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (scope,)).fetchone()
    return json.loads(row[0]) if row else None


def _require_record(repo, db, value):
    from .proposal_repository import ProposalRepository
    independent = value["mode"] == "independent_research"
    record = _record(db, value["validation_scope"])
    if (not isinstance(record, dict) or set(record) != {"schema_version", "intent", "configuration", "first_run_id", "lineage_id"}
            or record["schema_version"] != "edara.scientific-validation/v1"
            or record["intent"] != (INDEPENDENT_INTENT if independent else INTENT)
            or record["configuration"] != value
            or not independent and value["validation_scope"] != expected_scope(repo, db, value["origin_run_id"])):
        raise FrameworkError("identity_conflict", "Scientific validation authorization changed")
    first = ProposalRepository(repo.workspace, record["first_run_id"], verify=False)
    origin = first if independent else ProposalRepository(repo.workspace, value["origin_run_id"], verify=False)
    origin_goal = origin._goal(db, "method")
    if (configuration(first, db) != value or first._info(db)["campaign_id"] != origin._info(db)["campaign_id"]
            or first._goal(db, "method")["lineage_id"] != record["lineage_id"]
            or origin_goal["lineage_id"] != record["lineage_id"]
            or repo._info(db)["campaign_id"] != origin._info(db)["campaign_id"]
            or any(repo._goal(db, "method")[key] != origin_goal[key] for key in ("lineage_id", "problem", "subjects"))):
        raise FrameworkError("identity_conflict", "Scientific validation lost its original first run or research lineage")
    origin_binding = db.execute("SELECT lineage_id FROM research_run_bindings WHERE run_id=? AND target_id='method'",
                                (origin.run_id,)).fetchone()
    first_binding = db.execute("SELECT lineage_id,predecessor_run_id FROM research_run_bindings WHERE run_id=? AND target_id='method'",
                               (first.run_id,)).fetchone()
    if (not origin_binding or not first_binding or first_binding[0] != origin_binding[0]
            or first_binding[1] != (None if independent else origin.run_id)):
        raise FrameworkError("identity_conflict", "Validation first activation is not its authorized native handoff")
    current, seen = repo.run_id, set()
    while current != first.run_id:
        if current in seen:
            raise FrameworkError("identity_conflict", "Validation continuation lineage is cyclic")
        seen.add(current)
        binding = db.execute("SELECT lineage_id,predecessor_run_id FROM research_run_bindings WHERE run_id=? AND target_id='method'",
                             (current,)).fetchone()
        if not binding or binding[0] != origin_binding[0] or not binding[1] or run_scope(db, current) != value["validation_scope"]:
            raise FrameworkError("identity_conflict", "Validation run is outside its authorized continuation chain")
        current = binding[1]
    return record


def activation_mode(repo, db, target_config):
    target = LiveRunConfig.model_validate(target_config)
    requested = target.scientific_validation
    source = configuration(repo, db)
    if requested is None:
        if source is not None:
            raise FrameworkError("invalid_continuation_changes", "Continuation cannot drop its scientific validation scope")
        return "compatible_science"
    value = requested.model_dump(mode="json")
    if requested.mode == "materials_only_validation" and requested.validation_scope != expected_scope(repo, db, requested.origin_run_id):
        raise FrameworkError("identity_conflict", "Validation scope changed its original problem or material authorization")
    old = _record(db, requested.validation_scope)
    if source is not None:
        if source != value or old is None or old["configuration"] != value:
            raise FrameworkError("identity_conflict", "Engineering continuation must keep the original validation scope")
        _require_record(repo, db, value)
        return "compatible_science"
    if requested.mode == "independent_research":
        raise FrameworkError("invalid_continuation_changes", "Independent research starts in an empty workspace without a predecessor")
    if requested.origin_run_id != repo.run_id or old is not None:
        raise FrameworkError("invalid_continuation_changes", "Materials-only validation can be activated once from its exact origin")
    return "materials_only_validation"


def _install_exploration_gap(repo, db, scope):
    gap = EvidenceGap(gap_id=scope + ":exploration", target_id="method",
        description="This scientific validation has not yet executed and documented scoped literature exploration",
        needed_fact="Execute literature searches about the public research area, inspect relevant mechanisms, "
            "recent nearest work, baselines and failure boundaries, and identify a concrete source-grounded "
            "research question. Search execution alone does not establish novelty or coverage adequacy.")
    prior = db.execute("SELECT data FROM science_gaps WHERE run_id=? AND gap_id=?", (repo.run_id, gap.gap_id)).fetchone()
    if prior is not None and json.loads(prior[0]) != gap.model_dump(mode="json"):
        raise FrameworkError("identity_conflict", "Initial exploration obligation changed")
    db.execute("INSERT OR IGNORE INTO science_gaps VALUES (?,?,?,?)", (repo.run_id, gap.gap_id, "method", dump(gap)))


def register_independent(repo, db, config):
    value = config.scientific_validation.model_dump(mode="json")
    binding = db.execute("SELECT predecessor_run_id FROM research_run_bindings WHERE run_id=? AND target_id='method'",
                         (repo.run_id,)).fetchone()
    if (value["mode"] != "independent_research" or configuration(repo, db) != value
            or db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] != 1
            or binding is None or binding[0] is not None or _record(db, value["validation_scope"]) is not None):
        raise FrameworkError("invalid_continuation_changes", "Independent research requires an empty workspace and new native subjects")
    record = {"schema_version": "edara.scientific-validation/v1", "intent": INDEPENDENT_INTENT,
        "configuration": value, "first_run_id": repo.run_id,
        "lineage_id": repo._goal(db, "method")["lineage_id"]}
    db.execute("INSERT INTO metadata VALUES (?,?)", (value["validation_scope"], dump(record)))
    _install_exploration_gap(repo, db, value["validation_scope"])


def register_activation(repo, db, source_repo, target_config, activation):
    value = LiveRunConfig.model_validate(target_config).scientific_validation
    if value is None:
        return
    configuration_value = value.model_dump(mode="json")
    mode = activation["mode"] if isinstance(activation, dict) else activation
    scope = value.validation_scope
    old = _record(db, scope)
    if mode == "materials_only_validation":
        if value.origin_run_id != source_repo.run_id or scope != expected_scope(source_repo, db, value.origin_run_id):
            raise FrameworkError("identity_conflict", "Validation activation differs from its proved source")
        binding = db.execute("SELECT predecessor_run_id FROM research_run_bindings WHERE run_id=? AND target_id='method'",
                             (repo.run_id,)).fetchone()
        if (configuration(repo, db) != configuration_value or not binding or binding[0] != source_repo.run_id
                or any(repo._goal(db, "method")[key] != source_repo._goal(db, "method")[key]
                       for key in ("lineage_id", "problem", "subjects"))):
            raise FrameworkError("identity_conflict", "Materials activation must preserve its native predecessor and subject authority")
        record = {"schema_version": "edara.scientific-validation/v1", "intent": INTENT,
            "configuration": configuration_value, "first_run_id": repo.run_id,
            "lineage_id": source_repo._goal(db, "method")["lineage_id"]}
        if old is not None and old != record:
            raise FrameworkError("identity_conflict", "A new run cannot repeat materials-only validation")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (scope, dump(record)))
        _install_exploration_gap(repo, db, scope)
    elif mode != "compatible_science" or old is None or old["configuration"] != configuration_value:
        raise FrameworkError("identity_conflict", "Continuation lacks its original scientific validation authorization")


def verify_creation(repo, db, predecessor_run_id):
    """Every Proposal creation entry must finish the same atomic activation.

    Checking only a requested live flag would let a caller drop both the flag
    and plan, replacing the old subjects while keeping the research lineage.
    This check runs after native initialization, before its transaction commits.
    """
    from .proposal_repository import ProposalRepository
    previous = (configuration(ProposalRepository(repo.workspace, predecessor_run_id, verify=False), db)
                if predecessor_run_id else None)
    value = configuration(repo, db)
    if previous is not None and value != previous:
        raise FrameworkError("invalid_continuation_changes", "Creation cannot drop or replace its predecessor's validation scope")
    if value is None:
        return
    if value["mode"] == "independent_research" and predecessor_run_id is None:
        record = _require_record(repo, db, value)
        if record["first_run_id"] != repo.run_id:
            raise FrameworkError("invalid_continuation_changes", "Independent creation cannot repeat an existing scope")
        return
    from .scientific_continuation import _manifest, verify_continuation
    manifest = _manifest(repo, db)
    mode = "compatible_science" if previous is not None else "materials_only_validation"
    if (manifest is None or manifest["source_run_id"] != predecessor_run_id
            or manifest.get("activation") != {**value, "mode": mode}):
        raise FrameworkError("invalid_continuation_changes", "Creation requires its applied native scientific validation plan")
    verify_continuation(repo, db, manifest["plan_sha256"])
    _require_record(repo, db, value)


def state(repo, db, target_id="method"):
    value = configuration(repo, db, target_id)
    if value is None:
        return None
    _require_record(repo, db, value)
    from .scientific_coverage import search_catalog
    catalog = search_catalog(repo, db, target_id)
    proofs = [{"run_id": item["run_id"], "search_id": item["search_id"], "proof_sha256": item["proof_sha256"]}
              for item in catalog["searches"]]
    return {**value, "search_completed": bool(proofs), "search_proofs": proofs,
        "exploration_gap_id": value["validation_scope"] + ":exploration",
        "meaning": "New search execution only; independent coverage and contribution judgments remain required."}


def require_search(repo, db, target_id="method"):
    current = state(repo, db, target_id)
    if current is not None and not current["search_completed"]:
        raise FrameworkError("material_coverage", "This validation scope must execute settled, consumed literature search first")


def memory_runs(repo, db):
    value = configuration(repo, db)
    if value is None:
        return None
    _require_record(repo, db, value)
    return {row[0] for row in db.execute(
        "SELECT q.run_id FROM questions q JOIN runs r USING(run_id) WHERE r.campaign_id=? "
        "AND q.target_id='method' AND json_extract(q.data,'$.scientific_validation.validation_scope')=?",
        (repo._info(db)["campaign_id"], value["validation_scope"]))}


def candidate_admissions(repo, db, target_id):
    value = configuration(repo, db, target_id)
    if value is None:
        return []
    return [json.loads(row[0]) for row in db.execute(
        "SELECT value FROM metadata WHERE key LIKE 'scientific-validation-candidate:%' "
        "AND json_extract(value,'$.validation_scope')=?", (value["validation_scope"],))]


def reserve_candidate(repo, db, task, evidence_fingerprint):
    value = configuration(repo, db, task.target_id)
    if value is None or task.work_kind != "candidate":
        return
    require_search(repo, db, task.target_id)
    record = {"validation_scope": value["validation_scope"], "subject_id": task.subject_id,
        "evidence_fingerprint": evidence_fingerprint, "task_id": task.task_id, "run_id": repo.run_id}
    key = "scientific-validation-candidate:" + digest([value["validation_scope"], task.subject_id, evidence_fingerprint])
    previous = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    if previous is not None and json.loads(previous[0]) != record:
        raise FrameworkError("no_progress", "This validation already admitted the same initial candidate evidence")
    db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (key, dump(record)))
