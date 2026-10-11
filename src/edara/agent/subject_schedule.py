"""Explicit Subject turns and dependencies, shared by planning and collection."""
from copy import deepcopy
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .subject_grid import DIMENSIONS

SCHEMA = 'edara.subject-api-experiment/v3'
SCHEMAS = {SCHEMA, 'edara.subject-api-experiment/v4'}
REFERENCE_FIELDS = {'condition_id','replicate','agent_id','round'}
TURN_FIELDS = {'agent_id','round','instruction','visible','dependencies','parameters','seeds','share_with'}


def validate(plan):
    from .subject_api import validate_collection_plan, SUBJECT_EXPERIMENT_SCHEMA_V2, _integer, _text
    legacy = deepcopy(plan)
    legacy['schema_version'] = SUBJECT_EXPERIMENT_SCHEMA_V2
    if plan['shared_initial_judgments'] is not False:
        raise ArtifactValidationError('Scheduled Subjects require explicit sharing for each turn.')
    for condition in legacy['conditions']:
        condition.pop('turns',None); condition.pop('repetitions',None)
    validate_collection_plan(legacy)
    for condition in plan['conditions']:
        if not {'turns','repetitions'} <= condition.keys():
            raise ArtifactValidationError('Each scheduled condition requires turns and repetitions.')
        _integer(condition['repetitions'],1,64)
        if not isinstance(condition['turns'],list) or not condition['turns']:
            raise ArtifactValidationError('Scheduled condition has no explicit calls.')
        seen = set()
        for turn in condition['turns']:
            if not isinstance(turn,dict) or set(turn) != TURN_FIELDS:
                raise ArtifactValidationError('Scheduled turn fields differ.')
            if turn['agent_id'] not in condition['agent_ids'] or (turn['agent_id'],turn['round']) in seen:
                raise ArtifactValidationError('Scheduled turn repeats or changes its declared participant.')
            seen.add((turn['agent_id'],turn['round']))
            _integer(turn['round'],0,condition.get('rounds',plan['rounds'])-1)
            _text(turn['instruction'])
            for field in ('visible','dependencies'):
                if not isinstance(turn[field],list):
                    raise ArtifactValidationError('Scheduled dependencies must be explicit lists.')
                for ref in turn[field]:
                    validate_reference(ref)
            if turn['share_with'] is not None:
                validate_reference(turn['share_with'])
            seeds = turn['seeds']
            if (not isinstance(seeds,list) or len(seeds) != condition['repetitions']
                    or any(seed is not None and (type(seed) is not int or seed < 0) for seed in seeds)):
                raise ArtifactValidationError('Each scheduled replicate needs an explicit provider seed or null.')
            parameters = deepcopy(legacy)
            parameters['random_parameters'] = turn['parameters']
            validate_collection_plan(parameters)
            options = turn['parameters']['request_options']
            if set(options) & {'seed','seeds','scenario_seed'}:
                raise ArtifactValidationError('Provider seeds belong in the explicit per-replicate seed binding.')
    # Resolves every reference and rejects forward edges before dispatch.
    list(enumerate_calls(plan))
    return deepcopy(plan)


def validate_reference(ref):
    if (not isinstance(ref,dict) or set(ref) != REFERENCE_FIELDS
            or not all(isinstance(ref[k],str) and ref[k] for k in ('condition_id','agent_id'))
            or not (ref['replicate']=='same' or type(ref['replicate']) is int and 0<=ref['replicate']<64)
            or type(ref['round']) is not int or not 0<=ref['round']<16):
        raise ArtifactValidationError('Scheduled Subject reference is invalid.')


def reference_key(item,replicate,ref):
    return (item,ref['condition_id'],replicate if ref['replicate']=='same' else ref['replicate'],ref['agent_id'],ref['round'])


