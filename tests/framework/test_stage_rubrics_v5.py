"""Future artifact deadlines preserve current gates and frozen old prompts."""
from copy import deepcopy

from edara.framework.research import rubrics
from edara.framework.research.reviews import _freeze_prompts
from tests.framework.test_research_versions import research, approve
from tests.framework.test_stage_rubrics import adopt
from tests.framework.test_research_plan_tree import authorized, chain


def test_new_deadline_guidance_is_versioned_and_keeps_the_same_stage_criteria():
    old = rubrics.descriptor(rubrics.EXPLAINED_PROTOCOL)
    new = rubrics.descriptor(rubrics.TIMED_PROTOCOL)
    assert old['stage_criterion_ids'] == new['stage_criterion_ids']
    assert [len(new['stage_criterion_ids'][s]) for s in ('idea', 'method', 'proposal', 'experiment_plan')] == [5, 8, 4, 8]
    assert old['spec_sha256'] != new['spec_sha256']
    policy = {'rubric_protocol': rubrics.EXPLAINED_PROTOCOL}
    before = deepcopy(_freeze_prompts(policy))
    updated = _freeze_prompts({**policy, 'rubric_protocol': rubrics.TIMED_PROTOCOL})
    assert rubrics.TIMED_SYSTEM not in before['prompts']['reviewer']['text']
    assert rubrics.TIMED_SYSTEM in updated['prompts']['reviewer']['text']
    assert _freeze_prompts(policy) == before


def test_final_plan_requirement_does_not_block_proposal_but_remains_due_at_plan(research):
    from edara.framework.research.policy import LIGHT_POLICY
    research[1].apply_review_policy(research[1].review_policy_preview(LIGHT_POLICY),
        idempotency_key='deadline-light-policy', execution_context={'source': 'test', 'actor': 'fixture'})
    adopt(research[1], protocol=rubrics.TIMED_PROTOCOL)
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        versions = [plan]
        while versions[-1]['dependencies']:
            versions.append(service.get_version(versions[-1]['dependencies'][0]['version_id']))
        assert rubrics.active(db.conn)['protocol'] == rubrics.TIMED_PROTOCOL
        # A frozen explicit duty tests actual stage projection, independently of whether
        # a live reviewer follows the new instructions when creating its deadline.
        from edara.framework.research.models import VersionRequest, ExecutionContext, Requirement
        upstream = None
        for original in reversed(versions):
            payload = deepcopy(original['payload'])
            if original['kind'] == 'experiment_plan':
                science.advance_research_tree()
                payload['proposal_version_id'] = upstream['version_id']
                payload['mandate_version'] = science.mandate()['mandate_version']
                payload['design_contract'] = 'plan-design/v2'
            requirements = (Requirement(requirement_id='final-plan-expression',
                text='The final Plan must express its mechanism and a testable prediction.',
                required_by='plan_to_execution', verification_stage='design',
                source_ref='explicit-fixture-output-requirement'),) if upstream is None else ()
            current = service.create_version(VersionRequest(artifact_id=original['artifact_id'],
                kind=original['kind'], expected_head=original['version_id'],
                dependency_version_ids=(upstream['version_id'],) if upstream else (),
                topic_contract_version=contract['version_id'], payload=payload, requirements=requirements,
                idempotency_key='timed-duty-'+original['kind'], reason='Preserve the final artifact completion deadline.',
                execution_context=ExecutionContext(source='test', actor='author')))
            packet = service.review_packet(current['version_id'])
            criterion = 'requirement:final-plan-expression'
            if original['kind'] != 'experiment_plan':
                assert criterion not in packet['required_criteria']
                assert any(r['requirement_id'] == 'final-plan-expression' for r in packet['carried_limits'])
                assert approve(db, service, current)['qualification'] == 'eligible'
            else:
                assert criterion in packet['required_criteria']
                outcome = approve(db, service, current, overrides={criterion: 'partial'})
                assert outcome['qualification'] != 'eligible' and criterion in outcome['blocking_reasons']
            upstream = current
