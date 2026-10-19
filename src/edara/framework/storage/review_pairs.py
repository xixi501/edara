"""One blind challenge per exact positive review; no second execution loop."""
from collections import defaultdict

from ..domain.contracts import FrameworkError
from ..domain.proposal import ValidationObligation
from ..design.rules import assessment_selectable
from ..design.rubrics_data import SPEC
from .science_sources import digest


REVIEW_KINDS = {"check_candidate": "assessment", "compare_candidates": "comparison",
                "review_proposal": "proposal_review"}


def base_kind(record):
    return record["kind"].removesuffix("_challenge")


def proposed_pass(record):
    data, kind = record["data"], base_kind(record)
    if kind == "assessment":
        from .material_coverage import selectable
        return assessment_selectable(data) and (data.get("material_coverage") is None or selectable(data))
    if kind == "comparison":
        return data["recommendation"] == "select"
    return kind == "proposal_review" and not any(f["blocking"] for f in data["findings"])


def binding(repo, db, primary):
    original = repo._task(db, primary["task_id"])
    package = repo._package(db, original)
    return digest({"primary": primary["artifact_id"], "content": primary["content_hash"],
                   "source_reads": primary["source_reads"],
                   "package": package.model_dump(mode="json"), "rubrics": SPEC})


def challenge(repo, db, primary):
    rows = [repo._any_artifact(db, r[0]) for r in db.execute(
        "SELECT artifact_id FROM proposal_artifacts WHERE run_id=? AND kind=? "
        "AND json_extract(data,'$.challenge_of')=? ORDER BY rowid",
        (repo.run_id, primary["kind"] + "_challenge", primary["artifact_id"]))]
    if len(rows) > 1:
        raise FrameworkError("review_conflict", "An exact initial review has more than one challenge")
    if not rows or not rows[0]["current"]:
        return None
    result = rows[0]
    task = repo._task(db, result["task_id"])
    if (task.challenge_of != primary["artifact_id"] or task.task_id == primary["task_id"]
            or result.get("challenge_binding") != binding(repo, db, primary)):
        raise FrameworkError("review_conflict", "Challenge differs from its exact independent review binding")
    return result


def pair(repo, db, primary):
    second = challenge(repo, db, primary)
    return (primary, second) if second else (primary,)


def state(repo, db, primary):
    records = pair(repo, db, primary)
    complete = primary["current"] and (not proposed_pass(primary) or len(records) == 2)
    from .contribution_review import assessment_current, validate_final
    qualified = True
    for record in records:
        if base_kind(record) == "assessment":
            qualified &= assessment_current(repo, db, record)
        elif base_kind(record) == "proposal_review":
            try:
                validate_final(repo, db, record)
            except FrameworkError:
                qualified = False
    return {"ready": complete, "passed": complete and qualified and all(proposed_pass(r) for r in records),
            "review_ids": [r["artifact_id"] for r in records]}


def ready(repo, db, primary):
    if not primary["current"]:
        return False
    if not proposed_pass(primary):
        return True  # A negative initial review already supplies actionable science.
    return challenge(repo, db, primary) is not None


def passed(repo, db, primary):
    return state(repo, db, primary)["passed"]


def require_ready(repo, db, primary, *, approval=False):
    if not (passed(repo, db, primary) if approval else ready(repo, db, primary)):
        raise FrameworkError("review_incomplete", "Exact scientific review requires its independent blind challenge")


def require_selection(repo, db, comparison, candidate_id):
    require_ready(repo, db, comparison, approval=True)
    data = comparison["data"]
    if candidate_id not in data["candidate_ids"] or any(
            f["blocking"] and f["artifact_id"] == candidate_id
            for review in pair(repo, db, comparison) for f in review["data"]["findings"]):
        raise FrameworkError("candidate_blocked", "Both independent comparisons must permit the selected candidate")
    matches = [repo._any_artifact(db, identity) for identity in data["assessment_ids"]]
    matches = [record for record in matches if record["data"]["candidate_id"] == candidate_id]
    if len(matches) != 1:
        raise FrameworkError("review_conflict", "Selection requires one exact assessment of its candidate")
    require_ready(repo, db, matches[0], approval=True)
    from .contribution_review import require_assessment
    for record in pair(repo, db, matches[0]):
        require_assessment(repo, db, record, approval=True)


