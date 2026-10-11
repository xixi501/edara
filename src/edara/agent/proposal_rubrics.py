"""Versioned scientific standards and source-bound coverage, never approval."""
from copy import deepcopy

from .contracts import canonical_json_bytes
from .store_v2 import StateStoreError
from .resources import exact, string
from .preparation import sha, artifact_sha256 as digest

CONFIG = 'edara.proposal-rubrics-config/v1'
SPEC = 'edara.proposal-rubrics/v1'
STAGE = 'edara.proposal-rubrics-stage/v1'
ALIGNMENT = 'edara.proposal-rubrics-alignment/v1'
ASSESSMENT = 'edara.proposal-rubrics-assessment/v1'
V1_SHA256 = '8bafb39ebcdf0773b677d2e26a44797d9decbe2b8c66cdd1b79f32d5029f0254'
CRITERIA = tuple(prefix + '-' + suffix for prefix in
                 ('prb', 'bas', 'att', 'dat', 'ana', 'res', 'val') for suffix in ('01', '02'))
LEVELS = {'not_met', 'major_gap', 'stage_adequate', 'well_supported', 'pending', 'not_applicable'}
STAGES = {'hypothesis', 'method', 'experiment', 'review'}


def validate_spec(value):
    # Pin the approved content, not a mutable global "current" rule object.
    if not isinstance(value, dict) or value.get('schema_version') != SPEC or digest(value) != V1_SHA256:
        raise StateStoreError('Rubrics v1 differs from its approved immutable content.')
    return value


def configuration():
    """Return a complete copy to freeze in a new task's config capsule."""
    from .proposal_rubrics_data import SPEC as approved
    return dict(schema_version=CONFIG, version='v1', content_sha256=V1_SHA256,
                specification=deepcopy(validate_spec(approved)))


def validate_config(value):
    exact(value, {'schema_version', 'version', 'content_sha256', 'specification'}, 'Rubrics config')
    if (value['schema_version'] != CONFIG or value['version'] != 'v1'
            or value['content_sha256'] != V1_SHA256):
        raise StateStoreError('Unsupported Rubrics configuration.')
    validate_spec(value['specification'])
    return value


def effective(view):
    """Read only the task's original capsule, including on historical replay."""
    import json
    from .store_v2 import ObjectRef
    root = view.get('task', 'root')
    if root is None:
        return None
    raw = view.read_blob(ObjectRef.parse(root['config_capsule']))
    config = json.loads(raw) if raw.lstrip().startswith(b'{') else {}
    return None if 'proposal_rubrics' not in config else validate_config(config['proposal_rubrics'])


def stage_view(config, stage):
    validate_config(config)
    string(stage, 'Rubrics stage')
    if stage not in STAGES:
        raise StateStoreError('Unknown Rubrics responsibility stage.')
    body = dict(schema_version=STAGE, rubrics_sha256=config['content_sha256'], stage=stage,
                requirement=config['specification']['stage_policy'][stage],
                specification=deepcopy(config['specification']))
    return dict(body, content_sha256=digest(body))


def validate_stage(value):
    exact(value, {'schema_version', 'rubrics_sha256', 'stage', 'requirement', 'specification',
                  'content_sha256'}, 'Rubrics stage')
    expected = stage_view(dict(schema_version=CONFIG, version='v1', content_sha256=value['rubrics_sha256'],
                               specification=value['specification']), value['stage'])
    if value != expected:
        raise StateStoreError('Rubrics stage view changed its frozen content.')
    return value


def _pointer(value, path):
    from .scientific_definition import pointer
    # RFC 6901 root is the empty string; '/' denotes an actual empty object key.
    if path == '':
        return value
    return pointer(value, path)


