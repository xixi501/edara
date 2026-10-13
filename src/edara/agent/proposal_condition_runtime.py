"""Condition-aware work inside the existing Proposal capabilities and journal."""
from copy import deepcopy

from edara.errors import ArtifactValidationError
from . import proposal_conditions as conditions, proposal_rubrics as rubrics
from .condition_aware_proposal import LEGACY_SKILL_VERSION, SKILL_VERSION, COMPOSITION_SKILL_VERSION, composition_port
from .proposal_skills import (_ProposalSkill, _HYPOTHESIS_MODEL_FIELDS, _exact_model_payload,
    _digest, PROBLEM_ANCHOR_CAPABILITY, HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY)
from .proposal_contracts import validate_proposal_evidence_view
from .research_contracts import validate_research_scope
from .skill_contracts import build_skill_spec

ZERO = '0' * 64
ANCHOR_FIELDS = {'research_question', 'constraints', 'non_goals', 'success_conditions', 'uncertainties', 'gap'}
CANDIDATE_FIELDS = _HYPOTHESIS_MODEL_FIELDS | {'material_uses'}
COMPARISON_FIELDS = {'assessments', 'outcome', 'selected_candidate_id', 'rationale',
                     'revision_instructions', 'revision_target_candidate_id'}


def anchor_contract():
    return dict(research_question='Concrete source-grounded research question',
        constraints=['Preserve the original constraints'], non_goals=['Explicit excluded work'],
        success_conditions=['Required research delivery, not a claim of completed experiments'],
        uncertainties=['Unresolved scientific questions'], gap=dict(
            limitation='Concrete limitation supported by the cited original literature',
            evidence_ids=['Exact supplied Evidence ID'], target_improvement='What should improve and why',
            unknown_boundaries=['Unknown applicability or novelty boundary']))


def candidate_contract(*, composition=False):
    from .proposal_model_ports import _field_contract
    result = _field_contract(_HYPOTHESIS_MODEL_FIELDS, string_lists=('assumptions', 'unknowns'))
    result['material_uses'] = [dict(use_id='Stable identifier within this candidate', atom_id='Exact source atom ID',
        evidence_ids=['Reviewed Evidence ID for this atom'], purpose='Role in addressing the anchored limitation',
        source_condition='Exact canonical atom condition, copied unchanged', target_context='Target assumptions and population',
        adaptation='Combination or transformation, with its rationale', claim='The claim this adopted mechanism supports',
        condition_status='supported | unknown | contradicted', justification='Source-grounded reason',
        verification='Concrete test for every unresolved condition; may be empty only when supported')]
    if composition:
        result['interactions'] = [dict(from_use_id='Adopted influencing use ID', to_use_id='Different adopted affected use ID',
            affected_condition='Exact complete source_condition of the to-use',
            effect='How the combination changes or preserves that premise', justification='Source-grounded explanation',
            evidence_ids=['Preserve original Evidence IDs from BOTH endpoint uses'])]
    return result


def comparison_contract(*, composition=False):
    result = dict(assessments=[dict(candidate_id='Exact candidate ID', candidate_sha256='Exact candidate SHA256',
        checks=[dict(use_id='Every material use exactly once', status='supported | unknown | contradicted',
            evidence_ids=['All adopted Evidence plus any relevant counterevidence'], justification='Independent reasoning',
            verification='Required for unknown or contradicted', resolution='none | scope_restricted | mechanism_revised | boundary_study',
            resolution_basis='null for none; otherwise {field: target_context|adaptation|claim, quote: exact complete field text}')],
        criteria=[dict(criterion_id=key, rationale='Compare this hypothesis under the same stage standard')
                  for key in conditions.CRITERIA])],
        outcome='selected | revise | stop', selected_candidate_id='Exact candidate ID or null',
        rationale='Common-standard comparison and remaining uncertainty', revision_instructions=['Specific changes, or empty'],
        revision_target_candidate_id='Exactly one candidate ID only when outcome is revise, otherwise null')
    if composition:
        assessment = result['assessments'][0]
        basis = 'null for none; otherwise {use_id: actual endpoint, field: target_context|adaptation|claim, quote: exact COMPLETE field text}'
        assessment['checks'][0]['resolution_basis'] = basis
        assessment['interaction_checks'] = [dict(from_use_id='Influencing adopted use', to_use_id='Different affected adopted use',
            status='supported | unknown | contradicted | no_interaction',
            affected_condition='Exact target source_condition; null ONLY for no_interaction',
            evidence_ids=['All original Evidence of BOTH endpoint uses plus relevant counterevidence'],
            justification='Concrete independent analysis, including why no interaction if claimed',
            verification='Concrete discriminating test required for unknown or contradicted',
            resolution='none | scope_restricted | mechanism_revised | boundary_study', resolution_basis=basis)]
    return result


def unpack_generated_author(response, view):
    """Only generated envelope validation becomes a repairable output error."""
    from .store_v2 import StateStoreError
    try:
        return rubrics.unpack_author(response, evidence_ids=[r['evidence_id'] for r in view['evidence']])
    except StateStoreError as error:
        raise ArtifactValidationError(str(error)) from error


def candidate_payload(response, view, *, composition=False):
    payload, alignment = unpack_generated_author(response, view)
    return _exact_model_payload(payload, fields=CANDIDATE_FIELDS | ({'interactions'} if composition else set()), context='Conditioned hypothesis'), alignment


