"""Actual Policy/Review/preparation loop with fixed HTTP and receipt recovery."""
from copy import deepcopy
import json
import time

import httpx
import pytest

from edara.framework.experiments import store
from edara.framework.experiments.resources import ResourceService
from edara.framework.experiments.service import ExperimentService
from edara.framework.policy import research_tree as tree
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from tests.framework.experiment_fixture import JSONClient, implementation, make_version
from tests.framework.test_policy_experiments import plan_author_output
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy, TracingDispatcher
from tests.framework.test_preparation_loop import ReceiptBackend, config
from tests.framework.test_preparation_responsibility import POLICY
from tests.framework.test_research_dfs import CONFIG, idea, method
from tests.framework.test_research_versions import research, approve


def dfs_loop_fixture(research, monkeypatch, *, blocked_first=False):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(policy_version='research-stage/light-plan-v1', author_review_routing='author-review/v1'),
        idempotency_key='dfs-light', execution_context={'source':'test','actor':'fixture'})
    first, sibling = idea(service, contract, 'preferred-idea'), idea(service, contract, 'unexplored-idea')
    approve(db, service, first)
    selected_method = method(service, contract, first, 'preferred-method'); approve(db, service, selected_method)
    proposal = make_version(service, contract, 'proposal', {'title':'A bounded prospective observation',
        'problem':'The mechanism is not measured.', 'gap':'A controlled observation is missing.',
        'idea':'Measure the bounded contrast.', 'method':['Measure each independent unit.'],
        'validation':['Report every declared observation.'], 'rq_coverage':{'rq-1':'direct'}}, [selected_method['version_id']])
    approve(db, service, proposal)
    rejected, rejection = None, None
    if blocked_first:
        rejected = idea(service, contract, 'first-priority-rejected')
        rejection = approve(db, service, rejected, overrides={'alignment':'misaligned'})
    science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(contract['version_id']); science.sync_families()
    ExperimentService(db.conn).initialize()
    cfg = config(True) | CONFIG
    cfg['preparation']['responsibility_policy'] = POLICY
    cfg['policy_protocol'] = 'research/offers-v2'
    backend = ReceiptBackend(db.conn)
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    downloads = []
    transport = httpx.MockTransport(lambda request: (downloads.append(str(request.url)) or httpx.Response(200, content=b'fixed synthetic material')))

    class Designer(FakeStageClient):
        def response(self, packet):
            value = {'proposal_version_id':proposal['version_id'], 'mandate_version':packet['mandate_version'],
                'rq_ids':['rq-1'], 'purpose':'feasibility', 'objective':'Measure the declared bounded contrast.',
                'hypothesis':'The contrast changes the observed measurements.', 'conditions':['observed'],
                'falsification':'Measurements fail to show a difference.', 'independent_unit':'case_id',
                'sampling_plan':'Use all fixed cases once.', 'sample_size_rationale':'Feasibility only; no population claim.',
                'units':['u1','u2'], 'randomization':'Fixed order without causal inference.',
                'protocol':[{'node_id':'preflight','kind':'compute','purpose':'Check frozen inputs'},
                            {'node_id':'measure','kind':'model','purpose':'Measure independent input','user':'Return the observation','dependencies':['preflight']}],
                'analysis':{'estimand':'Mean observed measurement','metrics':['measurement'],'independent_unit':'case_id',
                    'aggregation':'Mean over independent cases','missing_rule':'error','uncertainty_method':'Descriptive only',
                    'interpretation_rules':['Report observations without hypothesis confirmation']},
                'resource_requirements':{'cpu':True}, 'stop_conditions':['Stop at declared resource bounds'],
                'decision_rules':['Decide whether a stronger study is needed.']}
            return plan_author_output(packet, value)

    def prepare(packet):
        history = packet['history']
        if not history:
            return {'action':'fetch_file','reason':'Acquire the fixed synthetic material',
                    'parameters':{'url':'https://fixture.invalid/material','purpose':'Prepare fixed input'}}
        if len(history) == 1:
            return {'action':'prepare_environment','reason':'Prepare a synthetic reproducible environment',
                'parameters':{'image_reference':'fixture:latest','plan_version_id':packet['plan_version_id'],
                    'files':{'ready.py':'print(1)'},'commands':[['python','ready.py']],'imports':[]}}
        if not any(h['action']=='submit_implementation' for h in history):
            value = implementation(packet['plan_version_id'])
            value['environment'] = {'environment_id':next(h['outcome']['id'] for h in history if h['action']=='prepare_environment')}
            value['files']['preflight.py'] = '# synthetic precondition'
            value['protocol_mapping']['preflight'] = 'preflight.py'
            value['node_schemas'] = {'preflight':{'input':{'type':'object'},'output':{'type':'object','required':['ready']}}}
            value['execution_schedule'] = {'plan_version_id':packet['plan_version_id'],'slots':[{
                'slot_id':'measure','node_id':'measure','profile_version':'subject','unit_id':'u1','condition':'observed'}], 'max_calls_by_profile':{'subject':1}}
            written = {h['outcome']['path'] for h in history if h['action']=='put_draft_file'}
            for path, content in value['files'].items():
                if path not in written:
                    return {'action':'put_draft_file','reason':'Save an unaccepted implementation file',
                            'parameters':{'path':path,'content':content,'expected_version':None}}
            value.pop('files'); value.pop('analysis_definition', None)
            value['manifest_id'] = next(h['outcome']['manifest_id'] for h in reversed(history) if h['action']=='put_draft_file')
            return {'action':'submit_implementation','reason':'Submit the frozen draft manifest','implementation':value}
        bundle = next(h['outcome']['id'] for h in history if h['action']=='submit_implementation')
        if not any(h['action']=='run_preflight' for h in history):
            return {'action':'run_preflight','reason':'Check only the synthetic prerequisite',
                    'parameters':{'implementation_id':bundle,'node_id':'preflight','input':{'fixture':True}}}
        if not any(h['action']=='verify_implementation' for h in history):
            return {'action':'verify_implementation','reason':'Request independent implementation verification','parameters':{'implementation_id':bundle}}
        return {'action':'finish','reason':'Preparation is complete without subjects','parameters':{'implementation_id':bundle}}

    class Policy(ObservingPolicy):
        def select(self, offers, observation, **kwargs):
            self.observations.append(deepcopy(observation))
            state = observation['research_tree']
            if not state['active_branch_id']:
                chosen = rejected or first
                offer = next(o for o in offers if o['enabled'] and o['action']=='focus_candidate' and o['target_version']==chosen['version_id'])
                task = {'purpose':'Prioritize this hypothesis while preserving the alternative',
                    'candidate_refs':[next(k for k,v in offer['catalog'].items() if v['id']==identity) for identity in
                        ([rejected['version_id']] if rejected else []) + [first['version_id'], sibling['version_id']]]}
            elif rejected and rejected['version_id'] in state['active_version_ids']:
                offer = next(o for o in offers if o['enabled'] and o['operation']=='backtrack' and o['target_version']==rejected['version_id'])
                task = {'purpose':'The exact independent rejection rules out this route; continue the nearest preserved alternative.',
                        'basis_kind':'review_rejection','basis_ref':rejection['review_bundle_id']}
            elif not any(v['kind']=='experiment_plan' for v in observation['research']['artifacts']):
                offer = next(o for o in offers if o['enabled'] and o['action']=='author_artifact' and o['artifact_kind']=='experiment_plan')
                task = {'problem_refs':[k for k,v in offer['catalog'].items() if v['kind']=='problem'][:1],
                    'evidence_refs':[k for k,v in offer['catalog'].items() if v['kind']=='evidence'],
                    'target_rq_refs':[k for k,v in offer['catalog'].items() if v['kind']=='rq' and v['id']=='rq-1'],
                    'change':'Specify the prospective preparation design.','approach':'Use the exact qualified Proposal.',
                    'expected_information':'A bounded independently reviewable Plan.'}
            else:
                offer = next(o for o in offers if o['enabled'] and o['operation']=='preparation_ready')
                task = {'scope':'Deliver preparation only; no experiment is authorized.'}
            selection = OfferSelection(offer_id=offer['offer_id'], reason='Advance the first prioritized viable research path.', research_task=task)
            self.selections.append(selection)
            return selection

    policy, designer, implementer = Policy(lambda _:None), Designer(db), JSONClient(db, prepare)
    clients = {'experiment_plan':designer, 'implementation':implementer,
        'reference_analyst':JSONClient(db, {'files':{'reference.py':'# independent reference'},'entrypoint':'reference.py'}),
        'implementation_verifier':JSONClient(db, {'verdict':'accepted','reason':'Independent fixed implementation review',
            'findings':[],'coverage':['protocol','analysis','isolation']})}
    return {'db':db,'service':service,'science':science,'config':cfg,'policy':policy,'designer':designer,
        'implementer':implementer,'clients':clients,'backend':backend,'transport':transport,'downloads':downloads,
        'first':first,'sibling':sibling,'proposal':proposal}


