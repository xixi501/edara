"""Actual candidate workers share one typed ID contract on wire and locally."""
import asyncio
import base64
from copy import deepcopy
import json

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.proposal_output import draft_schema, validate_draft
from edara.framework.providers import live
from edara.framework.providers.single_action import PROTOCOL, instruction
from edara.framework.runtime.proposal import execute_proposal_worker
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.run_repository import dump
from test_live_provider import config
from test_proposal_storage import pending_candidate, reparse_saved_source
from test_science_storage import finish, review


def live_candidate(tmp_path, protocol):
    """Seed reviewed fake evidence, then grant only an unused candidate mock-live calls."""
    repo, first, calls, result = pending_candidate(tmp_path)
    task = next(t for t in repo.tasks() if t.work_kind == "candidate" and t.task_id != first.task_id)
    assert not any(row["task_id"] == task.task_id for row in calls.rows())
    frozen = config()
    models = {role: model.model_copy(update={"tool_protocol": protocol}) for role,model in frozen.models.items()}
    frozen = frozen.model_copy(update={"models":models,"campaign_limit_microusd":100000,
        "generation_limit_microusd":80000,"evaluation_limit_microusd":20000})
    profile = models["design"]
    task = task.model_copy(update={"account_id":profile.account_id,"rate_group":profile.rate_group,
        "resources":task.resources.model_copy(update={"provider_mode":"live","budget_usd":.08})})
    repo.workspace.configure_account(profile.account_id)
    repo.workspace.identity["mode"] = "live"
    (repo.workspace.root / "workspace.json").write_text(dump(repo.workspace.identity),encoding="utf-8")
    with repo.workspace.transaction() as db:
        db.execute("UPDATE metadata SET value=? WHERE key='identity'",(dump(repo.workspace.identity),))
        db.execute("INSERT INTO live_configs VALUES (?,?)",(repo.run_id,dump(frozen)))
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?",(dump(task),repo.run_id,task.task_id))
        package = repo._package(db,task).model_copy(update={"output_token_limit":profile.parameters["max_tokens"]})
        db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?",(dump(package),repo.run_id,task.task_id))
    return repo,task,calls,result.draft.model_dump(mode="json")


def worker(repo, task, calls):
    async def execute():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "typed-output.sqlite")) as saver:
            return await execute_proposal_worker(task,repo,calls,saver)
    return asyncio.run(execute())


def table_count(repo, table, task):
    with repo.workspace.connection() as db:
        return db.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id=? AND task_id=?",
                          (repo.run_id,task.task_id)).fetchone()[0]


@pytest.mark.parametrize("protocol", ["native", PROTOCOL])
@pytest.mark.parametrize("invalid", [None, "statement_as_atom", "atom_as_evidence", "foreign_atom"])
def test_actual_worker_wire_contract_and_fee_preserving_local_rejection(tmp_path, monkeypatch, protocol, invalid):
    repo,task,calls,draft = live_candidate(tmp_path,protocol)
    scope = repo.candidate_material_ids(task)
    assert scope["atom_ids"] and scope["evidence_ids"]
    if invalid == "statement_as_atom":
        with repo.workspace.connection() as db:
            draft["candidate"]["material_uses"][0]["atom_id"] = next(key for key in scope["evidence_ids"]
                if repo._any_artifact(db,key)["kind"] == "statement")
    elif invalid == "atom_as_evidence":
        draft["candidate"]["material_uses"][0]["evidence_ids"] = [scope["atom_ids"][0]]
    elif invalid == "foreign_atom":
        draft["candidate"]["material_uses"][0]["atom_id"] = "artifact-outside-the-frozen-package"
    untouched = deepcopy(draft)
    prior = calls.rows()
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        assert len(sent) == 1, "Typed ID errors must not trigger a paid correction"
        if protocol == PROTOCOL:
            contract = json.loads(prepared.body["messages"][0]["content"])["output_contract"]
            schema = next(item["properties"]["arguments"] for item in contract["oneOf"]
                          if item["properties"]["tool"]["const"] == "ProposalDraft")
            message = {"role":"assistant","content":json.dumps({"tool":"ProposalDraft","arguments":draft})}
            finish_reason = "stop"
            assert "tools" not in prepared.body
        else:
            schema = next(tool["function"]["parameters"] for tool in prepared.body["tools"]
                          if tool["function"]["name"] == "ProposalDraft")
            message = {"role":"assistant","content":"","tool_calls":[{"id":"candidate-final","type":"function",
                "function":{"name":"ProposalDraft","arguments":json.dumps(draft)}}]}
            finish_reason = "tool_calls"
        material = schema["properties"]["candidate"]["properties"]["material_uses"]["items"]["properties"]
        assert material["atom_id"]["enum"] == list(scope["atom_ids"])
        assert material["evidence_ids"]["items"]["enum"] == list(scope["evidence_ids"])
        assert material["evidence_ids"]["minItems"] == 1 and material["evidence_ids"]["uniqueItems"]
        payload = {"model":profile.model,"choices":[{"finish_reason":finish_reason,"message":message}],
            "usage":{"prompt_tokens":100,"completion_tokens":10,"total_tokens":110}}
        return RawModelResponse(status_code=200,headers={"content-type":"application/json"},
            body_base64=base64.b64encode(json.dumps(payload).encode()).decode(),request_fingerprint=prepared.request_fingerprint)

    monkeypatch.setattr(live,"send_raw",send)
    if invalid:
        with pytest.raises(FrameworkError) as failure:
            worker(repo,task,calls)
        assert failure.value.code == "unbound_source" and "candidate.material_uses.0." in str(failure.value)
        assert table_count(repo,"tools",task) == table_count(repo,"proposal_commits",task) == 0
        assert table_count(repo,"proposal_artifacts",task) == table_count(repo,"format_repairs",task) == 0
        repo.report_failure(task.task_id,failure.value.code,str(failure.value))
    else:
        result = worker(repo,task,calls)
        assert result.draft.model_dump(mode="json") == untouched
        assert repo.submit(task,result).status == "recorded"
    row = next(row for row in calls.rows() if row["task_id"] == task.task_id)
    assert len(sent) == 1 and row["send_count"] == 1
    assert row["raw_response"] and row["response"] and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0
    if protocol == PROTOCOL:
        assert row["request"]["prepared_call"]["body"]["messages"][0] == instruction(row["request"]["tools"])
    assert row["response"]["data"]["tool_calls"][0]["args"] == untouched
    before_replay = calls.rows()
    if invalid:
        with pytest.raises(FrameworkError,match="candidate.material_uses.0."):
            worker(repo,task,calls)
        assert table_count(repo,"failures",task) == 1
    else:
        assert worker(repo,task,calls) == result
    assert calls.rows() == before_replay and len(sent) == 1
    by_id = {row["operation_id"]:row for row in calls.rows()}
    assert all(by_id[row["operation_id"]] == row for row in prior)