def validate_alignment_rows(rows, *, payload=None, evidence_ids=None):
    if not isinstance(rows, list):
        raise StateStoreError('Author alignment must be a list.')
    seen = set()
    for row in rows:
        exact(row, {'criterion_id', 'paths', 'evidence_ids', 'explanation', 'pending', 'claims'}, 'author alignment')
        criterion = row['criterion_id']
        string(criterion, 'alignment criterion')
        if criterion not in CRITERIA or criterion in seen:
            raise StateStoreError('Alignment repeats or invents a criterion.')
        seen.add(criterion)
        string(row['explanation'], 'alignment explanation')
        if not isinstance(row['paths'], list) or not all(isinstance(p, str) for p in row['paths']):
            raise StateStoreError('Alignment paths must be explicit JSON pointers.')
        for path in row['paths']:
            if path and not path.startswith('/'):
                raise StateStoreError('Alignment requires literal JSON pointers.')
            if payload is not None:
                _pointer(payload, path)
        ids = row['evidence_ids']
        if (not isinstance(ids, list) or any(not isinstance(i, str) or not i
                or (evidence_ids is not None and i not in evidence_ids) for i in ids)
                or len(ids) != len(set(ids))):
            raise StateStoreError('Alignment cites Evidence outside the exact source view.')
        if not isinstance(row['pending'], list) or not isinstance(row['claims'], list):
            raise StateStoreError('Alignment pending duties and claims must be lists.')
        for duty in row['pending']:
            exact(duty, {'responsible_stage', 'resolution'}, 'deferred obligation')
            string(duty['responsible_stage'], 'deferred responsibility')
            if duty['responsible_stage'] not in STAGES | {'preparation', 'analysis'}:
                raise StateStoreError('Deferred obligation lacks a responsible stage.')
            string(duty['resolution'], 'deferred resolution')
        if row['claims'] and criterion not in {'att-01', 'dat-01'}:
            raise StateStoreError('Detailed claim mappings are limited to evidence and composition.')
        for claim in row['claims']:
            exact(claim, {'path', 'conditions', 'extrapolation'}, 'conditional claim')
            if not isinstance(claim['path'], str) or (claim['path'] and not claim['path'].startswith('/')):
                raise StateStoreError('Conditional claim requires a JSON pointer.')
            if payload is not None:
                _pointer(payload, claim['path'])
            string(claim['conditions'], 'claim conditions')
            string(claim['extrapolation'], 'claim extrapolation')
    if seen != set(CRITERIA):
        raise StateStoreError('Alignment must address each criterion, explaining inapplicable items.')
    return rows


def author_contract(payload_contract):
    return dict(payload=payload_contract, alignment=[dict(
        criterion_id='Each of the fourteen frozen criterion IDs exactly once.',
        paths=['Literal JSON pointers into this response payload; [] if inapplicable.'],
        evidence_ids=['Existing source Evidence IDs only; [] when none.'],
        explanation='Brief mapping or reason for inapplicability, not a self-approval or score.',
        pending=[dict(responsible_stage='hypothesis | method | experiment | preparation | analysis | review',
                      resolution='What this stage must resolve and how.')],
        claims=[dict(path='Payload pointer; only att-01/dat-01 when relevant.',
                     conditions='Source conditions and compatibility.', extrapolation='Assumption and validation needed.')])])


def unpack_author(value, *, evidence_ids):
    exact(value, {'payload', 'alignment'}, 'rubric author response')
    if not isinstance(value['payload'], dict):
        raise StateStoreError('Author payload must be a scientific object.')
    validate_alignment_rows(value['alignment'], payload=value['payload'], evidence_ids=evidence_ids)
    return value['payload'], value['alignment']


