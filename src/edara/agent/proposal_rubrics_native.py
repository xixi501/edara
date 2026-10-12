"""Native provenance for frozen Rubrics and the actual author deliveries."""
from .store_v2 import ObjectRef, StateStoreError
from .preparation import artifact_sha256
from . import proposal_rubrics as rubrics

EARLY_AUTHORS = {
    'proposal.hypothesis.compose': ('hypothesis', 'candidate_sha256'),
    'proposal.hypothesis.rival.expand': ('hypothesis', 'candidate_sha256'),
    'proposal.method.design': ('method', 'method_sha256'),
}


def explicit_path_recovery(view,feedback):
    """One new input contract for a demonstrated old envelope-root error."""
    capability=feedback.get('capability_id')
    if capability not in {'proposal.hypothesis.compose','proposal.hypothesis.rival.expand'} or feedback.get('prepared_ref') is None:return False
    prepared=view.read_object(ObjectRef.parse(feedback['prepared_ref']))
    if prepared['skill_spec']['skill_version']!='v2':return False
    error=feedback['errors'].get('response','')
    prefix='Source binding does not resolve: /payload/'
    if not isinstance(error,str) or not error.startswith(prefix):return False
    from .stage_checkpoints import effective_skill_specs
    if not any(s['capability_id']==capability and s['skill_version']=='v3' for s in effective_skill_specs(view)):return False
    from .output_feedback import previous_output
    value=previous_output(view,feedback)
    if not isinstance(value,dict) or not isinstance(value.get('payload'),dict):return False
    try:rubrics._pointer(value['payload'],'/'+error[len(prefix):])
    except StateStoreError:return False
    from .execution_state import read_skill_executions
    return not any(e['skill_invocation']['capability_id']==capability
        and e['skill_spec']['skill_version']=='v3'
        and e['skill_invocation']['inputs']==prepared['invocation']['inputs'] for e in read_skill_executions(view))


def validate_author_request(view, prepared, request):
    """Verify the standard and canonical evidence actually sent to the author."""
    from .proposal_response_contract import validate_request_contract
    validate_request_contract(view, prepared, request)
    from .condition_aware_proposal import SKILL_VERSION, SKILL_VERSIONS, COMPOSITION_SKILL_VERSION
    if prepared.get('skill_spec', {}).get('skill_version') in {SKILL_VERSION, COMPOSITION_SKILL_VERSION, 'research-proposal-v2', 'research-proposal-v3'}:
        import json
        from .output_context import scientific_prompt
        from .output_correction_context import RUBRIC_PATH_ROOT, BUNDLED_RUBRIC_PATH_ROOT
        body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
        guidance = BUNDLED_RUBRIC_PATH_ROOT if body.get('operation') == 'compose_conditioned_hypotheses' else RUBRIC_PATH_ROOT
        if body.get('operation') != 'compare_hypotheses' and guidance not in body.get('instruction', ''):
            raise StateStoreError('Condition-aware author v2 requires its explicit payload-relative Rubrics paths.')
    from .proposal_delivery import validate_author_request as validate_plan_request
    if validate_plan_request(view, prepared, request):
        return
    if prepared.get('skill_spec', {}).get('skill_version') in SKILL_VERSIONS:
        from .proposal_condition_runtime import validate_request
        if validate_request(view, prepared, request):
            return
    config = rubrics.effective(view)
    call = prepared['invocation']
    if config is None or call['capability_id'] not in EARLY_AUTHORS:
        return
    import json
    from .output_context import scientific_prompt
    from .proposal_evidence_v5 import model_input, verify_sources
    from .store_v2 import StateRef
    from .research_workspace_v2 import ResearchArtifactReadView
    source = view.at(StateRef.parse(call['source_state_ref']))
    read = ResearchArtifactReadView(source).read_json
    evidence = verify_sources(read(call['inputs']['evidence_view_sha256']), source.read_object)
    body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
    if call['capability_id'] in {'proposal.hypothesis.compose','proposal.hypothesis.rival.expand'} and prepared.get('skill_spec',{}).get('skill_version')=='v3':
        from .output_correction_context import RUBRIC_PATH_ROOT
        if RUBRIC_PATH_ROOT not in body.get('instruction',''):
            raise StateStoreError('Hypothesis v3 requires its explicit Rubrics pointer-root contract.')
    stage = EARLY_AUTHORS[call['capability_id']][0]
    if stage=='method' and prepared.get('skill_spec',{}).get('skill_version')=='v4':
        from .prepared_subject_data import contract as prepared_contract
        if body.get('prepared_subject_data_contract')!=prepared_contract(limits=True):
            raise StateStoreError('Method v4 requires its exact prepared-data ceilings.')
    inputs = body.get('inputs', {})
    if (body.get('proposal_rubrics') != rubrics.stage_view(config, stage)
            or inputs.get('evidence_view') != model_input(evidence)):
        raise StateStoreError('Author request changed its frozen standard or canonical Evidence.')
    if stage == 'method':
        expected = {'candidate': read(call['inputs']['candidate_sha256'])}
        if 'comparison_sha256' in call['inputs']:
            expected['comparison'] = read(call['inputs']['comparison_sha256'])
            if prepared.get('skill_spec', {}).get('skill_version') == COMPOSITION_SKILL_VERSION:
                from .proposal_delivery import read_selection
                expected['comparison'] = read_selection(read, call['inputs']['comparison_sha256'],
                    candidate=expected['candidate'], evidence_view=evidence, rubrics=config['specification'])
        operation = 'design_method'
    else:
        parent = None
        if call['capability_id'] == 'proposal.hypothesis.rival.expand':
            candidates = read(call['inputs']['hypothesis_set_sha256'])
            selected = candidates['selected_candidate_id']
            parent = (next(c for c in candidates['candidates'] if c['candidate_id'] == selected)
                      if selected is not None else candidates['candidates'][-1])
        expected = {'anchor': read(call['inputs']['anchor_sha256']), 'parent': parent}
        operation = 'compose_hypothesis'
    if body.get('operation') != operation or any(inputs.get(k) != v for k,v in expected.items()):
        raise StateStoreError('Author request changed its actual upstream scientific material.')
    materials = {k:v for k,v in expected.items() if k in {'candidate','parent'}}
    if body.get('upstream_coverage') != author_coverage(view, call, materials):
        raise StateStoreError('Author request lost its upstream coverage or unresolved duties.')


