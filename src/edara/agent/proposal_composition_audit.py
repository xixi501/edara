"""Reconstruct new Proposal artifacts from saved model deliveries, without writes."""
from __future__ import annotations

import json
from .store_v2 import ObjectRef, StateStoreError
from .skill_contracts import canonical_sha256 as digest
from .proposal_composition import SCHEMA, validate_composition
from .proposal_rubrics import effective as effective_rubrics


class SavedPartsModel:
    """The generation algorithm must request exactly the original journaled calls."""
    def __init__(self, view, invocation, batch, *, role='proposer'):
        self.role = role
        from .model_recovery import active_calls
        self.view, self.invocation = view, invocation
        self.rows = {}
        self.call_ids, self.receipts, self.usages = [], [], []
        self.last_receipt = self.last_usage = None
        self.index = 0
        self.reused = set()
        prefix = invocation['invocation_id'] + ':model:' + role + ':'
        for key, call in active_calls(view):
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            operation = request['operation_id']
            if operation.startswith(prefix):
                suffix = operation[len(prefix):]
                if not suffix.isdigit() or int(suffix) in self.rows:
                    raise StateStoreError('Proposal part operation identity is not a unique ordinal.')
                self.rows[int(suffix)] = (key, call, request)
        for update in batch.updates:
            if update.collection != 'output_reuses':
                continue
            reuse = view.read_object(update.value)
            if reuse['invocation_id'] != invocation['invocation_id']:
                continue
            call = view.get('model_calls', reuse['call_id'])
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            if not request['operation_id'].startswith(prefix):
                continue
            ordinal = int(request['operation_id'].rsplit(':', 1)[-1])
            if ordinal in self.rows:
                raise StateStoreError('Proposal part is both newly called and reused.')
            self.rows[ordinal] = (reuse['call_id'], call, request)
            self.reused.add(reuse['call_id'])
        if set(self.rows) != set(range(len(self.rows))):
            raise StateStoreError('Proposal part journal has missing ordinals.')
        refs = {r.sha256:r for r in batch.audit_refs if r.kind == 'research_artifact'}
        from .research_contracts import RESEARCH_MODEL_CALL_SCHEMA_V2
        self.saved_receipts = [view.read_object(r) for r in refs.values()
            if r.object_schema == RESEARCH_MODEL_CALL_SCHEMA_V2]

    def output_capacity(self):
        from .model_capacity import role_capacity
        return role_capacity(self.view, self.role)

    def delivery_profile(self):
        from .work_successor import readable_skill, PROFILE
        prepared = self.view.get('skill_invocations', self.invocation['invocation_id'])
        return PROFILE if readable_skill(self.invocation['capability_id'], prepared['skill_spec']['skill_version']) else None

    def research_work_policy(self):
        from .research_work_policy import effective
        return effective(self.view, self.invocation)

    def authoring_capabilities(self):
        from .design_capabilities import for_invocation
        return for_invocation(self.view,self.invocation)

    def proposal_repair_seed(self):
        from .engineering_repair import seed_for_invocation
        return seed_for_invocation(self.view, self.invocation)

    def literal_context_repair(self, entry):
        from .context_readability_repair import build
        return build(self.view, self.invocation, entry)

    def dependency_recheck_enabled(self):
        from .output_context import scientific_prompt
        from .proposal_parts_v5 import decode_inputs
        if self.index not in self.rows:
            return False
        request = self.rows[self.index][2]
        inputs = decode_inputs(json.loads(scientific_prompt(self.view, request))['inputs'])
        return 'dependency_recheck' in inputs

    def revision_feedback(self):
        from .result_action_intent import revision_feedback
        return revision_feedback(self.view,self.invocation)

    def evidence_feedback(self):
        from .policy_evidence_need import feedback
        return feedback(self.view)

    def direction_feedback(self):
        from .direction_feedback import history
        return history(self.view)

    def preparation_resources(self):
        from .preparation_materials import resource_view
        return resource_view(self.view, self.invocation)

    def scientific_repair(self):
        from .scientific_preflight import repair_material
        return repair_material(self.view,self.invocation)

    def scientific_materials(self):
        from .scientific_materials import material_view
        return material_view(self.view,self.invocation)

    def proposal_author_coverage(self, materials):
        from .proposal_rubrics_native import author_coverage
        return author_coverage(self.view, self.invocation, materials)

    def preparation_materials(self):
        from .preparation_materials import material_view
        return material_view(self.view, self.invocation, self.role)

    def prepared_subject_config(self):
        from .prepared_subject_data import effective
        return effective(self.view)

    def prepared_subject_data(self):
        from .prepared_subject_data import available
        return available(self.view, self.invocation)

    def research_goal(self):
        from .design_context_coverage import goal_context
        return goal_context(self.view)

    def save_proposal_draft(self, record, *, receipt=None):
        from .proposal_drafts import SCHEMA as DRAFT_SCHEMA, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4, SCHEMA_V5, SCHEMA_V6, SCHEMA_V7, SCHEMA_V8, COLLECTION, validate, validate_v2, validate_v3
        rubric = record['contract_version'] == 'edara.proposal-part-contract/v9'
        readable = rubric or record['contract_version'] == 'edara.proposal-part-contract/v8'
        full = readable or record['contract_version'] == 'edara.proposal-part-contract/v7'
        normalized = full or record['contract_version'] == 'edara.proposal-part-contract/v6'
        development = normalized or record['contract_version'] == 'edara.proposal-part-contract/v5'
        newest = development or record['contract_version'] == 'edara.proposal-part-contract/v4'
        newer = record['contract_version'] == 'edara.proposal-part-contract/v3'
        if newer:
            DRAFT_SCHEMA, validate = SCHEMA_V2, validate_v2
        if newest:
            DRAFT_SCHEMA, validate = SCHEMA_V8 if rubric else SCHEMA_V7 if readable else SCHEMA_V6 if full else SCHEMA_V5 if normalized else SCHEMA_V4 if development else SCHEMA_V3, validate_v3
        receipt = self.last_receipt if receipt is None else receipt
        matches = [validate(self.view.read_object(ref)) for _, ref in self.view.references(COLLECTION)
            if ref.object_schema == DRAFT_SCHEMA and self.view.read_object(ref)['invocation_id'] == self.invocation['invocation_id']
            and all(self.view.read_object(ref)[key] == record[key] for key in ('node_id','ordinal','status','call_id'))]
        if len(matches) != 1:
            raise StateStoreError('Proposal replay lacks its unique persisted local draft.')
        saved = matches[0]
        implementation = 'proposal-parts/v11' if rubric else 'proposal-parts/v10' if readable else 'proposal-parts/v9' if full else 'proposal-parts/v8' if normalized else 'proposal-parts/v7' if development else 'proposal-parts/v6' if newest else 'proposal-parts/v5' if newer else 'proposal-parts/v4' if record['contract_version'] == 'edara.proposal-part-contract/v2' else 'proposal-parts/v3'
        expected = dict(schema_version=DRAFT_SCHEMA, implementation=implementation,
            invocation_id=self.invocation['invocation_id'], source_state_ref=self.invocation['source_state_ref'],
            receipt_ref=saved['receipt_ref'], **record)
        if expected != saved or ObjectRef.parse(saved['receipt_ref']).sha256 != digest(receipt):
            raise StateStoreError('Proposal local draft or diagnostic history changed during replay.')
        return digest(saved)

    def call(self, *, system, prompt):
        return self.call_proposal_part(system=system, prompt=prompt, max_tokens=32768)

    def context_fits(self, *, system, prompt, batch_target=False):
        # Reuse the recorded immutable source envelope, replacing only the exact
        # query. This performs the same wire encoding and frozen-role count.
        from .context_encoding import capsule_body, render_wire_body
        from .research_context import request_token_upper_bound
        from .model_budget_state import context_budget_for_role
        from .research_revision import revision_system
        from copy import deepcopy
        if self.rows:
            request = self.rows[min(self.rows)][2]
        else:
            seed = self.proposal_repair_seed()
            entries = [] if seed is None else [entry for entry in seed['entries']
                if entry['row'].get('role', 'proposer') == self.role]
            if not entries:
                raise StateStoreError('Capacity replay lacks its original or inherited role source capsule.')
            request = self.view.read_object(ObjectRef.parse(entries[0]['request_ref']))
        from .model_budget_state import read_model_authorization
        if request['model_identity'] != read_model_authorization(self.view)['roles'][self.role]['identity']:
            raise StateStoreError('Capacity capsule model identity differs from its frozen role.')
        captured = self.view.read_object(ObjectRef.parse(request['context_ref']))
        if captured['role'] != self.role:
            raise StateStoreError('Capacity capsule belongs to another role.')
        if not self.rows:
            from .research_context import validate_source_coverage
            validate_source_coverage(self.view, captured, invocation=self.invocation['invocation_id'])
        body = deepcopy(capsule_body(captured))
        # Actual capacity probes may omit optional retrieval hits for each new
        # query. Reusing a prior optional selection would change packet splits.
        from .research_memory import SOURCE_COLUMNS
        if body.get('source_columns') == SOURCE_COLUMNS:
            required = [row for row in body['sources'] if row[SOURCE_COLUMNS.index('required')]]
            groups = {group: index for index, group in enumerate(dict.fromkeys(row[1] for row in required))}
            body['sources'] = [[index, groups[row[1]], *row[2:]] for index, row in enumerate(required)]
        else:
            body['sources'] = [row for row in body['sources'] if row.get('required')]
        body['query'] = json.loads(prompt)
        from .context_wire_policy import effective as selected_wire
        from .context_encoding import WIRE_ENCODING
        from .context_wire_policy import READABLE_FIRST
        from .context_encoding import LITERAL_WIRE
        from .context_structured_encoding import WIRE_ENCODING as STRUCTURED
        selected = selected_wire(self.view,self.invocation) or WIRE_ENCODING
        from .work_successor import PROFILE
        if self.delivery_profile() == PROFILE:
            selected = LITERAL_WIRE
        encoding = LITERAL_WIRE if selected == READABLE_FIRST else selected
        wire, _ = render_wire_body(body, encoding=encoding)
        system = revision_system(self.view, self.invocation['invocation_id'], system, role=self.role)
        limit = context_budget_for_role(self.view, self.role)['input_limit']
        count = request_token_upper_bound([dict(role='system', content=system), dict(role='user', content=wire)])
        if selected == READABLE_FIRST and count > limit and 'literal_context_repair' not in body['query'].get('inputs',{}):
            wire, _ = render_wire_body(body, encoding=STRUCTURED)
            count = request_token_upper_bound([dict(role='system', content=system), dict(role='user', content=wire)])
        return count <= limit

    def call_proposal_part(self, *, system, prompt, max_tokens):
        from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
        from .research_memory import ContextBudgetExceeded
        from .output_feedback import ModelOutputError
        from .research_revision import revision_system
        from .context_encoding import prompt_matches
        from edara.llm.client import parse_json_response
        import hashlib
        if self.index not in self.rows:
            raise StateStoreError('Proposal assembly asks for an unsaved model response.')
        key, call, request = self.rows[self.index]
        self.index += 1
        captured = self.view.read_object(ObjectRef.parse(request['context_ref']))
        expected_system = revision_system(self.view, self.invocation['invocation_id'], system, role=self.role)
        # Context management may change the encoded representation, never the fixed scientific prompt.
        matches_prompt = prompt_matches(captured, prompt)
        if not matches_prompt:
            from .output_context import scientific_prompt
            from .context_management import validate_managed_request
            matches_prompt = (scientific_prompt(self.view, request) == prompt
                              and validate_managed_request(self.view, request, captured))
        if (captured['role'] != self.role or captured['messages'][0]['content'] != expected_system
                or not matches_prompt):
            raise StateStoreError('Saved Proposal part differs from its frozen inputs or dependencies.')
        from .model_budget_state import read_model_authorization
        if request['model_identity'] != read_model_authorization(self.view)['roles'][self.role]['identity']:
            raise StateStoreError('Proposal part uses another model identity.')
        if call['phase'] not in {'received', 'committed'} or call['usage'] is None:
            raise StateStoreError('Proposal part lacks a confirmed provider delivery.')
        self.last_request_max_tokens = request['parameters']['max_tokens']
        if not 0 < self.last_request_max_tokens <= max_tokens:
            raise StateStoreError('Proposal part exceeded its requested output capacity.')
        response, _ = read_provider_delivery(self.view.read_blob(ObjectRef.parse(call['response_ref'])),
            model_id=request['model_identity']['model_id'], usage=call['usage'], view=self.view)
        content = provider_response_content(response, allow_incomplete=True)
        request_hash = research_request_sha256(request['model_identity'], request['messages'])
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        matches = [r for r in self.saved_receipts if r['request_sha256'] == request_hash
                   and r['response_sha256'] == content_hash]
        if len(matches) != 1:
            raise StateStoreError('Proposal part lacks its unique actual model receipt.')
        self.last_receipt = matches[0]
        connections = sum(self.view.read_object(r)['invocation_id'] == key
                          for _, r in self.view.references('network_operations'))
        self.last_usage = dict(cost_microusd=self.last_receipt['cost_microusd'] or 0,
                               executor_calls=1, model_calls=1, network_requests=connections or 1)
        if key in self.reused:
            self.last_usage.update(cost_microusd=0, model_calls=0, network_requests=0)
        self.call_ids.append(key)
        self.receipts.append(self.last_receipt)
        self.usages.append(self.last_usage)
        if response['choices'][0].get('finish_reason') == 'length':
            raise ContextBudgetExceeded('Output requires compact regeneration.', management=dict(cause='output_truncated', call_id=key))
        if not content.strip():
            raise ModelOutputError('Provider returned empty content; saved response has no decision.')
        try:
            payload, _ = parse_json_response(content)
        except ValueError as exc:
            raise ModelOutputError('Research response content is not exact JSON.') from exc
        if not isinstance(payload, dict):
            raise ModelOutputError('Research response content must be a JSON object.')
        return payload, dict(self.last_receipt), dict(self.last_usage)


