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
        response, receipt, usage = self.reviewer.compare_hypotheses(anchor=anchor, evidence_view=view, candidates=candidates, **previous)
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        comparison = validate_generated(getattr(self.reviewer, 'model', None),
            lambda: build_comparison(response, anchor=anchor, view=view, candidates=candidates,
                                      rubric_config=self.reviewer.rubrics, **previous))
        comparison_sha = self.workspace.write_json(comparison)['sha256']
        artifacts = [comparison_sha, receipt_sha]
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
    if len(receipts) != 1:
        raise StateStoreError('Condition-aware operation requires one actual model receipt.')
    receipt = receipts[0]
    answers = consumed_payloads(view, batch, call, receipt)
    if len(answers) != 1:
        raise StateStoreError('Condition-aware operation requires its actual consumed model response.')
    response = answers[0]
    from .candidate_id_delivery import replay_payload
    response = replay_payload(view, batch, call, response)
    evidence = read(call['inputs']['evidence_view_sha256'])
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
