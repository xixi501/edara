"""Whole-dialogue admission retains independent terminal and downstream funding."""
from . import scientific_dialogue as dialogue
from .store_v2 import ObjectRef,StateStoreError


def delivery_upper(view,role,initial_tokens):
    """Cover each native format operation, compact regeneration and transport chain."""
    from .model_recovery import policy
    from .model_budget_state import read_model_authorization
    from .scientific_admission import unit_upper
    recovery=policy(view)
    transfers=1+(len(recovery['retry_delays_seconds']) if recovery is not None else 0)
    # A complete but invalid answer starts the next field repair at the configured
    # limit. Each such attempt may first use three native compact regenerations.
    # Reviewer parameters stay fixed even on compact; transports reuse exact bytes.
    ceiling=read_model_authorization(view)['roles'][role]['request_output_token_bound']
    limits=([min(initial_tokens*(2**i),ceiling) for i in range(4)]
        if role=='proposer' else [16384]*4)
    return 3*transfers*sum(unit_upper(view,role,tokens) for tokens in limits)


def admit(view,request,call):
    if not dialogue.enabled(view):raise StateStoreError('Scientific dialogue is not authorized.')
    data=dialogue.validate_input(view.get('research_artifacts',call['inputs']['input_sha256']))
    basis,definition,review,sources,history,issues=dialogue.frozen_context(view,data)
    from .scientific_definition import diagnostics
    if diagnostics(definition,sources):raise StateStoreError('Deterministic scientific findings must return to authors before dialogue.')
    from .preparation_resources import active_designs
    from .scientific_feasibility import sources_for
    methods={r.sha256:r for r,_,m in active_designs(view) if m['schema_version'].startswith('edara.method-design/')}
    method=methods.get(basis['sources']['method']['sha256'])
    if method is None or sources_for(view,method)!=basis['sources']:
        raise StateStoreError('Scientific dialogue sources are stale.')
    state=dialogue.current(view,basis['sources'],definition,review)
    if (state is None or dialogue.next_capability(state)!=call['capability_id']
        or data['history']!=[r[0].as_dict() for r in state['chain']]
        or data['reopens']!=state['reopens']):
        raise StateStoreError('Dialogue no longer has an eligible finite scientific action.')
    if call['capability_id']!='science.respond' and (request['parameters']['max_tokens']!=16384
        or request['parameters']['request_options'].get('stream') is not True):
        raise StateStoreError('Early dialogue Reviewer requires 16384 streaming tokens.')
    from .model_budget_state import read_model_authorization
    role='proposer' if call['capability_id']=='science.respond' else 'scientific_reviewer'
    if read_model_authorization(view)['roles'][role]['billing_mode']=='unpriced_authorized':return
    from .scientific_admission import segment_upper
    from .work_continuation import _config,budget_evidence
    from .preparation_delivery import admit_money
    bounds=segment_upper(view,basis,capability='science.review',max_tokens=16384)
    bounds['feasibility_review']=0
    rounds=state['rounds']
    remaining=max(0,dialogue.MAX_ROUNDS-rounds)
    proposer=max(_config(view)['roles']['proposer']['parameters']['max_tokens'],
        request['parameters']['max_tokens'] if call['capability_id']=='science.respond' else 0)
    if call['capability_id']=='science.adjudicate':remaining=0;clarifications=0
    else:clarifications=remaining+(1 if call['capability_id']=='science.clarify' else 0)
    # Existing output/transport repair allowance remains bounded; every remaining
    # complete exchange and the independent terminal are protected before dispatch.
    bounds['dialogue_authors']=remaining*delivery_upper(view,'proposer',proposer)
    bounds['dialogue_reviewers']=(clarifications+1)*delivery_upper(view,'scientific_reviewer',16384)
    admit_money(view,budget_evidence(view),sum(bounds.values()))
