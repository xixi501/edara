"""Research design and independent Review on the existing Proposal capabilities."""
from edara.errors import ArtifactValidationError
from . import proposal_contracts as pc
from . import proposal_delivery as delivery
from .proposal_skills import (
    MinimumExperimentDesignSkill, ProposalDesignReviewSkill, _exact_model_payload,
    _reviewer_finding, _validate_issue_evidence, _design_review_binding,
)
from .proposal_model_ports import _PROPOSER_SYSTEM, _REVIEWER_SYSTEM
from .skill_contracts import build_skill_spec
from .condition_aware_proposal import composition_port

VERSION = 'research-proposal-v1'
PLAN_VERSION = 'research-proposal-v2'
COMPOSITION_PLAN_VERSION = 'research-proposal-v3'
COMPOSITION_REVIEW_VERSION = 'research-proposal-review-v2'


def plan_contract(*, composition=False):
    result = dict(exact_fields=sorted(delivery.PAYLOAD_FIELDS_V2 if composition else delivery.PAYLOAD_FIELDS),
        nonempty_strings=sorted(delivery.TEXT_FIELDS), string_lists=sorted(delivery.LIST_FIELDS),
        allow_empty_lists=['ablations', 'unknowns'],
        condition_tests='One object per adopted candidate.material_uses use_id, exactly: '
            '{use_id,test,supports,falsifies,inconclusive}; all values nonempty strings. '
            'Specify discriminating observations and interpretations, not fabricated outcomes.')
    if composition:
        result['interaction_tests'] = ('One object for each selected comparison assessment.interaction_checks row '
            'whose status is not no_interaction, even if absent from author interactions. Exact fields '
            '{from_use_id,to_use_id,test,supports,falsifies,inconclusive}; all nonempty strings. '
            'Each ordered pair appears once. Shared procedures may test multiple pairs. Empty only if all pairs '
            'are no_interaction or candidate has one use. Do not output comparison_sha256: the harness binds it.')
    return result


def review_request(reviewer, *, candidate, method, experiment, evidence_view, comparison):
    return dict(system=_REVIEWER_SYSTEM, operation='review_research_proposal',
        contract=reviewer._contract(pc.PROPOSAL_REVIEW_RULES),
        inputs=dict(candidate=candidate, method=method, experiment=experiment, evidence_view=evidence_view, comparison=comparison),
        instruction='Review the research proposal at its declared design stage under the frozen Rubrics. '
            'Inspect the selected mechanism, source conditions, independent checks, transfer assumptions, '
            'baselines, confounding, procedures, analysis, resource estimates and falsification rules. '
            'Every adopted condition requires a discriminating test or justified scope restriction. '
            'Unknown effects are research questions, not observed failure. A planned experiment is not an '
            'executed experiment. Do not require Subject API ports, downloaded datasets, a prepared environment '
            'or measured results at this research-proposal boundary. Require concrete scientific choices '
            'and record actual missing choices or unsupported extrapolations as issues using the supplied '
            'rule IDs. Do not invent approval or issues; return an empty list if no supported issue remains.' +
            (' Inspect EVERY directed composition check, including ones the author omitted. Verify the scientific '
             'sufficiency of scoped claims or mechanism changes cited as resolutions; a field equality or edit '
             'does not prove a conflict resolved. Check that interaction_tests preserve the actual independent '
             'comparison and can discriminate support, falsification and inconclusive results.' if composition_port(reviewer) else ''))