def consumed_payloads(view, batch, call, receipt):
    from .model_transport import research_request_sha256
    from .output_composition import effective_payload
    consumed = {u.key for u in batch.updates if u.collection == 'model_calls'}
    for update in batch.updates:
        if update.collection == 'output_reuses':
            reuse = view.read_object(update.value)
            if (reuse['invocation_id'] == call['invocation_id']
                    and reuse['receipt_ref']['sha256'] == artifact_sha256(receipt)):
                consumed.add(reuse['call_id'])
    result = []
    for key in sorted(consumed):
        saved = view.get('model_calls', key)
        request = view.read_object(ObjectRef.parse(saved['request_ref']))
        if research_request_sha256(request['model_identity'], request['messages']) == receipt['request_sha256']:
            result.append(effective_payload(view, key, batch.audit_refs))
    return result


def validate_author_execution(view, batch, call, done):
    from .proposal_delivery import validate_author_execution as validate_plan_execution
    if validate_plan_execution(view, batch, call, done):
        return
    from .proposal_condition_runtime import validate_execution
    if validate_execution(view, batch, call, done):
        return
    config = rubrics.effective(view)
    if config is None or done['status'] != 'completed' or call['capability_id'] not in EARLY_AUTHORS:
        return
    stage, output = EARLY_AUTHORS[call['capability_id']]
    refs = {r.sha256: r for _, r in view.references('research_artifacts')}
    refs.update({r.sha256: r for r in batch.audit_refs if r.kind == 'research_artifact'})
    refs.update({u.key: u.value for u in batch.updates if u.collection == 'research_artifacts'})
    def read(key):
        if key not in refs:
            raise StateStoreError('Author alignment lacks an actual input or output artifact.')
        return view.read_object(refs[key])
    outputs = [read(key) for key in done['output_artifact_sha256']]
    alignments = [v for v in outputs if v['schema_version'] == rubrics.ALIGNMENT]
    if len(alignments) != 1:
        raise StateStoreError('Rubrics author must produce one source-bound alignment in the same execution.')
    alignment = alignments[0]
    receipt = read(alignment['model_receipt_sha256'])
    if alignment['model_receipt_sha256'] not in done['output_artifact_sha256']:
        raise StateStoreError('Author alignment lacks its returned model receipt.')
    answers = consumed_payloads(view, batch, call, receipt)
    if len(answers) != 1:
        raise StateStoreError('Author alignment lacks one actual consumed model answer.')
    evidence = read(call['inputs']['evidence_view_sha256'])
    from .proposal_evidence_v5 import verify_sources
    verify_sources(evidence, view.read_object)
    payload, rows = rubrics.unpack_author(answers[0], evidence_ids=[r['evidence_id'] for r in evidence['evidence']])
    if rows != alignment['rows']:
        raise StateStoreError('Author alignment changed the actual model coverage.')
    rubrics.verify_alignment(alignment, stage=rubrics.stage_view(config, stage),
        artifact=read(done['outputs'][output]), payload=payload, evidence_view=evidence, receipt=receipt)


