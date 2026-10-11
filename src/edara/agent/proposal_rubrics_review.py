"""Frozen Rubrics for the existing independent staged whole-design Review."""
from copy import deepcopy
import json
from . import proposal_final_adjudication as legacy
from . import proposal_rubrics as rubrics
from .output_feedback import ModelOutputError
from .store_v2 import StateStoreError
from .skill_contracts import canonical_sha256 as digest

CONTRACT = 'edara.staged-review-output/v4'
SCHEMA = 'edara.proposal-review-dossier/v13'
IMPLEMENTATION = 'proposal-review/v15'
ROUND = 'edara.review-cycle-round/v6'
LEDGER = 'edara.proposal-issue-ledger/v3'
FINDING_FIELDS = {'criterion_id', 'locations', 'required_change'}


def validate_context(value):
    if not isinstance(value, dict) or value.get('schema_version') != 'edara.scientific-dialogue-context/v2':
        raise StateStoreError('Rubrics Review requires its versioned dialogue context.')
    rubrics.validate_stage(value['proposal_rubrics'])
    base = {k: deepcopy(v) for k,v in value.items() if k != 'proposal_rubrics'}
    base['schema_version'] = legacy.CONTEXT_SCHEMA
    legacy.validate_context(base)
    return value


def validate_finding(value, inputs=None):
    from .resources import string
    if not FINDING_FIELDS <= set(value):
        raise ModelOutputError('Rubrics finding lacks its criterion, location or requested change.')
    try:
        string(value['criterion_id'], 'criterion')
        string(value['required_change'], 'requested change')
        if value['criterion_id'] not in rubrics.CRITERIA:
            raise StateStoreError('Finding cites an unknown criterion.')
        paths = value['locations']
        if not isinstance(paths, list) or not paths or len(set(paths)) != len(paths):
            raise StateStoreError('Finding requires unique original material locations.')
        from .scientific_definition import pointer
        for path in paths:
            if not isinstance(path,str) or not path.startswith(('/candidate/','/method/','/experiment/','/evidence_view/','/scientific_definitions/')):
                raise StateStoreError('Finding must locate an original scientific field.')
            if inputs is not None: pointer(inputs, path)
    except (StateStoreError, TypeError) as error:
        raise ModelOutputError(str(error)) from error
    return value


def _plain(payload):
    return {k:v for k,v in payload.items() if k != 'ratings'}


def _ratings(payload, inputs):
    try:
        rubrics.validate_stage(inputs['proposal_rubrics'])
        rubrics.validate_ratings(payload.get('ratings'))
    except (StateStoreError, KeyError) as error:
        raise ModelOutputError(str(error)) from error
    for issue in payload['issues']: validate_finding(issue, inputs)


def validate_unit(payload, inputs, phase):
    legacy.validate_unit(_plain(payload), inputs, phase)
    _ratings(payload, inputs)
    return payload


def validate_final(payload, inputs, units):
    for phase, value in units.items(): validate_unit(value, inputs, phase)
    legacy.validate_final(_plain(payload), inputs, {k:_plain(v) for k,v in units.items()})
    _ratings(payload, inputs)
    return payload


def messages(inputs, phase, units=None, feedback=None, *, dialogue_context):
    validate_context(dialogue_context)
    if dialogue_context['proposal_rubrics'] != inputs['proposal_rubrics']:
        raise StateStoreError('Whole Review changed its frozen standard.')
    old_context = {k:deepcopy(v) for k,v in dialogue_context.items() if k != 'proposal_rubrics'}
    old_context['schema_version'] = legacy.CONTEXT_SCHEMA
    original = legacy.messages(inputs, phase, None if units is None else {k:_plain(v) for k,v in units.items()},
                               feedback, dialogue_context=old_context)
    body = json.loads(original['prompt'])
    body['output_contract_version'] = CONTRACT
    body['inputs']['review_composition'].update(implementation=IMPLEMENTATION,
        root_sha256=digest(dict(implementation=IMPLEMENTATION, frozen_inputs=inputs, dialogue_context=dialogue_context)))
    body['inputs']['scientific_dialogue'] = deepcopy(dialogue_context)
    body['inputs']['proposal_rubrics'] = deepcopy(inputs['proposal_rubrics'])
    body['inputs']['author_coverage'] = deepcopy(inputs['author_coverage'])
    if units is not None: body['inputs']['question_reviews'] = deepcopy(units)
    rating = dict(type='object', properties={
        'dimension':dict(type='string', enum=['prb','bas','att','dat','ana','res','val']),
        'level':dict(type='string', enum=sorted(rubrics.LEVELS)), 'reason':dict(type='string',minLength=1)},
        required=['dimension','level','reason'], additionalProperties=False)
    shape = dict(type='array',items=rating,minItems=7,maxItems=7)
    body['output_schema']['properties']['ratings'] = shape
    body['output_schema']['required'].append('ratings')
    body['contract']['ratings'] = rubrics.rating_contract()
    def extend(node):
        if isinstance(node,dict):
            props=node.get('properties',{})
            if {'rule_id','message','evidence_ids'} <= set(props):
                props.update(criterion_id=dict(type='string',enum=list(rubrics.CRITERIA)),
                    locations=dict(type='array',items=dict(type='string',pattern='^/'),minItems=1),
                    required_change=dict(type='string',minLength=1))
                node['required'] = list(dict.fromkeys([*node['required'], *sorted(FINDING_FIELDS)]))
            for item in node.values(): extend(item)
        elif isinstance(node,list):
            for item in node: extend(item)
    extend(body['output_schema'])
    body['instruction'] += (' Use the frozen stage-relative Rubrics. Return seven ratings in this same response; '
        'ratings never cancel blockers or grant approval. Every issue retains rule_id for responsibility and adds '
        'criterion_id, literal locations in the original scientific fields, and required_change. Inspect omissions '
        'independently of author coverage. Preserve source conditions and deferred duties. Descriptive, replication, '
        'small, simple and negative-result studies are valid when their evidence supports their declared scope.')
    original['prompt'] = json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return original