def build_candidates(response, *, anchor, view, previous=None, comparison=None, composition=False):
    """Only harness code owns identities, two-candidate count and revision lineage."""
    if previous is None:
        if not isinstance(response, dict) or set(response) != {'candidates'} or not isinstance(response['candidates'], list) or len(response['candidates']) != 2:
            raise ArtifactValidationError('Initial composition requires exactly two authored candidates.')
        authored = response['candidates']
        source = None
    else:
        source = next(c for c in previous['candidates'] if c['candidate_id'] == comparison['revision_target_candidate_id'])
        authored = [response]
    created, author_rows = [], []
    for answer in authored:
        payload, alignment = candidate_payload(answer, view, composition=composition)
        candidate = conditions.build_candidate(schema_version=conditions.CANDIDATE_V3 if composition else conditions.CANDIDATE,
            **payload, anchor_sha256=_digest(anchor),
            evidence_view_sha256=_digest(view), evidence_ids=[r['evidence_id'] for r in view['evidence']],
            revision=1 if source is None else source['revision'] + 1,
            parent_candidate_id=None if source is None else source['candidate_id'],
            derivation=None if source is None else source['derivation'],
            trigger_reason='conditioned_initial_hypothesis' if source is None else 'conditioned_targeted_revision',
            status='draft' if source is None else 'revised')
        created.append(candidate)
        author_rows.append((candidate, payload, alignment))
    if previous is not None:
        created = [created[0] if c['candidate_id'] == source['candidate_id'] else c for c in previous['candidates']]
    candidates = conditions.build_set(schema_version=conditions.SET_V3 if composition else conditions.SET,
        anchor_sha256=_digest(anchor), evidence_view_sha256=_digest(view),
        candidates=created, selected_candidate_id=None, revision_round=0 if previous is None else 1,
        parent_set_sha256=None if previous is None else _digest(previous))
    conditions.validate_sources(anchor=anchor, candidates=candidates, evidence_view=view)
    if previous is not None:
        conditions.bind_revision(candidates, previous=previous, comparison=comparison)
    return candidates, author_rows


def build_comparison(response, *, anchor, view, candidates, rubric_config,
                     previous_candidates=None, previous_comparison=None):
    payload = _exact_model_payload(response, fields=COMPARISON_FIELDS, context='Independent candidate comparison')
    composition = candidates['schema_version'] == conditions.SET_V3
    extra = dict(previous_comparison_sha256=None if previous_comparison is None else _digest(previous_comparison)) if composition else {}
    record = conditions.build_comparison(schema_version=conditions.COMPARISON_V2 if composition else conditions.COMPARISON,
        **payload, **extra, anchor_sha256=_digest(anchor),
        evidence_view_sha256=_digest(view), hypothesis_set_sha256=_digest(candidates),
        rubrics_sha256=_digest(rubric_config['specification']), revision_round=candidates['revision_round'])
    return conditions.bind_comparison(record, candidates=candidates, anchor=anchor,
        evidence_view=view, rubrics=rubric_config['specification'],
        previous_candidates=previous_candidates, previous_comparison=previous_comparison)


def selected_artifacts(candidates, comparison):
    if comparison['outcome'] != 'selected':
        return None, None
    original = next(c for c in candidates['candidates'] if c['candidate_id'] == comparison['selected_candidate_id'])
    fields = {k: deepcopy(v) for k, v in original.items() if k not in {'schema_version', 'candidate_id'}}
    fields.update(parent_candidate_id=original['candidate_id'], revision=original['revision'] + 1,
                  trigger_reason='hypothesis_selected', status='selected')
    selected = conditions.build_candidate(schema_version=original['schema_version'], **fields)
    fields = {k: deepcopy(v) for k, v in candidates.items() if k not in {'schema_version', 'hypothesis_set_id'}}
    fields.update(candidates=[selected if c == original else c for c in candidates['candidates']],
                  selected_candidate_id=selected['candidate_id'])
    return selected, conditions.build_set(schema_version=candidates['schema_version'], **fields)


def _spec(capability, inputs, outputs, *, composition=False):
    version = COMPOSITION_SKILL_VERSION if composition else (LEGACY_SKILL_VERSION if capability == HYPOTHESIS_SELECT_CAPABILITY else SKILL_VERSION)
    return build_skill_spec(skill_id='skill.' + capability, skill_version=version,
        capability_id=capability, input_schema=inputs, output_schema=outputs,
        required_permissions=['filesystem_read', 'filesystem_write', 'model_calls'],
        evidence_requirement='independent_evaluator',
        failure_classes=['budget_exhausted', 'harness_failure', 'plan_error', 'resource_unavailable'],
        idempotency='content_hash', compensation_action=None)


class ConditionedAnchorSkill(_ProposalSkill):
    def __init__(self, workspace, proposer):
        super().__init__(workspace)
        self.proposer = proposer
        self._bind_model_port(proposer, role='proposer')
        self._spec = _spec(PROBLEM_ANCHOR_CAPABILITY,
            dict(evidence_view_sha256='sha256', scope_sha256='sha256'), dict(anchor_sha256='sha256'), composition=composition_port(proposer))

    def execute(self, invocation):
        call = self._call(invocation)
        scope = validate_research_scope(self.workspace.read_json(call['inputs']['scope_sha256']))
        view = validate_proposal_evidence_view(self.workspace.read_json(call['inputs']['evidence_view_sha256']))
        response, receipt, usage = self.proposer.synthesize_problem(scope=scope, evidence_view=view)
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        payload, rows = self._author_alignment(response, view)
        config = self.proposer.condition_aware_proposal
        from .output_feedback import validate_generated
        def validate():
            _exact_model_payload(payload, fields=ANCHOR_FIELDS, context='Literature-grounded problem')
            anchor = conditions.build_anchor(**payload, research_scope_sha256=_digest(scope),
                evidence_view_sha256=_digest(view), delivery=dict(kind=config['delivery'], requirements=config['requirements']))
            conditions.validate_sources(anchor=anchor, evidence_view=view)
            return anchor
        anchor = validate_generated(getattr(self.proposer, 'model', None), validate)
        anchor_sha = self.workspace.write_json(anchor)['sha256']
        alignments = self._write_author_alignment(stage='hypothesis', artifact=anchor, payload=payload,
            rows=rows, evidence_view=view, receipt=receipt)
        return self._complete(call, reason='literature_problem_synthesized', outputs=dict(anchor_sha256=anchor_sha),
            artifacts=[anchor_sha, receipt_sha, *alignments], usage=usage)