def audit_composition(view, batch, prepared, result):
    """Return recovery call IDs only after independent deterministic reconstruction."""
    from .proposal_skills import EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY
    call, version = prepared['invocation'], prepared['skill_spec']['skill_version']
    initial = call['capability_id'] == EXPERIMENT_DESIGN_CAPABILITY and version in {'v7', 'v8', 'v9', 'v10', 'v11', 'v12', 'v13', 'v14', 'v15', 'v16', 'v17'}
    linked = call['capability_id'] == DESIGN_REVISE_CAPABILITY and version in {'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9', 'v10', 'v11', 'v12', 'v13'}
    if not (initial or linked) or result['status'] != 'completed':
        return set()
    rubric = (initial and version == 'v17') or (linked and version == 'v13')
    readable = rubric or (initial and version == 'v16') or (linked and version == 'v12')
    full = readable or (initial and version == 'v15') or (linked and version == 'v11')
    normalized = full or (initial and version == 'v14') or (linked and version == 'v10')
    development = normalized or (initial and version == 'v13') or (linked and version == 'v9')
    newest = development or (initial and version == 'v12') or (linked and version == 'v8')
    owned = newest or (initial and version == 'v11') or (linked and version == 'v7')
    refs = [r for r in batch.audit_refs if r.object_schema == ('edara.proposal-composition/v8' if rubric else 'edara.proposal-composition/v7' if readable else 'edara.proposal-composition/v6' if full else 'edara.proposal-composition/v5' if normalized else 'edara.proposal-composition/v4' if development else 'edara.proposal-composition/v3' if newest else 'edara.proposal-composition/v2' if owned else SCHEMA)
            and r.sha256 in result['output_artifact_sha256']]
    if len(refs) != 1:
        raise StateStoreError('New Proposal execution requires exactly one composition record.')
    record = validate_composition(view.read_object(refs[0]))
    from .research_workspace_v2 import ResearchArtifactReadView
    workspace = ResearchArtifactReadView(view, staged_refs=tuple(r for r in batch.audit_refs if r.kind == 'research_artifact'))
    from .proposal_model_ports import ProposalModelProposer
    from .model_budget_state import read_model_authorization
    from .exploration_design import frozen_resources, revise_linked_design
    from .task_state import read_task_root
    model = SavedPartsModel(view, call, batch)
    port = ProposalModelProposer(model, read_model_authorization(view)['roles']['proposer']['identity'],
                                resource_summary=frozen_resources(view),
                                rubrics=effective_rubrics(view) if rubric else None,
                                parts_version='v11' if rubric else 'v10' if readable else 'v9' if full else 'v8' if normalized else 'v7' if development else 'v6' if newest else 'v5' if owned else 'v4' if version in {'v10', 'v6'} else 'v3' if version in {'v9', 'v5'} else 'v2' if version in {'v8', 'v4'} else 'v1')
    reviewer_model = None
    if newest:
        from .proposal_model_ports import ProposalModelReviewer
        from .native_proposal_state import proposal_review_history
        reviewer_model = SavedPartsModel(view, call, batch, role='scientific_reviewer')
        port.dependency_reviewer = ProposalModelReviewer(reviewer_model,
            read_model_authorization(view)['roles']['scientific_reviewer']['identity'], resource_summary=frozen_resources(view),
            review_history=lambda: proposal_review_history(view, call['invocation_id']))
    # Older parts have no feedback marker. Reconstruct their exact instructions
    # and diagnostic text instead of applying the current generation wording.
    from .output_context import scientific_prompt
    from .proposal_composition import FEEDBACK_VERSION, DRAFT_FEEDBACK_VERSION
    versions = {json.loads(scientific_prompt(view, row[2]))['inputs']['composition'].get('feedback_version')
                for row in model.rows.values()}
    if len(versions) != 1 or not versions <= {None, FEEDBACK_VERSION, DRAFT_FEEDBACK_VERSION, 'owned-field-repair/v1'}:
        raise StateStoreError('Proposal parts have mixed or unsupported feedback versions.')
    port.composition_feedback_version = next(iter(versions))
    inputs = call['inputs']
    candidate = workspace.read_json(inputs['candidate_sha256'])
    method = workspace.read_json(inputs['method_sha256'])
    if initial:
        config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
        from .subject_api import subject_api_ports
        setting = config.get('subject_api')
        catalog = [dict(port=name, identity=s['identity'], limits=s['limits'])
                   for name, s in subject_api_ports(setting)] if setting is not None else []
        extra = {'evidence_view': workspace.read_json(inputs['evidence_view_sha256'])} if rubric else {}
        if version in {'v8', 'v9', 'v10', 'v11', 'v12', 'v13', 'v14', 'v15', 'v16', 'v17'}:
            from .experiment_commitment import commitment_for_inputs
            commitment = commitment_for_inputs(view, inputs)
            if commitment is not None:
                if commitment['materials'] != {key: inputs[key] for key in ('candidate_sha256', 'method_sha256')}:
                    raise StateStoreError('Experiment differs from its Policy commitment materials.')
                extra['experiment_commitment'] = commitment
            from .result_action_intent import experiment_followup
            followup = experiment_followup(view, inputs)
            if followup is not None:
                extra['result_followup'] = followup
        rebuilt = port.design_experiment_parts(candidate=candidate, method=method, subject_api_catalog=catalog,
            experiment_scope=inputs['experiment_scope'], scope_reason=inputs['scope_reason'], **extra)
        body = dict(rebuilt.payload)
        if inputs['experiment_scope'] == 'exploratory' and not body.get('upgrade_conditions'):
            body['upgrade_conditions'] = [
                'Upgrade to a complete experiment when this exploratory result does not resolve the declared uncertainty.']
        elif inputs['experiment_scope'] == 'complete' and 'upgrade_conditions' not in body:
            body['upgrade_conditions'] = []
        payload = dict(body, experiment_scope=inputs['experiment_scope'], scope_reason=inputs['scope_reason'],
            source_state_ref=call['source_state_ref'], scope_state_ref_sha256=inputs['scope_state_ref_sha256'],
            policy_view_sha256=inputs['policy_view_sha256'])
        from .proposal_contracts import build_experiment_plan
        artifact = build_experiment_plan(candidate_sha256=digest(candidate), method_sha256=digest(method), **payload)
        expected = dict(experiment_plan_sha256=digest(artifact))
    else:
        experiment = workspace.read_json(inputs['experiment_plan_sha256'])
        ledger = workspace.read_json(inputs['ledger_sha256'])
        issues = [i for i in ledger['issues'] if i['status'] == 'open']
        strategy = {0:'narrow_hypothesis', 1:'revise_method', 2:'revise_experiment'}[inputs['strategy_code']]
        extra = {'evidence_view': workspace.read_json(inputs['evidence_view_sha256'])} if rubric else {}
        if version in {'v4', 'v5', 'v6', 'v7', 'v8', 'v9', 'v10', 'v11', 'v12', 'v13'}:
            from .execution_preflight import frozen_subject_config
            from .subject_api import subject_api_ports
            setting = frozen_subject_config(view)
            extra['subject_api_catalog'] = [dict(port=name, identity=s['identity'], limits=s['limits'])
                for name,s in subject_api_ports(setting)] if setting is not None else []
        rebuilt = port.revise_linked_parts(candidate=candidate, method=method, experiment=experiment, issues=issues, strategy=strategy, **extra)
        revision, revised = revise_linked_design(candidate=candidate, method=method, experiment=experiment,
                                               payload=rebuilt.payload, issues=issues)
        expected = dict(revision_sha256=digest(revision), ledger_sha256=inputs['ledger_sha256'],
            revised_candidate_sha256=digest(revised['hypothesis']), revised_method_sha256=digest(revised['method']),
            revised_experiment_sha256=digest(revised['experiment']))
    if reviewer_model is not None and reviewer_model.index != len(reviewer_model.rows):
        raise StateStoreError('Proposal composition omitted a dependency Reviewer delivery.')
    if model.index != len(model.rows) or rebuilt.composition != record or result['outputs'] != expected:
        changed = sorted(k for k in record if rebuilt.composition.get(k) != record[k])
        attempt_changes = [dict(ordinal=i, fields=sorted(k for k in a if a.get(k) != b.get(k)))
            for i, (a, b) in enumerate(zip(record['attempts'], rebuilt.composition['attempts'])) if a != b]
        raise StateStoreError('Proposal assembly or outputs differ from the saved part responses: '
            + json.dumps(dict(composition_fields=changed, attempts=attempt_changes,
                              output_match=result['outputs'] == expected, consumed=model.index, saved=len(model.rows))))
    return set(record['recovery_call_ids']) - set(record.get('inherited_call_ids', []))