class ResearchProposalPlanSkill(MinimumExperimentDesignSkill):
    def __init__(self, workspace, proposer):
        super().__init__(workspace, proposer, composite=False)
        self._spec = dict(self._spec, skill_version=COMPOSITION_PLAN_VERSION if composition_port(proposer) else PLAN_VERSION,
            input_schema=dict(self._spec['input_schema'], comparison_sha256='sha256'))
        self._spec = build_skill_spec(**{k: v for k, v in self._spec.items()
            if k not in {'schema_version', 'skill_spec_id'}})

    def execute(self, invocation):
        call = self._call(invocation)
        read = self.workspace.read_json
        candidate = pc.validate_hypothesis_candidate(read(call['inputs']['candidate_sha256']))
        method = pc.validate_method_design(read(call['inputs']['method_sha256']))
        view = pc.validate_proposal_evidence_view(read(call['inputs']['evidence_view_sha256']))
        comparison = delivery.read_selection(read, call['inputs']['comparison_sha256'], candidate=candidate,
            evidence_view=view, rubrics=self.proposer.rubrics['specification'])
        composition = composition_port(self.proposer)
        payload, receipt, usage = self.proposer._call(system=_PROPOSER_SYSTEM,
            operation='design_research_plan', contract=plan_contract(composition=composition),
            inputs=dict(candidate=candidate, method=method, evidence_view=view, comparison=comparison),
            instruction='Design a concrete research experiment for the selected idea; do not execute it. '
                'Carry the selected mechanism, original conditions, transfer assumptions and comparison '
                'requirements into procedures and condition_tests. Specify data split, fair baselines, '
                'ablation rationale, variables, measurements, analysis, bounded resources and interpretable '
                'support, failure, inconclusive and stop outcomes. This is a research-proposal delivery: '
                'no Subject API card, installed environment or invented resource availability is required. '
                'Do not substitute resource preparation for a test of a scientific uncertainty.' +
                (' interaction_tests must cover the actual selected independent comparison\'s non-no_interaction '
                 'pairs, including interactions omitted by the candidate author.' if composition else ''))
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        payload, alignment = self._author_alignment(payload, view)
        from .output_feedback import validate_generated
        def validate():
            _exact_model_payload(payload, fields=delivery.PAYLOAD_FIELDS_V2 if composition else delivery.PAYLOAD_FIELDS, context='Research plan response')
            value = delivery.build_plan(schema_version=delivery.PLAN_V2 if composition else delivery.PLAN,
                **({'comparison_sha256': pc._digest(comparison)} if composition else {}),
                candidate_sha256=pc._digest(candidate), method_sha256=pc._digest(method),
                evidence_view_sha256=pc._digest(view), **payload)
            return delivery.bind_plan(value, candidate=candidate, method=method, evidence_view=view, comparison=comparison)
        plan = validate_generated(getattr(self.proposer, 'model', None), validate)
        ref = self.workspace.write_json(plan)
        artifacts = [str(ref['sha256']), receipt_sha]
        artifacts += self._write_author_alignment(stage='experiment', artifact=plan, payload=payload,
            rows=alignment, evidence_view=view, receipt=receipt)
        return self._complete(call, reason='research_proposal_plan_authored',
            outputs=dict(experiment_plan_sha256=ref['sha256']), artifacts=artifacts, usage=usage)


class ResearchProposalReviewSkill(ProposalDesignReviewSkill):
    def __init__(self, workspace, reviewer, proposer_identity):
        super().__init__(workspace, reviewer, proposer_identity, execution_checks=False, batched=False)
        self._spec = dict(self._spec, skill_version=COMPOSITION_REVIEW_VERSION if composition_port(reviewer) else VERSION,
            input_schema=dict(self._spec['input_schema'], comparison_sha256='sha256'))
        self._spec = build_skill_spec(**{k: v for k, v in self._spec.items()
            if k not in {'schema_version', 'skill_spec_id'}})

    def execute(self, invocation):
        call = self._call(invocation)
        read = self.workspace.read_json
        candidate = pc.validate_hypothesis_candidate(read(call['inputs']['candidate_sha256']))
        method = pc.validate_method_design(read(call['inputs']['method_sha256']))
        plan = delivery.validate_plan(read(call['inputs']['experiment_plan_sha256']))
        view = pc.validate_proposal_evidence_view(read(call['inputs']['evidence_view_sha256']))
        comparison = delivery.read_selection(read, call['inputs']['comparison_sha256'], candidate=candidate,
            evidence_view=view, rubrics=self.reviewer.rubrics['specification'])
        delivery.bind_plan(plan, candidate=candidate, method=method, evidence_view=view, comparison=comparison)
        if call['inputs']['research_review_sha256'] != pc.ZERO_SHA256:
            raise ArtifactValidationError('This design-only delivery has no executed research result.')
        payload, receipt, usage = self.reviewer._call(**review_request(self.reviewer,
            candidate=candidate, method=method, experiment=plan, evidence_view=view, comparison=comparison))
        receipt_sha, usage = self._write_model_receipt(receipt, usage)
        from .output_feedback import validate_generated
        def validate():
            if not isinstance(payload, dict) or set(payload) != {'issues'} or not isinstance(payload['issues'], list):
                raise ArtifactValidationError('Research proposal Review requires explicit findings.')
            issues = [_reviewer_finding(row, candidate_sha256=pc._digest(candidate)) for row in payload['issues']]
            _validate_issue_evidence(issues, view)
            review_sha = _design_review_binding(proposer_identity=self.proposer_identity,
                reviewer_identity=self.reviewer_identity, reviewer_receipt_sha256=receipt_sha,
                issues=issues, candidate=candidate, method=method, experiment=plan, evidence_view=view)
            return pc.build_proposal_issue_ledger(candidate_sha256=pc._digest(candidate),
                review_sha256=review_sha, proposer_identity=self.proposer_identity,
                reviewer_identity=self.reviewer_identity, reviewer_receipt_sha256=receipt_sha, issues=issues)
        ledger = validate_generated(getattr(self.reviewer, 'model', None), validate)
        ref = self.workspace.write_json(ledger)
        return self._complete(call, reason='research_proposal_reviewed',
            outputs=dict(ledger_sha256=ref['sha256'], accepted=not ledger['issues'], issue_count=len(ledger['issues'])),
            artifacts=[str(ref['sha256']), receipt_sha], usage=usage,
            outcome='positive' if not ledger['issues'] else 'inconclusive')
