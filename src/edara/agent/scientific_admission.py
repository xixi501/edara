"""Admission of the complete prospective scientific segment, using native billing."""
from .store_v2 import ObjectRef, StateStoreError
from .scientific_authority import enabled
from .scientific_definition import diagnostics, validate_definition
from .preparation import artifact_sha256


def unit_upper(view, role, tokens):
    from .model_budget_state import read_model_authorization
    from .work_continuation import _config
    from edara.llm.budget import _priced_microusd
    author=read_model_authorization(view)['roles'][role]
    if author['billing_mode']=='unpriced_authorized':
        return 0
    config=_config(view)
    price=next(p for p in config['billing_policy']['pricing']
        if p['base_url']==author['base_url'] and p['model']==author['identity']['model_id'])
    return (_priced_microusd(author['request_input_token_bound'],price['input_microusd_per_million_tokens'])
        +_priced_microusd(tokens,price['output_microusd_per_million_tokens']))


def segment_upper(view, data, *, capability, max_tokens):
    from .work_continuation import _config
    config=_config(view)
    commitment=data['experiment_commitment']
    method=view.read_object(ObjectRef.parse(data['sources']['method']))
    proposer=config['roles']['proposer']['parameters']['max_tokens']
    reviewer=config['roles']['scientific_reviewer']['parameters']['max_tokens']
    # Native preparation allows the initial request, one targeted correction and
    # one transport replacement per role. Keep exactly that bound per requirement.
    preparation=len(method.get('preparation_requirements',[]))*3*(
        unit_upper(view,'proposer',proposer)+unit_upper(view,'scientific_reviewer',reviewer))
    early_review=3*unit_upper(view,'scientific_reviewer',max_tokens if capability=='science.review' else 16384)
    author=3*unit_upper(view,'proposer',max_tokens) if capability=='science.define' else 0
    protected=commitment['analysis_review_reserve_microusd']
    for _,ref in view.references('turn_decisions'):
        saved=(view.read_object(ref).get('policy_decision') or {}).get('experiment_commitment')
        if saved:protected=max(protected,saved['analysis_review_reserve_microusd'])
    return dict(author=author,feasibility_review=early_review,preparation=preparation,
        collection=commitment['collection_cost_limit_microusd'],analysis_review=protected)


def admit_request(view,request):
    if not enabled(view):return
    invocation_id=request['operation_id'].split(':model:',1)[0]
    prepared=view.get('skill_invocations',invocation_id)
    if prepared is None:return
    call=prepared['invocation'];cap=call['capability_id']
    if cap in {'preparation.generate','preparation.review'}:
        from .scientific_feasibility import sources_for,records,preparation_source_issues
        from .preparation_planning import artifact,PreparationBlocked
        spec=artifact(view,call['inputs']['spec_sha256'])[1]
        source_ref=ObjectRef.parse(spec['source_ref'])
        issues=preparation_source_issues(view,source_ref)
        if issues:raise PreparationBlocked(issues)
        source=view.read_object(source_ref)
        # Discovery profiling precedes Method authoring and has its own priced
        # preparation admission. It cannot have a scientific definition yet.
        if source['schema_version']=='edara.resource-preparation-requirement/v1':
            return
        method=source_ref if source['schema_version'].startswith('edara.method-design/') else artifact(view,source['method_sha256'])[0]
        data=records(view,sources_for(view,method))['science.define'][2]
        from .model_budget_state import read_model_authorization
        role='proposer' if cap=='preparation.generate' else 'scientific_reviewer'
        if read_model_authorization(view)['roles'][role]['billing_mode']=='unpriced_authorized':
            return
        from .preparation_delivery import facts,remaining_upper,admit_money,COLLECTION
        from .work_continuation import budget_evidence
        segment=facts(view,request)
        if segment is not None:
            saved=view.get(COLLECTION,segment['segment_id'])
            remaining=segment['cost_upper_microusd'] if saved is None else remaining_upper(view,saved,request)
            protected=max(segment['protected_review_reserve_microusd'],data['experiment_commitment']['analysis_review_reserve_microusd'])
            admit_money(view,budget_evidence(view),remaining+protected+data['experiment_commitment']['collection_cost_limit_microusd'])
        return
    from .scientific_dialogue import CAPABILITIES as DIALOGUE_CAPABILITIES
    if cap in DIALOGUE_CAPABILITIES:
        from .scientific_dialogue_admission import admit
        admit(view,request,call)
        return
    if cap not in {'science.define','science.review'}:return
    from .scientific_feasibility import sources_for
    data=view.get('research_artifacts',call['inputs']['input_sha256'])
    if data is None:
        raise StateStoreError('Scientific request lacks committed input.')
    from .preparation_resources import active_designs
    methods={ref.sha256:ref for ref,_,m in active_designs(view) if m['schema_version'].startswith('edara.method-design/')}
    method=methods.get(data['sources']['method']['sha256'])
    if method is None or data['sources']!=sources_for(view,method):
        raise StateStoreError('Scientific request sources are stale.')
    if cap=='science.review':
        if request['parameters']['max_tokens']!=16384 or request['parameters']['request_options'].get('stream') is not True:
            raise StateStoreError('Feasibility Review requires the bounded independent unit parameters.')
        definition=validate_definition(view.get('research_artifacts',call['inputs']['definition_sha256']))
        if (definition['input_sha256']!=call['inputs']['input_sha256']
                or definition['experiment_commitment']!=data['experiment_commitment']
                or diagnostics(definition,{k:view.read_object(ObjectRef.parse(r)) for k,r in data['sources'].items()})):
            raise StateStoreError('Deterministic scientific blockers prohibit a paid Review.')
    from .model_budget_state import read_model_authorization
    role='proposer' if cap=='science.define' else 'scientific_reviewer'
    if read_model_authorization(view)['roles'][role]['billing_mode']=='unpriced_authorized':
        return
    from .work_continuation import budget_evidence
    from .preparation_delivery import admit_money
    bounds=segment_upper(view,data,capability=cap,max_tokens=request['parameters']['max_tokens'])
    admit_money(view,budget_evidence(view),sum(bounds.values()))
