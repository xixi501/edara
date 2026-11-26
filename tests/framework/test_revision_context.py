"""Intent and exact diffs are observations, never inferred scientific acceptance."""
import json

from edara.framework.policy.revision_context import build
from tests.framework.test_research_versions import research, idea_request


def test_revision_context_keeps_intent_diff_and_only_supplied_review(research):
    db, service, contract = research
    db.execute(
        "CREATE TABLE IF NOT EXISTS policy_steps ("
        "step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, idempotency_key TEXT, "
        "observation_sha256 TEXT, action TEXT, decision_json TEXT, status TEXT, result_json TEXT, created_at TEXT)"
    )
    before = service.create_version(idea_request(contract))
    after = service.create_version(idea_request(contract, head=before['version_id'], key='revision',
        payload={**before['payload'], 'prediction': 'The revised contrast changes the measured outcome.'}))
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,"
        "decision_json,status,result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ('step','run',1,'key','obs','author_artifact',json.dumps({'reason':'Repair the comparison.',
         'proposed_change':'Change the prediction rather than repeat its limitation.'}),'done',
         json.dumps({'version_id':after['version_id']}),'2026-01-01'))
    db.conn.commit()
    problems = [{'problem_id':'p', 'stage':'idea', 'feedback':[{'target_version':after['version_id'],
        'source_version':before['version_id'], 'applicability':'awaiting_review'}]}]
    result = build(db.conn, [after], problems)
    item = result['attempts'][0]
    assert item['changed_paths'] == ['/prediction']
    assert item['intent']['reason'] == 'Repair the comparison.'
    assert item['subsequent_review'] == [] and item['review_state'] == 'inspect_exact_version'
    assert result['complete_history'] is False
    assert build(db.conn, [after], [])['attempts'] == []