def upstream(view, sources):
    """Resolve selected hypotheses to their author without rebinding old coverage."""
    from .execution_state import read_skill_executions
    from .scientific_revision import author_target
    result = {}
    executions = read_skill_executions(view)
    for source in ('hypothesis', 'method'):
        authored = author_target(view, sources, source)
        matches = []
        for execution in executions:
            call, done = execution['skill_invocation'], execution['skill_result']
            if done['status'] != 'completed':
                continue
            for key in done['output_artifact_sha256']:
                ref = view.reference('research_artifacts', key)
                if ref is None or ref.object_schema != rubrics.ALIGNMENT:
                    continue
                record = rubrics.validate_alignment(view.read_object(ref))
                if record['artifact_sha256'] == authored and record['stage'] == source:
                    matches.append(record)
        unique = {artifact_sha256(r): r for r in matches}
        if not unique:
            coverage = material_coverage(view, sources[source]['sha256'])
            record = dict(schema_version='edara.proposal-rubrics-coverage-lineage/v1', stage=source,
                artifact_sha256=sources[source]['sha256'], evidence_view_sha256=sources['evidence']['sha256'],
                rubrics_sha256=rubrics.effective(view)['content_sha256'], provenance=coverage)
            result[source] = dict(source_sha256=sources[source]['sha256'],
                author_sha256=sources[source]['sha256'], alignment=record)
            continue
        if len(unique) != 1:
            raise StateStoreError('Scientific input requires one current native author alignment for ' + source + '.')
        result[source] = dict(source_sha256=sources[source]['sha256'],
            author_sha256=authored, alignment=next(iter(unique.values())))
    return result


def scientific_binding(view, sources):
    config = rubrics.effective(view)
    return {} if config is None else dict(proposal_rubrics=rubrics.stage_view(config, 'review'),
                                          author_alignments=upstream(view, sources))


def validate_scientific_binding(data):
    rubrics.validate_stage(data['proposal_rubrics'])
    from .resources import exact
    from .preparation import sha
    exact(data['author_alignments'], {'hypothesis', 'method'}, 'scientific author coverage')
    for source, row in data['author_alignments'].items():
        exact(row, {'source_sha256', 'author_sha256', 'alignment'}, 'upstream author coverage')
        sha(row['author_sha256'], 'author material')
        record = row['alignment']
        if record.get('schema_version') == 'edara.proposal-rubrics-coverage-lineage/v1':
            exact(record, {'schema_version','stage','artifact_sha256','evidence_view_sha256','rubrics_sha256','provenance'}, 'coverage lineage')
            if not isinstance(record['provenance'],dict) or record['provenance'].get('artifact_sha256') != record['artifact_sha256']:
                raise StateStoreError('Coverage lineage changed its final material.')
        else:
            rubrics.validate_alignment(record)
        if (row['source_sha256'] != data['sources'][source]['sha256']
                or row['author_sha256'] != record['artifact_sha256']
                or record['stage'] != source
                or record['rubrics_sha256'] != data['proposal_rubrics']['rubrics_sha256']
                or record['evidence_view_sha256'] != data['sources']['evidence']['sha256']):
            raise StateStoreError('Scientific input changed its author coverage or Evidence binding.')


def assessment(data, definition_sha, receipt_sha, ratings):
    return rubrics.validate_assessment(dict(schema_version=rubrics.ASSESSMENT,
        rubrics_sha256=data['proposal_rubrics']['rubrics_sha256'],
        material_sha256=[data['sources'][k]['sha256'] for k in sorted(data['sources'])] + [definition_sha],
        alignment_sha256=[artifact_sha256(data['author_alignments'][k]['alignment'])
                          for k in sorted(data['author_alignments'])],
        model_receipt_sha256=receipt_sha, ratings=ratings))


