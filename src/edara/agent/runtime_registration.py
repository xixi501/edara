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
from .network_state import NETWORK_CODEC, PREPARATION_NETWORK_CODEC, validate_network_transition
from .plan_state import PLAN_CODECS, validate_plan_transition
from .research_context import validate_native_context_transition
from .research_execution_state import RESEARCH_EXECUTION_CODECS, validate_research_execution_transition
from .research_memory import CAPSULE_V4_CODEC, CAPSULE_V5_CODEC, validate_context_transition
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
          NETWORK_CODEC, PREPARATION_NETWORK_CODEC, CAPSULE_V4_CODEC, CAPSULE_V5_CODEC, CONNECTION_CODEC, *PROPOSAL_CODECS,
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
from .first_result_boundary import validate_transition as validate_first_result_boundary
VALIDATORS['first_result_boundary'] = validate_first_result_boundary
from .proposal_drafts import CODEC as PROPOSAL_DRAFT_CODEC, CODEC_V2 as PROPOSAL_DRAFT_V2_CODEC, CODEC_V3 as PROPOSAL_DRAFT_V3_CODEC, CODEC_V4 as PROPOSAL_DRAFT_V4_CODEC, CODEC_V5 as PROPOSAL_DRAFT_V5_CODEC, CODEC_V6 as PROPOSAL_DRAFT_V6_CODEC
CODECS = (*CODECS, PROPOSAL_DRAFT_CODEC, PROPOSAL_DRAFT_V2_CODEC, PROPOSAL_DRAFT_V3_CODEC, PROPOSAL_DRAFT_V4_CODEC, PROPOSAL_DRAFT_V5_CODEC, PROPOSAL_DRAFT_V6_CODEC)
# Draft transitions are checked by the existing research_execution validator.

from .proposal_escalation import CODEC as PROPOSAL_ESCALATION_CODEC
CODECS = (*CODECS, PROPOSAL_ESCALATION_CODEC)

from .resume_state import validate_transition as validate_resume_transition
VALIDATORS['resume_implementation'] = validate_resume_transition
from .work_successor import CODEC as SUCCESSOR_CODEC, ID_CODEC as ID_SUCCESSOR_CODEC, validate_transition as validate_successor_transition
CODECS = (*CODECS, SUCCESSOR_CODEC, ID_SUCCESSOR_CODEC)
VALIDATORS['work_successor'] = validate_successor_transition
from .proposal_review_v3 import validate_snapshot_transition
VALIDATORS['review_input_snapshot'] = validate_snapshot_transition

from .evidence_pair_evaluation import CODECS as PAIR_EVAL_CODECS, validate_transition as validate_pair_evaluation
CODECS = (*CODECS, *PAIR_EVAL_CODECS)
VALIDATORS["pair_evaluation"] = validate_pair_evaluation

from .evaluation_closure import CODECS as EVALUATION_CLOSURE_CODECS, validate_transition as validate_evaluation_closure
CODECS = (*CODECS, *EVALUATION_CLOSURE_CODECS)
VALIDATORS['evaluation_closure'] = validate_evaluation_closure

from .work_continuation import CODECS as WORK_CONTINUATION_CODECS, validate_transition as validate_work_continuation
CODECS = (*CODECS, *WORK_CONTINUATION_CODECS)
VALIDATORS['work_continuation'] = validate_work_continuation

from .review_handoff import CODEC as REVIEW_HANDOFF_CODEC, validate_transition as validate_review_handoff
CODECS = (*CODECS, REVIEW_HANDOFF_CODEC)
VALIDATORS['review_handoff'] = validate_review_handoff

from .review_trial_closure import CODEC as REVIEW_TRIAL_CLOSURE_CODEC, validate_transition as validate_review_trial_closure
CODECS = (*CODECS, REVIEW_TRIAL_CLOSURE_CODEC)
VALIDATORS['review_trial_closure'] = validate_review_trial_closure

from .review_cycle import CODECS as REVIEW_CYCLE_CODECS, validate_transition as validate_review_cycle
CODECS = (*CODECS, *REVIEW_CYCLE_CODECS)
VALIDATORS['review_cycle'] = validate_review_cycle

from .method_document_recovery import CODEC as METHOD_DOCUMENT_CODEC, validate_transition as validate_method_document
CODECS = (*CODECS, METHOD_DOCUMENT_CODEC)
VALIDATORS["method_document_recovery"] = validate_method_document

from .review_citation_recovery import CODEC as REVIEW_CITATION_CODEC, validate_transition as validate_review_citation
CODECS = (*CODECS, REVIEW_CITATION_CODEC)
VALIDATORS["review_citation_recovery"] = validate_review_citation