def bind_alignment(*, stage, artifact, payload, rows, evidence_view, receipt):
    """Called after artifact construction; model statements never supply hashes."""
    validate_stage(stage)
    from .proposal_evidence_v5 import validate as validate_evidence
    validate_evidence(evidence_view)
    from .research_contracts import validate_research_model_call
    validate_research_model_call(receipt)
    if receipt['role'] != 'research_proposer':
        raise StateStoreError('Author coverage requires the actual author receipt.')
    ids = [r['evidence_id'] for r in evidence_view['evidence']]
    validate_alignment_rows(rows, payload=payload, evidence_ids=ids)
    # Builders may add IDs and metadata, but must preserve every authored field.
    if any(key not in artifact or canonical_json_bytes(artifact[key]) != canonical_json_bytes(value)
           for key, value in payload.items()):
        raise StateStoreError('Alignment payload differs from the final scientific artifact.')
    return dict(schema_version=ALIGNMENT, rubrics_sha256=stage['rubrics_sha256'],
                stage=stage['stage'], artifact_sha256=digest(artifact), payload_sha256=digest(payload),
                evidence_view_sha256=digest(evidence_view), model_receipt_sha256=digest(receipt),
                rows=deepcopy(rows))


def validate_alignment(value):
    exact(value, {'schema_version', 'rubrics_sha256', 'stage', 'artifact_sha256', 'payload_sha256',
                  'evidence_view_sha256', 'model_receipt_sha256', 'rows'}, 'bound alignment')
    string(value['stage'], 'alignment stage')
    if value['schema_version'] != ALIGNMENT or value['rubrics_sha256'] != V1_SHA256 or value['stage'] not in STAGES:
        raise StateStoreError('Unknown bound alignment standard or stage.')
    for key in ('artifact_sha256', 'payload_sha256', 'evidence_view_sha256', 'model_receipt_sha256'):
        sha(value[key], key)
    validate_alignment_rows(value['rows'])
    return value


def verify_alignment(value, *, stage, artifact, payload, evidence_view, receipt):
    validate_alignment(value)
    expected = bind_alignment(stage=stage, artifact=artifact, payload=payload, rows=value['rows'],
                              evidence_view=evidence_view, receipt=receipt)
    if value != expected:
        raise StateStoreError('Author coverage belongs to a different material, rule or receipt.')
    return value


def validate_ratings(value):
    if not isinstance(value, list):
        raise StateStoreError('Independent assessment requires seven dimension ratings.')
    seen = set()
    for row in value:
        exact(row, {'dimension', 'level', 'reason'}, 'independent dimension rating')
        string(row['dimension'], 'assessment dimension')
        string(row['level'], 'assessment level')
        if row['dimension'] not in {'prb', 'bas', 'att', 'dat', 'ana', 'res', 'val'} or row['dimension'] in seen:
            raise StateStoreError('Assessment repeats or invents a dimension.')
        seen.add(row['dimension'])
        if row['level'] not in LEVELS:
            raise StateStoreError('Assessment uses an unknown rating anchor.')
        string(row['reason'], 'rating reason, including pending and not applicable')
    if seen != {'prb', 'bas', 'att', 'dat', 'ana', 'res', 'val'}:
        raise StateStoreError('Independent assessment omits a dimension.')
    return value


def rating_contract():
    return [dict(dimension='Each of prb, bas, att, dat, ana, res, val exactly once.',
                 level='not_met | major_gap | stage_adequate | well_supported | pending | not_applicable',
                 reason='Stage-relative explanation; a rating cannot approve or close an issue.')]


def validate_assessment(value):
    exact(value, {'schema_version', 'rubrics_sha256', 'material_sha256', 'alignment_sha256',
                  'model_receipt_sha256', 'ratings'}, 'bound independent assessment')
    if value['schema_version'] != ASSESSMENT or value['rubrics_sha256'] != V1_SHA256:
        raise StateStoreError('Unknown independent assessment standard.')
    for key in ('material_sha256', 'alignment_sha256'):
        if not isinstance(value[key], list):
            raise StateStoreError('Assessment requires exact ordered material bindings.')
        for item in value[key]:
            sha(item, key)
    if not value['material_sha256']:
        raise StateStoreError('An assessment must evaluate actual scientific material.')
    sha(value['model_receipt_sha256'], 'reviewer receipt')
    validate_ratings(value['ratings'])
    return value


VALIDATORS = {SPEC: validate_spec, STAGE: validate_stage, ALIGNMENT: validate_alignment,
              ASSESSMENT: validate_assessment}