class ConditionedComposeSkill(_ProposalSkill):
    def __init__(self, workspace, proposer):
        super().__init__(workspace)
        self.proposer = proposer
        self._bind_model_port(proposer, role='proposer')
        self._spec = _spec(HYPOTHESIS_COMPOSE_CAPABILITY, dict(anchor_sha256='sha256',
            evidence_view_sha256='sha256', hypothesis_set_sha256='sha256', comparison_sha256='sha256'),
            dict(candidate_sha256='sha256', hypothesis_set_sha256='sha256', candidate_count='integer'), composition=composition_port(proposer))

    def execute(self, invocation):
        call = self._call(invocation)
        inputs = call['inputs']
        anchor = conditions.validate_anchor(self.workspace.read_json(inputs['anchor_sha256']))
        view = validate_proposal_evidence_view(self.workspace.read_json(inputs['evidence_view_sha256']))
        previous = comparison = None
        from .candidate_id_delivery import reuse_for_skill
        reused = reuse_for_skill(self.proposer, call)
        if inputs['hypothesis_set_sha256'] != ZERO:
            previous = conditions.validate_set(self.workspace.read_json(inputs['hypothesis_set_sha256']))
            comparison = conditions.validate_comparison(self.workspace.read_json(inputs['comparison_sha256']))
            conditions.bind_comparison(comparison, candidates=previous, anchor=anchor, evidence_view=view,
                                       rubrics=self.proposer.rubrics['specification'])
            if previous['revision_round'] != 0 or comparison['outcome'] != 'revise':
                raise ArtifactValidationError('Composition has no remaining targeted revision authorization.')
            result = self.proposer.revise_conditioned_hypothesis(anchor=anchor, evidence_view=view,
                                                               candidates=previous, comparison=comparison)
        else:
            if inputs['comparison_sha256'] != ZERO:
                raise ArtifactValidationError('Initial composition cannot bind a revision comparison.')
            conditions.validate_sources(anchor=anchor, evidence_view=view)
            result = reused if reused is not None else self.proposer.compose_conditioned_hypotheses(anchor=anchor, evidence_view=view)
        response, receipt, usage = result
        if reused is not None:
            receipt_sha = self.workspace.write_json(self._validated_model_receipt(receipt))['sha256']
        else:
            receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        candidates, authored = validate_generated(getattr(self.proposer, 'model', None),
            lambda: build_candidates(response, anchor=anchor, view=view, previous=previous, comparison=comparison,
                                     composition=composition_port(self.proposer)))
        artifacts = [receipt_sha]
        candidate_shas = [self.workspace.write_json(c)['sha256'] for c in candidates['candidates']]
        artifacts += candidate_shas
        for candidate, payload, rows in authored:
            artifacts += self._write_author_alignment(stage='hypothesis', artifact=candidate, payload=payload,
                rows=rows, evidence_view=view, receipt=receipt)
        set_sha = self.workspace.write_json(candidates)['sha256']
        return self._complete(call, reason='conditioned_candidates_composed',
            outputs=dict(candidate_sha256=candidate_shas[0], hypothesis_set_sha256=set_sha, candidate_count=2),
            artifacts=artifacts + [set_sha], usage=usage)


class ConditionedSelectSkill(_ProposalSkill):
    def __init__(self, workspace, reviewer):
        super().__init__(workspace)
        self.reviewer = reviewer
        self._bind_model_port(reviewer, role='reviewer')
        self._spec = _spec(HYPOTHESIS_SELECT_CAPABILITY, dict(anchor_sha256='sha256',
            evidence_view_sha256='sha256', hypothesis_set_sha256='sha256',
            **({'previous_comparison_sha256': 'sha256'} if composition_port(reviewer) else {})),
            dict(comparison_sha256='sha256', outcome='string', selected_candidate_sha256='sha256',
                 selected_hypothesis_set_sha256='sha256'), composition=composition_port(reviewer))

    def execute(self, invocation):
        call = self._call(invocation)
        inputs = call['inputs']
        anchor = conditions.validate_anchor(self.workspace.read_json(inputs['anchor_sha256']))
        view = validate_proposal_evidence_view(self.workspace.read_json(inputs['evidence_view_sha256']))
        candidates = conditions.validate_set(self.workspace.read_json(inputs['hypothesis_set_sha256']))
        conditions.validate_sources(anchor=anchor, candidates=candidates, evidence_view=view)
        previous = comparison_parent(self.workspace.read_json, candidates, inputs.get('previous_comparison_sha256', ZERO))
        fixed = fixed_comparison(self, anchor=anchor, evidence_view=view, candidates=candidates, parents=previous)
        if fixed is None:
            response, receipt, usage = self.reviewer.compare_hypotheses(anchor=anchor, evidence_view=view, candidates=candidates, **previous)
            receipt_sha, usage = self._write_model_receipt(receipt, usage)
            provenance = [receipt_sha]
        else:
            response, provenance, usage = fixed
        from .output_feedback import validate_generated
        comparison = validate_generated(getattr(self.reviewer, 'model', None),
            lambda: build_comparison(response, anchor=anchor, view=view, candidates=candidates,
                                      rubric_config=self.reviewer.rubrics, **previous))
        comparison_sha = self.workspace.write_json(comparison)['sha256']
        artifacts = [comparison_sha, *provenance]
        selected, selected_set = selected_artifacts(candidates, comparison)
        outputs = dict(comparison_sha256=comparison_sha, outcome=comparison['outcome'],
                       selected_candidate_sha256=ZERO, selected_hypothesis_set_sha256=ZERO)
        if selected is not None:
            for key, value in (('selected_candidate_sha256', selected), ('selected_hypothesis_set_sha256', selected_set)):
                outputs[key] = self.workspace.write_json(value)['sha256']
                artifacts.append(outputs[key])
        return self._complete(call, reason='conditioned_candidates_compared', outputs=outputs,
            artifacts=artifacts, usage=usage, outcome='positive' if selected is not None else 'inconclusive')


def comparison_parent(read, candidates, previous_comparison_sha256):
    """Resolve lineage from harness-bound inputs, never model-selected history."""
    if candidates['schema_version'] != conditions.SET_V3:
        return {}
    if candidates['revision_round'] == 0:
        if previous_comparison_sha256 != ZERO:
            raise ArtifactValidationError('Initial comparison cannot carry a previous comparison.')
        return {}
    previous = conditions.validate_set(read(candidates['parent_set_sha256']))
    comparison = conditions.validate_comparison(read(previous_comparison_sha256))
    conditions.bind_revision(candidates, previous=previous, comparison=comparison)
    return dict(previous_candidates=previous, previous_comparison=comparison)