from .review_reasoning_recovery import CODEC as REVIEW_REASONING_CODEC, validate_transition as validate_review_reasoning
CODECS = (*CODECS, REVIEW_REASONING_CODEC)
VALIDATORS["review_reasoning_recovery"] = validate_review_reasoning

from .review_formal_recovery import CODEC as REVIEW_FORMAL_CODEC, validate_transition as validate_review_formal
CODECS = (*CODECS, REVIEW_FORMAL_CODEC)
VALIDATORS["review_formal_recovery"] = validate_review_formal

from .review_round_closure import CODEC as REVIEW_ROUND_CLOSURE_CODEC, PREFLIGHT_CODEC as REVIEW_PREFLIGHT_CLOSURE_CODEC, validate_transition as validate_review_round_closure
CODECS = (*CODECS, REVIEW_ROUND_CLOSURE_CODEC, REVIEW_PREFLIGHT_CLOSURE_CODEC)
VALIDATORS["review_round_closure"] = validate_review_round_closure

from .review_missing_recovery import CODEC as REVIEW_MISSING_CODEC
CODECS = (*CODECS, REVIEW_MISSING_CODEC)

from .proposal_drafts import CODEC_V7 as PROPOSAL_DRAFT_V7_CODEC
CODECS = (*CODECS, PROPOSAL_DRAFT_V7_CODEC)

from .proposal_delivery_budget import CODEC as DELIVERY_BUDGET_CODEC, validate_transition as validate_delivery_budget
CODECS = (*CODECS, DELIVERY_BUDGET_CODEC)
VALIDATORS['proposal_delivery_budget'] = validate_delivery_budget

from .resources import CODEC as RESOURCE_CODEC, validate_transition as validate_resource_transition
from .operator_commands import CODEC as OPERATOR_CODEC, validate_transition as validate_operator_transition
from .preparation_authority import CODEC as PREPARATION_AUTH_CODEC, validate_transition as validate_preparation_authority
CODECS = (*CODECS, RESOURCE_CODEC, OPERATOR_CODEC, PREPARATION_AUTH_CODEC)
VALIDATORS.update(resources=validate_resource_transition, operator_commands=validate_operator_transition, preparation_authority=validate_preparation_authority)

from .preparation_selection import validate_transition as validate_preparation_selection
VALIDATORS['preparation_selection']=validate_preparation_selection
from .resource_state import validate_transition as validate_resource_discovery
from .resource_discovery import COMPLETION as RESOURCE_COMPLETION,validate_completion as validate_resource_completion
CODECS += (ObjectCodec('completion',RESOURCE_COMPLETION,validate_resource_completion,'artifact_json'),)
VALIDATORS['resource_discovery']=validate_resource_discovery
from .preparation_state import validate_transition as validate_preparation_execution
VALIDATORS['preparation_execution']=validate_preparation_execution

from .preparation_delivery import CODEC as PREPARATION_DELIVERY_CODEC, validate_transition as validate_preparation_delivery
CODECS=(*CODECS,PREPARATION_DELIVERY_CODEC)
VALIDATORS['preparation_delivery']=validate_preparation_delivery

from .scientific_authority import CODEC as SCIENCE_AUTH_CODEC, validate_transition as validate_science_authority
from .scientific_feasibility import validate_transition as validate_science_selection
CODECS=(*CODECS,SCIENCE_AUTH_CODEC)
VALIDATORS['scientific_authority']=validate_science_authority
VALIDATORS['scientific_selection']=validate_science_selection
from .scientific_feasibility import validate_execution as validate_science_execution
VALIDATORS['scientific_execution']=validate_science_execution

from .preparation_holds import CODEC as PREPARATION_HOLD_CODEC, validate_transition as validate_preparation_hold
CODECS=(*CODECS,PREPARATION_HOLD_CODEC)
VALIDATORS['preparation_hold']=validate_preparation_hold

from .scientific_dialogue import CODEC as DIALOGUE_AUTH_CODEC, validate_authority_transition
CODECS=(*CODECS,DIALOGUE_AUTH_CODEC)
VALIDATORS["scientific_dialogue_authority"]=validate_authority_transition

from .proposal_drafts import CODEC_V8 as PROPOSAL_DRAFT_V8_CODEC
CODECS = (*CODECS, PROPOSAL_DRAFT_V8_CODEC)
from .policy_source_context import CODEC as POLICY_SOURCE_CODEC, validate_transition as validate_policy_sources
CODECS = (*CODECS, POLICY_SOURCE_CODEC)
VALIDATORS['policy_sources'] = validate_policy_sources
