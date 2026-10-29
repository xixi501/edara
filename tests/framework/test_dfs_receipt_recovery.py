"""Real DFS Policy actions recover committed facts across a lost caller receipt."""
from copy import deepcopy
import json
import time

import pytest

from edara.framework.experiments import store
from edara.framework.policy import research_tree as tree
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.research.fake import fake_reviewers
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher
from tests.framework.test_research_dfs import idea
from tests.framework.test_research_dfs_loop import dfs_loop_fixture
from tests.framework.test_research_recovery import FixtureCrash
from tests.framework.test_policy_recovery import _resume
from tests.framework.test_research_versions import research


def make_loop(f, *, policy=None, reviewers=None, run_id=None, execution_id=None):
    dispatcher = TracingDispatcher(f['db'].path.parent, mode='fake', experiment_clients=f['clients'],
        reviewers=reviewers or fake_reviewers(f['db']), experiment_backend=f['backend'], experiment_transport=f['transport'])
    chosen = policy or f['policy']
    return PolicyLoop(f['db'].path.parent, chosen, dispatcher, mode='fake', execute=True,
        audit_model=chosen, budget_microusd=100000, config=f['config'], run_id=run_id, execution_id=execution_id)


def immutable_facts(db):
    return {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')]
            for table in ('calls', 'research_versions', 'research_review_attempts', 'research_review_bundles',
                          'policy_research_tree_events')}


