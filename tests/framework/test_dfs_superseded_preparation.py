"""A resolved historical design wait cannot trap a scientifically rejected new Plan."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.experiments import store
from edara.framework.experiments.tasks import active_view
from edara.framework.p1a.db import now
from edara.framework.policy import research_tree as tree
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.entrypoints import finish_job
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.models import VersionRequest
from tests.framework.experiment_fixture import JSONClient
from tests.framework.test_dfs_preparation_authority import activate_plan, dfs_config
from tests.framework.test_experiment_effects import job
from tests.framework.test_policy_experiments import plan_author_output
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_preparation_loop import prepare_authority
from tests.framework.test_research_dfs import idea
from tests.framework.test_research_versions import research, approve


def rejected_revision_after_design_wait(research, *, resolution=True):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(policy_version='research-stage/light-plan-v1',
        author_review_routing='author-review/v1'), idempotency_key='superseded-light',
        execution_context={'source':'test','actor':'fixture'})
    experiments, base, _ = prepare_authority(research)
    alternate = idea(service, contract, 'unexplored-alternative')
    science = PolicyScienceService(db.conn)
    cfg = {**dfs_config(), 'policy_protocol':'research/offers-v2', 'author_review_routing':'author-review/v1'}
    implementer = JSONClient(db, {'action':'needs_design', 'reason':'An actual preparation check found an ambiguous stopping rule.',
        'design_task':{'question':'Specify a justified prospective stopping rule.', 'required_outputs':['A reviewed explicit stopping rule']}})
    class Designer(FakeStageClient):
        def response(self, packet):
            assert packet['reopen_source']['trigger_kind'] == 'implementation_finding'
            value = deepcopy(packet['target'])
            value['objective'] = 'A revised prospective design addressing the stopping-rule finding.'
            return plan_author_output(packet, value)
    designer = Designer(db)
    class Policy(ObservingPolicy):
        def select(self, offers, observation, **kwargs):
            offer = next(o for o in offers if o['enabled'] and o['action']=='author_artifact' and o['operation']=='reopen')
            source = next(k for k,v in offer['catalog'].items() if v['kind']=='design_trigger')
            selected = OfferSelection(offer_id=offer['offer_id'], reason='Revise from the saved preparation finding.', research_task={
                'problem_refs':[], 'evidence_refs':[k for k,v in offer['catalog'].items() if v['kind']=='evidence'],
                'target_rq_refs':[k for k,v in offer['catalog'].items() if v['kind']=='rq' and v['id']=='rq-1'],
                'change':'Resolve the prospective stopping rule.', 'approach':'Use only the stored preparation finding.',
                'expected_information':'A revised independently reviewable Plan.',
                'reopen_basis':{'target_version':base['version_id'], 'trigger_kind':'implementation_finding', 'trigger_ref':source,
                    'affected_fields':['objective'], 'reason':'The exact preparation finding requires a clearer design.'}})
            self.selections.append(selected)
            return selected
    with execution_scope(db, kind='superseded-preparation-fixture', config=cfg, budget_microusd=100000) as execution:
        mandate = activate_plan(db, science, cfg, execution['execution_id'], base)
        parent = job(db, 'original-preparation')
        with job_scope(db, parent):
            finding = experiments.implement({'job_id':parent, 'plan_version_id':base['version_id'],
                'mandate_version':mandate['mandate_version'], 'idempotency_key':'original-design-finding'}, implementer)
            finish_job(db, parent, result=finding)
        assert finding['status'] == 'needs_design'
        task_id = finding['task_id']
        task = dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task_id,)))
        assert task['status'] == 'waiting'
        if resolution:
            policy = Policy(lambda _:None)
            with pytest.raises(FrameworkError) as paused:
                run_policy(db, policy, steps=2, policy_config=cfg,
                    experiment_clients={'experiment_plan':designer},
                    reviewers=fake_reviewers(db, overrides={'experimental_design':'misaligned'}))
            assert paused.value.code == 'runtime_paused'
            assert len(designer.requests) == len(policy.selections) == 1
        else:
            # A direct scientific edit does not imply that the earlier task's
            # implementation finding received a Designer resolution.
            revised = service.create_version(VersionRequest(artifact_id=base['artifact_id'], kind='experiment_plan',
                expected_head=base['version_id'], topic_contract_version=contract['version_id'],
                dependency_version_ids=tuple(d['version_id'] for d in base['dependencies']),
                payload={**base['payload'], 'mandate_version':mandate['mandate_version'],
                    'objective':'A direct scientific edit without resolving the preparation task.'},
                idempotency_key='direct-unresolved-edit', reason='Explicit fixture edit of the scientific Plan',
                execution_context={'source':'test','actor':'fixture'}))
            tree.register_version(db.conn, revised)
            approve(db, service, revised, overrides={'experimental_design':'misaligned'})
    current = service.head(base['artifact_id'])
    qualification = service.eligibility(current['version_id'])
    assert current['version_id'] != base['version_id']
    assert qualification['qualification'] == 'ineligible' and qualification['review_completed']
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task_id,))) == task
    assert next(t for t in active_view(db.conn) if t['task_id']==task_id)['effective_state'] == 'superseded'
    resolutions = store.values(db.conn,'design_resolutions',task_id=task_id)
    assert bool(resolutions) == resolution
    return db, service, base, current, alternate, task, qualification


def test_resolved_superseded_preparation_does_not_block_current_scientific_backtrack(research):
    db, service, base, current, alternate, task, qualification = rejected_revision_after_design_wait(research)
    original = {name:[dict(r) for r in db.fetchall('SELECT * FROM '+name+' ORDER BY rowid')] for name in
        ('calls','research_versions','research_review_attempts','research_review_bundles','experiment_design_resolutions','experiment_preparation_steps')}
    event = tree.backtrack(db.conn, reason='The current independently reviewed Plan explicitly rejects this route.',
        basis={'kind':'review_rejection','reference':qualification['review_bundle_id']}, idempotency_key='backtrack-resolved-history')
    assert event['branch_id'] == tree.branch_for(db.conn, alternate['version_id'])
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task['job_id'],))) == task
    assert service.eligibility(current['version_id']) == qualification
    for name, values in original.items():
        assert [dict(r) for r in db.fetchall('SELECT * FROM '+name+' ORDER BY rowid')] == values


@pytest.mark.parametrize('boundary',['unknown','hold','no_resolution'])
def test_superseded_task_without_resolution_or_with_original_liability_still_blocks(research,boundary):
    db, service, base, current, alternate, task, qualification = rejected_revision_after_design_wait(research,resolution=boundary!='no_resolution')
    if boundary in {'unknown','hold'}:
        # Preserve an explicit legacy source liability; this seeds a failure
        # fixture, never changes a scientific or preparation success status.
        db.execute('INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,cost_microusd,held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            ('original-liability',task['job_id'],'fixture','live','fixed-http',
             'unknown' if boundary=='unknown' else 'prepared',1,'{}',0,17,now(),now()))
        db.conn.commit()
    before = tree.view(db.conn)
    with pytest.raises(FrameworkError) as blocked:
        tree.backtrack(db.conn,reason='This unresolved original task must remain recoverable.',
            basis={'kind':'review_rejection','reference':qualification['review_bundle_id']},idempotency_key='blocked-'+boundary)
    assert blocked.value.code == 'research_tree_waiting'
    assert tree.view(db.conn) == before
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task['job_id'],))) == task
    if boundary!='no_resolution':
        assert db.fetchone("SELECT held_microusd FROM calls WHERE call_id='original-liability'")['held_microusd'] == 17
