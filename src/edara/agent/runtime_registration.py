"""The explicit codec and validator set for new command-line runs."""
from .call_journal import CALL_CODECS, validate_call_transition
from .connection_recovery import CODEC as CONNECTION_CODEC, validate_recovery_transition
from .model_recovery import CODECS as MODEL_RECOVERY_CODECS, validate_transition as validate_model_recovery_transition
from .evidence_state import EVIDENCE_CODEC, validate_evidence_transition
from .subject_api import SUBJECT_CODECS, validate_subject_call_transition
from .api_analysis import CODECS as ANALYSIS_CODECS
from .execution_state import EXECUTION_CODECS, validate_execution_transition
from .model_budget_state import validate_model_budget_transition
from .native_proposal_state import PROPOSAL_CODECS, validate_native_proposal_transition
from .network_state import NETWORK_CODEC, validate_network_transition
from .plan_state import PLAN_CODECS, validate_plan_transition
from .research_context import validate_native_context_transition
from .research_execution_state import RESEARCH_EXECUTION_CODECS, validate_research_execution_transition
from .research_memory import CAPSULE_V4_CODEC, validate_context_transition
from .research_workspace_v2 import RESEARCH_CODECS
from .research_cycle import CYCLE_SCHEMA, validate_cycle_record
from .run_control import CONTROL_CODECS, validate_control_transition
from .task_state import TASK_CODECS, validate_task_transition
from .turn_state import TURN_CODECS, validate_turn_transition
from .store_v2 import ObjectCodec
from .research_revision import CODECS as REVISION_CODECS, validate_transition as validate_revision_transition
from .context_management import CODECS as CONTEXT_CODECS, validate_transition as validate_management_plan

CODECS = (*TASK_CODECS, *PLAN_CODECS, *EXECUTION_CODECS, *CALL_CODECS, *RESEARCH_CODECS,
          *RESEARCH_EXECUTION_CODECS, EVIDENCE_CODEC, *TURN_CODECS, *CONTROL_CODECS,
          NETWORK_CODEC, CAPSULE_V4_CODEC, CONNECTION_CODEC, *PROPOSAL_CODECS,
          *MODEL_RECOVERY_CODECS, *SUBJECT_CODECS, *ANALYSIS_CODECS, *REVISION_CODECS,
          *CONTEXT_CODECS)
from .decisions import CAPSULE_CODEC as DECISIONS_CAPSULE_CODEC, SELECTION_CODEC
CODECS = (*CODECS, DECISIONS_CAPSULE_CODEC, SELECTION_CODEC)
CODECS = (*CODECS, ObjectCodec('research_artifact', CYCLE_SCHEMA, validate_cycle_record, 'artifact_json'))
VALIDATORS = dict(task=validate_task_transition, plan=validate_plan_transition,
    execution=validate_execution_transition, calls=validate_call_transition,
    model_budget=validate_model_budget_transition, research_execution=validate_research_execution_transition,
    evidence=validate_evidence_transition, turn=validate_turn_transition, control=validate_control_transition,
    network=validate_network_transition, context=validate_context_transition,
    native_context=validate_native_context_transition,
    native_proposal=validate_native_proposal_transition, connection_recovery=validate_recovery_transition,
    model_recovery=validate_model_recovery_transition, subject_calls=validate_subject_call_transition,
    revision=validate_revision_transition)
VALIDATORS['context_plan'] = validate_management_plan
from .proposal_drafts import CODEC as PROPOSAL_DRAFT_CODEC
CODECS = (*CODECS, PROPOSAL_DRAFT_CODEC)
# Draft transitions are checked by the existing research_execution validator.
