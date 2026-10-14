"""Read-only checks over one saved Study run, importing its installed framework.

This helper never changes sys.path, resumes a graph, contacts a provider, or
touches a Docker job. A final driver can combine it with its single replay pass.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math


def _canonical(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False,
                       allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def _equal(actual, expected, path):
    if isinstance(expected, float):
        assert type(actual) in (float, int) and math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12), path
    elif isinstance(expected, dict):
        assert isinstance(actual, dict) and actual.keys() == expected.keys(), path
        for key, value in expected.items():
            _equal(actual[key], value, f"{path}.{key}")
    elif isinstance(expected, (list, tuple)):
        assert isinstance(actual, (list, tuple)) and len(actual) == len(expected), path
        for index, value in enumerate(expected):
            _equal(actual[index], value, f"{path}[{index}]")
    else:
        assert actual == expected, path


def validate_saved(repo, *, check_database=True):
    """Check immutable Study facts and independently recompute saved analyses.

    Pass check_database=False only when the final driver already checked the
    same frozen workspace's SQLite integrity in this acceptance pass.
    """
    from edara.framework.analysis.reference import calculate
    from edara.framework.analysis.rules import UnsupportedAnalysis
    from edara.framework.domain.analysis import AnalysisSpec
    from edara.framework.domain.execution import ExperimentCommitment
    from edara.framework.domain.workspace import ScopedBlob
    from edara.framework.storage.resources import ResourceLedger

    assert getattr(repo, "study", False), "Expected a StudyRepository"
    records = {item["artifact_id"]: item for item in repo.inspect("proposal")}
    resources = {row["resource_id"]: json.loads(row["data"]) for row in repo.inspect("resource")}
    commitments = {item.commitment_id: item for item in (
        ExperimentCommitment.model_validate_json(row["data"]) for row in repo.inspect("commitment"))}
    checked_blobs = set()
    def read(ref):
        bound = ScopedBlob.model_validate(ref)
        assert bound.run_id == repo.run_id, "Cross-run immutable content reference"
        value = repo.blobs.get(bound)
        checked_blobs.add(bound.sha256)
        return value
    for item in records.values():
        assert read(item["content"]) == item["data"], item["artifact_id"]
    for item in resources.values():
        read(item["content"])
    with repo.workspace.connection() as db:
        source = db.execute("SELECT source_version FROM runs WHERE run_id=?", (repo.run_id,)).fetchone()[0]
        goals = {row["lineage_id"]: json.loads(row["data"]) for row in db.execute(
            "SELECT lineage_id,data FROM study_goals WHERE run_id=?", (repo.run_id,))}
        edges = [dict(row) for row in db.execute(
            "SELECT artifact_id,dependency_id,kind,fingerprint FROM proposal_dependencies WHERE run_id=?", (repo.run_id,))]
        if check_database:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity"
            assert not db.execute("PRAGMA foreign_key_check").fetchall(), "SQLite foreign keys"
    for frozen in commitments.values():
        named = {name: records[getattr(frozen, field)] for name, field in (
            ("candidate", "candidate_id"), ("method", "method_id"), ("plan", "plan_id"),
            ("spec", "spec_id"), ("analysis", "analysis_spec_id"),
            ("implementation", "implementation_id"), ("review", "review_id"))}
        inputs = [resources[identity] for identity in frozen.resource_ids]
        evaluators = [resources[identity] for identity in frozen.evaluator_resource_ids]
        assert all(item["visibility"] == "executor" for item in inputs)
        assert all(item["visibility"] == "evaluator" for item in evaluators)
        manifest_files = {item.name: item for item in frozen.resource_manifest.files}
        for item in inputs + evaluators:
            assert manifest_files[item["resource_id"]].content == ScopedBlob.model_validate(item["content"])
        fingerprint = hashlib.sha256(_canonical({
            "versions": {key: (value["artifact_id"], value["content_hash"]) for key, value in named.items()},
            "resources": inputs, "evaluator_resources": evaluators,
            "environment": goals[frozen.lineage_id].get("environment"),
            "resource_manifest": frozen.resource_manifest.model_dump(mode="json"),
            "problem_fingerprint": frozen.problem_fingerprint,
            "backend": named["spec"]["data"]["backend"]})).hexdigest()
        assert fingerprint == frozen.fingerprint, "Frozen specification/resource/environment fingerprint"
    results = {key: item for key, item in records.items() if item["kind"] == "experiment_result"}
    raw_results = {}
    for identity, result in results.items():
        data = result["data"]
        frozen = commitments[data["commitment_id"]]
        raw = raw_results[identity] = read(data["raw"])
        observation = raw["observation"]
        assert (observation["run_id"], observation["job_key"], observation["job_id"], observation["status"]) == (
            repo.run_id, frozen.commitment_id, data["job_id"], data["execution_status"]), identity
    analyses = []
    for identity, item in records.items():
        if item["kind"] != "analysis_result":
            continue
        linked = [records[edge["dependency_id"]] for edge in edges
                  if edge["artifact_id"] == identity and edge["kind"] == "historical_binding"]
        definitions = [record for record in linked if record["kind"] == "analysis_spec"]
        outputs = [record for record in linked if record["kind"] == "experiment_result"]
        assert len(definitions) == len(outputs) == 1, "An analysis must bind exactly one definition and raw result"
        definition, output = definitions[0], outputs[0]
        frozen = commitments[output["data"]["commitment_id"]]
        assert len(frozen.evaluator_resource_ids) == len(frozen.resource_ids) == 1
        truth = read(resources[frozen.evaluator_resource_ids[0]]["content"])
        observations = (raw_results[output["artifact_id"]].get("output") or {}).get("observations", [])
        spec = AnalysisSpec.model_validate(definition["data"])
        checks = [record for record in records.values()
                  if record["kind"] == "verification" and record["task_id"] == item["task_id"]]
        assert len(checks) == 1, "An analysis requires its saved independent verification"
        checked = checks[0]["data"]
        try:
            independently_calculated = calculate(spec, observations, truth).model_dump(mode="json")
        except UnsupportedAnalysis:
            assert item["data"]["scientific_observation"] == "not_assessable"
            assert checked["status"] == "unsupported" and checked["reference"] is None
            analyses.append({"analysis_id": identity, "analysis_spec_id": definition["artifact_id"],
                             "result_id": output["artifact_id"], "calculation": "unsupported"})
            continue
        _equal(checked["reference"], independently_calculated, checks[0]["artifact_id"] + ".reference")
        # Execution and complete-grid validity add checks outside the statistic;
        # they do not change included units or numerical results of recomputation.
        scientific = ("included_units", "excluded_units", "units", "n", "estimate", "interval")
        for key in scientific:
            _equal(item["data"][key], independently_calculated[key], f"{identity}.{key}")
        execution = records[frozen.spec_id]["data"]
        inputs = read(resources[frozen.resource_ids[0]]["content"])
        if execution["backend"] == "docker":
            keys = ("unit_id", "group", "repetition")
            expected = Counter((unit["unit_id"], group, rep) for unit in inputs["datasets"]
                               for group in execution["groups"] for rep in range(execution["repetitions"]))
        else:
            keys = ("unit_id", "group", "repetition", "subject", "round")
            expected = Counter((unit["item_id"], group, rep, subject, turn) for unit in inputs["subject_items"]
                               for group in execution["groups"] for rep in range(execution["repetitions"])
                               for subject in execution["parameters"]["subjects"] for turn in range(execution["parameters"]["rounds"]))
        actual = Counter(tuple(row.get(key) for key in keys) for row in observations if isinstance(row, dict))
        if expected != actual or output["data"]["execution_status"] != "succeeded":
            assert item["data"]["data_status"] == "invalid"
            assert item["data"]["scientific_observation"] == "not_assessable"
            assert checked["status"] == "incomplete"
        else:
            _equal(item["data"], independently_calculated, identity)
            assert checked["status"] == "verified" and not checked["mismatches"]
        analyses.append({"analysis_id": identity, "analysis_spec_id": definition["artifact_id"],
                         "result_id": output["artifact_id"], "calculation": "independently_reproduced"})
    informed = [item for item in records.values() if item["kind"] == "result_informed_analysis"]
    for item in informed:
        change = item["data"]
        assert change["spec_id"] != change["original_spec_id"]
        assert records[change["spec_id"]]["data"] == change["spec"]
        assert change["result_id"] in change["exposed_result_ids"]
        matching = [row for row in analyses if row["result_id"] == change["result_id"]]
        assert {change["spec_id"], change["original_spec_id"]} <= {row["analysis_spec_id"] for row in matching}
    result_reviews = [item for item in records.values() if item["kind"] == "result_review"]
    negative_reviews = []
    for item in result_reviews:
        review = item["data"]
        assert review["result_id"] in raw_results, "Historical result review lost its original raw result"
        assert review["analysis_id"] in records and review["verification_id"] in records
        if review["scientific_observation"] == "negative":
            assert records[review["analysis_id"]]["data"]["scientific_observation"] == "negative"
            assert records[review["verification_id"]]["data"]["status"] == "verified"
            assert results[review["result_id"]]["data"]["execution_status"] == "succeeded"
            negative_reviews.append(item["artifact_id"])
    # A newer result without findings is not an independent resolution of a
    # historical design problem. Resolution requires the explicit review link.
    resolved = set()
    for item in records.values():
        if item["kind"] in {"assessment", "proposal_review"} and item["data"].get("resolution_evidence"):
            resolved.update(item["data"].get("resolved_finding_keys", ()))
    unresolved = {finding["key"] for item in result_reviews for finding in item["data"].get("findings", ())
                  if finding["blocking"]} - resolved
    manifests = [item for item in records.values() if item["kind"] == "study_manifest"]
    if manifests:
        assert unresolved <= set(manifests[-1]["data"]["open_findings"]), "A historical unresolved finding disappeared"
    calls = ResourceLedger(repo).rows()  # Also verifies all recorded request/response blobs.
    assert all(row["actual_paid_cost_microusd"] == 0 for row in calls)
    return {"schema_version": "edara.study-saved-inspection/v1", "run_id": repo.run_id,
            "source_environment_fingerprint": source, "status": "passed", "checked_blob_count": len(checked_blobs),
            "commitments": len(commitments), "raw_results": len(results), "analyses": analyses,
            "result_informed_versions": len(informed), "sqlite_checked": check_database,
            "preserved_negative_review_ids": negative_reviews, "unresolved_finding_keys": sorted(unresolved),
            "send_count": sum(row["send_count"] for row in calls), "actual_paid_cost_microusd": 0}
