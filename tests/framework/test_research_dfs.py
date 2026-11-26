"""Single-path routing preserves independent science and all original facts."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import now
from edara.framework.policy import research_tree as tree
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.models import VersionRequest
from tests.framework.test_research_versions import research, idea_request, approve

CONFIG = {'authorization_scope': 'research_preparation',
          'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'preparation_ready'}}


def idea(service, contract, name):
    request = idea_request(contract, artifact=name, key=name)
    return service.create_version(request.model_copy(update={'payload': {**request.payload, 'prediction': 'Distinct prediction ' + name}}))


def method(service, contract, parent, name, *, previous=None):
    return service.create_version(VersionRequest(artifact_id=name, kind='method', expected_head=previous,
        topic_contract_version=contract['version_id'], dependency_version_ids=(parent['version_id'],),
        idempotency_key=name + (previous or ''), reason='Bind a prospective scientific alternative',
        execution_context={'source':'test', 'actor':'fixture'},
        payload={'title':name, 'steps':['Measure the declared contrast using ' + name + str(previous)],
                 'validation':['Compare bounded observations'], 'required_evidence':['e1']}))


def setup(research):
    db, service, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'])
    first, second = [idea(service, contract, name) for name in ('route-a', 'route-b')]
    science.sync_families()
    tree.configure(db.conn, CONFIG)
    tree.sync(db.conn)
    return db, service, contract, science, first, second


def test_configuration_is_explicit_and_subject_authority_is_absent(research):
    db, service, contract = research
    assert not tree.enabled(db.conn) and tree.view(db.conn) == {}
    assert tree.configure(db.conn, {}) is None
    with pytest.raises(FrameworkError, match='research_preparation'):
        tree.configure(db.conn, {'research_tree': CONFIG['research_tree']})
    science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(contract['version_id'])
    from edara.framework.execution.service import RuntimeService
    runtime = RuntimeService(db.conn); runtime.initialize()
    execution = runtime.submit({'kind':'policy'}, idempotency_key='dfs-authority', config=CONFIG)
    mandate = science.configure_research_tree(CONFIG, execution['execution_id'])
    assert 'execute_experiment' not in mandate['allowed_actions']
    assert mandate['authorization']['budget_granted'] is False
    assert tree.view(db.conn)['status'] == 'selecting'


def test_policy_priority_selects_only_one_path_and_recovery_reuses_event(research):
    db, service, contract, science, first, second = setup(research)
    event = tree.activate(db.conn, first['version_id'], reason='Prioritize the first mechanistic hypothesis',
        priority=[first['version_id'], second['version_id']], idempotency_key='select')
    assert tree.activate(db.conn, first['version_id'], reason='Prioritize the first mechanistic hypothesis',
        priority=[first['version_id'], second['version_id']], idempotency_key='select') == event
    state = tree.view(db.conn)
    assert state['active_version_ids'] == [first['version_id']]
    assert {b['artifact_id']: b['state'] for b in state['branches']} == {'route-a':'active', 'route-b':'unexplored'}
    with pytest.raises(FrameworkError) as error:
        tree.activate(db.conn, second['version_id'], reason='Change preference without scientific failure', idempotency_key='illegal-switch')
    assert error.value.code == 'research_tree_path_active'
    with pytest.raises(FrameworkError) as error:
        tree.check_action(db.conn, {'action':'review_version', 'target_version':second['version_id']})
    assert error.value.code == 'research_tree_inactive_path'
    assert tree.view(db.conn)['active_path_revision'] == 1


def test_nearest_scientific_backtrack_preserves_failed_reviews_fees_and_sibling(research):
    db, service, contract, science, first, second = setup(research)
    approve(db, service, first); approve(db, service, second)
    a = method(service, contract, first, 'method-a')
    b = method(service, contract, first, 'method-b')
    failure = approve(db, service, a, overrides={'alignment':'misaligned'})
    approve(db, service, b)
    science.sync_families(); tree.sync(db.conn)
    tree.activate(db.conn, first['version_id'], reason='Preferred root hypothesis', idempotency_key='root')
    tree.activate(db.conn, a['version_id'], reason='First ranked method alternative', priority=[a['version_id'], b['version_id']], idempotency_key='method')
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,response_json,cost_microusd,held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ('historical-failure','historical-job','fixture','fake','fixed','failed',1,'{}','{}',19,0,now(),now()))
    db.conn.commit()
    original = {table:[dict(r) for r in db.fetchall('SELECT * FROM ' + table)] for table in
                ('calls', 'research_review_attempts', 'research_review_bundles', 'research_versions')}
    event = tree.backtrack(db.conn, reason='Independent rejection rules out this method',
        basis={'kind':'review_rejection', 'reference':failure['review_bundle_id']}, idempotency_key='backtrack')
    assert event['branch_id'] == tree.branch_for(db.conn, b['version_id'])
    assert event['backtracked_to'] == tree.branch_for(db.conn, first['version_id'])
    state = tree.view(db.conn)
    assert next(x for x in state['branches'] if x['artifact_id']=='route-b')['state'] == 'unexplored'
    for table, before in original.items():
        assert [dict(r) for r in db.fetchall('SELECT * FROM ' + table)] == before
    assert tree.backtrack(db.conn, reason='Independent rejection rules out this method',
        basis={'kind':'review_rejection', 'reference':failure['review_bundle_id']}, idempotency_key='backtrack') == event


def test_ordinary_revision_keeps_branch_and_insufficient_review_does_not_backtrack(research):
    db, service, contract, science, first, second = setup(research)
    tree.activate(db.conn, first['version_id'], reason='Investigate first route', idempotency_key='select')
    review = approve(db, service, first, overrides={'grounding':'insufficient'})
    with pytest.raises(FrameworkError) as error:
        tree.backtrack(db.conn, reason='The missing evidence should first be acquired',
            basis={'kind':'review_rejection', 'reference':review['review_bundle_id']}, idempotency_key='no-rejection')
    assert error.value.code == 'research_tree_scientific_basis_invalid'
    updated = service.create_version(idea_request(contract, artifact=first['artifact_id'], head=first['version_id'], key='revision',
        payload={**first['payload'], 'prediction':'A refined bounded testable prediction'}))
    tree.register_version(db.conn, updated)
    state = tree.view(db.conn)
    assert len(state['branches']) == 2
    assert tree.branch_for(db.conn, first['version_id']) == tree.branch_for(db.conn, updated['version_id'])
    assert state['active_version_ids'] == [updated['version_id']]


@pytest.mark.parametrize('kind', ['technical', 'needs_resources', 'budget_exceeded', 'unknown'])
def test_non_scientific_wait_never_changes_path(research, kind):
    db, service, contract, science, first, second = setup(research)
    tree.activate(db.conn, first['version_id'], reason='Investigate first route', idempotency_key='select')
    before = deepcopy(tree.view(db.conn))
    with pytest.raises(FrameworkError) as error:
        tree.backtrack(db.conn, reason='Must preserve this unresolved operation', basis={'kind':kind,'reference':'original'}, idempotency_key='wait')
    assert error.value.code == 'research_tree_scientific_basis_invalid'
    assert tree.view(db.conn) == before


@pytest.mark.parametrize('phase', ['sending', 'dispatching', 'outcome_unknown'])
def test_branch_scoped_unresolved_execution_attempt_blocks_subtree_only(research, phase):
    from edara.framework.execution.context import inherited_execution_context
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeControlError, RuntimeService
    from edara.framework.execution.store import canonical, transaction
    from edara.framework.policy import tree_store
    from edara.framework.policy.tree_engine import (
        TreePipelineEngine,
        build_world_state_summary,
        compute_stage_dependency_digest,
    )
    from tests.framework.test_execution_operations import _prepared

    db, service, contract, science, first, second = setup(research)
    ws = db.path.parent
    rt = RuntimeService(db.conn)
    rt.initialize()
    tree_store.ensure_tree_schema(db.conn)
    eng = TreePipelineEngine(
        ws,
        db=db,
        mode="fake",
        config={"execution_profile": "tree_research", "authorization_scope": "research_preparation"},
    )
    ex = eng._ensure_execution(idempotency_key=f"dfs-unknown-{phase}")
    eid = ex["execution_id"]
    owner = rt.claim_owner("dfs-owner", ttl_seconds=120)
    rt.start(eid, owner)
    try:
        br_a = tree_store.insert_branch(
            db.conn,
            branch_id="br-dfs-a",
            execution_id=eid,
            artifact_id=first["artifact_id"],
            kind="idea",
            fork_reason="initial",
        )
        br_b = tree_store.insert_branch(
            db.conn,
            branch_id="br-dfs-b",
            execution_id=eid,
            artifact_id=second["artifact_id"],
            kind="idea",
            fork_reason="divergent_candidate",
        )
        summary = build_world_state_summary(topic_contract_version=contract["version_id"])
        dep = compute_stage_dependency_digest(contract["version_id"], "sha-dfs")
        ckpt_a = tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-dfs-a",
            execution_id=eid,
            branch_id=br_a["branch_id"],
            stage="stage_3",
            stage_status="active",
            version_id=first["version_id"],
            evidence_bundle_sha256="sha-dfs",
            stage_dependency_digest=dep,
            world_state_summary=summary,
            score_metrics={"base_score": 0.9},
        )
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-dfs-b",
            execution_id=eid,
            branch_id=br_b["branch_id"],
            stage="stage_3",
            stage_status="active",
            version_id=second["version_id"],
            evidence_bundle_sha256="sha-dfs",
            stage_dependency_digest=dep,
            world_state_summary=summary,
            score_metrics={"base_score": 0.8},
        )
        rt.update_tree_cursor(eid, active_branch_id=br_a["branch_id"], active_checkpoint_id=ckpt_a["checkpoint_id"])
        with transaction(db.conn):
            db.conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-dfs-a", "research", "author", "p2", "running", canonical({"branch_id": br_a["branch_id"]}), now()),
            )
            db.conn.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-dfs-b", "research", "author", "p2", "running", canonical({"branch_id": br_b["branch_id"]}), now()),
            )
        rt.bind_job("job-dfs-a", eid, parent_job_id=eid)
        rt.bind_job("job-dfs-b", eid, parent_job_id=eid)

        with inherited_execution_context(
            {
                "database": str(db.path.resolve()),
                "execution_id": eid,
                "owner_token": owner,
                "control_revision": ex["control_revision"],
            }
        ):
            profile, prepared = _prepared("dfs-branch-a")
            op_svc = OperationService(db.conn)
            op_svc.initialize()
            op_svc.prepare(
                "op-dfs-a",
                job_id="job-dfs-a",
                kind="fixture",
                profile=profile,
                prepared=prepared,
                request={"system": "system", "user": "dfs-branch-a", "prepared": prepared.model_dump(mode="json")},
            )
            op_svc.claim("op-dfs-a")
            if phase != "dispatching":
                with transaction(db.conn):
                    db.conn.execute(
                        "UPDATE execution_attempts SET transport_status=?, billing_status='billing_unknown', held_microusd=31 "
                        "WHERE operation_id='op-dfs-a' AND number=1",
                        (phase,),
                    )
            else:
                with transaction(db.conn):
                    db.conn.execute(
                        "UPDATE execution_attempts SET held_microusd=31 WHERE operation_id='op-dfs-a' AND number=1"
                    )

            with pytest.raises(RuntimeControlError) as error:
                eng.dependency_repair(
                    origin_branch_id=br_a["branch_id"],
                    origin_version_id=first["version_id"],
                    owner_token=owner,
                    control_revision=ex["control_revision"],
                )
            assert error.value.code == "outcome_unknown"

            state = rt.get_execution(eid)
            if phase == "outcome_unknown":
                assert br_a["branch_id"] in state["blocked_branch_ids"]
            assert br_b["branch_id"] not in state["blocked_branch_ids"]
            rt.check_job_dependencies("job-dfs-b")
            if phase == "outcome_unknown":
                assert [c["branch_id"] for c in eng.forward_candidates(execution_id=eid)] == [br_b["branch_id"]]
            # Sibling subtree repair is NOT blocked by br_a's unresolved attempt.
            sibling_repair = eng.dependency_repair(
                origin_branch_id=br_b["branch_id"],
                origin_version_id=second["version_id"],
                owner_token=owner,
                control_revision=ex["control_revision"],
            )
            assert br_a["branch_id"] not in sibling_repair["invalidated_branch_ids"]
            row_att = db.fetchone(
                "SELECT transport_status, held_microusd FROM execution_attempts WHERE operation_id='op-dfs-a' AND number=1"
            )
            assert row_att["transport_status"] == phase
            assert row_att["held_microusd"] == 31
    finally:
        rt.release(owner)


def test_no_remaining_candidate_delivers_inconclusive_without_deleting_history(research):
    db, service, contract, science, first, second = setup(research)
    failures = [approve(db, service, value, overrides={'alignment':'misaligned'}) for value in (first, second)]
    tree.activate(db.conn, first['version_id'], reason='First ranked path', idempotency_key='select')
    for index, failure in enumerate(failures):
        tree.backtrack(db.conn, reason='The independently rejected route is not viable',
            basis={'kind':'review_rejection','reference':failure['review_bundle_id']}, idempotency_key='reject-' + str(index))
    assert tree.view(db.conn)['status'] == 'inconclusive'
    assert len(tree.view(db.conn)['branches']) == 2
    assert db.fetchone('SELECT COUNT(*) n FROM research_review_attempts')['n'] == 6


def test_forged_preparation_ready_cannot_complete_a_route(research):
    db, service, contract, science, first, second = setup(research)
    tree.activate(db.conn, first['version_id'], reason='First ranked path', idempotency_key='select')
    with pytest.raises(FrameworkError) as error:
        tree.complete(db.conn, {'conclusion_id':'invented', 'status':'preparation_ready', 'version_id':first['version_id']})
    assert error.value.code == 'research_tree_completion_invalid'
    assert tree.view(db.conn)['status'] == 'active'


def test_old_rejection_cannot_override_a_later_effective_review(research):
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.research.models import ReviewRequest
    from edara.framework.research.reviews import Reviewer, run_bundle

    db, service, contract, science, first, second = setup(research)
    rejected = approve(db, service, first, overrides={'alignment':'misaligned'})
    reviewers = [Reviewer('second-' + r.reviewer_id, r.model_family, 'second-' + r.config_hash, r.client) for r in fake_reviewers(db)]
    policy = service.review_policy(first['version_id'], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review(ReviewRequest(version_id=first['version_id'], expected_head=first['version_id'],
        expected_topic_contract_version=contract['version_id'], idempotency_key='second-review', mode='fake',
        execution_context={'source':'test','actor':'second-independent-review'}), policy)
    run_bundle(db, bundle['bundle_id'], reviewers)
    assert service.eligibility(first['version_id'])['qualification'] == 'eligible'
    tree.activate(db.conn, first['version_id'], reason='Continue the currently qualified route', idempotency_key='select')
    with pytest.raises(FrameworkError) as error:
        tree.backtrack(db.conn, reason='Historical rejection is not current evidence',
            basis={'kind':'review_rejection','reference':rejected['review_bundle_id']}, idempotency_key='old-rejection')
    assert error.value.code == 'research_tree_scientific_basis_invalid'
    assert tree.view(db.conn)['active_version_ids'] == [first['version_id']]


@pytest.mark.parametrize('case', ['new', 'renamed', 'foreign_target'])
def test_new_evidence_backtrack_consumes_bound_saved_assessment_not_an_identifier(research, case):
    from edara.framework.research.store import digest

    db, service, contract, science, first, second = setup(research)
    family = science.family_for(first['version_id'])
    problem = science.register_problem(family, {'criterion':'alignment','stage':'idea','required_action':'resolve'})
    stamp = now()
    with db.transaction() as conn:
        if case == 'renamed':
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) SELECT 'new-evidence',paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at FROM evidence WHERE evidence_id='e1'")
        else:
            conn.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ('new-source','Independent observation','fixture','new-raw-sha','fixture','fake','parsed',stamp))
            conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                ('new-section','new-source',1,'Result','The outcome changes in the opposite direction.','new-section-sha',stamp))
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ('new-evidence','new-source','new-section','atom','The opposite direction was observed.','{}','The outcome changes in the opposite direction.','admitted','accepted_with_limits',stamp))
    assessment = {'binding':{'contract_version':contract['version_id'], 'target_version':(second if case=='foreign_target' else first)['version_id'],
        'evidence':{'new-evidence':digest(service._evidence('new-evidence'))}},
        'assessments':[{'problem_id':problem,'verdict':'contradicts','evidence_refs':['new-evidence'], 'reason':'The measured relation contradicts this route.', 'limitations':[]}]}
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)",
        ('assessment','fixture','policy_assess_evidence','policy_actions','done','{}',json.dumps(assessment),stamp))
    db.conn.commit()
    tree.activate(db.conn, first['version_id'], reason='Investigate the first hypothesis', idempotency_key='select')
    kwargs = dict(reason='New measured contrary evidence changes the scientific route', basis={'kind':'new_evidence','reference':'assessment'}, idempotency_key='new-basis')
    if case == 'new':
        event = tree.backtrack(db.conn, **kwargs)
        assert event['branch_id'] == tree.branch_for(db.conn, second['version_id'])
        assert first['artifact_id'] not in science._active_candidates()
        assert science.family_for(first['version_id']) == family
    else:
        with pytest.raises(FrameworkError) as error:
            tree.backtrack(db.conn, **kwargs)
        assert error.value.code == 'research_tree_scientific_basis_invalid'
        assert tree.view(db.conn)['active_version_ids'] == [first['version_id']]
