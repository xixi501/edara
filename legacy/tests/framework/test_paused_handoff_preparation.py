"""Explicit paused handoff through CLI and frozen preparation; no real service."""
import ast
import inspect
import json
import sqlite3
from types import SimpleNamespace

import pytest

from edara.framework import cli
from edara.framework.domain.contracts import FrameworkError
from edara.framework.runtime.ownership import own_run
from edara.framework.storage.async_calls import AsyncCalls
from tools import framework_live_attempt as attempt
from test_live_execution import live_workspace, install_sender, invoke
from test_live_profile import PARSER


def paused_response(tmp_path, monkeypatch):
    repo, config, _ = live_workspace(tmp_path, monkeypatch)
    install_sender(monkeypatch, ('{"action":"stop","reason":"Saved fixture response"}', "stop", 10))

    def fault(boundary, operation):
        if boundary == "after_response_saved":
            raise RuntimeError("offline interruption before settlement")

    with pytest.raises(RuntimeError, match="before settlement"):
        invoke(AsyncCalls(repo, fault=fault), repo.root_task().task_id + "/fixture")
    repo.report_failure(repo.root_task().task_id, "provider_http_error", "Retained engineering interruption")
    with own_run(repo.root):
        pass
    repo.pause(True)
    assert AsyncCalls(repo).rows()[0]["phase"] == "received_unsettled"
    return repo, config


def cli_arguments(tmp_path, repo, config):
    config_path, parser_path = tmp_path / "config.json", tmp_path / "parser.json"
    config_path.write_text(config.model_dump_json(), encoding="utf-8")
    parser_path.write_text(json.dumps(PARSER), encoding="utf-8")
    return ["live-run", "--workspace", str(repo.workspace.root), "--campaign", "shared-campaign",
        "--config", str(config_path), "--parser-config", str(parser_path), "--predecessor-run-id", repo.run_id]


def test_handoff_flag_defaults_off_and_requires_exact_predecessor(tmp_path, capsys):
    args = cli._parser().parse_args(["live-run", "--workspace", str(tmp_path), "--campaign", "c",
        "--config", "unused", "--parser-config", "unused"])
    assert args.handoff_paused_predecessor is False
    code = cli.main(["live-run", "--workspace", str(tmp_path), "--campaign", "c",
        "--config", "unused", "--parser-config", "unused", "--handoff-paused-predecessor"])
    assert code == 2
    assert "requires --predecessor-run-id" in json.loads(capsys.readouterr().err)["error"]["message"]
    prepare = attempt._parser().parse_args(["prepare", "--attempt", "52", "--repo", str(tmp_path),
        "--data-root", str(tmp_path), "--campaign", "c", "--predecessor-run-id", "predecessor",
        "--config-template", "unused", "--parser-template", "unused", "--papers-manifest", "unused",
        "--parser-cache-workspace", str(tmp_path), "--workspace", str(tmp_path)])
    assert prepare.handoff_paused_predecessor is False