def challenge_package(repo, db, task, *, check_current=False):
    primary = repo._proposal_record(db, task.challenge_of)
    original = repo._task(db, primary["task_id"])
    if (original.challenge_of or original.work_kind not in REVIEW_KINDS
            or primary["kind"] != REVIEW_KINDS[original.work_kind]
            or not proposed_pass(primary) or task.work_kind != original.work_kind
            or task.role != "reviewer" or task.target_id != original.target_id
            or task.subject_id != original.subject_id or task.input_artifact_ids != original.input_artifact_ids):
        raise FrameworkError("review_scope", "Challenge must bind an exact current positive initial review")
    if check_current and not repo._proposal_current(db, primary):
        raise FrameworkError("stale_dependency", "The initial review changed before its blind challenge")
    from .review_corrections import opportunity_root
    siblings = {opportunity_root(repo, db, t).task_id for t in repo._tasks(db) if t.challenge_of == primary["artifact_id"]}
    if siblings and siblings != {opportunity_root(repo, db, task).task_id}:
        raise FrameworkError("review_conflict", "The single challenge opportunity has already been assigned")
    # The original frozen package predates the initial response. Reusing its
    # scientific material preserves old objections without leaking that response.
    # A corrected primary may contain its own rejected judgments. They must
    # never leak into a blind challenge of that primary's successful result.
    package = repo._package(db, opportunity_root(repo, db, original))
    if primary["artifact_id"] in (*package.artifact_ids, *package.context_artifact_ids):
        raise FrameworkError("review_conflict", "Initial review leaked into the blind input snapshot")
    if any(read["document_id"] not in package.document_ids for read in primary["source_reads"]):
        raise FrameworkError("review_scope", "Initial review read outside its frozen authorized documents")
    if check_current:
        spans = {span.span_id: (doc.document_id, span.text_sha256)
                 for doc in repo._documents(db, original) for span in doc.spans}
        if any(spans.get(read["span_id"]) != (read["document_id"], read["text_sha256"])
               for read in primary["source_reads"]):
            raise FrameworkError("unbound_source", "Initial review lost its exact original source receipts")
    required = set(package.required_span_ids) | {read["span_id"] for read in primary["source_reads"]}
    return package.model_copy(update={"task_id": task.task_id, "package_id": task.package_id,
        "review_phase": "challenge", "challenge_binding": binding(repo, db, primary),
        "required_span_ids": tuple(sorted(required))})


def obligations(records):
    """Preserve both independent obligations; qualify only colliding local keys."""
    groups = defaultdict(dict)
    for record in records:
        if base_kind(record) != "assessment":
            continue
        for value in record["data"]["obligations"]:
            groups[value["key"]][digest(value)] = value
    result = []
    for key, values in sorted(groups.items()):
        for identity, value in sorted(values.items()):
            result.append(ValidationObligation.model_validate({**value,
                "key": key if len(values) == 1 else key + ":" + identity[:16]}))
    return tuple(result)


def finding_projection(records):
    """Disambiguate reviewer-local keys without changing either formal answer."""
    from ..domain.proposal import ReviewFinding
    groups = defaultdict(dict)
    origins = defaultdict(set)
    for record in records:
        for finding in record["data"].get("findings", ()):
            identity = digest(finding)
            groups[finding["key"]][identity] = finding
            origins[(finding["key"], identity)].add(record["artifact_id"])
    findings, bindings = [], {}
    for local_key, variants in sorted(groups.items()):
        for identity, value in sorted(variants.items()):
            key = local_key if len(variants) == 1 else local_key + ":" + identity[:16]
            findings.append(ReviewFinding.model_validate({**value, "key": key}))
            bindings[key] = {"original_key": local_key,
                             "review_ids": sorted(origins[(local_key, identity)])}
    return tuple(findings), bindings
