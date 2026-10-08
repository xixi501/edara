from copy import deepcopy
import json
import pytest
from edara.errors import ArtifactValidationError
from edara.agent.subject_schedule import SCHEMA, enumerate_calls
from edara.agent.subject_api import validate_collection_plan
from edara.agent.execution_preflight import execution_preflight
from test_subject_api import _collection_plan, _store, _collection_fixture, CollectionPort


def scheduled_plan():
    plan = _collection_plan(schema_version=SCHEMA,protocol='sequential',rounds=2,
        response_fields=['judgment'])
    def ref(condition,agent,round_number):
        return dict(condition_id=condition,replicate='same',agent_id=agent,round=round_number)
    def turn(agent,round_number,*,visible=(),dependencies=(),share=None):
        return dict(agent_id=agent,round=round_number,instruction='Make the frozen response.',
            visible=list(visible),dependencies=list(dependencies),share_with=share,
            seeds=[17,29],parameters=deepcopy(plan['random_parameters']))
    plan['conditions'] = [dict(condition_id='baseline',instruction='Initial estimate',agent_ids=['analyst'],
        protocol='sequential',rounds=1,repetitions=2,turns=[turn('analyst',0)]),
        dict(condition_id='dialogue',instruction='Independent critique and revision',agent_ids=['analyst','critic'],
            protocol='sequential',rounds=2,repetitions=2,turns=[
                turn('analyst',0,share=ref('baseline','analyst',0)),
                turn('critic',0,visible=[ref('dialogue','analyst',0)]),
                turn('analyst',1,visible=[ref('dialogue','analyst',0),ref('dialogue','critic',0)],
                    dependencies=[ref('baseline','analyst',0)])])]
    return plan


def test_preflight_collector_and_recovery_share_exact_schedule(tmp_path,monkeypatch):
    monkeypatch.setattr('edara.agent.execution_preflight.frozen_subject_config',lambda view:None)
    plan = validate_collection_plan(scheduled_plan())
    rows = list(enumerate_calls(plan))
    assert len(rows)==8 and len({r['physical_key'] for r in rows})==6
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace,skill,call = _collection_fixture(store,plan,port)
        card = workspace.read_json(call['inputs']['execution_card_sha256'])
        preview = execution_preflight(card)
        assert (preview['observation_count'],preview['unique_request_count']) == (8,6)
        result = skill.execute(call)
        assert len(port.calls)==6
        collected = workspace.read_json(result['outputs']['collection_sha256'])
        assert collected['status']=='complete'
        critic = json.loads(port.calls[2]['messages'][1]['content'])
        assert len(critic['transcript'])==1 and critic['agent']['agent_id']=='critic'
        final = json.loads(port.calls[3]['messages'][1]['content'])
        assert len(final['transcript'])==2 and len(final['required_call_records'])==1
        assert final['required_call_records'][0]['usage']['model_calls']==1
        assert port.calls[0]['parameters']['request_options']=={'seed':17}
        skill.execute(call)
        assert len(port.calls)==6
        assert store.verify()['verdict']=='passed'


@pytest.mark.parametrize('change',['instruction','parameters','future','seed_mapping'])
def test_invalid_sharing_and_dependencies_stop_before_dispatch(change):
    plan = scheduled_plan()
    turn = plan['conditions'][1]['turns'][0]
    if change=='instruction':turn['instruction']='Different intervention'
    elif change=='parameters':turn['parameters']['temperature']=0.5
    elif change=='future':turn['share_with']['round']=1
    else:turn['parameters']['request_options']['scenario_seed']={'0':17}
    with pytest.raises(ArtifactValidationError):
        validate_collection_plan(plan)


def test_condition_repetition_is_not_global_cartesian_product():
    plan = scheduled_plan()
    plan['conditions'][1]['repetitions']=1
    for turn in plan['conditions'][1]['turns']:turn['seeds']=[17]
    assert len(list(enumerate_calls(validate_collection_plan(plan))))==5