def validate_request(view, prepared, request):
    """Bind new model operations to the exact prepared native invocation."""
    capability = prepared['invocation']['capability_id']
    if capability not in {PROBLEM_ANCHOR_CAPABILITY, HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY}:
        return False
    import json
    from .condition_aware_proposal import effective
    from .store_v2 import StateRef, StateStoreError
    from .output_context import scientific_prompt
    from .research_workspace_v2 import ResearchArtifactReadView
    from .proposal_evidence_v5 import model_input, verify_sources
    call = prepared['invocation']
    source = view.at(StateRef.parse(call['source_state_ref']))
    config = effective(source)
    if config is None:
        raise StateStoreError('Condition-aware operation is not enabled in its source capsule.')
    read = ResearchArtifactReadView(source).read_json
    evidence = verify_sources(read(call['inputs']['evidence_view_sha256']), source.read_object)
    expected = dict(evidence_view=model_input(evidence))
    if capability == PROBLEM_ANCHOR_CAPABILITY:
        operation = 'synthesize_problem'
        expected.update(scope=read(call['inputs']['scope_sha256']), delivery=config)
    else:
        expected['anchor'] = read(call['inputs']['anchor_sha256'])
        if capability == HYPOTHESIS_SELECT_CAPABILITY:
            operation = 'compare_hypotheses'
            candidates = read(call['inputs']['hypothesis_set_sha256'])
            expected.update(candidates=candidates, revision_round=candidates['revision_round'],
                candidate_refs={c['candidate_id']: _digest(c) for c in candidates['candidates']})
            expected.update(comparison_parent(read, candidates, call['inputs'].get('previous_comparison_sha256', ZERO)))
            if candidates['schema_version'] == conditions.SET_V3:
                validate_comparison_parent_source(source, call)
        elif call['inputs']['comparison_sha256'] == ZERO:
            operation = 'compose_conditioned_hypotheses'
        else:
            operation = 'revise_conditioned_hypothesis'
            expected.update(candidates=read(call['inputs']['hypothesis_set_sha256']),
                            comparison=read(call['inputs']['comparison_sha256']))
    body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
    if (body.get('operation') != operation or body.get('inputs') != expected
            or body.get('proposal_rubrics') != rubrics.stage_view(rubrics.effective(source), 'hypothesis')):
        raise StateStoreError('Condition-aware request changed its frozen scientific material or standard.')
    if operation == 'compare_hypotheses' and 'response_task' in body:
        validate_fixed_request(view, body, inputs=dict(expected, evidence_view=evidence), rubric_config=rubrics.effective(source))
    return True


def validate_execution(view, batch, call, done):
    """Rebuild authored artifacts and comparison from the response actually consumed."""
    from .condition_aware_proposal import effective
    caps = {PROBLEM_ANCHOR_CAPABILITY, HYPOTHESIS_COMPOSE_CAPABILITY, HYPOTHESIS_SELECT_CAPABILITY}
    if call['capability_id'] not in caps or done['status'] != 'completed' or effective(view) is None:
        return False
    from .store_v2 import StateStoreError
    from .proposal_rubrics_native import consumed_payloads
    from .research_contracts import validate_research_model_call
    refs = {r.sha256: r for _, r in view.references('research_artifacts')}
    refs.update({r.sha256: r for r in batch.audit_refs if r.kind == 'research_artifact'})
    refs.update({u.key: u.value for u in batch.updates if u.collection == 'research_artifacts'})
    def read(key):
        if key not in refs:
            raise StateStoreError('Condition-aware operation lost a bound artifact.')
        return view.read_object(refs[key])
    outputs = [read(key) for key in done['output_artifact_sha256']]
    receipts = []
    for output in outputs:
        try:
            receipts.append(validate_research_model_call(output))
        except ArtifactValidationError:
            pass
    evidence = read(call['inputs']['evidence_view_sha256'])
    response = None
    if call['capability_id'] == HYPOTHESIS_SELECT_CAPABILITY:
        candidates = read(call['inputs']['hypothesis_set_sha256'])
        parents = comparison_parent(read, candidates, call['inputs'].get('previous_comparison_sha256', ZERO))
        response = fixed_execution_response(view, batch, call, done, outputs, inputs=comparison_inputs(
            read(call['inputs']['anchor_sha256']), evidence, candidates, parents))
    if response is None:
        if len(receipts) != 1:
            raise StateStoreError('Condition-aware operation requires one actual model receipt.')
        receipt = receipts[0]
        answers = consumed_payloads(view, batch, call, receipt)
        if len(answers) != 1:
            raise StateStoreError('Condition-aware operation requires its actual consumed model response.')
        response = answers[0]
        from .candidate_id_delivery import replay_payload
        response = replay_payload(view, batch, call, response)
    from .proposal_evidence_v5 import verify_sources
    verify_sources(evidence, view.read_object)
    authored = []
    if call['capability_id'] == PROBLEM_ANCHOR_CAPABILITY:
        payload, rows = rubrics.unpack_author(response, evidence_ids=[r['evidence_id'] for r in evidence['evidence']])
        config = effective(view)
        expected = conditions.build_anchor(**_exact_model_payload(payload, fields=ANCHOR_FIELDS, context='Problem author'),
            research_scope_sha256=call['inputs']['scope_sha256'], evidence_view_sha256=_digest(evidence),
            delivery=dict(kind=config['delivery'], requirements=config['requirements']))
        if read(done['outputs']['anchor_sha256']) != expected:
            raise StateStoreError('Problem anchor differs from its actual author response.')
        conditions.validate_sources(anchor=expected, evidence_view=evidence)
        authored = [(expected, payload, rows)]
    else:
        anchor = read(call['inputs']['anchor_sha256'])
        previous = None if call['inputs']['hypothesis_set_sha256'] == ZERO else read(call['inputs']['hypothesis_set_sha256'])
        if call['capability_id'] == HYPOTHESIS_COMPOSE_CAPABILITY:
            comparison = None if call['inputs']['comparison_sha256'] == ZERO else read(call['inputs']['comparison_sha256'])
            from .condition_aware_proposal import CONFIG_V2
            expected, authored = build_candidates(response, anchor=anchor, view=evidence, previous=previous, comparison=comparison,
                composition=effective(view)['schema_version'] == CONFIG_V2)
            if read(done['outputs']['hypothesis_set_sha256']) != expected or done['outputs']['candidate_count'] != 2:
                raise StateStoreError('Candidate set differs from its actual author response.')
            if done['outputs']['candidate_sha256'] != _digest(expected['candidates'][0]):
                raise StateStoreError('Candidate directory output differs from the first authored candidate.')
        else:
            parents = comparison_parent(read, previous, call['inputs'].get('previous_comparison_sha256', ZERO))
            if previous['schema_version'] == conditions.SET_V3:
                validate_comparison_parent_source(view, call)
            expected = build_comparison(response, anchor=anchor, view=evidence, candidates=previous,
                                        rubric_config=rubrics.effective(view), **parents)
            if read(done['outputs']['comparison_sha256']) != expected or done['outputs']['outcome'] != expected['outcome']:
                raise StateStoreError('Independent comparison differs from the consumed reviewer response.')
            selected, selected_set = selected_artifacts(previous, expected)
            for key, material in (('selected_candidate_sha256', selected), ('selected_hypothesis_set_sha256', selected_set)):
                if (material is None and done['outputs'][key] != ZERO
                        or material is not None and read(done['outputs'][key]) != material):
                    raise StateStoreError('Selection changed the independent reviewer decision or candidate.')
    alignments = [v for v in outputs if v.get('schema_version') == rubrics.ALIGNMENT]
    if len(alignments) != len(authored):
        raise StateStoreError('Each actual candidate author delivery requires its own alignment.')
    for artifact, payload, rows in authored:
        matches = [a for a in alignments if a['artifact_sha256'] == _digest(artifact)]
        if len(matches) != 1 or matches[0]['rows'] != rows:
            raise StateStoreError('Author alignment changed its actual candidate or response.')
        rubrics.verify_alignment(matches[0], stage=rubrics.stage_view(rubrics.effective(view), 'hypothesis'),
            artifact=artifact, payload=payload, evidence_view=evidence, receipt=receipt)
    return True