@pytest.mark.parametrize('blocked_first', [False, True])
def test_dfs_actual_policy_loop_stops_first_prepared_route_and_replay_sends_nothing(research, monkeypatch, blocked_first):
    start = time.monotonic(); f = dfs_loop_fixture(research, monkeypatch, blocked_first=blocked_first)
    original = [dict(r) for r in f['db'].fetchall('SELECT * FROM research_review_bundles ORDER BY rowid')]
    options = dict(experiment_clients=f['clients'], reviewers=fake_reviewers(f['db']),
        experiment_backend=f['backend'], experiment_transport=f['transport'])
    result, dispatcher = run_policy(f['db'], f['policy'], steps=None, policy_config=f['config'], **options)
    assert result['status'] == 'preparation_ready', result
    state = tree.view(f['db'].conn)
    assert state['status'] == 'preparation_ready'
    assert next(b for b in state['branches'] if b['artifact_id']==f['sibling']['artifact_id'])['state'] == 'unexplored'
    assert len(f['designer'].requests) == 1
    assert len(f['downloads']) == 1
    assert len(f['policy'].selections) == (4 if blocked_first else 3)
    if blocked_first:
        assert next(b for b in state['branches'] if b['artifact_id']=='first-priority-rejected')['state'] == 'abandoned'
    final = f['service'].get_version(state['final_version_id'])
    assert f['service'].eligibility(final['version_id'])['qualification'] == 'eligible'
    assert f['service'].eligibility(final['version_id'])['completed_reviewers'] == 1
    assert [dict(f['db'].fetchone('SELECT * FROM research_review_bundles WHERE bundle_id=?',(r['bundle_id'],))) for r in original] == original
    assert not store.values(f['db'].conn, 'commitments')
    assert all(r['task_kind'] != 'experiment' for r in f['backend'].requests)
    before = {table:f['db'].fetchone('SELECT COUNT(*) n FROM ' + table)['n'] for table in ('calls','execution_attempts','research_versions','policy_research_tree_events')}
    again, _ = run_policy(f['db'], f['policy'], steps=None, policy_config=f['config'], **options)
    assert again['status'] == 'preparation_ready', again
    assert {table:f['db'].fetchone('SELECT COUNT(*) n FROM ' + table)['n'] for table in before} == before
    assert len(f['downloads']) == 1 and len(f['designer'].requests) == 1
    print(json.dumps({'status':result['status'],'elapsed_seconds':time.monotonic()-start,'policy_calls':len(f['policy'].selections),
        'plan_author_calls':len(f['designer'].requests),'plan_reviews':1,'implementation_calls':len(f['implementer'].requests),
        'fixed_http_downloads':len(f['downloads']),'duplicate_calls':0,'subject_calls':0}))