def build_issue(finding, *, candidate_sha256, allowed_rules=None):
    from .proposal_contracts import build_proposal_issue_from_finding
    validate_finding(finding)
    base = build_proposal_issue_from_finding({k:v for k,v in finding.items() if k not in FINDING_FIELDS},
        candidate_sha256=candidate_sha256, allowed_rules=allowed_rules)
    base.update({k:deepcopy(finding[k]) for k in FINDING_FIELDS})
    base['locations'] = sorted(base['locations'])
    # Scientific responsibility/location survives wording, material and rule-version changes.
    base['issue_id'] = 'proposal-rubric-issue-' + digest({k:base[k] for k in ('rule_id','owner_path','locations')})
    return base


def validate_issue(value):
    finding = {k:value[k] for k in ('rule_id','evidence_ids','message',*FINDING_FIELDS)}
    expected = build_issue(finding, candidate_sha256=value['candidate_sha256'])
    if value.get('status') not in {'open','resolved','superseded'}:
        raise StateStoreError('Rubrics issue has an unknown state.')
    expected['status'] = value['status']
    if value != expected: raise StateStoreError('Rubrics issue changed its responsibility or stable identity.')
    return value


def build_ledger(**fields):
    # The native ledger retains the existing route fields; v2 is the separate W06 path.
    fields = dict(fields, issues=sorted(fields['issues'],key=lambda r:r['issue_id']))
    body = dict(schema_version=LEDGER, **fields)
    return validate_ledger(dict(ledger_id='proposal-ledger-'+digest(body), **body))


def validate_ledger(value):
    from .resources import exact
    from .proposal_contracts import validate_proposal_role_identities
    from .preparation import sha
    exact(value, {'schema_version','ledger_id','candidate_sha256','review_sha256','proposer_identity',
                  'reviewer_identity','reviewer_receipt_sha256','issues','assessment'}, 'Rubrics issue ledger')
    if value['schema_version'] != LEDGER: raise StateStoreError('Unknown Rubrics ledger.')
    validate_proposal_role_identities(proposer_identity=value['proposer_identity'], reviewer_identity=value['reviewer_identity'])
    for key in ('candidate_sha256','review_sha256','reviewer_receipt_sha256'): sha(value[key],key)
    assessment=rubrics.validate_assessment(value['assessment'])
    if assessment['model_receipt_sha256'] != value['reviewer_receipt_sha256']:
        raise StateStoreError('Ledger assessment differs from the actual reviewer.')
    if not isinstance(value['issues'], list):
        raise StateStoreError('Rubrics ledger requires an explicit issue list.')
    for row in value['issues']:
        validate_issue(row)
        if row['candidate_sha256'] != value['candidate_sha256']:
            raise StateStoreError('Rubrics issue belongs to a different candidate.')
    if len({r['issue_id'] for r in value['issues']}) != len(value['issues']):
        raise StateStoreError('Rubrics ledger repeats a scientific obligation.')
    body={k:v for k,v in value.items() if k!='ledger_id'}
    if value['ledger_id'] != 'proposal-ledger-'+digest(body): raise StateStoreError('Rubrics ledger content identity differs.')
    return value