def validate_comparison_parent_source(view, call):
    """The parent comparison comes from the actual candidate-author invocation."""
    from .execution_state import read_skill_executions
    from .store_v2 import StateRef, StateStoreError
    from .plan_state import read_plan
    source = view.at(StateRef.parse(call['source_state_ref']))
    node = next(n for n in read_plan(source)['nodes'] if n['node_id'] == call['plan_node_id'])
    matches = [e for e in read_skill_executions(source)
        if e['skill_invocation']['capability_id'] == HYPOTHESIS_COMPOSE_CAPABILITY
        and e['skill_invocation']['plan_node_id'] in node['dependencies']
        and e['skill_result']['status'] == 'completed'
        and e['skill_result']['outputs'].get('hypothesis_set_sha256') == call['inputs']['hypothesis_set_sha256']]
    if len(matches) != 1 or call['inputs']['previous_comparison_sha256'] != matches[0]['skill_invocation']['inputs']['comparison_sha256']:
        raise StateStoreError('Recomparison changed the actual candidate-author revision authorization.')


def comparison_inputs(anchor, evidence_view, candidates, parents=None):
    return dict(anchor=anchor, evidence_view=evidence_view, candidates=candidates,
        revision_round=candidates['revision_round'],
        candidate_refs={c['candidate_id']: _digest(c) for c in candidates['candidates']}, **(parents or {}))


def comparison_history(model, candidates):
    """Read actual journal deliveries in the existing stage window."""
    from .proposal_delivery_admission import _response_binding, _response_calls, response_body
    from .output_context import scientific_prompt
    from .store_v2 import ObjectRef, StateStoreError
    from .model_transport import read_provider_delivery
    from .proposal_response_protocol import classify_delivery
    from .output_composition import effective_payload
    view = model.transport.journal.store.view(staged_refs=getattr(model, 'compositions', ()))
    invocation = view.get('skill_invocations', model._operation_prefix)['invocation']
    rows = []
    for key, call, request, _ in _response_calls(view, _response_binding(view, invocation)):
        body = response_body(scientific_prompt(view, request))
        if _digest(body['inputs'].get('candidates')) != _digest(candidates):
            continue
        if call['phase'] == 'prepared':
            continue
        if call['phase'] == 'dispatched':
            from .proposal_composition import PartCapacityUnavailable
            raise PartCapacityUnavailable('Fixed comparison must reconcile its unknown send first.')
        raw, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
            model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
        classification = classify_delivery(raw)
        payload = None
        if classification['kind'] == 'complete':
            try:
                payload = effective_payload(view, key, getattr(model, 'compositions', ()))
                from .proposal_response_protocol import normalize_response
                payload, _ = normalize_response('compare_hypotheses', payload)
            except StateStoreError:
                raise
            except (ValueError, ArtifactValidationError):
                pass
        rows.append(dict(call_id=key, call=call, request=request, body=body,
            payload=payload, classification=classification,
            sequence=call['prepared_state_ref']['sequence'],
            call_ref=view.reference('model_calls', key).as_dict()))
    return sorted(rows, key=lambda r: (r['sequence'], r['call_id']))


def assessment_record(row, *, inputs, rubric_config):
    from .proposal_response_protocol import ASSESSMENT
    from .proposal_response_contract import diagnose_response
    task = row['body'].get('response_task')
    if task is None or task['task_id'] not in {'h1', 'h2'} or row['payload'] is None:
        raise ArtifactValidationError('No complete fixed candidate assessment was delivered.')
    validate_comparison_task(task, inputs=inputs, rubric_config=rubric_config)
    validate_task_repair_scope(row)
    diagnostic = diagnose_response('compare_hypotheses', row['payload'], inputs=inputs,
        rubrics=rubric_config, response_task=task)
    if diagnostic['issues']:
        raise ArtifactValidationError('Saved assessment remains invalid: ' + str(diagnostic['issues']))
    return conditions.validate_assessment_artifact(dict(schema_version=ASSESSMENT,
        response_task=task, bindings=dict(anchor_sha256=_digest(inputs['anchor']),
            evidence_view_sha256=_digest(inputs['evidence_view']),
            hypothesis_set_sha256=_digest(inputs['candidates']), rubrics_sha256=_digest(rubric_config['specification']),
            comparison_schema=conditions.COMPARISON_V2 if inputs['candidates']['schema_version'] == conditions.SET_V3 else conditions.COMPARISON),
        assessment=row['payload']['assessments'][0], call_id=row['call_id'],
        request_ref=row['call']['request_ref'], response_ref=row['call']['response_ref']))


