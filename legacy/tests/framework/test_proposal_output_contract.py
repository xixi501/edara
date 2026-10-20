"""Current proposal tools expose exactly the scientific objects they authorize."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

from langchain_core.messages import AIMessage
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import ProposalDraft
from edara.framework.domain.proposal_output import CONTENT_FIELDS, REQUIRED, REVIEW_KINDS, draft_schema, validate_draft
from edara.framework.runtime.host import run
from edara.framework.runtime.proposal import validate_batch
from edara.framework.storage.async_calls import AsyncCalls
from test_proposal_runtime import atom, evidence, package, candidate, assessment, generate
from test_proposal_recovery import setup_run


def task(kind):
    return SimpleNamespace(work_kind=kind, role="reviewer" if kind in REVIEW_KINDS else "design")


@pytest.fixture(scope="module")
def drafts():
    settings = package()
    source = [atom(), evidence()]
    first, second = candidate("candidate-a", settings, source), candidate("candidate-b", settings, source)
    check_a, check_b = assessment(first, settings), assessment(second, settings)
    method = {"artifact_id": "method-1", "kind": "method", "data": generate("method", settings, [first])["method"]}
    plan = {"artifact_id": "plan-1", "kind": "plan", "data": generate("plan", settings, [first, check_a, method])["plan"]}
    result = {
        "candidate": generate("candidate", settings, source),
        "check_candidate": generate("check_candidate", settings, [first]),
        "compare_candidates": generate("compare_candidates", settings, [first, second, check_a, check_b]),
        "method": generate("method", settings, [first]),
        "plan": generate("plan", settings, [first, check_a, method]),
        "review_proposal": generate("review_proposal", settings, [first, method, plan]),
    }
    repair_settings = package("proposal_candidate_revision")
    original = candidate("original", repair_settings, source)
    result["revise_candidate"] = generate("revise_candidate", repair_settings, [original, assessment(original, repair_settings)])
    linked = package("proposal_linked_repair")
    selected = candidate("selected", linked, source)
    check = assessment(selected, linked)
    method = {"artifact_id": "method", "kind": "method", "data": generate("method", linked, [selected])["method"]}
    plan = {"artifact_id": "plan", "kind": "plan", "data": generate("plan", linked, [selected, check, method])["plan"]}
    review = {"artifact_id": "review", "kind": "proposal_review", "data": generate("review_proposal", linked, [selected, method, plan])["review"]}
    result["revise_proposal"] = generate("revise_proposal", linked, [selected, check, method, plan, review])
    return result


@pytest.mark.parametrize("kind", tuple(REQUIRED))
def test_schema_requires_exact_nonnull_objects_and_original_pydantic_contract(kind, drafts):
    schema = draft_schema(kind)
    assert schema["title"] == "ProposalDraft" and schema["properties"]["kind"] == {"type": "string", "const": kind}
    assert set(schema["required"]) == {"kind", "text", *REQUIRED[kind]}
    for field in CONTENT_FIELDS:
        definition = schema["properties"][field]
        if field in REQUIRED[kind]:
            assert "$ref" in definition and "anyOf" not in definition and "default" not in definition
            assert definition["$ref"].removeprefix("#/$defs/") in schema["$defs"]
        else:
            assert definition == {"type": "null", "const": None, "default": None}
    expected_defs = {schema["properties"][field]["$ref"].removeprefix("#/$defs/") for field in REQUIRED[kind]}
    for field in set(CONTENT_FIELDS) - set(REQUIRED[kind]):
        original = ProposalDraft.model_json_schema()["properties"][field]["anyOf"][0]["$ref"].removeprefix("#/$defs/")
        if original not in expected_defs:
            assert original not in schema["$defs"]
    value = deepcopy(drafts[kind])
    assert validate_draft(value, task(kind)) == ProposalDraft.model_validate(value)
    validate_batch(AIMessage(content="", tool_calls=[{"id": "draft", "name": "ProposalDraft", "args": value}]), task(kind), None)
    assert value == drafts[kind]


def test_bare_candidate_assessment_is_enveloped_without_scientific_change(drafts):
    value = deepcopy(drafts["check_candidate"]["assessment"])
    expected = deepcopy(value)
    result = validate_draft(value, task("check_candidate"))
    assert result.kind == "check_candidate"
    assert result.assessment.model_dump(mode="json") == expected
    assert value == expected


@pytest.mark.parametrize("kind", tuple(REQUIRED))
def test_null_or_missing_required_scientific_content_names_the_exact_fields(kind, drafts):
    for field in REQUIRED[kind]:
        for missing in (False, True):
            value = deepcopy(drafts[kind])
            if missing:
                value.pop(field)
            else:
                value[field] = None
            with pytest.raises(FrameworkError) as failure:
                validate_draft(value, task(kind))
            assert failure.value.code == "invalid_model_output"
            assert field in str(failure.value) and "non-null" in str(failure.value)


@pytest.mark.parametrize("kind", tuple(REQUIRED))
def test_unauthorized_objects_are_rejected_without_deleting_them(kind, drafts):
    value = deepcopy(drafts[kind])
    forbidden = next(field for field in CONTENT_FIELDS if field not in REQUIRED[kind])
    value[forbidden] = {"scientific_content": "Must not be silently removed"}
    before = deepcopy(value)
    with pytest.raises(FrameworkError) as failure:
        validate_batch(AIMessage(content="", tool_calls=[{"id": "draft", "name": "ProposalDraft", "args": value}]), task(kind), None)
    assert failure.value.code == "scope_violation" and forbidden in str(failure.value)
    assert value == before


def test_role_kind_and_nested_field_failures_remain_actionable(drafts):
    for kind in REVIEW_KINDS:
        wrong_role = SimpleNamespace(work_kind=kind, role="design")
        with pytest.raises(FrameworkError, match="authorized role") as failure:
            validate_draft(drafts[kind], wrong_role)
        assert failure.value.code == "scope_violation"
    with pytest.raises(FrameworkError, match="role/work kind"):
        validate_draft(drafts["method"], task("plan"))
    malformed = deepcopy(drafts["candidate"])
    malformed["candidate"].pop("mechanism")
    with pytest.raises(FrameworkError) as failure:
        validate_draft(malformed, task("candidate"))
    assert failure.value.code == "invalid_model_output" and "candidate.mechanism" in str(failure.value)
    malformed = {**deepcopy(drafts["candidate"]), "kind": "CANDIDATE"}
    with pytest.raises(FrameworkError) as failure:
        validate_draft(malformed, task("candidate"))
    assert failure.value.code == "invalid_model_output" and "kind" in str(failure.value)


@pytest.mark.parametrize("profile", ["proposal_supported", "proposal_candidate_revision", "proposal_linked_repair"])
def test_real_agent_binds_each_final_schema_and_submits_original_proposal_contract(tmp_path, profile):
    repo = setup_run(tmp_path, profile)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert output["observation"]["research"][0]["proposal"]["manifest"]["status"] == "accepted"
    seen = set()
    for row in calls.rows():
        authorized = repo.task(row["task_id"])
        if authorized.work_kind not in REQUIRED or row["kind"] != "model":
            continue
        schema = next(tool["function"]["parameters"] for tool in row["request"]["tools"]
                      if tool["function"]["name"] == "ProposalDraft")
        assert schema["properties"]["kind"]["const"] == authorized.work_kind
        assert set(REQUIRED[authorized.work_kind]) <= set(schema["required"])
        assert all(schema["properties"][key].get("type") != "null" for key in REQUIRED[authorized.work_kind])
        for field in set(CONTENT_FIELDS) - set(REQUIRED[authorized.work_kind]):
            assert schema["properties"][field]["type"] == "null"
        assert row["send_count"] == 1
        seen.add(authorized.work_kind)
    assert {"candidate", "check_candidate", "compare_candidates", "method", "plan", "review_proposal"} <= seen
    if profile == "proposal_candidate_revision":
        assert "revise_candidate" in seen
    if profile == "proposal_linked_repair":
        assert "revise_proposal" in seen
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before
