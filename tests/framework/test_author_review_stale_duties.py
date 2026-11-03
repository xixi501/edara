"""A saved child must adopt changed parent duties before another Review."""
from types import SimpleNamespace

from edara.framework.policy.author_review import choose, pending
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.research import rubrics
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import Reviewer, run_bundle
from tests.framework.test_author_review_routing import enable, saved_author
from tests.framework.test_policy_science import _science
from tests.framework.test_research_versions import research, idea_request, approve, promotion
from tests.framework.test_stage_rubrics import adopt


def test_changed_parent_duty_returns_stale_child_to_policy_without_rereview(research):
    db, service, contract, science, _ = _science(research)
    enable(service)
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea)
    service.promote(promotion(service, idea))
    request = {
        'artifact_id': 'method', 'kind': 'method', 'expected_head': None,
        'topic_contract_version': contract['version_id'],
        'dependency_version_ids': [idea['version_id']],
        'idempotency_key': 'original-method', 'reason': 'Define the initial comparison',
        'execution_context': {'source': 'test', 'actor': 'author'},
        'payload': {'title': 'Method', 'steps': ['Compare paired units'],
                    'validation': ['Estimate the contrast'], 'required_evidence': ['e1']},
    }
    method = service.create_version(request)
    approve(db, service, method)
    saved_author(db, idea, 'authored-idea')
    saved_author(db, method, 'authored-method')

    # An explicit new rubric requires independent reassessment of the parent.
    # Its newly recorded scientific obligation must enter a new child version.
    adopt(service, protocol=rubrics.TIMED_PROTOCOL)

    class NewDuty(FakeStageClient):
        def response(self, packet):
            result = super().response(packet)
            result['carried_limits'] = [{
                'text': 'Specify a control for the source limitation.',
                'required_by': 'method_to_proposal',
                'evidence_refs': ['e1'],
                'verification_stage': 'design',
                'responsible_version': packet['packet']['target']['version_id'],
            }]
            return result

    reviewers = [Reviewer('duty-reviewer', 'fixture', 'new-duty-v1', NewDuty(db))]
    bundle = service.prepare_review({
        'version_id': idea['version_id'], 'expected_head': idea['version_id'],
        'expected_topic_contract_version': contract['version_id'],
        'idempotency_key': 'parent-duty-review', 'mode': 'fake',
        'execution_context': {'source': 'test', 'actor': 'reviewer'},
    }, service.review_policy(idea['version_id'], reviewers=[r.descriptor() for r in reviewers]))
    run_bundle(db, bundle['bundle_id'], reviewers)
    assert service.eligibility(idea['version_id'])['qualification'] == 'eligible'
    stale = service.eligibility(method['version_id'])
    assert stale['qualification'] == 'stale'
    assert stale['blocking_reasons'][0]['code'] == 'inherited_requirements_changed'
    assert stale['required_actions'] == ['revise_requirements']

    original_reviews = [tuple(r) for r in db.conn.execute('SELECT * FROM research_review_attempts')]
    original_calls = [tuple(r) for r in db.conn.execute('SELECT * FROM calls')]
    science.sync_families()
    before = db.conn.total_changes
    loop = SimpleNamespace(db=db, config={}, run_id='test-run')
    assert pending(db.conn, service) == []
    view = snapshot(db.conn, budget_microusd=1000000)
    assert choose(loop, {'step_id': 'unsent-next-step'}, view) is None
    assert any(o.enabled and o.action == 'author_artifact' and o.target_version == method['version_id']
               for o in offers_from_view(view))
    assert original_reviews == [tuple(r) for r in db.conn.execute('SELECT * FROM research_review_attempts')]
    assert original_calls == [tuple(r) for r in db.conn.execute('SELECT * FROM calls')]
    assert service.eligibility(method['version_id']) == stale
    assert db.conn.total_changes == before

    revised = service.create_version({**request,
        'expected_head': method['version_id'], 'idempotency_key': 'adopt-parent-duty',
        'reason': 'Adopt the independent parent obligation and specify its control',
        'payload': {**request['payload'], 'steps': ['Compare paired units with a source-matched control']},
    })
    saved_author(db, revised, 'authored-revised-method')
    assert [p['version_id'] for p in pending(db.conn, service)] == [revised['version_id']]
    duty = service.eligibility(idea['version_id'])['carried_limits'][0]
    criterion = 'requirement:' + duty['requirement_id']
    assert criterion in service.review_packet(revised['version_id'])['required_criteria']
    rejected = approve(db, service, revised, overrides={criterion: 'partial'})
    assert rejected['qualification'] == 'ineligible'