def validate_comparison_task(task, *, inputs, rubric_config):
    from .proposal_response_protocol import validate_response_task
    validate_response_task(task)
    expected = conditions.comparison_package_id(anchor=inputs['anchor'], evidence_view=inputs['evidence_view'],
        candidates=inputs['candidates'], rubrics=rubric_config['specification'])
    if task['package_id'] != expected or task['hypothesis_set_sha256'] != _digest(inputs['candidates']):
        raise ArtifactValidationError('Fixed comparison task changed its scientific input snapshot.')
    assigned = None if task['task_id'] in {'full', 'joint'} else inputs['candidates']['candidates'][int(task['task_id'][1])-1]
    if task['candidate_sha256'] != (None if assigned is None else _digest(assigned)):
        raise ArtifactValidationError('Fixed assessment replaced its assigned candidate.')
    if task['task_id'] != 'joint' and task['dependency_refs']:
        raise ArtifactValidationError('Independent assessment cannot inherit another candidate judgment.')
    return task


def fixed_comparison(skill, *, anchor, evidence_view, candidates, parents):
    """Three fixed scientific duties, each at most two sends; no helper loop."""
    from .proposal_response_protocol import make_response_task
    from .proposal_response_contract import diagnose_response
    from .proposal_composition import PartCapacityUnavailable
    from .research_memory import ContextBudgetExceeded
    from .output_feedback import ModelOutputError
    reviewer, model = skill.reviewer, skill.reviewer.model
    from .proposal_response_protocol import DELIVERY_V3
    version = getattr(model, 'proposal_response_delivery_version', None)
    maximum = callable(version) and version() == DELIVERY_V3
    enabled = getattr(model, 'proposal_response_recovery_enabled', None)
    if not callable(enabled) or not enabled():
        return None
    inputs = comparison_inputs(anchor, evidence_view, candidates, parents)
    rows = comparison_history(model, candidates)
    full = [row for row in rows if row['body'].get('response_task', {}).get('task_id', 'full') == 'full']
    if not full:
        return None  # Preserve the first ordinary complete request.
    fixed = [row for row in rows if row['body'].get('response_task', {}).get('task_id', 'full') != 'full']
    latest = full[-1]
    if not fixed and latest['payload'] is not None:
        try:
            build_comparison(latest['payload'], anchor=anchor, view=evidence_view, candidates=candidates, rubric_config=reviewer.rubrics, **parents)
            return None  # Replay a valid whole response through its original consumer.
        except ArtifactValidationError:
            pass
    if not fixed and len(full) == 1:
        try:
            complete = latest['classification']['kind'] in {'complete', 'final_missing'}
            if not complete and not maximum:
                require_growth_authorization(model, latest['request']['parameters']['max_tokens'])
            preview = reviewer.compare_hypotheses(anchor=anchor, evidence_view=evidence_view,
                candidates=candidates, **parents, preview=True)
            previous_limit = latest['request']['parameters']['max_tokens']
            target = previous_limit + 1 if maximum else min(65536, 2 * previous_limit)
            if complete or preview['parameters']['max_tokens'] >= target and target > latest['request']['parameters']['max_tokens']:
                return None
        except (PartCapacityUnavailable, ContextBudgetExceeded):
            pass  # The complete larger envelope did not fit; do not send it.
    replay_fixed_pending(model, rows)
    package = conditions.comparison_package_id(anchor=anchor, evidence_view=evidence_view,
        candidates=candidates, rubrics=reviewer.rubrics['specification'])
    records, refs, failures = [], [], []
    def tasks(name):
        return [row for row in comparison_history(model, candidates)
                if row['body'].get('response_task', {}).get('task_id') == name]
    for task_id in ('h1', 'h2', 'joint'):
        if task_id == 'joint' and len(records) != 2:
            break  # Never invent an absent assessment or a joint decision.
        successful = None
        for attempt in range(2):
            saved = tasks(task_id)
            if saved:
                row = saved[-1]
                try:
                    if task_id != 'joint':
                        successful = assessment_record(row, inputs=inputs, rubric_config=reviewer.rubrics)
                    elif row['payload'] is not None:
                        validate_task_repair_scope(row)
                        answer = conditions.joint_response(row['payload'], records)
                        build_comparison(answer, anchor=anchor, view=evidence_view, candidates=candidates,
                            rubric_config=reviewer.rubrics, **parents)
                        successful = answer
                except ArtifactValidationError:
                    pass
                if successful is not None:
                    break
            if len(saved) > attempt:
                continue
            candidate = None if task_id == 'joint' else candidates['candidates'][int(task_id[1])-1]
            task = make_response_task(package_id=package, task_id=task_id, attempt=attempt,
                hypothesis_set_sha256=_digest(candidates), candidate_sha256=None if candidate is None else _digest(candidate),
                dependency_refs=refs if task_id == 'joint' else ())
            source = saved[-1] if saved else latest
            diagnostic = None
            repair = None
            if saved and source['classification']['kind'] in {'complete', 'final_missing'}:
                diagnostic = diagnose_response('compare_hypotheses', source['payload'], inputs=inputs,
                    rubrics=reviewer.rubrics, response_task=task, assessment_records=records if task_id == 'joint' else None)
                paths = [issue['path'] for issue in diagnostic['issues']]
                if not paths:
                    failures.append(task_id + ': no specific repair obligation')
                    break
                kind = 'repair_fields'
                repair = (dict(previous_output=source['payload'], diagnostic=diagnostic) if source['payload'] is not None else
                          dict(mode='regenerate_invalid_json', source_response_ref=source['call']['response_ref']))
            elif saved:
                kind, paths = 'expand_output', []
            else:
                kind, paths = 'fixed_subtask', []
            reason = dict(kind=kind, source_call_id=source['call_id'], diagnostic_paths=paths,
                previous_output_limit=source['request']['parameters']['max_tokens'])
            arguments = dict(anchor=anchor, evidence_view=evidence_view, candidates=candidates, **parents,
                response_task=task, assessment_records=records if task_id == 'joint' else None,
                response_attempt=reason, response_repair=repair)
            try:
                if kind == 'expand_output':
                    if not maximum:
                        require_growth_authorization(model, reason['previous_output_limit'])
                    preview = reviewer.compare_hypotheses(**arguments, preview=True)
                    target = (reason['previous_output_limit'] + 1 if maximum else
                              min(65536, 2 * reason['previous_output_limit']))
                    if preview['parameters']['max_tokens'] < target or target <= reason['previous_output_limit']:
                        raise PartCapacityUnavailable('No complete enlarged fixed-task envelope fits.')
                reviewer.compare_hypotheses(**arguments)
            except (ModelOutputError, ContextBudgetExceeded, PartCapacityUnavailable) as error:
                failures.append(task_id + ': ' + str(error))
                if len(tasks(task_id)) == len(saved):
                    break  # No provider send occurred; repeating the same preflight has no effect.
                continue
        saved = tasks(task_id)
        if successful is None and saved:
            try:
                if task_id != 'joint':
                    successful = assessment_record(saved[-1], inputs=inputs, rubric_config=reviewer.rubrics)
                elif saved[-1]['payload'] is not None:
                    validate_task_repair_scope(saved[-1])
                    answer = conditions.joint_response(saved[-1]['payload'], records)
                    build_comparison(answer, anchor=anchor, view=evidence_view, candidates=candidates,
                        rubric_config=reviewer.rubrics, **parents)
                    successful = answer
            except ArtifactValidationError:
                pass
        if successful is None:
            failures.append(task_id + ': no complete verified result')
        elif task_id != 'joint':
            records.append(successful)
            refs.append(skill.workspace.write_json(successful))
        else:
            receipts = [skill.workspace.write_json(receipt)['sha256'] for receipt in model.receipts]
            usage = dict(cost_microusd=0, model_calls=0, network_requests=0, executor_calls=1)
            for used in model.usages:
                for key in ('cost_microusd', 'model_calls', 'network_requests'):
                    usage[key] += used[key]
            return successful, [ref['sha256'] for ref in refs] + receipts, usage
    message = 'fixed_comparison_incomplete: ' + '; '.join(failures)
    if model.call_ids:
        # The normal failed execution batch must retain every actual response,
        # usage and normalization before the bounded-task stop is recorded.
        import json
        saved = [dict(call_id=record['call_id'], artifact_ref=ref) for record, ref in zip(records, refs)]
        raise ModelOutputError(message, errors=dict(fixed_comparison_incomplete=message,
            completed_assessment_refs=json.dumps(saved, sort_keys=True)))
    raise PartCapacityUnavailable(message)