def test_catalog_is_read_only_and_excludes_pending_rejected_and_stale_sources(tmp_path):
    repo,task,calls,result = pending_candidate(tmp_path)
    before_calls, before_reads = calls.rows(), repo.proposal_reads(task.task_id)
    initial = repo.candidate_material_ids(task)
    assert calls.rows() == before_calls and repo.proposal_reads(task.task_id) == before_reads
    with repo.workspace.transaction() as db:
        original = repo._any_artifact(db,initial["atom_ids"][0])
        author = repo._task(db,original["task_id"])
        payload = {**original["data"],"mechanism":original["data"]["mechanism"] + " Pending independent review."}
        pending = repo._put_artifact(db,author,"atom",payload,repo._science_reads(db,author.task_id))
        package = repo._package(db,task).model_copy(update={"artifact_ids":(*repo._package(db,task).artifact_ids,pending)})
        db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?",(dump(package),repo.run_id,task.task_id))
    assert pending not in repo.candidate_material_ids(task)["atom_ids"]
    reviewer,draft = review(repo)
    draft = draft.model_copy(update={"reviews":tuple(item.model_copy(update={"verdict":"insufficient","reason":"The fixture mechanism remains unverified."}) for item in draft.reviews)})
    finish(repo,reviewer,draft,"insufficient-pending")
    assert pending not in repo.candidate_material_ids(task)["atom_ids"]
    previous,current = reparse_saved_source(repo,calls)
    assert previous.document_id != current.document_id
    stale = repo.candidate_material_ids(task)
    assert not set(initial["atom_ids"]) & set(stale["atom_ids"])
    assert not set(initial["evidence_ids"]) & set(stale["evidence_ids"])
    with pytest.raises(FrameworkError) as refused:
        draft_schema("candidate",material_ids=stale)
    assert refused.value.code == "unbound_source"


@pytest.mark.parametrize("kind", ["candidate","revise_candidate"])
def test_candidate_and_revision_local_checks_use_exact_scoped_ids(tmp_path,kind):
    repo,task,_,result = pending_candidate(tmp_path)
    scope = repo.candidate_material_ids(task)
    task = task.model_copy(update={"work_kind":kind})
    draft = result.draft.model_dump(mode="json")
    draft["kind"] = kind
    if kind == "revise_candidate":
        draft["revision"] = {"original_ids":["old-candidate"],"finding_keys":["original-finding"],
            "changed_locations":["scope"],"new_evidence_ids":[],"expected_resolution":"Independent reassessment is required."}
    before = deepcopy(draft)
    assert validate_draft(draft,task,material_ids=scope).candidate == result.draft.candidate
    assert draft == before
    draft["candidate"]["material_uses"][0]["evidence_ids"] = []
    with pytest.raises(FrameworkError) as empty:
        validate_draft(draft,task,material_ids=scope)
    assert empty.value.code == "unbound_source"
    draft["candidate"]["material_uses"][0]["evidence_ids"] = [scope["evidence_ids"][0]] * 2
    with pytest.raises(FrameworkError) as duplicate:
        validate_draft(draft,task,material_ids=scope)
    assert duplicate.value.code == "unbound_source"
