"""Continuous research rules selected by the run's frozen configuration."""
import json
import hashlib
from datetime import datetime, timezone
from collections.abc import Mapping

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .experiment_cycle import _content_id
from .store_v2 import ObjectRef, StateStoreError
from .task_state import read_task_root

CONFIG_SCHEMA = 'edara.research-cycle-config/v1'
CYCLE_SCHEMA = 'edara.research-cycle/v1'


def _sha(value, label):
    if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ArtifactValidationError(f'{label} must be a sha256.')
    return value


def _utc(value):
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ArtifactValidationError('Research cycle timestamp is invalid.')


def validate_cycle_record(value):
    fields = {'schema_version','cycle_id','source_state_ref','parent_result_sha256',
              'parent_execution_card_sha256','action','reason','next_objective',
              'preserved_prefix','invalidated_suffix','execution_status','paper_status','created_at'}
    if not isinstance(value, Mapping) or set(value) != fields or value['schema_version'] != CYCLE_SCHEMA:
        raise ArtifactValidationError('Research cycle record fields are invalid.')
    from .store_v2 import StateRef
    StateRef.parse(value['source_state_ref'])
    for key in ('parent_result_sha256','parent_execution_card_sha256'):
        _sha(value[key], key)
    if value['action'] not in {'repair','revise_proposal','supplement_evidence','expand_experiment','stop'}:
        raise ArtifactValidationError('Research cycle action is invalid.')
    for key in ('reason','execution_status','paper_status'):
        if not isinstance(value[key], str) or not value[key].strip():
            raise ArtifactValidationError(f'Research cycle {key} is invalid.')
    if value['next_objective'] is not None and (not isinstance(value['next_objective'], str) or not value['next_objective'].strip()):
        raise ArtifactValidationError('Research cycle objective is invalid.')
    for key in ('preserved_prefix','invalidated_suffix'):
        if not isinstance(value[key], list) or any(_sha(item, key) is None for item in value[key]):
            raise ArtifactValidationError(f'Research cycle {key} is invalid.')
    _utc(value['created_at'])
    body = {key: value[key] for key in fields if key != 'cycle_id'}
    if value['cycle_id'] != _content_id('research-cycle', body):
        raise ArtifactValidationError('Research cycle identity differs from its content.')
    return dict(value)


def build_cycle_record(*, source_state_ref, result_review, action, reason, next_objective,
                       preserved_prefix=(), invalidated_suffix=(), created_at=None):
    """Record a feedback round without changing the parent experiment."""
    result_sha = result_review.get('result_sha256')
    card_sha = result_review.get('execution_card_sha256')
    body = dict(schema_version=CYCLE_SCHEMA, source_state_ref=dict(source_state_ref),
        parent_result_sha256=_sha(result_sha, 'parent result'),
        parent_execution_card_sha256=_sha(card_sha, 'parent execution card'), action=action,
        reason=reason, next_objective=next_objective,
        preserved_prefix=list(preserved_prefix), invalidated_suffix=list(invalidated_suffix),
        execution_status='pending', paper_status='pending',
        created_at=created_at or datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
    return validate_cycle_record({**body, 'cycle_id': _content_id('research-cycle', body)})


def validate_cycle_config(value):
    if not isinstance(value, dict) or value != {
            'schema_version': CONFIG_SCHEMA, 'completion': 'policy_stop'}:
        raise StateStoreError('Continuous research requires the versioned Policy-stop contract.')
    return dict(value)


def continuous_research(view):
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    setting = config.get('research_cycle')
    if setting is None:
        return False
    validate_cycle_config(setting)
    return True


def latest_feedback(view, *, plan):
    from .execution_state import read_skill_executions
    from .experiment_skills import FEEDBACK_ACTIONS
    verified = {node['node_id'] for node in plan['nodes'] if node['state'] == 'verified'}
    decisions = [execution for execution in read_skill_executions(view)
                 if execution['skill_invocation']['capability_id'] in FEEDBACK_ACTIONS
                 and execution['skill_invocation']['plan_node_id'] in verified
                 and execution['skill_result']['status'] == 'completed']
    if not decisions:
        return None
    sha = decisions[-1]['skill_result']['outputs']['feedback_decision_sha256']
    ref = view.reference('research_artifacts', sha)
    if ref is None:
        raise StateStoreError('Research continuation lacks its committed feedback.')
    return view.read_object(ref)


def can_finish_research(view, *, plan):
    decision = latest_feedback(view, plan=plan)
    return decision is not None and decision['action'] == 'stop'