def test_cli_and_preparation_share_qualification_and_preserve_unsettled_cost(tmp_path, monkeypatch, capsys):
    from edara.framework.runtime import host
    repo, config = paused_response(tmp_path, monkeypatch)
    args = cli_arguments(tmp_path, repo, config)
    for model in config.models.values():
        monkeypatch.setenv(model.credential_env, "explicit-offline-test-credential")
    with pytest.raises(FrameworkError) as rejected:
        attempt._predecessor_proof(repo.workspace.root, "shared-campaign", repo.run_id, config.model_dump(mode="json"))
    original_calls = AsyncCalls(repo).rows()
    assert cli.main(args) == 1
    failure = json.loads(capsys.readouterr().err)
    assert failure["error"]["code"] == rejected.value.code
    assert AsyncCalls(repo).rows() == original_calls
    proof = attempt._predecessor_proof(repo.workspace.root, "shared-campaign", repo.run_id,
        config.model_dump(mode="json"), handoff_paused_predecessor=True)
    assert proof["handoff_paused_predecessor"] is True and proof["predecessor_kind"] == "paused_engineering"
    created = []

    async def no_provider(new_repo, calls):
        created.append(new_repo)
        return {"run_id": new_repo.run_id, "calls": []}

    monkeypatch.setattr(host, "run", no_provider)
    assert cli.main([*args, "--handoff-paused-predecessor"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert len(created) == 1 and output["run_id"] == created[0].run_id
    assert AsyncCalls(created[0]).rows() == []
    assert AsyncCalls(repo).rows() == original_calls
    with repo.workspace.connection() as db:
        old = db.execute("SELECT paused,stopped FROM runs WHERE run_id=?", (repo.run_id,)).fetchone()
    assert tuple(old) == (1, 0)


def prepare_arguments(tmp_path, repo, config):
    fake_repo = tmp_path / "source"
    fake_repo.mkdir()
    (fake_repo / "pyproject.toml").write_text("[project]\nname='offline-fixture'\n", encoding="utf-8")
    cli_arguments(tmp_path, repo, config)
    return SimpleNamespace(attempt=52, repo=fake_repo, data_root=tmp_path / "data",
        workspace=repo.workspace.root, campaign="shared-campaign", predecessor_run_id=repo.run_id,
        config_template=tmp_path / "config.json", parser_template=tmp_path / "parser.json",
        papers_manifest=tmp_path / "papers.json", parser_cache_workspace=tmp_path / "parser-cache",
        host_parallel=4, handoff_paused_predecessor=False)


def test_prepare_rejects_ineligible_paused_run_before_expensive_freeze(tmp_path, monkeypatch):
    repo, config = paused_response(tmp_path, monkeypatch)
    args = prepare_arguments(tmp_path, repo, config)
    monkeypatch.setattr(attempt, "_project_environment", lambda _: {})
    monkeypatch.setattr(attempt, "_git", lambda _, *args: "" if args[0] == "status" else "fixture")
    monkeypatch.setattr(attempt, "_logged_command", lambda *a, **kw: pytest.fail("Ineligible predecessor reached wheel/environment freeze"))
    before = AsyncCalls(repo).rows()
    result = attempt.prepare_run(args)
    assert result["status"] == "failed" and result["error"]["code"].startswith("research_")
    assert not (attempt._run_dir(args.data_root, 52) / "wheel").exists()
    assert AsyncCalls(repo).rows() == before


def test_preparation_proof_uses_normal_readonly_identity_without_changing_ledger(tmp_path, monkeypatch):
    repo, config = paused_response(tmp_path, monkeypatch)
    database = repo.workspace.root / "application.sqlite"
    before = attempt._sha256(database)
    original_connect = sqlite3.connect
    opened = []

    def readonly_connect(path, *args, **kwargs):
        opened.append(str(path))
        assert kwargs.get("uri") and "mode=ro" in str(path)
        return original_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", readonly_connect)
    proof = attempt._predecessor_proof(repo.workspace.root, "shared-campaign", repo.run_id,
        config.model_dump(mode="json"), handoff_paused_predecessor=True)
    assert proof["predecessor_kind"] == "paused_engineering" and opened
    assert all("immutable" not in name for name in opened)
    assert attempt._sha256(database) == before
    # Normal SQLite readers may create WAL/shared-memory coordination files.
    # Their presence is not a ledger write; no frames or database bytes change.
    assert attempt._wal_bytes(database) == 0


def test_prepare_cannot_select_older_stopped_run_while_paused_current_exists(tmp_path, monkeypatch):
    from edara.framework.storage.live_repository import create_live_run
    older, config, _ = live_workspace(tmp_path, monkeypatch)
    with older.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,stop_reason='Offline stopped fixture' WHERE run_id=?", (older.run_id,))
    current = create_live_run(older.workspace, "shared-campaign", config, PARSER, predecessor_run_id=older.run_id)
    current.pause(True)
    args = prepare_arguments(tmp_path, older, config)
    monkeypatch.setattr(attempt, "_project_environment", lambda _: {})
    monkeypatch.setattr(attempt, "_git", lambda _, *args: "" if args[0] == "status" else "fixture")
    monkeypatch.setattr(attempt, "_logged_command", lambda *a, **kw: pytest.fail("Wrong historical predecessor reached expensive freeze"))
    result = attempt.prepare_run(args)
    assert result["status"] == "failed" and result["error"]["code"] == "research_lineage_active"
    assert not (attempt._run_dir(args.data_root, 52) / "wheel").exists()


def operator_templates(tmp_path):
    data = tmp_path / "data"
    template = data / attempt.TEMPLATE_RUN_RELATIVE
    template.mkdir(parents=True)
    start = '''import json
def main():
    ready = json.loads((ROOT / "release-ready.json").read_bytes())
    if marker:
        if False:
            if marker:
                unknown = dict(db.execute("SELECT phase,hold,slot_active,send_count FROM operations WHERE operation_id=?", ("00000000000000000000000000000000:policy/policy/1/0",)).fetchone())
                assert unknown == {"phase":"outcome_unknown", "hold":8342, "slot_active":1, "send_count":1}
                unknown_all = [dict(row) for row in db.execute("SELECT operation_id,phase,hold,slot_active,send_count FROM operations WHERE campaign_id=? AND phase='outcome_unknown' ORDER BY operation_id", (campaign,))]
                assert unknown_all == ready["all_unknown_preserved"]
                seal(intent_path, {"campaign_id":campaign})
        intent = json.loads(intent_path.read_bytes())
        prior = {row["run_id"] for row in intent["prior_runs"]}
        extras = [row for row in current if row["run_id"] not in prior]
        assert len(extras) <= 1
        if extras:
            repo = workspace.run(extras[0]["run_id"])
            repo.verify_source_version()
        else:
            repo = create_live_run(workspace, campaign, config, json.loads(parser_path.read_bytes()), predecessor_run_id=ready["predecessor_run_id"])
    identity = {"run_id":repo.run_id, "predecessor_run_id":ready["predecessor_run_id"]}
    return identity
'''
    (template / "start.py").write_text(start, encoding="utf-8")
    (template / "observe.py").write_text('"""Attempt 31: immutable fixture"""\n', encoding="utf-8")
    (template / "resume.py").write_text('''"""Attempt 31: immutable fixture"""
import contextlib
import io
import json
import sys
with contextlib.redirect_stdout(io.StringIO()) as output:
    result = main(["resume", "--workspace", identity["workspace"], "--run-id", repo.run_id, "--provider", "live"])
text = output.getvalue()
atomic_write_bytes(root / f"resume-{sequence}-stdout.jsonl", text.encode("utf-8"))
atomic_write_bytes(root / f"resume-{sequence}-result.json", canonical(json.loads(text)))
print(text, end="", flush=True)
raise SystemExit(result)
''', encoding="utf-8")
    return data, template


@pytest.mark.parametrize("explicit", [False, True])
def test_generated_start_freezes_explicit_mode_in_call_intent_and_identity(tmp_path, explicit):
    data, template = operator_templates(tmp_path)
    before = {path.name: path.read_bytes() for path in template.iterdir()}
    target = tmp_path / "new-attempt"
    target.mkdir()
    scripts, origin = attempt._generate_operator_scripts(data, target, 52, handoff_paused_predecessor=explicit)
    assert {path.name: path.read_bytes() for path in template.iterdir()} == before
    source = (target / "start.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    creation = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "create_live_run")
    keywords = {field.arg: field.value for field in creation.keywords}
    assert isinstance(keywords["handoff_paused_predecessor"], ast.Constant)
    assert keywords["handoff_paused_predecessor"].value is explicit
    assert ast.unparse(keywords["expected_predecessor_eligibility"]) == "ready['predecessor_proof']"
    assert f'assert ready["handoff_paused_predecessor"] is {explicit!r}' in source
    assert f'assert intent["handoff_paused_predecessor"] is {explicit!r}' in source
    assert source.count(f'"handoff_paused_predecessor":{explicit!r}') == 2
    assert scripts["start.py"] == attempt._sha256(target / "start.py")
    assert origin["handoff_paused_predecessor"] is explicit


def test_generate_refuses_template_without_explicit_creation_anchor(tmp_path):
    data, template = operator_templates(tmp_path)
    path = template / "start.py"
    path.write_text(path.read_text(encoding="utf-8").replace('predecessor_run_id=ready["predecessor_run_id"]', 'predecessor_run_id=other'), encoding="utf-8")
    target = tmp_path / "new-attempt"
    target.mkdir()
    with pytest.raises(attempt.ToolFailure) as error:
        attempt._generate_operator_scripts(data, target, 52, handoff_paused_predecessor=True)
    assert error.value.code == "operator_template_changed"


@pytest.mark.parametrize("cli_code,stdout,stderr,expected_code,expected_error,stream", [
    (0, '{"run_id":"fixture","stopped":false}\n', 'RuntimeWarning: fixture\n', 0, None, "stdout"),
    (3, "", 'RuntimeWarning: fixture\n{"error":{"code":"execution_error","message":"database is locked"}}\n',
     3, "execution_error", "stderr"),
    (3, "", 'RuntimeWarning: fixture\n{\n  "error": {"code":"execution_error","message":"locked"}\n}\nLater warning\n',
     3, "execution_error", "stderr"),
    (3, 'partial non-JSON text\n', 'original CLI diagnostic\n', 3, "invalid_cli_output", None),
    (0, "", 'original CLI diagnostic\n', 1, "invalid_cli_output", None),
    (0, '{"error":{"code":"execution_error","message":"bad return code"}}\n', "",
     1, "execution_error", "stdout"),
    (3, '{"run_id":"fixture","stopped":false}\n', 'nonzero CLI diagnostic\n',
     3, "cli_execution_failed", "stdout"),
    (0, '{"run_id":"fixture"}\n{"run_id":"other"}\n', "", 1, "invalid_cli_output", None),
])
def test_generated_resume_preserves_cli_result_and_diagnostics(
    tmp_path, cli_code, stdout, stderr, expected_code, expected_error, stream,
):
    from types import SimpleNamespace
    import sys
    data, template = operator_templates(tmp_path)
    original = (template / "resume.py").read_bytes()
    target = tmp_path / "resume-output"
    target.mkdir()
    attempt._generate_operator_scripts(data, target, 60)
    invocations = []

    def fake_main(arguments):
        invocations.append(arguments)
        print(stdout, end="")
        print(stderr, end="", file=sys.stderr)
        return cli_code

    namespace = {"root": target, "sequence": 2, "repo": SimpleNamespace(run_id="fixture"),
        "identity": {"workspace": "unused-fake-workspace"}, "main": fake_main,
        "atomic_write_bytes": lambda path, content: path.write_bytes(content),
        "canonical": attempt._canonical}
    with pytest.raises(SystemExit) as stopped:
        exec(compile((target / "resume.py").read_text(encoding="utf-8"), str(target / "resume.py"), "exec"), namespace)
    assert stopped.value.code == expected_code
    assert invocations == [["resume", "--workspace", "unused-fake-workspace", "--run-id", "fixture", "--provider", "live"]]
    assert (template / "resume.py").read_bytes() == original
    assert (target / "resume-2-stdout.jsonl").read_bytes() == stdout.encode("utf-8")
    assert (target / "resume-2-stderr.log").read_bytes() == stderr.encode("utf-8")
    saved = json.loads((target / "resume-2-result.json").read_bytes())
    assert saved.get("error", {}).get("code") == expected_error
    if expected_error == "execution_error":
        assert saved["error"]["message"] in {"database is locked", "locked", "bad return code"}
    assert saved["operator_execution"] == {"cli_exit_code": cli_code, "exit_code": expected_code,
        "result_stream": stream, "stdout_file": "resume-2-stdout.jsonl", "stderr_file": "resume-2-stderr.log"}


def test_generate_refuses_changed_resume_result_capture(tmp_path):
    data, template = operator_templates(tmp_path)
    (template / "resume.py").write_text("print('unrecognized resume wrapper')\n", encoding="utf-8")
    target = tmp_path / "changed-resume"
    target.mkdir()
    with pytest.raises(attempt.ToolFailure) as error:
        attempt._generate_operator_scripts(data, target, 60)
    assert error.value.code == "operator_template_changed"


def test_generated_creation_rejects_changed_proof_before_handoff_writes(tmp_path, monkeypatch):
    from edara.framework.storage.live_repository import create_live_run
    repo, config = paused_response(tmp_path, monkeypatch)
    proof = attempt._predecessor_proof(repo.workspace.root, "shared-campaign", repo.run_id,
        config.model_dump(mode="json"), handoff_paused_predecessor=True)
    data, _ = operator_templates(tmp_path)
    target = tmp_path / "new-attempt"
    target.mkdir()
    attempt._generate_operator_scripts(data, target, 52, handoff_paused_predecessor=True)
    tree = ast.parse((target / "start.py").read_text(encoding="utf-8"))
    creation = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "create_live_run")
    parser = tmp_path / "parser.json"
    parser.write_text(json.dumps(PARSER), encoding="utf-8")
    with repo.workspace.transaction() as db:
        db.execute("UPDATE failures SET message='New retained diagnostic without any fee change' WHERE run_id=?", (repo.run_id,))
    original_calls = AsyncCalls(repo).rows()
    with pytest.raises(FrameworkError) as error:
        eval(compile(ast.Expression(creation), str(target / "start.py"), "eval"), {
            "create_live_run": create_live_run, "workspace": repo.workspace, "campaign": "shared-campaign",
            "config": config, "json": json, "parser_path": parser,
            "ready": {"predecessor_run_id": repo.run_id, "predecessor_proof": proof}})
    assert error.value.code == "predecessor_snapshot_changed"
    assert AsyncCalls(repo).rows() == original_calls
    with repo.workspace.connection() as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "current"


@pytest.mark.parametrize("tamper", [None, "mode", "proof_hash", "stored_proof"])
def test_generated_start_reuses_interrupted_identity_without_new_creation(tmp_path, monkeypatch, tamper):
    from edara.framework.storage.live_repository import create_live_run
    repo, config = paused_response(tmp_path, monkeypatch)
    proof = attempt._predecessor_proof(repo.workspace.root, "shared-campaign", repo.run_id,
        config.model_dump(mode="json"), handoff_paused_predecessor=True)
    with repo.workspace.connection() as db:
        prior = [dict(row) for row in db.execute("SELECT run_id,paused,stopped FROM runs WHERE campaign_id='shared-campaign'")]
    created = create_live_run(repo.workspace, "shared-campaign", config, PARSER,
        predecessor_run_id=repo.run_id, handoff_paused_predecessor=True)
    with repo.workspace.connection() as db:
        current = [dict(row) for row in db.execute("SELECT run_id,paused,stopped FROM runs WHERE campaign_id='shared-campaign'")]
    data, _ = operator_templates(tmp_path)
    target = tmp_path / "launch"
    target.mkdir()
    attempt._write_json(target / "predecessor-proof.json", proof)
    ready = {"handoff_paused_predecessor": True, "predecessor_run_id": repo.run_id,
             "predecessor_proof": proof}
    attempt._write_json(target / "release-ready.json", ready)
    intent = {"handoff_paused_predecessor": tamper != "mode", "prior_runs": prior,
        "predecessor_proof_sha256": "wrong" if tamper == "proof_hash" else attempt._sha256(target / "predecessor-proof.json"),
        "at": 1234}
    intent_path = target / "launch-intent.json"
    attempt._write_json(intent_path, intent)
    if tamper == "stored_proof":
        with repo.workspace.transaction() as db:
            db.execute("DELETE FROM metadata WHERE key=?", ("paused-branch-predecessor:" + created.run_id,))
    original_intent = intent_path.read_bytes()
    calls_before = AsyncCalls(repo).rows()
    attempt._generate_operator_scripts(data, target, 52, handoff_paused_predecessor=True)
    namespace = {"ROOT": target, "marker": True, "intent_path": intent_path,
        "workspace": repo.workspace, "campaign": "shared-campaign", "config": config,
        "current": current, "sha": attempt._sha256,
        "create_live_run": lambda *a, **kw: pytest.fail("Interrupted launch created another run"),
        "seal": lambda *a, **kw: pytest.fail("Interrupted launch refreshed the original intent")}
    exec(compile((target / "start.py").read_text(encoding="utf-8"), str(target / "start.py"), "exec"), namespace)
    if tamper:
        with pytest.raises(AssertionError):
            namespace["main"]()
    else:
        identity = namespace["main"]()
        assert identity["run_id"] == created.run_id and identity["predecessor_run_id"] == repo.run_id
        assert identity["handoff_paused_predecessor"] is True
        assert identity["predecessor_proof_sha256"] == intent["predecessor_proof_sha256"]
    assert intent_path.read_bytes() == original_intent
    assert AsyncCalls(repo).rows() == calls_before
    with repo.workspace.connection() as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 2


@pytest.mark.parametrize("exhausted", [False, True])
def test_generation_budget_excludes_evaluation_and_retains_unsettled_hold(tmp_path, monkeypatch, exhausted):
    repo, configuration, clock = live_workspace(tmp_path, monkeypatch, expensive=True)
    output = 11000 if exhausted else 1000
    sent = install_sender(monkeypatch,
        ('{"action":"stop","reason":"Recorded offline billing fixture"}', "stop", 13000),
        ('{"action":"stop","reason":"Recorded offline billing fixture"}', "stop", output))
    invoke(AsyncCalls(repo), "settled-generation", output_limit=13000)
    clock.advance()
    if exhausted:
        invoke(AsyncCalls(repo), "remaining-generation", output_limit=output)
    else:
        def fault(boundary, operation):
            if boundary == "after_response_saved":
                raise RuntimeError("captured response with unsettled fee")
        with pytest.raises(RuntimeError, match="unsettled fee"):
            invoke(AsyncCalls(repo, fault=fault), "remaining-generation", output_limit=output)
    assert len(sent) == 2
    original = AsyncCalls(repo).rows()
    balance = attempt.read_generation_balance(repo.workspace.root, "shared-campaign",
        configuration.generation_limit_microusd)
    assert balance == {"limit_microusd": 24_000_000,
        "spent_microusd": 24_000_000 if exhausted else 13_000_000,
        "held_microusd": 0 if exhausted else 1_000_000,
        "available_microusd": 0 if exhausted else 10_000_000}
    snapshot = attempt.read_ledger_snapshot(repo.workspace.root, "shared-campaign", repo.run_id)
    budget = attempt._budget_state(snapshot, configuration.model_dump(mode="json"), generation_balance=balance)
    assert budget["generation"] == balance
    assert budget["available_microusd"] == balance["available_microusd"] + 6_000_000
    assert budget["generation_available_microusd"] == balance["available_microusd"]
    assert budget["ready"] is not exhausted
    # Execute the actual preparation call expression with only its external
    # wire builder replaced; this catches accidentally passing campaign money.
    tree = ast.parse(inspect.getsource(attempt.prepare_run))
    wire_call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name) and node.func.id == "_wire_preview")
    supplied = eval(compile(ast.Expression(wire_call), "<actual prepare wire budget>", "eval"), {
        "_wire_preview": lambda *args: args[-1], "target": tmp_path, "python": "unused",
        "environment": {}, "configuration": configuration.model_dump(mode="json"), "requests": [],
        "arguments": SimpleNamespace(campaign="shared-campaign", predecessor_run_id=repo.run_id), "budget": budget})
    assert supplied == balance["available_microusd"]
    assert supplied != budget["available_microusd"]
    assert AsyncCalls(repo).rows() == original