def enumerate_calls(plan):
    """Yield exact observation identities, physical call identities and dependencies."""
    agents = {row['agent_id']:row for row in plan['agents']}
    for item in plan['items']:
        prior = {}
        for condition in plan['conditions']:
            for replicate in range(condition['repetitions']):
                for turn in condition['turns']:
                    key = (item['item_id'],condition['condition_id'],replicate,turn['agent_id'],turn['round'])
                    visible = [reference_key(key[0],replicate,ref) for ref in turn['visible']]
                    dependencies = [reference_key(key[0],replicate,ref) for ref in turn['dependencies']]
                    shared = None if turn['share_with'] is None else reference_key(key[0],replicate,turn['share_with'])
                    if key in prior or any(ref not in prior for ref in visible+dependencies+([] if shared is None else [shared])):
                        raise ArtifactValidationError('Subject schedule has a duplicate, missing or forward dependency.')
                    parameters = deepcopy(turn['parameters'])
                    if turn['seeds'][replicate] is not None:
                        parameters['request_options']['seed'] = turn['seeds'][replicate]
                    row = dict(key=key,item=item,agent=agents[turn['agent_id']],instruction=turn['instruction'],
                        visible=visible,dependencies=dependencies,parameters=parameters,physical_key=key)
                    if shared is not None:
                        original = prior[shared]
                        if any(row[field] != original[field] for field in ('item','agent','instruction','visible','dependencies','parameters')):
                            raise ArtifactValidationError('Shared Subject call changes its actual input or parameters.')
                        if (key[2],key[4]) != (shared[2],shared[4]):
                            raise ArtifactValidationError('Shared Subject call changes its replicate or round input.')
                        row['physical_key'] = original['physical_key']
                    prior[key] = row
                    yield row


def messages(plan,row,completed,read_content):
    def history(key):
        saved,response = completed[key]
        return dict(identity=dict(zip(DIMENSIONS,key)),request_sha256=saved['request_ref']['sha256'],
            response=read_content(response),usage=response['usage'])
    prompt = dict(item={'item_id':row['item']['item_id'],'prompt':row['item']['prompt']},
        materials=plan['materials'],replicate=row['key'][2],round=row['key'][4],agent=row['agent'],
        instruction=row['instruction'],transcript=[history(k) for k in row['visible']],
        required_call_records=[history(k) for k in row['dependencies']])
    return [{'role':'system','content':plan['prompt_template']},
            {'role':'user','content':canonical_json_bytes(prompt).decode().strip()}]


def collect(skill,plan,call,card_sha,journal,identities):
    from .subject_api import build_collection_request
    records,artifacts,responses,completed = [],set(),{},{}
    def content(response):
        return skill.workspace.read_bytes(response['model_content_sha256'],suffix='experiment').decode('utf-8')
    for row in enumerate_calls(plan):
        key,physical = row['key'],row['physical_key']
        observation = dict(zip(DIMENSIONS,key),port=row['agent']['port'])
        dependencies = row['visible']+row['dependencies']+([] if key==physical else [physical])
        if any(ref not in completed or completed[ref][1]['status'] != 'completed' for ref in dependencies):
            records.append(dict(observation,request_sha256=None,response_sha256=None,provider_raw_sha256=None,
                model_content_sha256=None,status='blocked'))
            continue
        if physical != key:
            saved,response = completed[physical]
        else:
            request = build_collection_request(source_state_ref=call['source_state_ref'],execution_card_sha256=card_sha,
                **dict(zip(DIMENSIONS,key)),port=row['agent']['port'],model_identity=identities[row['agent']['port']],
                parameters=row['parameters'],messages=messages(plan,row,completed,content))
            saved,response = skill._invoke(journal,request)
        completed[key] = saved,response
        request_sha,response_sha = saved['request_ref']['sha256'],saved['response_ref']['sha256']
        records.append(dict(observation,request_sha256=request_sha,response_sha256=response_sha,
            provider_raw_sha256=response['provider_raw_sha256'],model_content_sha256=response['model_content_sha256'],status=response['status']))
        artifacts.update([request_sha,response_sha,*[response[k] for k in ('provider_raw_sha256','model_content_sha256') if response[k]]])
        responses[request_sha] = response
    return records,artifacts,responses


def audit_requests(view,plan,collection,journal):
    """Rebuild actual messages, including exact visible response and budget records."""
    from .store_v2 import ObjectRef, StateStoreError
    rows = {tuple(record[k] for k in DIMENSIONS):record for record in collection['responses']}
    completed = {}
    def content(response):
        return view.read_scoped_blob(response['model_content_sha256'],kind='experiment_file').decode('utf-8')
    for row in enumerate_calls(plan):
        observation = rows[row['key']]
        if observation['status']=='blocked':
            continue
        record,request = journal[observation['request_sha256']]
        response = view.read_object(ObjectRef.parse(record['response_ref']))
        if tuple(request[k] for k in DIMENSIONS) != row['physical_key'] or request['parameters'] != row['parameters']:
            raise StateStoreError('Subject scheduled identity or parameters differ from the frozen plan.')
        if row['key'] == row['physical_key']:
            if request['messages'] != messages(plan,row,completed,content):
                raise StateStoreError('Subject scheduled visible history differs from the frozen plan.')
        elif completed[row['physical_key']][0]['request_ref'] != record['request_ref']:
            raise StateStoreError('Subject shared call is not its explicitly bound request.')
        completed[row['key']] = record,response
