"""Prospective authoring capabilities; never injected into an already received Review."""
SCHEMA = 'edara.design-authoring-capabilities/v1'


def for_invocation(view, invocation):
    from .work_successor import for_node
    selected = for_node(view, invocation['plan_node_id'])
    if selected is not None:
        from .store_v2 import ObjectRef, StateRef
        source = view.at(StateRef.parse(selected['source_state_ref']))
        original = source.read_object(ObjectRef.parse(selected['binding']['source_prepared_ref']))
        return for_invocation(source, original['invocation'])
    from .proposal_consumer import effective, JOINT
    if effective(view, cutoff=invocation['source_state_ref']['sequence']) != JOINT:
        return None
    from .probability_analysis import REGISTRY_ID, SCHEMA as PROBABILITY_SCHEMA
    from .subject_schedule import SCHEMA as SUBJECT_SCHEMA
    return dict(schema_version=SCHEMA, probability_registry=REGISTRY_ID,
        probability_parameters=PROBABILITY_SCHEMA, subject_protocol=SUBJECT_SCHEMA,
        scientific_obligation_rule='Explicitly distinguish untested research hypotheses from missing prerequisites required to conduct or interpret the experiment. '
            'Explain the disposition of each original opinion; do not assume every hypothesis must be proven before testing it.',
        probability_contract=dict(
            exact_fields=['schema_version','input_field','population','analyses','outputs'],
            input_field='model_content.probability',
            population='Ordered {item_id,outcome,generative_probability}; binary outcome and generative probability must match actual frozen collection truth.',
            analyses='List of {analysis_id,arms,loss,tail_cutoff,band_width,membership,missing_rule,missing_penalties,minimum_items,interval,interpretation}. Separate named analyses register sensitivity checks.',
            arms='List of {arm_id,condition_id,agent_id,round,replicates,aggregation,minimum_valid_count}; aggregation is mean or median; no critic or unselected round is averaged.',
            loss='Exactly {threshold,false_negative_cost,false_positive_cost,log_clip_lower,log_clip_upper}; explicit finite scientific parameters.',
            missing='missing_rule is complete_pairs or frozen_penalties. missing_penalties is null for complete_pairs, otherwise {brier,log_loss,decision_loss,tail_error} with frozen finite metric penalties.',
            interval='Exactly {confidence_level,quantile_method,resample_indices}. quantile_method=linear; resample_indices maps included item counts (strings) to explicit whole-item index draws. Missing count definitions produce undefined intervals.',
            outputs='List of {key,analysis_id,statistic,metric,left,right}. Keys must match critical_quantities exactly. statistic is mean, paired_mean, paired_lower, paired_upper, shift_absolute or shift_signed. metric is brier,log_loss,decision_loss,tail_error for loss statistics and null for shift statistics. left/right are arm IDs; right=null for mean. Pair contrasts are left minus right. Shift is right minus left; membership is before or generative. Shift requires complete_pairs; metric-level missing penalties cannot define a missing probability shift. Use separate analyses for those sensitivity definitions.',
            undefined='Tail uses generative probability < tail_cutoff. Near-threshold membership is [threshold-band_width, threshold). Empty subsets, zero shift denominators and insufficient items stay undefined with reasons. Register interpretations; never count parameter constants as measured quantities.'),
        collection_contract='Declare condition repetitions and ordered turns explicitly. Each turn binds participant, round, full instruction, visible prior responses, required call records, actual parameters, provider seeds and optional share_with. References use condition_id,replicate (integer or same),agent_id,round. Dependencies must be earlier. Sharing requires identical actual inputs and parameters. Provider seeds are separate from item-generation seeds; null explicitly leaves provider sampling unseeded.')


def scheduled(dependencies):
    value = dependencies.get('authoring_capabilities')
    return isinstance(value,dict) and value.get('schema_version') == SCHEMA