def material_coverage(view, artifact_sha, *, history=None, active=()):
    """Keep earlier coverage attached to its original material across native revisions."""
    from .execution_state import read_skill_executions
    from .condition_aware_proposal import SKILL_VERSIONS
    history = read_skill_executions(view) if history is None else history
    if artifact_sha in active:
        raise StateStoreError('Author coverage provenance is cyclic.')
    for execution in reversed(history):
        call, done = execution['skill_invocation'], execution['skill_result']
        if done['status'] != 'completed' or (artifact_sha not in done['outputs'].values()
                and not (execution['skill_spec']['skill_version'] in SKILL_VERSIONS
                         and artifact_sha in done['output_artifact_sha256'])):
            continue
        if call['capability_id'] == 'proposal.hypothesis.select':
            if 'comparison_sha256' in done['outputs']:
                comparison = view.get('research_artifacts', done['outputs']['comparison_sha256'])
                original = next(a['candidate_sha256'] for a in comparison['assessments']
                                if a['candidate_id'] == comparison['selected_candidate_id'])
            else:
                original = call['inputs']['candidate_sha256']
            return dict(artifact_sha256=artifact_sha, selected_from=material_coverage(view, original,
                history=history, active=(*active, artifact_sha)))
        records = []
        for key in done['output_artifact_sha256']:
            ref = view.reference('research_artifacts', key)
            if ref and ref.object_schema in {rubrics.ALIGNMENT, 'edara.proposal-composition/v8'}:
                record = view.read_object(ref)
                if ref.object_schema == rubrics.ALIGNMENT and record['artifact_sha256'] != artifact_sha:
                    continue
                # The complete artifact remains retrievable by its source ref.
                # Downstream coverage must not duplicate part bodies, rules or retries.
                if ref.object_schema == rubrics.ALIGNMENT:
                    coverage = record
                else:
                    coverage = dict(rubrics_sha256=record['proposal_rubrics']['rubrics_sha256'],
                        evidence_view_sha256=record['evidence_view_sha256'],
                        payload_sha256=record['payload_sha256'], author_parts=[
                            {k:v for k,v in part.items() if k != 'payload'} for part in record['author_parts']])
                records.append(dict(source_ref=ref.as_dict(), coverage=coverage))
        if not records:
            continue
        result = dict(artifact_sha256=artifact_sha, records=records)
        if call['capability_id'] == 'proposal.design.revise':
            result['inherited'] = {name: material_coverage(view, call['inputs'][name], history=history,
                active=(*active, artifact_sha)) for name in ('candidate_sha256','method_sha256','experiment_plan_sha256')
                if call['inputs'][name] != artifact_sha}
        return result
    raise StateStoreError('Current scientific material lacks native Rubrics author provenance.')


def review_binding(view, call):
    config = rubrics.effective(view)
    if config is None: return {}
    from .execution_state import read_skill_executions
    history = read_skill_executions(view)
    return dict(proposal_rubrics=rubrics.stage_view(config, 'review'), author_coverage={
        name: material_coverage(view, call['inputs'][key], history=history) for name,key in (
            ('candidate','candidate_sha256'),('method','method_sha256'),('experiment','experiment_plan_sha256'))})


def author_coverage(view, call, materials):
    from .store_v2 import StateRef
    from .execution_state import read_skill_executions
    source = view.at(StateRef.parse(call['source_state_ref']))
    history = read_skill_executions(source)
    return {name: material_coverage(source, artifact_sha256(value), history=history)
            for name,value in materials.items() if value is not None}


def final_assessment(inputs, receipt_sha, ratings):
    return rubrics.validate_assessment(dict(schema_version=rubrics.ASSESSMENT,
        rubrics_sha256=inputs['proposal_rubrics']['rubrics_sha256'],
        material_sha256=[artifact_sha256(inputs[k]) for k in ('candidate','method','experiment','evidence_view')],
        alignment_sha256=[artifact_sha256(inputs['author_coverage'][k]) for k in ('candidate','method','experiment')],
        model_receipt_sha256=receipt_sha, ratings=ratings))
