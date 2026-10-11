"""Exact author definitions handed to downstream authors and final Review."""
from .store_v2 import StateRef
from .scientific_authority import enabled
from .scientific_feasibility import sources_for,records,issues_for
from .preparation import artifact_sha256


def material_view(view, invocation):
    source=view.at(StateRef.parse(invocation['source_state_ref']))
    if not enabled(source):return None
    from .preparation_planning import methods
    result=[]
    from .scientific_definition import schedule_summary
    from .subject_schedule import SCHEMAS as SCHEDULES
    key=invocation['inputs'].get('experiment_plan_sha256')
    experiment=source.get('research_artifacts',key) if key else None
    schedule=None if experiment is None else experiment.get('subject_api')
    counts=schedule_summary(schedule if schedule is not None and schedule['schema_version'] in SCHEDULES else None)
    for ref,method in methods(source,invocation['inputs']):
        if not method['schema_version'].startswith('edara.method-design/'):continue
        sources=sources_for(source,ref)
        if issues_for(source,sources):continue
        found=records(source,sources)
        definition=found['science.define'][0];review=found['science.review'][0]
        from .scientific_dialogue import approval
        adjudication=approval(source,sources)
        coverage = {}
        from .scientific_definition import REVIEW_V2
        if review['schema_version'] == REVIEW_V2:
            basis = source.get('research_artifacts', review['input_sha256'])
            coverage = dict(proposal_rubrics=basis['proposal_rubrics'],
                author_alignments=basis['author_alignments'], feasibility_assessment=review['assessment'])
        result.append(dict(definition_sha256=artifact_sha256(definition),definition=definition,
            feasibility_review_sha256=artifact_sha256(review),call_schedule=counts,
            **coverage,
            **({} if adjudication is None else {'early_adjudication':adjudication}),
            consumer_rule='Use these author-defined parameters by reference; conflicting values require upstream revision. '
                          'This preliminary Review does not establish final scientific acceptance.'))
    return result