def audit_scientific_escalation(view, batch, prepared, record):
    """Replay actual parts until the same typed refusal or whole-assembly issue."""
    from .proposal_composition import CompositeScientificRevisionRequired
    from .proposal_escalation import build_record
    from .proposal_model_ports import ProposalModelProposer
    from .research_workspace_v2 import ResearchArtifactReadView
    from .model_budget_state import read_model_authorization
    from .exploration_design import frozen_resources
    from .execution_preflight import frozen_subject_config
    from .subject_api import subject_api_ports
    call = prepared['invocation']
    capability, version = call['capability_id'], prepared['skill_spec']['skill_version']
    if (capability,version) not in {('proposal.experiment.design','v11'),('proposal.design.revise','v7'),('proposal.experiment.design','v12'),('proposal.design.revise','v8'),('proposal.experiment.design','v13'),('proposal.design.revise','v9'),('proposal.experiment.design','v14'),('proposal.design.revise','v10'),('proposal.experiment.design','v15'),('proposal.design.revise','v11'),('proposal.experiment.design','v16'),('proposal.design.revise','v12'),('proposal.experiment.design','v17'),('proposal.design.revise','v13')}:
        raise StateStoreError('Scientific escalation lacks its versioned Proposal invocation.')
    workspace = ResearchArtifactReadView(view,
        staged_refs=tuple(ref for ref in batch.audit_refs if ref.kind=='research_artifact'))
    model = SavedPartsModel(view,call,batch)
    port = ProposalModelProposer(model,read_model_authorization(view)['roles']['proposer']['identity'],
        rubrics=effective_rubrics(view) if (capability, version) in {('proposal.experiment.design','v17'),('proposal.design.revise','v13')} else None,
        resource_summary=frozen_resources(view),parts_version='v' + str(int(version[1:]) - (6 if capability == 'proposal.experiment.design' else 2)))
    reviewer_model = None
    if port.parts_version != 'v5':
        from .proposal_model_ports import ProposalModelReviewer
        from .native_proposal_state import proposal_review_history
        reviewer_model = SavedPartsModel(view, call, batch, role='scientific_reviewer')
        port.dependency_reviewer = ProposalModelReviewer(reviewer_model,
            read_model_authorization(view)['roles']['scientific_reviewer']['identity'], resource_summary=frozen_resources(view),
            review_history=lambda: proposal_review_history(view, call['invocation_id']))
    inputs = call['inputs']
    candidate = workspace.read_json(inputs['candidate_sha256'])
    method = workspace.read_json(inputs['method_sha256'])
    setting = frozen_subject_config(view)
    catalog = [dict(port=name,identity=value['identity'],limits=value['limits'])
        for name,value in subject_api_ports(setting)] if setting is not None else []
    try:
        if capability=='proposal.experiment.design':
            from .experiment_commitment import commitment_for_inputs
            from .result_action_intent import experiment_followup
            extra = {'evidence_view': workspace.read_json(inputs['evidence_view_sha256'])} if port.parts_version == 'v11' else {}
            commitment = commitment_for_inputs(view,inputs)
            if commitment is not None:
                if commitment['materials'] != {key:inputs[key] for key in ('candidate_sha256','method_sha256')}:
                    raise StateStoreError('Escalated experiment differs from its Policy commitment.')
                extra['experiment_commitment'] = commitment
            followup = experiment_followup(view,inputs)
            if followup is not None:
                extra['result_followup'] = followup
            port.design_experiment_parts(candidate=candidate,method=method,subject_api_catalog=catalog,
                experiment_scope=inputs['experiment_scope'],scope_reason=inputs['scope_reason'],**extra)
        else:
            experiment = workspace.read_json(inputs['experiment_plan_sha256'])
            ledger = workspace.read_json(inputs['ledger_sha256'])
            issues = [issue for issue in ledger['issues'] if issue['status']=='open']
            strategy = {0:'narrow_hypothesis',1:'revise_method',2:'revise_experiment'}[inputs['strategy_code']]
            port.revise_linked_parts(candidate=candidate,method=method,experiment=experiment,
                issues=issues,strategy=strategy,subject_api_catalog=catalog,
                **({'evidence_view':workspace.read_json(inputs['evidence_view_sha256'])} if port.parts_version=='v11' else {}))
    except CompositeScientificRevisionRequired as error:
        if model.index != len(model.rows) or build_record(view,call,error) != record:
            raise StateStoreError('Scientific escalation differs from actual part deliveries or assembly diagnostics.')
        return
    raise StateStoreError('Saved Proposal parts do not reproduce the claimed scientific escalation.')