def require_growth_authorization(model, previous_limit):
    """Skip an impossible whole envelope before rendering the old output path."""
    from .model_budget_state import read_model_authorization
    from .proposal_composition import PartCapacityUnavailable
    limit = read_model_authorization(model.transport.journal.store.view())['roles'][model.role]['request_output_token_bound']
    target = min(65536, previous_limit * 2)
    if target <= previous_limit or limit < target:
        raise PartCapacityUnavailable('The complete enlarged output envelope is not authorized.')


def validate_task_repair_scope(row):
    from .proposal_response_protocol import repair_scope
    repair = row['body'].get('response_repair')
    if repair is None or repair.get('mode') == 'regenerate_invalid_json':
        return
    checked = repair_scope(repair['previous_output'], row['payload'],
        diagnostic_paths=[issue['path'] for issue in repair['diagnostic']['issues']], operation='compare_hypotheses')
    if checked['out_of_scope']:
        raise ArtifactValidationError('Fixed task repair changed unrelated scientific judgments: ' +
            ', '.join(change['path'] for change in checked['out_of_scope']))


def saved_task_delivery(view, call_id, staged=()):
    """Recover one real request/response pair without rewriting its journal phase."""
    from .store_v2 import ObjectRef, StateStoreError
    from .proposal_delivery_admission import response_body
    from .output_context import scientific_prompt
    from .output_composition import effective_payload
    from .model_transport import read_provider_delivery
    from .proposal_response_protocol import classify_delivery
    call = view.get('model_calls', call_id)
    if call is None or call['phase'] not in {'received', 'committed'}:
        raise StateStoreError('Saved comparison piece lacks a confirmed provider response.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    body = response_body(scientific_prompt(view, request))
    if body is None or body['operation'] != 'compare_hypotheses':
        raise StateStoreError('Saved comparison piece belongs to another responsibility.')
    raw, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    classification = classify_delivery(raw)
    payload = None
    if classification['kind'] == 'complete':
        try:
            payload = effective_payload(view, call_id, staged)
            from .proposal_response_protocol import normalize_response
            payload, _ = normalize_response('compare_hypotheses', payload)
        except StateStoreError:
            raise
        except ValueError:
            pass
    return dict(call_id=call_id, call=call, request=request, body=body,
        payload=payload, classification=classification)


def verify_assessment_source(view, record, *, inputs, rubric_config, window_id, staged=()):
    from .store_v2 import StateStoreError
    from .proposal_evidence_v5 import model_input
    conditions.validate_assessment_artifact(record)
    row = saved_task_delivery(view, record['call_id'], staged)
    expected_inputs = dict(inputs, evidence_view=model_input(inputs['evidence_view']))
    if (row['body']['inputs'] != expected_inputs or
            row['body']['response_delivery']['window_id'] != window_id or
            record['request_ref'] != row['call']['request_ref'] or
            record['response_ref'] != row['call']['response_ref'] or
            record != assessment_record(row, inputs=inputs, rubric_config=rubric_config)):
        raise StateStoreError('Saved assessment differs from its actual source-bound provider delivery.')
    return record


def validate_fixed_request(view, body, *, inputs, rubric_config, staged=()):
    from .store_v2 import ObjectRef, StateStoreError
    from .proposal_response_contract import diagnose_response
    task = validate_comparison_task(body['response_task'], inputs=inputs, rubric_config=rubric_config)
    records = body.get('comparison_assessments')
    if task['task_id'] == 'joint':
        if not isinstance(records, list) or len(records) != 2 or len(task['dependency_refs']) != 2:
            raise StateStoreError('Joint request needs both complete source-bound assessment objects.')
        if [record['response_task']['task_id'] for record in records] != ['h1', 'h2']:
            raise StateStoreError('Joint request must cover H1 and H2 in their frozen order.')
        for ref, record in zip(task['dependency_refs'], records):
            parsed = ObjectRef.parse(ref)
            from .contracts import canonical_json_bytes
            expected_ref = ObjectRef(view.state_ref.run_id, 'research_artifact', record['schema_version'],
                _digest(record), len(canonical_json_bytes(record)))
            if parsed != expected_ref:
                raise StateStoreError('Joint dependency differs from its complete source-reconstructable assessment.')
            verify_assessment_source(view, record, inputs=inputs, rubric_config=rubric_config,
                window_id=body['response_delivery']['window_id'], staged=staged)
    elif records is not None:
        raise StateStoreError('An independent assessment must not inherit another task judgment.')
    repair = body.get('response_repair')
    reason = body.get('response_attempt', {})
    if task['task_id'] == 'full':
        return
    if reason.get('kind') != 'repair_fields':
        if repair is not None:
            raise StateStoreError('Only an explicit targeted remedy may include a response repair.')
        return
    source = saved_task_delivery(view, reason['source_call_id'], staged)
    previous_task = source['body'].get('response_task', {})
    if (previous_task.get('task_id') != task['task_id'] or previous_task.get('package_id') != task['package_id']
            or source['body']['inputs'] != body['inputs']):
        raise StateStoreError('Fixed repair changed its actual prior task or inputs.')
    diagnostic = diagnose_response('compare_hypotheses', source['payload'], inputs=inputs,
        rubrics=rubric_config, response_task=task, assessment_records=records)
    paths = [issue['path'] for issue in diagnostic['issues']]
    if paths != reason['diagnostic_paths'] or not paths:
        raise StateStoreError('Fixed repair changed its complete actual diagnostic.')
    expected = (dict(previous_output=source['payload'], diagnostic=diagnostic) if source['payload'] is not None else
                dict(mode='regenerate_invalid_json', source_response_ref=source['call']['response_ref']))
    if repair != expected:
        raise StateStoreError('Fixed repair changed its saved original response or diagnostic.')


def fixed_execution_response(view, batch, call, done, outputs, *, inputs):
    """Rebuild the final choice from original H1/H2 deliveries and the actual joint response."""
    from .store_v2 import StateStoreError
    from .proposal_response_protocol import ASSESSMENT
    records = [value for value in outputs if value.get('schema_version') == ASSESSMENT]
    if not records:
        return None
    rubric_config = rubrics.effective(view)
    rows = []
    for update in batch.updates:
        if update.collection != 'model_calls':
            continue
        row = saved_task_delivery(view, update.key, batch.audit_refs)
        task = row['body'].get('response_task', {})
        if task.get('task_id') == 'joint' and row['payload'] is not None:
            try:
                validate_fixed_request(view, row['body'], inputs=inputs, rubric_config=rubric_config, staged=batch.audit_refs)
                validate_task_repair_scope(row)
                answer = conditions.joint_response(row['payload'], row['body']['comparison_assessments'])
                build_comparison(answer, anchor=inputs['anchor'], view=inputs['evidence_view'], candidates=inputs['candidates'],
                    rubric_config=rubric_config, **{key: inputs[key] for key in ('previous_candidates', 'previous_comparison') if key in inputs})
                rows.append((row, answer))
            except ArtifactValidationError:
                continue
    if len(rows) != 1:
        raise StateStoreError('Fixed comparison needs exactly one valid consumed joint decision.')
    row, answer = rows[0]
    if sorted(records, key=lambda r: r['response_task']['task_id']) != row['body']['comparison_assessments']:
        raise StateStoreError('Final comparison omitted or changed an original assessment artifact.')
    return answer


def audit_fixed_comparison(view, batch, prepared, result):
    """Incomplete intermediate sends remain charged; only verified final science completes."""
    if prepared['invocation']['capability_id'] != HYPOTHESIS_SELECT_CAPABILITY or result['status'] != 'completed':
        return set()
    from .proposal_response_protocol import ASSESSMENT
    artifacts = [view.read_object(ref) for ref in batch.audit_refs
        if ref.kind == 'research_artifact' and ref.sha256 in result['output_artifact_sha256']]
    if not any(value.get('schema_version') == ASSESSMENT for value in artifacts):
        return set()
    # The ordinary native consumer independently reconstructs the final source-bound comparison.
    validate_execution(view, batch, prepared['invocation'], result)
    return {update.key for update in batch.updates if update.collection == 'model_calls'}


def replay_fixed_pending(model, rows):
    """Reconsume already received own calls, retaining receipts and normalization."""
    from .store_v2 import ObjectRef
    from .output_context import scientific_prompt
    from .output_feedback import ModelOutputError
    from .research_memory import ContextBudgetExceeded
    view = model.transport.journal.store.view()
    for row in rows:
        request, call = row['request'], row['call']
        if (call['phase'] != 'received' or row['call_id'] in model.call_ids or
                not request['operation_id'].startswith(model._operation_prefix + ':model:') or
                row['body'].get('response_task', {}).get('task_id') not in {'h1', 'h2', 'joint'}):
            continue
        context = view.read_object(ObjectRef.parse(request['context_ref']))
        try:
            model.call(system=context['messages'][0]['content'], prompt=scientific_prompt(view, request),
                       _operation=request['operation_id'])
        except (ModelOutputError, ContextBudgetExceeded):
            pass  # Original saved failures are charged and retained, not accepted science.