def assert_prior_facts(db, before):
    for table, original in before.items():
        current = [dict(r) for r in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')]
        assert current[:len(original)] == original, table


def assert_ready_replay(f, result, *, policy=None, reviewers=None):
    db = f['db']
    before = immutable_facts(db)
    count = {table: db.fetchone('SELECT COUNT(*) n FROM ' + table)['n'] for table in
             ('execution_attempts', 'execution_effects', 'execution_scopes')}
    scopes = [dict(r) for r in db.fetchall('SELECT * FROM execution_scopes ORDER BY rowid')]
    author_calls, implementation_calls, downloads = len(f['designer'].requests), len(f['implementer'].requests), len(f['downloads'])
    loop = make_loop(f, policy=policy, reviewers=reviewers, run_id=result['run_id'], execution_id=result['execution_id'])
    again = loop.run()
    assert again['status'] in {'completed', 'preparation_ready'}, again
    assert tree.view(db.conn)['status'] == 'preparation_ready'
    assert immutable_facts(db) == before
    assert {table: db.fetchone('SELECT COUNT(*) n FROM ' + table)['n'] for table in count} == count
    assert [dict(r) for r in db.fetchall('SELECT * FROM execution_scopes ORDER BY rowid')] == scopes
    assert (len(f['designer'].requests), len(f['implementer'].requests), len(f['downloads'])) == (author_calls, implementation_calls, downloads)
    assert not store.values(db.conn, 'commitments')
    assert all(request['task_kind'] != 'experiment' for request in f['backend'].requests)


def metrics(f, result):
    """Reusable measured output for the later multi-Topic offline acceptance."""
    from edara.framework.execution.service import RuntimeService
    db = f['db']
    return {'recorded_calls': db.fetchone('SELECT COUNT(*) n FROM calls')['n'],
        'recorded_effects': db.fetchone('SELECT COUNT(*) n FROM execution_effects')['n'],
        'recorded_attempts': db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'],
        'budget': RuntimeService(db.conn).budget('run:' + result['execution_id']),
        'tree_status': tree.view(db.conn)['status'],
        'wait_states': [dict(r) for r in db.fetchall("SELECT status,COUNT(*) n FROM policy_steps WHERE policy_run_id=? AND status IN ('resource_waiting','output_waiting','technical_waiting','paused') GROUP BY status", (result['run_id'],))]}


@pytest.mark.parametrize('boundary', ['focus', 'author'])
def test_committed_route_or_plan_recovers_same_policy_step_without_rebuy(research, monkeypatch, boundary):
    started = time.monotonic()
    f = dfs_loop_fixture(research, monkeypatch)
    db = f['db']
    crashed = []
    if boundary == 'focus':
        from edara.framework.policy import actions
        original = actions.finish_job
        def finish(database, job_id, **kwargs):
            job = database.fetchone('SELECT kind,payload FROM jobs WHERE job_id=?', (job_id,))
            if not crashed and job['kind'] == 'policy_focus_candidate':
                receipt = database.fetchone('SELECT * FROM policy_research_tree_events WHERE event_key=?', (job_id + ':tree',))
                assert receipt is not None
                crashed.append(job_id)
                raise FixtureCrash('Caller disappeared after route event committed')
            return original(database, job_id, **kwargs)
        monkeypatch.setattr(actions, 'finish_job', finish)
    else:
        original = tree.register_version
        def register(conn, version, *args, **kwargs):
            identity = version if isinstance(version, str) else version['version_id']
            stored = f['service'].get_version(identity)
            if not crashed and stored['kind'] == 'experiment_plan':
                assert db.fetchone('SELECT * FROM research_commands WHERE json_extract(result_json,\'$.version_id\')=?', (identity,))
                crashed.append(identity)
                raise FixtureCrash('Caller disappeared after immutable Plan version committed')
            return original(conn, version, *args, **kwargs)
        monkeypatch.setattr(tree, 'register_version', register)
    first = make_loop(f)
    with pytest.raises(FixtureCrash):
        first.run()
    assert len(crashed) == 1
    original_facts = immutable_facts(db)
    from edara.framework.execution.service import RuntimeService
    budget_limit = RuntimeService(db.conn).budget('run:' + first.execution_id)['limit_microusd']
    _resume(db, first, key='dfs-receipt-resume-' + boundary)
    second = make_loop(f, run_id=first.run_id, execution_id=first.execution_id)
    result = second.run()
    assert result['status'] == 'preparation_ready', result
    assert_prior_facts(db, original_facts)
    assert len(f['designer'].requests) == 1 and len(f['downloads']) == 1
    assert len(f['policy'].selections) == 3
    assert RuntimeService(db.conn).budget('run:' + first.execution_id)['limit_microusd'] == budget_limit == 100000
    recovered = db.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE policy_run_id=? AND status='done_recovered'", (first.run_id,))['n']
    assert recovered >= 1
    assert next(b for b in tree.view(db.conn)['branches'] if b['artifact_id'] == f['sibling']['artifact_id'])['state'] == 'unexplored'
    assert_ready_replay(f, result)
    print(json.dumps({'boundary': boundary, 'status': result['status'], 'seconds': time.monotonic() - started,
        'policy_calls': len(f['policy'].selections), 'author_calls': len(f['designer'].requests),
        'implementation_calls': len(f['implementer'].requests), 'fixed_http_downloads': len(f['downloads']),
        'recovered_steps': recovered, 'subject_calls': 0, 'duplicate_author_calls': 0, 'duplicate_downloads': 0,
        **metrics(f, result)}))


def rejected_path_fixture(research, monkeypatch):
    """Keep the ready-path fixture, adding a higher-priority explicitly rejected route."""
    f = dfs_loop_fixture(research, monkeypatch)
    db, service, contract = research
    rejected = idea(service, contract, 'first-rejected-idea')
    f['science'].sync_families()
    reviewers = fake_reviewers(db)
    for reviewer in reviewers:
        original = reviewer.client.response
        def response(packet, original=original):
            output = original(packet)
            if packet['packet']['target']['version_id'] == rejected['version_id']:
                item = output['items']['alignment']
                item.update(verdict='misaligned', reason='The proposed contrast does not test its stated mechanistic proposition.',
                            required_changes=['Choose a different scientific route.'])
            return output
        reviewer.client.response = response
    class Policy(ObservingPolicy):
        def select(self, offers, observation, **kwargs):
            self.observations.append(deepcopy(observation))
            state = observation['research_tree']
            if not state['active_branch_id']:
                offer = next(o for o in offers if o['enabled'] and o['operation'] == 'activate_path' and o['target_version'] == rejected['version_id'])
                order = [rejected['version_id'], f['first']['version_id'], f['sibling']['version_id']]
                task = {'purpose': 'Investigate the highest-priority path before its alternatives.',
                        'candidate_refs': [next(k for k, v in offer['catalog'].items() if v['id'] == identity) for identity in order]}
            elif rejected['version_id'] in state['active_version_ids']:
                qualification = service.eligibility(rejected['version_id'])
                if qualification['qualification'] == 'ineligible':
                    offer = next(o for o in offers if o['enabled'] and o['operation'] == 'backtrack' and o['target_version'] == rejected['version_id'])
                    task = {'purpose': 'The completed independent Review explicitly rejects this scientific route.',
                            'basis_kind': 'review_rejection', 'basis_ref': qualification['review_bundle_id']}
                else:
                    offer = next(o for o in offers if o['enabled'] and o['action'] == 'review_version' and o['target_version'] == rejected['version_id'])
                    task = {'purpose': 'Independently review the prioritized route before further work.'}
            else:
                selected = f['policy'].select(offers, observation, **kwargs)
                self.selections.append(selected)
                return selected
            selected = OfferSelection(offer_id=offer['offer_id'], reason=task['purpose'], research_task=task)
            self.selections.append(selected)
            return selected
    return f, rejected, Policy(lambda _: None), reviewers


def test_scientific_backtrack_receipt_recovery_then_first_ready_preserves_rejection(research, monkeypatch):
    started = time.monotonic()
    f, rejected, policy, reviewers = rejected_path_fixture(research, monkeypatch)
    db = f['db']
    from edara.framework.policy import actions
    original = actions.finish_job
    crashed = []
    def finish(database, job_id, **kwargs):
        job = database.fetchone('SELECT kind,payload FROM jobs WHERE job_id=?', (job_id,))
        params = json.loads(job['payload']).get('decision', {}).get('parameters', {})
        if not crashed and job['kind'] == 'policy_focus_candidate' and params.get('tree_operation') == 'backtrack':
            receipt = database.fetchone('SELECT * FROM policy_research_tree_events WHERE event_key=?', (job_id + ':tree',))
            assert receipt and json.loads(receipt['result_json'])['operation'] == 'backtrack'
            crashed.append(job_id)
            raise FixtureCrash('Caller disappeared after scientific backtrack committed')
        return original(database, job_id, **kwargs)
    monkeypatch.setattr(actions, 'finish_job', finish)
    first = make_loop(f, policy=policy, reviewers=reviewers)
    with pytest.raises(FixtureCrash):
        first.run()
    original_facts = immutable_facts(db)
    rejection = deepcopy(f['service'].eligibility(rejected['version_id']))
    assert rejection['qualification'] == 'ineligible' and rejection['review_completed']
    _resume(db, first, key='dfs-backtrack-receipt-resume')
    result = make_loop(f, policy=policy, reviewers=reviewers, run_id=first.run_id, execution_id=first.execution_id).run()
    assert result['status'] == 'preparation_ready', result
    assert_prior_facts(db, original_facts)
    assert f['service'].eligibility(rejected['version_id']) == rejection
    states = {b['artifact_id']: b['state'] for b in tree.view(db.conn)['branches']}
    assert states[rejected['artifact_id']] == 'abandoned'
    assert states[f['sibling']['artifact_id']] == 'unexplored'
    assert sum(json.loads(r['result_json'])['operation'] == 'backtrack' for r in db.fetchall('SELECT result_json FROM policy_research_tree_events')) == 1
    assert len(f['designer'].requests) == 1 and len(f['downloads']) == 1
    assert_ready_replay(f, result, policy=policy, reviewers=reviewers)
    print(json.dumps({'status': result['status'], 'seconds': time.monotonic() - started,
        'scientific_backtracks': 1, 'policy_calls': len(policy.selections), 'plan_author_calls': len(f['designer'].requests),
        'subject_calls': 0, 'duplicate_downloads': 0, 'unexplored_candidates': 1, **metrics(f, result)}))
