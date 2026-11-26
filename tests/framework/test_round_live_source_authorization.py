"""Live source entry verifies its own current Policy action, not a search-only role."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.db import now
from edara.framework.policy import research_rounds, tree_store
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.policy.entrypoints import finish_job
from edara.framework.research.policy import LIGHT_POLICY, active_policy
from edara.framework.research.service import ResearchService
from edara.framework.scout.admission import AdmissionRunner
from edara.framework.scout.db import ensure_schema as ensure_scout_schema
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_rounds import CAP, make_round_request, policy_config, research, start_round

TEXT = 'The observed procedure retains bounded capacity under the declared source condition.'


def test_live_current_round_unscreened_source_requires_exact_original_policy_action(research, monkeypatch):
    db, service, contract = research
    ensure_scout_schema(db)
    with db.transaction() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_runs ("
            "policy_run_id TEXT PRIMARY KEY, workspace TEXT, mode TEXT, policy_model TEXT, audit_model TEXT, "
            "max_steps INTEGER, budget_microusd INTEGER, config_sha256 TEXT, status TEXT, started_at TEXT, execution_id TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps ("
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, "
            "observation_sha256 TEXT, action TEXT, decision_json TEXT, status TEXT, decision_job_id TEXT, "
            "action_job_id TEXT, created_at TEXT)"
        )
    receipt = start_round(db, make_round_request(db, service, contract))
    hit, wrong = 'sh-target-1', 'sh-wrong-2'
    stamp = now()
    for hid, title in ((hit, 'Target Selected Source'), (wrong, 'Other Unscreened Source')):
        db.execute(
            "INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (hid, 'q-round', 'fixture', hid, title, 'Fixture', '2026', f'https://example.invalid/{hid}',
             'A bounded source abstract.', 'reference', hid, stamp),
        )
    db.conn.commit()
    profile = _profile()
    document = db.path.parent / 'live-round-selected-source.md'
    document.write_text('## Method\n\n' + TEXT + '\n')
    authorizations = []
    original = AdmissionRunner._metadata_read_authorization

    def authorized(runner, identity, step_id):
        before = runner.db.conn.total_changes
        for invalid_hit, invalid_step in [(wrong, step_id), (identity, 'foreign-policy-step')]:
            with pytest.raises(FrameworkError) as denied:
                original(runner, invalid_hit, invalid_step)
            assert denied.value.code == 'metadata_read_not_authorized'
        assert runner.db.conn.total_changes == before
        proof = original(runner, identity, step_id)
        assert proof['authorization'] == 'policy_program_verified_source_read'
        assert not proof['audit_performed'] and not proof['scientific_acceptance']
        assert runner._hit(identity)['status'] == 'reference'
        authorizations.append(proof)
        return proof

    monkeypatch.setattr(AdmissionRunner, '_metadata_read_authorization', authorized)
    sent = []

    async def send(prepared, configured):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(packet)
        if 'section_text' in packet:
            value = {'atoms': [{'claim': TEXT, 'mechanism': 'Retain the declared bounded capacity.',
                'conditions': ['Only the declared source condition'], 'effect': 'Capacity remains bounded.',
                'quote': TEXT, 'limitations': ['No external generalization is established.']}], 'statements': []}
        elif 'atoms' in packet and 'statements' in packet:
            value = {'relations': []}
        elif 'sections' in packet:
            value = {'section_ids': [x['section_id'] for x in packet['sections']], 'reason': 'Read the fixed selected source method.'}
        else:
            raise AssertionError(('Unexpected fixed HTTP request', list(packet)))
        return _raw(prepared, content=json.dumps(value), model=configured.model)

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-live-source-auth')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)

    cfg = {**policy_config(receipt), 'mode': 'live',
           'policy_model_config': profile.model_dump(mode='json'),
           'supplement_admission_model_config': profile.model_dump(mode='json')}
    run_id = 'run-live-source-auth'
    step_id = 'step-admit-1'
    dec_job_id = 'job-dec-admit-1'
    act_job_id = 'job-act-admit-1'
    decision = {'action': 'admit_evidence', 'target': hit,
                'review_policy_version': active_policy(db.conn) or LIGHT_POLICY,
                'parameters': {'hit_id': hit, 'purpose': 'Extract the exact selected source conditions.'}}
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config=cfg, budget_microusd=100_000) as execution:
        exec_id = execution['execution_id']
        _ensure_mandate(db.conn, contract['version_id'])
        tree_store.ensure_tree_schema(db.conn)
        db.execute(
            "INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, str(db.path.parent), 'live', 'fixture', 'fixture', 1, 100_000, 'sha', 'running', stamp, exec_id),
        )
        db.execute(
            "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,execution_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (dec_job_id, 'research', 'policy_decision', 'policy', 'done',
             json.dumps({'step_id': step_id, 'policy_run_id': run_id}), json.dumps(decision), exec_id, stamp),
        )
        db.execute(
            "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,execution_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (act_job_id, 'research', 'policy_admit_evidence', 'policy_dispatch', 'running',
             json.dumps({'decision': decision}), exec_id, stamp),
        )
        db.execute(
            "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,decision_job_id,action_job_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (step_id, run_id, 1, 'k-admit-1', 'obs-sha', 'admit_evidence', json.dumps(decision), 'running', dec_job_id, act_job_id, stamp),
        )
        db.conn.commit()
        runner = AdmissionRunner(db.path.parent)
        try:
            with job_scope(db, act_job_id, reference_existing=True):
                admitted_res = runner.run(hit, document=document, mode='live',
                                          model_config=profile.model_dump(mode='json'),
                                          budget_microusd=100_000, metadata_step_id=step_id)
            finish_job(db, act_job_id, status='done', result=admitted_res)
            db.event('policy', 'source_action_completed', act_job_id, {'result': admitted_res})
        finally:
            runner.close()
    actual = db.fetchone('SELECT status,admission_status,admitted_paper_id FROM scout_hits WHERE hit_id=?', (hit,))
    assert actual['admission_status'] == 'admitted'
    assert authorizations and research_rounds.allows_paper(db.conn, actual['admitted_paper_id'])
    assert authorizations[0]['execution_id'] == exec_id
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == 0
    assert len(sent) >= 1
