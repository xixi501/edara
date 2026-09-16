"""The explicit codec and validator set for new command-line runs."""
from functools import partial

from .call_journal import CALL_CODECS, validate_call_transition
from .connection_recovery import CODEC as CONNECTION_CODEC, validate_recovery_transition
from .model_recovery import CODECS as MODEL_RECOVERY_CODECS, validate_transition as validate_model_recovery_transition
from .evidence_state import EVIDENCE_CODEC, validate_evidence_transition
from .experiment_cycle import EXPERIMENT_CODECS
from .grouped_measurements import CODECS as MEASUREMENT_CODECS
from .experiment_checker import CODECS as CHECKER_CODECS
from .measurement_state import validate_transition as validate_measurement_transition
from .experiment_input import CODECS as EXPERIMENT_INPUT_CODECS, validate_adoption_transition
from .experiment_qualification import CODECS as QUALIFICATION_CODECS, validate_definition_transition
from .execution_state import EXECUTION_CODECS, validate_execution_transition
from .model_budget_state import validate_model_budget_transition
from .native_proposal_state import PROPOSAL_CODECS, validate_native_proposal_transition
from .network_state import NETWORK_CODEC, validate_network_transition
from .plan_state import PLAN_CODECS, validate_plan_transition
from .research_context import validate_native_context_transition
from .research_execution_state import RESEARCH_EXECUTION_CODECS, validate_research_execution_transition
from .research_memory import MEMORY_CODEC, CAPSULE_V2_CODEC, CAPSULE_V3_CODEC, validate_memory_transition, validate_context_transition
from .research_memory_sources import validate_native_memory_transition
from .research_workspace_v2 import RESEARCH_CODECS
from .research_cycle import CYCLE_SCHEMA, validate_cycle_record
from .resource_supply import CODEC as RESOURCE_SUPPLY_CODEC, validate_supply_transition
from .run_control import CONTROL_CODECS, validate_control_transition
from .runtime_migration import CODEC as SOURCE_MIGRATION_CODEC
from .task_state import TASK_CODECS, validate_task_transition
from .turn_state import TURN_CODECS, validate_turn_transition
from .store_v2 import ObjectCodec

CODECS = (*TASK_CODECS, *PLAN_CODECS, *EXECUTION_CODECS, *CALL_CODECS, *RESEARCH_CODECS,
          *RESEARCH_EXECUTION_CODECS, EVIDENCE_CODEC, *TURN_CODECS, *CONTROL_CODECS,
          NETWORK_CODEC, MEMORY_CODEC, CAPSULE_V2_CODEC, CAPSULE_V3_CODEC, CONNECTION_CODEC, *PROPOSAL_CODECS,
          *EXPERIMENT_CODECS, *MODEL_RECOVERY_CODECS, *MEASUREMENT_CODECS, *CHECKER_CODECS, *EXPERIMENT_INPUT_CODECS,
          *QUALIFICATION_CODECS)
CODECS = (*CODECS, ObjectCodec('research_artifact', CYCLE_SCHEMA, validate_cycle_record, 'artifact_json'),
          RESOURCE_SUPPLY_CODEC, SOURCE_MIGRATION_CODEC)
VALIDATORS = dict(task=validate_task_transition, plan=validate_plan_transition,
    execution=validate_execution_transition, calls=validate_call_transition,
    model_budget=validate_model_budget_transition, research_execution=validate_research_execution_transition,
    evidence=validate_evidence_transition, turn=validate_turn_transition, control=validate_control_transition,
    network=validate_network_transition, memory=validate_memory_transition, context=validate_context_transition,
    native_memory=validate_native_memory_transition, native_context=validate_native_context_transition,
    native_proposal=validate_native_proposal_transition, connection_recovery=validate_recovery_transition,
    model_recovery=validate_model_recovery_transition, measurements=validate_measurement_transition,
    experiment_input=validate_adoption_transition, experiment_definition=validate_definition_transition,
    resource_supply=validate_supply_transition)

MIGRATION_VALIDATORS = dict(
    VALIDATORS,
    turn=partial(
        validate_turn_transition,
        allow_historical_policy_view=True,
    ),
    control=partial(
        validate_control_transition,
        allow_source_migration_turn_cancel=True,
    ),
)
