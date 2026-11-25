"""Program-bound actions with model-authored scientific tasks; R1/R2 remain authoritative."""
from __future__ import annotations
from typing import Any, Literal
from pydantic import Field
from ..domain.contracts import Contract, FrameworkError
from ..research.models import TRANSITIONS
from ..research.store import digest
from .models import PolicyDecision

PROTOCOL = 'research/offers-v2'
from .action_contract import (ACTION_CONTRACT, INPUT_CONTRACT, V2_INPUT_CONTRACT, LEGACY_INPUT_CONTRACT,
    INPUT_CONTRACTS, SCOPED_INPUT_CONTRACTS, TASK_BOUND_PROTOCOLS,
    DESIGN, Inquiry, SearchTask, ReadTask, AssessmentTask, Motivation, AuthorTask, InitialIdeaTask,
    ReviewTask, Criterion, Comparison, SelectionTask, SearchDisposition, ConclusionTask, QuestionTask,
    TASKS, task_type)

class PolicyOffer(Contract):
    offer_id: str
    action: str
    operation: str = ''
    artifact_kind: str | None = None
    target_version: str | None = None
    expected_head: str | None = None
    family_id: str | None = None
    parent_versions: tuple[str, ...] = ()
    parameters: dict[str, Any] = Field(default_factory=dict)
    budget_microusd: int = 0
    transition: str | None = None
    contract_version: str | None = None
    mandate_version: str | None = None
    observation_id: str | None = None
    expected_selection_revision: int = 0
    expected_active_path_revision: int | None = Field(default=None, exclude_if=lambda value: value is None)
    summary: str = ''
    observation_revision: str = ''
    enabled: bool = True
    blocking_reasons: tuple[str, ...] = ()
    catalog: dict[str, dict] = Field(default_factory=dict)
    task_schema: dict = Field(default_factory=dict)
    protocol: Literal['research/offers-v2'] = PROTOCOL
    scientific_route: dict = Field(default_factory=dict)
    review_policy_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    disposition_contract: str | None = Field(default=None, exclude_if=lambda value: value is None)
    input_contract_version: Literal['offer-input/v1', 'offer-input/v2', 'offer-input/v3'] | None = Field(default=None, exclude_if=lambda value: value is None)

    def public(self):
        aliases = {v['id']: k for k, v in self.catalog.items()}
        value = {**{k: getattr(self, k) for k in ('offer_id', 'action', 'operation', 'artifact_kind',
                'summary', 'enabled', 'blocking_reasons', 'budget_microusd', 'task_schema')},
                'target_ref': aliases.get(self.target_version or self.parameters.get('identity') or
                    self.parameters.get('hit_id') or self.parameters.get('document_sha256')),
                'parent_refs': [aliases[p] for p in self.parent_versions if p in aliases]}
        if self.input_contract_version in INPUT_CONTRACTS - {None}:
            target = (self.target_version or self.parameters.get('identity') or self.parameters.get('hit_id')
                      or self.parameters.get('document_sha256') or self.parameters.get('paper_id'))
            value['target_ref'] = aliases.get(target)
            sections = [aliases[identity] for identity in self.parameters.get('section_ids', []) if identity in aliases]
            if (target and value['target_ref'] is None) or len(sections) != len(self.parameters.get('section_ids', [])):
                raise FrameworkError('offer_target_unbound', 'An offered target or section has no typed public reference')
            if sections:
                value['section_refs'] = sections
            if self.parameters.get('collection'):
                value['page'] = {'collection_ref': value['target_ref'], 'cursor': self.parameters.get('cursor', '0'),
                                 'limit': self.parameters.get('limit', 50)}
        if self.disposition_contract:
            value['disposition_contract'] = self.disposition_contract
        return value

class OfferSelection(Contract):
    offer_id: str = Field(min_length=3, max_length=120)
    reason: str = Field(min_length=1)
    research_task: dict


def reference_catalog(view):
    result = {}
    def add(prefix, kind, items, key, label):
        for n, item in enumerate(sorted(items, key=lambda i: str(i.get(key, ''))), 1):
            if item.get(key):
                result[f'{prefix}{n}'] = {'kind': kind, 'id': item[key], 'label': label(item)}
    add('p', 'problem', view.get('problems', []), 'problem_id', lambda i: i.get('question') or i.get('criterion') or i.get('required_action', ''))
    add('dt', 'design_trigger', view.get('plan_reopen_candidates', []), 'trigger_ref', lambda i: i['trigger_kind'])
    triggers={item['trigger_ref']:item for item in view.get('plan_reopen_candidates',[])}
    for entry in result.values():
        if entry['kind']=='design_trigger':
            entry.update({k:triggers[entry['id']][k] for k in ('target_version','trigger_kind','source_sha256','review_bundle_id')})
    evidence = [e for e in view.get('evidence', []) if not str(view.get('evidence_bindings', {}).get(e['evidence_id'], '')).startswith('unavailable:')]
    add('e', 'evidence', evidence, 'evidence_id', lambda i: i.get('claim', ''))
    add('v', 'version', view.get('research', {}).get('artifacts', []), 'version_id', lambda i: i.get('payload', {}).get('title') or i['kind'])
    versions = {v['version_id']: v for v in view.get('research', {}).get('artifacts', [])}
    for entry in result.values():
        if entry['kind'] == 'version':
            entry['artifact_kind'] = versions[entry['id']]['kind']
            entry['qualification'] = versions[entry['id']].get('eligibility', {}).get('qualification')
    add('r', 'source', view.get('literature_hits', []), 'hit_id', lambda i: i.get('title', ''))
    add('s', 'search', view.get('run_requirements', {}).get('searches', []), 'job_id', lambda i: i.get('query', ''))
    requirement = view.get('run_requirements', {})
    if 'disposition_sources' in requirement:
        existing_sources = {v['id'] for v in result.values() if v['kind'] == 'source'}
        add('rs', 'source', [v for v in requirement['disposition_sources'] if v['hit_id'] not in existing_sources],
            'hit_id', lambda v: v.get('title', ''))
        aliases = {v['id']: k for k, v in result.items() if v['kind'] == 'source'}
        queries = {v['job_id']: v for v in requirement.get('disposition_inputs', [])}
        for entry in result.values():
            if entry['kind'] == 'search':
                entry['returned_source_refs'] = [aliases[h] for h in queries.get(entry['id'], {}).get('hit_ids', []) if h in aliases]
    groups = view.get('run_requirements', {}).get('query_groups', [])
    # Catalog labels participate in frozen Offer identity. Historical observations
    # must retain their original label; only new read projections change wording.
    sample_label = ('metadata samples' if view.get('run_requirements', {}).get('reading_projection') == 'source-reading/v1'
                    else 'metadata only')
    add('sg', 'search_group', groups, 'group_id', lambda g: f"{g['query_count']} queries; {g['returned_source_count']} returned sources; {sample_label}")
    search_aliases = {entry['id']: alias for alias, entry in result.items() if entry['kind'] == 'search'}
    by_group = {group['group_id']: group for group in groups}
    for entry in result.values():
        if entry['kind'] == 'search_group':
            group = by_group[entry['id']]
            entry['member_refs'] = [search_aliases[identity] for identity in group['search_job_ids']]
            entry['binding_hash'] = group['binding_hash']
            if 'disposition_sources' in requirement:
                entry['returned_source_refs'] = list(dict.fromkeys(
                    ref for member in entry['member_refs'] for ref in result[member]['returned_source_refs']))
    add('u', 'upload', view.get('staged_documents', []), 'document_sha256', lambda i: i.get('title', ''))
    topic = (view.get('research', {}).get('topic_contract') or {}).get('payload', {})
    add('q', 'rq', [q for q in topic.get('questions', []) if q['rq_id'] in topic.get('scope_rq_ids', [])], 'rq_id', lambda i: i['question'])
    outcomes = {o['step_id']: o for f in view.get('families', []) for o in f.get('outcomes', [])}
    outcomes.update({o['step_id']: o for o in view.get('outcomes', [])})
    add('o', 'outcome', list(outcomes.values()), 'step_id', lambda i: i.get('research_progress', ''))
    if view.get('offer_contract_version') in INPUT_CONTRACTS - {None}:
        _target_catalog(view, result, add)
    return result


def _target_catalog(view, result, add):
    """Expose only known read targets; these references grant no write authority."""
    papers = {p['paper_id']: p for p in view.get('source_states', []) if p.get('paper_id')}
    for upload in view.get('staged_documents', []):
        if upload.get('paper_id'):
            papers.setdefault(upload['paper_id'], upload)
    add('paper', 'paper', list(papers.values()), 'paper_id', lambda p: p.get('title') or p['paper_id'])
    paper_refs = {v['id']: k for k, v in result.items() if v['kind'] == 'paper'}
    sections = {s['section_id']: {**s, 'paper_ref': paper_refs[p['paper_id']]}
                for p in papers.values() for s in p.get('sections', []) if s.get('section_id')}
    add('section', 'section', list(sections.values()), 'section_id', lambda s: s.get('title') or s['section_id'])
    executions = {e['execution_id']: e for e in view.get('runtime', {}).get('executions', []) if e.get('execution_id')}
    add('exec', 'execution', list(executions.values()), 'execution_id',
        lambda e: (e.get('command') or {}).get('kind', 'execution') + ' · ' + str(e.get('status', 'unknown')))
    collections = [{'identity': 'collection:' + name, 'name': name} for name in view.get('pagination', {})]
    add('collection', 'collection', collections, 'identity', lambda c: c['name'])
    families = [f for f in view.get('families', []) if f.get('family_id')]
    add('family', 'family', families, 'family_id', lambda f: 'Research family ' + f['family_id'])
    steps = {s['step_id']: s for s in view.get('recent_steps', []) if s.get('step_id')}
    steps.update({s['step_id']: {**steps.get(s['step_id'], {}), **s} for s in view.get('outcomes', []) if s.get('step_id')})
    # An outcome already has an alias with scientific meaning; use it for its
    # same stored step rather than assigning two interchangeable reference types.
    known = {v['id'] for v in result.values()}
    add('step', 'policy_step', [s for key, s in steps.items() if key not in known], 'step_id',
        lambda s: str(s.get('action') or (s.get('material_changes') or {}).get('action') or 'Research step'))
    from .observation_projection import atom_history_refs
    known = {item['id'] for item in result.values()}
    for index, reference in enumerate(atom_history_refs(view), 1):
        if reference['target'] not in known:
            result['ah' + str(index)] = {'kind': reference['kind'], 'id': reference['target'],
                'label': 'Stored atom evidence ' + reference['kind'] + ' detail'}
            known.add(reference['target'])
    for entry in result.values():
        kind, identity = entry['kind'], entry['id']
        if kind in {'paper', 'section', 'execution', 'family', 'policy_step', 'outcome'}:
            entry['display_id'] = identity
        if kind == 'section':
            entry['paper_ref'] = sections[identity]['paper_ref']
        elif kind == 'execution':
            entry.update(status=executions[identity].get('status'), created_at=executions[identity].get('created_at'))
        elif kind == 'outcome' and identity in steps:
            entry.update(action=steps[identity].get('action'), status=steps[identity].get('status'),
                         created_at=steps[identity].get('created_at'))


def _offer_family_id(families, target, parents, params):
    """Resolve the unique family identity attached to an Offer or target."""
    return (families.get(target)
            or next((families[p] for p in parents if p in families), None)
            or (params or {}).get('scope', {}).get('family_id'))


def offer_catalog(
    catalog,
    view,
    *,
    action,
    operation='',
    kind=None,
    target=None,
    parents=(),
    params=None,
    families=None,
    catalog_override=None,
    permitted_evidence=None,
    scoped_evidence=True,
    scoped_problems=True,
    bind_downstream_family=True,
):
    """Build the deterministic reference catalog subset exposed to one Offer."""
    action_catalog = catalog_override or None
    if action_catalog is None and action == 'seek_evidence' and operation == 'atom_evidence_batch':
        target_ids = {item['atom_id'] for item in (params or {}).get('targets', [])
                      if isinstance(item, dict) and item.get('atom_id')}
        action_catalog = {alias: item for alias, item in catalog.items()
                          if item.get('kind') == 'evidence' and item.get('id') in target_ids} or None
    action_catalog = catalog if action_catalog is None else action_catalog
    if scoped_evidence and action == 'author_artifact':
        permitted = permitted_evidence
        if permitted is None:
            from .plan_completion import closing_binding
            if not closing_binding(view, action, kind, operation, target, parents):
                from .search_obligations import author_offer_basis, source_revision
                recovery = source_revision(view, target)
                basis = author_offer_basis(view, target=target, parents=parents)
                if recovery:
                    permitted = set(recovery['searched_evidence_ids'])
                elif basis is not None:
                    permitted = set(basis['ready_evidence_ids'])
        if permitted is not None:
            # A source-bounded revision may cite only already searched
            # evidence, never the atom whose search cannot continue.
            action_catalog = {alias: item for alias, item in catalog.items()
                              if item['kind'] != 'evidence' or item['id'] in permitted}
    if scoped_problems:
        from .problem_scope import problem_scope
        if families is None:
            families = {identity: f['family_id'] for f in view.get('families', []) for identity in f.get('version_ids', [])}
        creates_candidate = (action == 'author_artifact' and kind == 'idea'
                             and (not target or bool((params or {}).get('fork'))))
        family_id = _offer_family_id(families, target, parents, params)
        # New downstream artifacts have parents but no target version yet.
        # Bind their catalog to the same family as the compiled decision,
        # even when there is no research-tree cursor to supply an active version.
        problem_view = {**view, 'family_id': family_id} if bind_downstream_family and family_id and not target else view
        allowed_problems = problem_scope(action, target, problem_view, creates_candidate=creates_candidate)
        action_catalog = {alias: item for alias, item in action_catalog.items()
                          if item['kind'] != 'problem' or item['id'] in allowed_problems}
    return action_catalog


def binding_errors(action, kind, operation, target, parents, view):
    from .action_contract import binding_errors as shared_binding_errors
    return shared_binding_errors(action, kind, operation, target, parents, view)


def offers_from_view(view):
    mandate, research = view.get('mandate') or {}, view.get('research') or {}
    contract = research.get('topic_contract') or {}
    raw_portfolio = view.get('idea_portfolio') or {}
    comparison = raw_portfolio if raw_portfolio.get('protocol') == 'candidate-comparison/v2' else {}
    portfolio = raw_portfolio if raw_portfolio.get('protocol') == 'idea-portfolio/v1' else {}
    input_contract = view.get('offer_contract_version')
    if input_contract not in INPUT_CONTRACTS:
        raise FrameworkError('offer_contract_invalid', 'Unsupported Offer input contract')
    allowed = set(mandate.get('allowed_actions', ['inspect', 'request_user_input']))
    if not mandate.get('active', True):
        allowed = {'inspect', 'request_user_input'}
    remaining = max(0, int(view.get('budget', {}).get('remaining_microusd', 0)))
    catalog, versions, offers = reference_catalog(view), research.get('artifacts', []), []
    from ..research.policy import is_light
    light = is_light(view.get('review_policy_version'))
    from .action_contract import plan_only, plan_rq_ids
    plan_scope = plan_only(view)
    plan_proposal_id = mandate.get('plan_proposal_version_id')
    plan_proposal = next((v for v in versions if v['version_id'] == plan_proposal_id), None)
    families = {identity: f['family_id'] for f in view.get('families', []) for identity in f.get('version_ids', [])}
    selected = (research.get('current_selection') or {}).get('version_id')
    if comparison and not comparison.get('selected_candidate_valid'):
        selected = None
    tree = view.get('research_tree') or {}
    def add(action, *, kind=None, op='', target=None, parents=(), params=None, summary='', blocked=(), catalog_override=None):
        if action not in allowed or kind and kind not in mandate.get('allowed_artifact_kinds', []):
            return
        from .plan_completion import closing_binding
        closing_task = closing_binding(view, action, kind, op, target, parents)
        if tree.get('delivery') and action != 'inspect' and not closing_task:
            return
        reasons = [*blocked, *binding_errors(action, kind, op, target, parents, view)]
        if portfolio.get('portfolio_exhausted') and action in {
                'seek_evidence', 'admit_evidence', 'assess_evidence', 'review_portfolio'}:
            reasons.append('idea_portfolio_exhausted')
        if action=='admit_evidence' and (params or {}).get('hit_id'):
            from .source_reading import source_wait_for
            hit=next((x for x in view.get('literature_hits',[]) if x['hit_id']==params['hit_id']),{})
            if hit.get('admission_status')!='admitted' and source_wait_for(view.get('source_access_waits',[]),params['hit_id'],url=hit.get('url')):
                reasons.append('public_source_waiting')
        for pending in view.get('output_pending', []):
            from .plan_completion import deferred_review_pending
            if closing_task and deferred_review_pending(view, pending):
                continue  # Receipt retains this unfinished Review as a delivery defect.
            previous = pending['decision']
            if pending['status'] != 'blocked' or previous.get('contract_version') != contract.get('version_id'):
                continue
            same_source = (bool((params or {}).get('hit_id')) and previous.get('target') == (params or {}).get('hit_id') or
                           any(previous.get('parameters', {}).get(key) == value for key, value in (params or {}).items()
                               if key in {'document_sha256', 'paper_id'} and value))
            if (params or {}).get('section_ids'):
                same_source = same_source and bool(set(previous.get('parameters', {}).get('section_ids', [])) & set(params['section_ids']))
            failed_source = pending.get('failed_source') or {}
            if failed_source.get('paper_id') and failed_source['paper_id'] == (params or {}).get('paper_id'):
                sections, failed_sections = (params or {}).get('section_ids'), failed_source.get('section_ids')
                same_source = not sections or not failed_sections or bool(set(sections) & set(failed_sections))
            same_artifact = (previous.get('artifact_kind') == kind and previous.get('target_version') == target
                             and set(previous.get('parent_versions', [])) == set(parents))
            pending_scope = {identity for identity in [previous.get('target_version'), *previous.get('parent_versions', [])] if identity}
            offered_scope = {identity for identity in [target, *parents] if identity}
            overlaps_mutation = (action == 'author_artifact' and
                                 previous.get('action') in {'author_artifact', 'review_version'} and
                                 bool(pending_scope & offered_scope))
            if (overlaps_mutation or previous.get('action') == action and
                    (action == 'author_artifact' and same_artifact or
                     action == 'review_version' and previous.get('target_version') == target or
                     action == 'admit_evidence' and same_source or
                     action == 'organize_evidence' and all(previous.get('parameters',{}).get(key)==(params or {}).get(key)
                         for key in ('core_operation','core_target','round_id','core_set_id')) or
                     action == 'implement_experiment' and view.get('preparation_task_runtime')=='preparation-task/v2' and previous.get('target_version') == target or
                     action == 'assess_evidence')):
                reasons.append('original_output_contract_blocked')
        if light and action == 'conclude':
            from .light import conclusion_key
            key = conclusion_key(op, target, (params or {}).get('scope'))
            if any(r['action_key'] == key and not r.get('reporting_correction_required') for r in view.get('rejected_conclusions', [])):
                reasons.append('unchanged_conclusion_rejected')
        from .failure_recovery import blocked as task_blocked, subject as task_subject
        failure_task = task_subject({'action': action, 'artifact_kind': kind, 'target_version': target,
                                    'parent_versions': list(parents), 'parameters': params or {}})
        if task_blocked(view, action, failure_task['operation'], failure_task['targets']):
            reasons.append('task_isolated_after_recovery')
        paid = (
            action in {'organize_evidence', 'author_artifact', 'assess_evidence', 'admit_evidence', 'review_version', 'review_portfolio', 'compare_candidates', 'prepare_resources', 'implement_experiment', 'verify_implementation'}
            or op in {'atom_evidence', 'atom_evidence_batch'}
            or (op == 'novelty_search' and (mandate.get('idea_portfolio') or {}).get('oversight_protocol') == 'research-design/v4')
        )
        if paid and remaining <= 0:
            reasons.append('budget_unavailable')
        from .action_contract import task_schema
        disposition_contract = view.get('run_requirements', {}).get('disposition_contract') if action == 'conclude' else None
        plan_tree = (view.get('research_tree') or {}).get('completion_target') == 'plan_reviewed'
        if op == 'plan_delivered':
            disposition_contract = None
        if plan_scope and op == 'plan_reviewed' and not plan_tree:
            disposition_contract = None
        if disposition_contract and (op in {'design_ready', 'proposal_reviewed', 'inconclusive'} or plan_tree and op == 'plan_reviewed'):
            params = {**(params or {}), 'search_disposition_inputs': view['run_requirements'].get('disposition_inputs', [])}
        permitted = None
        if action == 'author_artifact' and not closing_task:
            from .author_review import MATERIAL_WAIT_PROTOCOL
            waits = view.get('author_material_waits') or {}
            if (op in {'revise', 'fork'} and waits.get('protocol') == MATERIAL_WAIT_PROTOCOL
                    and any(item.get('version_id') == target for item in waits.get('items', []))):
                reasons.append('author_material_required')
            from .search_obligations import author_offer_basis, source_revision
            recovery = source_revision(view, target)
            if recovery:
                params = {**(params or {}), 'source_recovery': recovery}
            basis = author_offer_basis(view, target=target, parents=parents)
            permitted = (set(recovery['searched_evidence_ids'])
                         if recovery else None)
            if basis is not None:
                reasons.extend(basis['blocking_reasons'])
                params = {**(params or {}), 'author_basis': basis}
                if permitted is None:
                    permitted = set(basis['ready_evidence_ids'])
        family_id = _offer_family_id(families, target, parents, params)
        action_catalog = offer_catalog(
            catalog, view, action=action, operation=op, kind=kind,
            target=target, parents=parents, params=params, families=families,
            catalog_override=catalog_override, permitted_evidence=permitted,
            scoped_evidence=permitted is not None,
        )
        if action == 'author_artifact' and not closing_task and op in {'revise', 'fork'} and target:
            waits = view.get('author_material_waits') or {}
            prior = (waits.get('cleared_by_version') or {}).get(target)
            if (prior and prior.get('non_evidence_unchanged')
                    and not (params or {}).get('reopen_contract')
                    and not (params or {}).get('source_recovery')):
                supplied = set(prior.get('supplied_evidence_ids', ()))
                ev_entries = [(alias, entry['id']) for alias, entry in action_catalog.items()
                              if entry.get('kind') == 'evidence']
                new_ev = sorted((alias, eid) for alias, eid in ev_entries if eid not in supplied)
                old_ev = sorted((alias, eid) for alias, eid in ev_entries if eid in supplied)
                if new_ev:
                    new_aliases = [alias for alias, _ in new_ev]
                    old_aliases = [alias for alias, _ in old_ev]
                    params = {
                        **(params or {}),
                        'prior_evidence_handoff': {
                            'step_id': prior['step_id'],
                            'supplied_evidence_ids': prior['supplied_evidence_ids'],
                            'problem_ids': prior.get('problem_ids', []),
                            'new_evidence_ids': sorted(eid for _, eid in new_ev),
                        },
                    }
                    summary += (
                        f" (prior evidence_needed handoff {prior['step_id']} already supplied "
                        f"[{', '.join(old_aliases)}]; select at least one new evidence ref from "
                        f"[{', '.join(new_aliases[:24])}] to supply the newly admitted material)"
                    )
        if (action == 'author_artifact' and not closing_task and kind in {'method', 'proposal'}
                and op in {'create', 'revise'}
                and (mandate.get('idea_portfolio') or {}).get('oversight_protocol') == 'research-design/v4'
                and not (params or {}).get('reopen_contract')
                and not (params or {}).get('source_recovery')):
            eid_to_paper = {
                e['evidence_id']: e.get('paper_id')
                for e in view.get('evidence', [])
                if e.get('evidence_id') and e.get('paper_id')
            }
            staged_hashes = {
                d.get('document_sha256') for d in view.get('staged_documents', []) if d.get('document_sha256')
            }
            upload_papers = {
                s.get('paper_id') for s in view.get('source_states', [])
                if s.get('document_sha256') in staged_hashes and s.get('paper_id')
            }
            ev_entries = [
                (alias, entry['id']) for alias, entry in action_catalog.items()
                if entry.get('kind') == 'evidence'
            ]
            catalog_papers = {eid_to_paper.get(eid) for _, eid in ev_entries if eid_to_paper.get(eid)}
            supp_ev = sorted(
                (alias, eid) for alias, eid in ev_entries
                if eid_to_paper.get(eid) and eid_to_paper.get(eid) not in upload_papers
            )
            if len(catalog_papers) >= 2 and supp_ev:
                supp_aliases = [alias for alias, _ in supp_ev]
                params = {
                    **(params or {}),
                    'supplementary_evidence_ids': sorted(eid for _, eid in supp_ev),
                }
                summary += (
                    f" (include nearest-work evidence refs from [{', '.join(supp_aliases[:16])}] "
                    "to ground mechanism contrast across multiple admitted papers)"
                )
        schema = task_schema(action, op, kind, target, action_catalog, input_contract=input_contract, disposition_contract=disposition_contract)
        repairs = (params or {}).get('source_recovery', {}).get('dependency_repairs', [])
        if action == 'author_artifact' and kind == 'idea' and any(p['owner_kind'] == 'gap' for p in repairs):
            schema['required'] = list(dict.fromkeys([*schema.get('required', []), 'motivation']))
        if action == 'author_artifact' and kind == 'experiment_plan':
            permitted_rqs = plan_rq_ids(plan_proposal)
            params = {**(params or {}), 'allowed_target_rq_ids': permitted_rqs}
            aliases = [alias for alias, entry in catalog.items() if entry['kind'] == 'rq' and entry['id'] in permitted_rqs]
            schema['properties']['target_rq_refs']['items'] = {'type': 'string', 'enum': aliases} if aliases else False
        if action in {'review_portfolio', 'compare_candidates'}:
            candidate_ids = list((params or {}).get('candidate_version_ids', []))
            aliases = [alias for alias, entry in action_catalog.items()
                       if entry['kind'] == 'version' and entry['id'] in candidate_ids]
            schema['properties']['candidate_refs']['items'] = (
                {'type': 'string', 'enum': aliases} if aliases else False
            )
            schema['properties']['candidate_refs']['minItems'] = len(candidate_ids)
            schema['properties']['candidate_refs']['maxItems'] = len(candidate_ids)
        if action == 'select_candidate' and (params or {}).get('portfolio_id'):
            schema['properties']['portfolio_id'] = {'const': params['portfolio_id']}
        if action == 'seek_evidence':
            from .search_contract import limits
            bounds = limits({'search_limits': view.get('search_limits', {}),
                             'research_scope': view.get('research_scope')})
            params = {**(params or {}), 'search_limits': bounds}
            if op in {'search', 'novelty_search'} and view.get('research_scope') and 'topic_queries' in view.get('core_evidence_budget', {}):
                from .research_scope import topic_query_contract
                bounds = topic_query_contract(view['research_scope'], view['core_evidence_budget']['topic_queries'])
                params['query_contract'] = bounds
                if bounds['blocking_reason']:
                    reasons.append(bounds['blocking_reason'])
            if op == 'atom_evidence' and view.get('task_constraint_protocol') in TASK_BOUND_PROTOCOLS:
                configured_target = params.get('evidence_target')
                target_bounds = (configured_target or {}).get('limits') or params.get('atom_evidence_limits')
                if target_bounds:
                    bounds = {key: target_bounds[key] for key in ('max_queries', 'max_results_per_query')}
                    if configured_target:
                        from .atom_evidence import query_contract as need_query_contract
                        state = next((n for n in view.get('atom_evidence_needs', [])
                            if n['need_id'] == configured_target['need_id']), {})
                        bounds = need_query_contract(configured_target, state)
                    params['query_contract'] = bounds
            if op == 'atom_evidence_batch':
                schema['properties']['members']['maxItems'] = min(3, max(1, len((params or {}).get('targets') or ())))
                member = schema['$defs']['AtomEvidenceBatchMember']
                for configured in params.get('targets', []):
                    query_bounds = configured.get('query_contract')
                    if query_bounds is None:
                        continue
                    alias = next(k for k, v in action_catalog.items() if v['id'] == configured['atom_id'])
                    member.setdefault('allOf', []).append({
                        'if': {'properties': {'target_ref': {'const': alias}}, 'required': ['target_ref']},
                        'then': {'properties': {'queries': {'minItems': query_bounds['min_queries'],
                            'maxItems': query_bounds['max_queries']},
                            'max_results': {'maximum': query_bounds['max_results_per_query']}}}})
                    needs = configured.get('existing_needs', [])
                    allowed_needs = list(dict.fromkeys([*configured.get('available_needs', []),
                        *(n['target']['requested_need'] for n in needs)]))
                    member['allOf'][-1]['then']['properties']['requested_need'] = {'enum': allowed_needs}
                    for need in needs:
                        member['allOf'].append({'if': {'properties': {'target_ref': {'const': alias},
                            'requested_need': {'const': need['target']['requested_need']}},
                            'required': ['target_ref', 'requested_need']}, 'then': {'properties': {
                                'search_scope': {'enum': [need['target']['search_scope'], None]}}}})
            else:
                schema['properties']['queries']['maxItems'] = bounds['max_queries']
                schema['properties']['max_results']['maximum'] = bounds['max_results_per_query']
            if not view.get('search_availability', {}).get('available', True):
                reasons.append('search_rate_limited')
            if op == 'atom_evidence':
                if (params or {}).get('evidence_target'):
                    schema['properties']['requested_need']['const'] = params['evidence_target']['requested_need']
                    if view.get('task_constraint_protocol') in TASK_BOUND_PROTOCOLS:
                        schema['properties']['search_scope']['enum'] = [params['evidence_target']['search_scope'], None]
                    else:
                        schema['properties']['search_scope']['const'] = params['evidence_target']['search_scope']
                elif (params or {}).get('available_needs'):
                    schema['properties']['requested_need']['enum'] = params['available_needs']
        if (action == 'seek_evidence' and op in {'atom_evidence', 'atom_evidence_batch'}
                and view.get('task_constraint_protocol') == 'mainline-task/v3'):
            from .action_contract import need_scope_schema
            need_scope_schema(schema, params, action_catalog, batch=op == 'atom_evidence_batch')
        fields = dict(action=action, operation=op, artifact_kind=kind, target_version=target, expected_head=target,
            parent_versions=tuple(parents), family_id=family_id,
            parameters=params or {}, transition=TRANSITIONS.get(kind), budget_microusd=remaining if paid else 0,
            contract_version=contract.get('version_id'), mandate_version=mandate.get('version_id'), observation_id=view.get('observation_id'),
            expected_selection_revision=research.get('selection_revision', 0), observation_revision=view.get('scientific_snapshot_token', ''),
            summary=summary, enabled=not reasons, blocking_reasons=tuple(dict.fromkeys(reasons)), catalog=action_catalog,
            task_schema=schema)
        if tree:
            fields['expected_active_path_revision'] = tree['active_path_revision']
        if light:
            fields['review_policy_version'] = view['review_policy_version']
        if action == 'review_version' and target:
            for family in view.get('families', []):
                authored = next((o for o in family.get('outcomes', []) if o.get('material_changes', {}).get('version_id') == target), None)
                admission = next((a for a in family.get('admissions', []) if authored and a['admission_id'] == authored['admission_id'] and a['decision']['action'] == 'author_artifact'), None)
                if admission:
                    fields['scientific_route'] = {key: admission['decision'].get(key) for key in ('strategy', 'problem_ids')}
                    break
        if input_contract:
            fields['input_contract_version'] = input_contract
        if disposition_contract:
            fields['disposition_contract'] = disposition_contract
        identity = 'offer-' + digest({k: v for k, v in fields.items() if k not in {'summary', 'task_schema'}})[:32]
        offers.append(PolicyOffer(offer_id=identity, **fields))
    for core_task in (view.get('topic_core') or {}).get('operations', []):
        add('organize_evidence', op=core_task['operation'],
            params={'core_operation':core_task['operation'],'core_target':core_task.get('target_id'),
                    'round_id':view['topic_core']['round_id'],'core_set_id':view['topic_core'].get('core_set_id'),
                    **({'identity':core_task['identity']} if core_task.get('identity') else {})},
            summary=core_task['summary'])
    from .budget_stage import search_allowance, search_budget_blocked
    search_blocked = ('closing_reserve_protected',) if search_budget_blocked(view.get('budget')) else ()
    strict_portfolio = view.get('idea_portfolio') or {}
    from ..research.design_oversight import is_oversight
    if is_oversight((mandate.get('idea_portfolio') or {}).get('oversight_protocol')):
        for candidate in strict_portfolio.get('candidates', []):
            available = strict_portfolio.get('novelty_search_remaining', {}).get(candidate['lineage_id'], 0)
            add('seek_evidence', op='novelty_search', params={
                'novelty_version_id':candidate['version_id'], 'novelty_lineage_id':candidate['lineage_id']},
                blocked=search_blocked + (() if available else ('novelty_search_exhausted',)),
                summary='Inspect nearest work and establish a substantive contribution contrast for '+candidate['version_id'])
    search_obl = view.get('search_obligations') or {}
    topic_search_pending = (search_obl.get('topic_search') or {}).get('status') == 'topic_search_required'
    has_candidate = bool((view.get('research') or {}).get('artifacts') or view.get('candidates'))
    pending_atom_obl = any(
        not item.get('completed')
        for item in (search_obl.get('atoms') or {}).get('targets', [])
    )
    active_id = tree.get('active_branch_id')
    branches = tree.get('branches') or ()
    active_branch = next((b for b in branches if b.get('branch_id') == active_id), None) if active_id else None
    child_needs_focus = bool(
        active_branch
        and active_branch.get('current_version_ids')
        and all(
            (active_branch.get('qualifications') or {}).get(vid, {}).get('qualification') == 'eligible'
            for vid in active_branch['current_version_ids']
        )
        and any(
            b.get('parent_id') == active_id and b.get('state') in {'unexplored', 'invalidated'}
            for b in branches
        )
    )
    needs_path_activation = bool(
        tree and branches and (not active_id or child_needs_focus)
        and not pending_atom_obl
    )
    idea_first_topic_gate = (
        (('topic_search_required',) if topic_search_pending
         else (('candidate_draft_required',) if not has_candidate
               else (('activate_research_path_required',) if needs_path_activation else ())))
        if search_obl.get('protocol') == 'idea-first-evidence/v3'
        else ()
    )
    add('seek_evidence', op='search',
        summary=('Complete the required Topic-level literature search to unblock author_artifact (clears topic_search_required; atom_evidence cannot substitute)'
                 if topic_search_pending else 'Search for evidence relevant to selected research problems'),
        blocked=search_blocked)
    scoped = view.get('research_scope') is not None
    search_allowed = (view.get('core_evidence_budget') or {}).get('search_allowed', {})
    batch_targets, batch_aliases = [], {}
    for target in view.get('atom_evidence_targets', []):
        from .atom_evidence import NEEDS
        core = view.get('topic_core') or {}
        if core.get('protocol') == 'topic-core-first-atom/v2' and (
                not core.get('core_set_id') or not core.get('usable_for_idea')
                and target['atom_id'] not in {m['atom_id'] for m in core.get('members', [])}):
            continue
        search_ready = search_allowed.get(target['atom_id'], True) if scoped else True
        from .failure_recovery import blocked as task_blocked
        if task_blocked(view, 'seek_evidence', None, [target['atom_id']]):
            search_ready = False
        existing = [n for n in view.get('atom_evidence_needs', []) if n['target']['atom_id'] == target['atom_id']]
        remaining_needs = [n for n in NEEDS if n not in {e['target']['requested_need'] for e in existing}]
        from .atom_evidence import query_contract as need_query_contract
        available_existing = [n for n in existing if not need_query_contract(n['target'], n)['blocking_reason']]
        if scoped and search_ready and (remaining_needs or available_existing):
            alias = next((key for key, item in catalog.items()
                          if item.get('kind') == 'evidence' and item.get('id') == target['atom_id']), None)
            if alias:
                batch_aliases[alias] = catalog[alias]
                batch_targets.append({'atom_id': target['atom_id'], 'atom_binding': target,
                    'atom_evidence_limits': view['atom_evidence_limits'],
                    'available_needs': remaining_needs,
                    'existing_needs': [{key: need[key] for key in ('need_id','target')} for need in available_existing]})
                usage = (view.get('core_evidence_budget') or {}).get('usage', {}).get(target['atom_id'])
                if usage is not None and view.get('task_constraint_protocol') in TASK_BOUND_PROTOCOLS:
                    from .research_scope import query_contract
                    batch_targets[-1]['query_contract'] = query_contract(view['research_scope'], usage,
                        view['core_evidence_budget']['stage'])
        elif remaining_needs and search_ready:
            add('seek_evidence', op='atom_evidence', params={'identity': target['atom_id'],
                'atom_binding': target, 'atom_evidence_limits': view['atom_evidence_limits'], 'available_needs': remaining_needs},
                blocked=search_blocked + idea_first_topic_gate,
                summary='Supplement this exact atom with independently reviewed evidence: '+target['proposition'])
        for need in existing:
            if search_ready and not scoped:
                add('seek_evidence', op='atom_evidence', params={'identity': target['atom_id'], 'evidence_target': need['target']},
                    blocked=tuple(([need['stop_reason']] if need['stop_reason'] else []) + list(search_blocked) + list(idea_first_topic_gate)),
                    summary='Continue the original '+need['target']['requested_need']+' need: '+target['proposition'])
    if scoped and batch_targets:
        # Prioritize incomplete mandatory dependency atoms before truncating to
        # the spendable batch cap so closing loops are never starved by already-
        # completed atoms ahead of them in view order.
        obligations = (view.get('search_obligations') or {}).get('atoms') or {}
        pending_ids = {item['atom_id'] for item in obligations.get('targets', [])
                       if not item.get('completed')}
        if pending_ids:
            if search_obl.get('protocol') == 'idea-first-evidence/v3':
                pending_only = [item for item in batch_targets if item['atom_id'] in pending_ids]
                if pending_only:
                    batch_targets = pending_only
                    keep_pending = {item['atom_id'] for item in batch_targets}
                    batch_aliases = {alias: item for alias, item in batch_aliases.items()
                                     if item.get('id') in keep_pending}
            batch_targets.sort(key=lambda item: item['atom_id'] not in pending_ids)
        # A single batch quote must fit the spendable part of the current
        # balance. Keep at least one target; the remaining atoms stay in the
        # observation and can be offered again after the next receipt.
        spendable = search_allowance(view.get('budget'))
        per_target = 400_000
        affordable = max(1, spendable // per_target)
        capped = len(batch_targets) > affordable
        if capped:
            batch_targets = batch_targets[:affordable]
            keep = {item['atom_id'] for item in batch_targets}
            batch_aliases = {alias: item for alias, item in batch_aliases.items()
                             if item.get('id') in keep}
        add('seek_evidence', op='atom_evidence_batch',
            params={'targets':batch_targets},
            blocked=search_blocked + idea_first_topic_gate,
            summary=('Advance up to three independent core evidence chains (at most one member per distinct target_ref) in one bounded batch'
                     + (f' (budget-capped to {len(batch_targets)})' if capped else '')),
            catalog_override=batch_aliases)
    for query in view.get('run_requirements', {}).get('searches', []):
        add('inspect', op='search_results', params={'identity': query['job_id']}, summary='Read complete query results: '+query.get('query', ''))
    for name, page in view.get('pagination', {}).items():
        if page.get('next_cursor') is not None:
            add('inspect', op='material_page', params={'identity': 'collection:'+name, 'collection': name,
                'cursor': page['next_cursor'], 'limit': page['limit']}, summary='Read the next '+name+' page')
        cursors = {page.get('next_cursor')}
        for direction in ('first', 'previous'):
            cursor = page.get(direction + '_cursor')
            if cursor is not None and cursor not in cursors:
                add('inspect', op='material_page', params={'identity': 'collection:'+name, 'collection': name,
                    'cursor': cursor, 'limit': page['limit']}, summary='Read the '+direction+' '+name+' page')
                cursors.add(cursor)
    if view.get('material_window_version'):
        from .observation_projection import compact_policy_observation
        for reference in compact_policy_observation(view).get('detail_refs', []):
            if reference.get('target') and reference.get('action') == 'inspect':
                params = {'identity': reference['target'], **reference.get('parameters', {})}
                if any(offer.action == 'inspect' and offer.parameters == params for offer in offers):
                    continue
                add('inspect', op='material_page' if params.get('collection') else 'saved_detail', params=params,
                    summary='Read saved '+reference.get('kind', 'research')+' detail')
    from .observation_projection import atom_history_refs
    for reference in atom_history_refs(view):
        if not any(o.action == 'inspect' and (o.parameters.get('identity') or o.target_version) == reference['target'] for o in offers):
            add('inspect', op='atom_history', params={'identity': reference['target']},
                summary='Read the exact stored atom evidence '+reference['kind']+' record')
    for item in view.get('evidence', []):
        add('inspect', op='evidence', params={'identity': item['evidence_id']}, summary='Inspect evidence: '+item.get('claim', ''))
    batch = (view.get('topic_core') or {}).get('core_source_batch') or {}
    batched_hits, batched_papers = set(batch.get('hit_ids', [])), set(batch.get('paper_ids', []))
    from ..scout.admission import is_open_pdf_candidate
    portfolio_cfg = mandate.get('idea_portfolio') or {}
    grounded_oversight = portfolio_cfg.get('oversight_protocol') == 'research-design/v4'
    max_supp_papers = portfolio_cfg.get('max_supplementary_papers')
    supp_admitted_count = (view.get('idea_portfolio') or {}).get('supplementary_admitted_count')
    if supp_admitted_count is None and isinstance(max_supp_papers, int):
        grounding_vals = ((view.get('idea_portfolio') or {}).get('novelty_grounding') or {}).values()
        supp_admitted_count = max((int(g.get('supplementary_papers') or 0) for g in grounding_vals), default=0)
    routing_needs_evidence = bool(
        (view.get('plan_repair_routing') or {}).get('priority_action') == 'evidence_search'
        or any(
            (item.get('design_repair_routing') or {}).get('priority_action') == 'evidence_search'
            and (item.get('eligibility') or {}).get('qualification') != 'eligible'
            for item in (view.get('research') or {}).get('artifacts', [])
        )
    )
    supp_soft_cap_reached = bool(
        isinstance(max_supp_papers, int)
        and supp_admitted_count is not None
        and supp_admitted_count >= max_supp_papers
        and not routing_needs_evidence
    )
    ordered_hits = (
        sorted(
            view.get('literature_hits', []),
            key=lambda item: (0 if is_open_pdf_candidate(item.get('url', ''), item.get('source', '')) else 1),
        )
        if grounded_oversight
        else list(view.get('literature_hits', []))
    )
    for hit in ordered_hits:
        open_pdf = grounded_oversight and is_open_pdf_candidate(hit.get('url', ''), hit.get('source', ''))
        add('inspect', op='source', params={'identity': hit['hit_id']}, summary='Inspect source: '+hit.get('title', ''))
        if not hit.get('admission_status') and hit['hit_id'] not in batched_hits:
            prefix = 'Read source [open-pdf]: ' if open_pdf else 'Read source: '
            hit_blocked = []
            if hit.get('recovery_pending'):
                hit_blocked.append('recover_original_source_operation')
            if supp_soft_cap_reached:
                hit_blocked.append('supplementary_paper_soft_cap_reached')
            add('admit_evidence', op='read_source', params={'hit_id': hit['hit_id']}, summary=prefix+hit.get('title', ''), blocked=tuple(hit_blocked))
    for item in view.get('staged_documents', []):
        add('inspect', op='upload', params={'identity': item['document_sha256']}, summary='Inspect upload: '+item.get('title', ''))
        if not item.get('processed'):
            add('admit_evidence', op='read_upload', params={'source': 'uploads', 'document_sha256': item['document_sha256']}, summary='Read upload: '+item.get('title', ''), blocked=('recover_original_source_operation',) if item.get('recovery_pending') else () if item.get('exists', True) else ('upload_missing',))
    for paper in view.get('source_states', []):
        if input_contract == INPUT_CONTRACT and paper.get('paper_id'):
            add('inspect', op='paper', params={'identity': paper['paper_id']},
                summary='Inspect registered source: '+paper.get('title', ''))
        for section in paper.get('sections', []):
            add('inspect', op='section', params={'identity': paper['paper_id'], 'paper_id': paper['paper_id'],
                'section_ids': [section['section_id']]}, summary='Read section: '+section.get('title', ''))
            if not section.get('atomized') and paper.get('paper_id') not in batched_papers:
                add('admit_evidence', op='read_sections', params={'source': 'sections', 'paper_id': paper['paper_id'], 'section_ids': [section['section_id']]}, summary='Extract unread section: '+section.get('title', ''), blocked=('recover_original_source_operation',) if paper.get('recovery_pending') else ())
    add('assess_evidence', op='assess', summary='Assess content against selected problems', blocked=() if any(r['kind']=='evidence' for r in catalog.values()) else ('body_evidence_required',))
    add('author_artifact', kind='idea', op='create', summary='Create a distinct evidence-grounded candidate')
    if comparison.get('comparison_ready'):
        candidate_ids = tuple(comparison.get('candidate_version_ids', []))
        add('compare_candidates', parents=candidate_ids,
            params={'candidate_version_ids': list(candidate_ids)},
            summary='Compare substantive Idea differences and set an evidence-bound review order')
    if portfolio.get('review_ready') and not portfolio.get('portfolio_id'):
        candidate_ids = tuple(portfolio.get('review_candidate_ids')
                              or [item['version_id'] for item in portfolio.get('candidates', [])])
        add('review_portfolio', parents=candidate_ids,
            params={'candidate_version_ids': list(candidate_ids)},
            summary='Compare the frozen Idea directions once and compute the trusted frontier')
    if plan_scope and plan_proposal and not any(v['kind'] == 'experiment_plan' and
            any(d['version_id'] == plan_proposal_id for d in v.get('dependencies', [])) for v in versions):
        add('author_artifact', kind='experiment_plan', op='create', parents=(plan_proposal_id,),
            summary='Design a bounded ExperimentPlan from the authorized exact Proposal')
    for item in versions:
        kind, target = item['kind'], item['version_id']
        # Route navigation survives a missing Proposal binding. In particular,
        # an active Plan must still expose backtracking after its parent changes.
        if tree and kind in ({'method', 'experiment_plan'} if portfolio else {'idea', 'method', 'experiment_plan'}):
            add('focus_candidate', op='activate_path', target=target,
                params={'tree_operation': 'activate_path'},
                summary=('Activate this research path (clears research_tree_inactive_path so '
                         'review_version, revise, fork and downstream stages become enabled): '
                         + item['artifact_id']))
            if target in tree.get('active_version_ids', []) and any(
                    b['branch_id'] == tree['active_branch_id'] and target in b['current_version_ids']
                    for b in tree['branches']):
                add('focus_candidate', op='backtrack', target=target, params={'tree_operation': 'backtrack'},
                    summary='Backtrack only from explicit independent rejection, verified stagnation or new contradictory evidence')
        if kind not in DESIGN and not (plan_scope and kind == 'experiment_plan'):
            continue
        qual = item.get('eligibility', {})
        pending = next((p for p in view.get('technical_pending', []) if p.get('version_id') == target), None)
        parents = [d['version_id'] for d in item.get('dependencies', [])]
        add('inspect', op='version', target=target, summary='Inspect exact version '+item['artifact_id'])
        from .reopening import guarded, PROTOCOL as PLAN_REOPEN, RESEARCH_PROTOCOL
        guarded_plan = guarded(view, item)
        reopen = [b for b in view.get('plan_reopen_candidates',[]) if b.get('target_version')==target]
        params = {'reopen_contract': PLAN_REOPEN if kind == 'experiment_plan' else RESEARCH_PROTOCOL} if guarded_plan else None
        add('author_artifact', kind=kind, op='revise', target=target, parents=parents, params=params,
            summary='Revise '+item['artifact_id'], blocked=('qualified_plan_requires_new_basis',)
                if kind == 'experiment_plan' and guarded_plan and qual.get('qualification') == 'eligible' else ())
        if guarded_plan and qual.get('qualification')=='eligible' and reopen:
            add('author_artifact',kind=kind,op='reopen',target=target,parents=parents,params=params,
                summary='Reopen this qualified Plan only from a newly saved design finding, evidence or user change'
                    if kind == 'experiment_plan' else
                    'Reopen this qualified '+kind+' to revise its own scientific definition before rebuilding '
                    'dependent artifacts; bind new evidence, a downstream Review or an explicit user change')
        if (kind == 'idea' and not portfolio) or tree and kind in {'method', 'experiment_plan'}:
            add('author_artifact', kind=kind, op='fork', target=target, parents=parents, params={'fork': True}, summary='Preserve a mutually exclusive scientific alternative to '+item['artifact_id'])
            if not tree:
                add('focus_candidate', op='focus', target=target, params={},
                    summary='Choose this research route and record priority: '+item['artifact_id'])
        if (pending or not qual.get('review_bundle_id')) and (not plan_scope or kind == 'experiment_plan'):
            add('review_version', op='recover' if pending else 'review', target=target,
                params={'bundle_id': pending['bundle_id']} if pending and pending.get('bundle_id') else {}, summary='Recover original review' if pending else 'Request independent review')
        if kind == 'idea' and portfolio:
            if (portfolio.get('selection_ready') and target == portfolio.get('winner_version_id')
                    and target != selected):
                add('select_candidate', op='select', target=target,
                    params={'portfolio_id': portfolio['portfolio_id']},
                    summary='Select the deterministic trusted-frontier winner')
        elif kind == 'idea' and qual.get('qualification') == 'eligible' and target != selected:
            add('select_candidate', op='select', target=target, summary='Select qualified candidate '+item['artifact_id'])
        if kind == 'idea' and portfolio:
            idea_can_advance = (
                portfolio.get('selection_ready')
                and target == portfolio.get('winner_version_id')
                and target == selected
            )
        else:
            idea_can_advance = kind == 'idea' and (
                target == selected or tree and target in tree.get('active_version_ids', [])
            )
        if idea_can_advance or kind == 'method':
            child = {'idea': 'method', 'method': 'proposal'}[kind]
            if not any(a['kind'] == child and any(d['version_id'] == target for d in a.get('dependencies', [])) for a in versions):
                add('author_artifact', kind=child, op='create', parents=(target,), summary='Design '+child+' from this exact '+kind)
        if kind == 'experiment_plan' and plan_scope and mandate.get('preparation_plan_version_id'):
            add('implement_experiment', op='prepare', target=target, params={'preparation_protocol': 'experiment-preparation/v1'},
                summary='Autonomously prepare materials, environment, implementation and exact trial quote; never execute subjects',
                blocked=() if qual.get('qualification') == 'eligible' else ('plan_ineligible',))
            add('conclude', op='preparation_ready', target=target,
                summary='Deliver verified preparation bindings and quote, awaiting separate experiment authorization')
        elif kind == 'experiment_plan' and plan_scope:
            add('conclude', op='plan_delivered' if tree.get('completion_target') == 'plan_delivered' else 'plan_reviewed', target=target,
                summary='Deliver the eligible Plan and its single independent review without authorizing execution')
        if kind == 'proposal' and not plan_scope:
            if light:
                add('conclude', op='proposal_reviewed', target=target, summary='Deliver this Proposal and its three completed reviews; report design qualification separately')
            else:
                add('conclude', op='design_ready', target=target, summary='Conclude this exact design chain is ready')
        if kind == 'idea' and not plan_scope:
            add('conclude', op='direction_abandoned', target=target, params={'scope': {'level': 'candidate', 'artifact_id': item['artifact_id']}}, summary='Abandon candidate with evidence and reopening conditions')
            if not light:
                add('conclude', op='inconclusive', target=target, summary='Conclude uncertainty for this candidate within a stated scope')
    for window in ([] if plan_scope else view.get('strategy_windows', [])):
        add('conclude', op='direction_abandoned', params={'scope': {'level': 'route',
            'family_id': window['family_id'], 'strategy_window_id': window['window_id']}},
            summary='Abandon this research approach: '+str(window.get('strategy', {}).get('mechanism', '')))
    if selected:
        add('select_candidate', op='withdraw', params={'operation': 'withdraw'}, summary='Withdraw current selection at a safe boundary')
    add('conclude', op='inconclusive', summary='Conclude within a stated scope and preserve unresolved questions')
    add('request_user_input', op='request', summary='Ask for a necessary user decision or resource')
    if portfolio and not portfolio.get('selected_portfolio_valid') and not portfolio.get('portfolio_exhausted'):
        from .program_schedule import next_program_obligation
        obligation = next_program_obligation(view)
        if obligation:
            action, target = obligation['action'], obligation.get('target')
            direct_ready = any(
                offer.enabled and offer.action == action and offer.target_version == target
                for offer in offers
            )
            if direct_ready:
                def program_block(offer):
                    if offer.action == action and offer.target_version == target:
                        return offer
                    return offer.model_copy(update={
                        'enabled': False,
                        'blocking_reasons': tuple(dict.fromkeys([*offer.blocking_reasons,
                                                                 'program_obligation_' + action]))})
            else:
                from .search_obligations import source_revision
                if (action == 'review_version' and target and source_revision(view, target)
                        and any(o.enabled and o.action == 'author_artifact' and o.target_version == target for o in offers)):
                    def program_block(offer):
                        if offer.action == 'author_artifact' and offer.target_version == target:
                            return offer
                        return offer.model_copy(update={
                            'enabled': False,
                            'blocking_reasons': tuple(dict.fromkeys([*offer.blocking_reasons,
                                                                     'program_obligation_' + action]))})
                elif (action == 'review_version'
                        and any(o.enabled and o.action == 'seek_evidence'
                                and o.operation in {'atom_evidence_batch', 'atom_evidence'} for o in offers)):
                    def program_block(offer):
                        if offer.action == 'seek_evidence' and offer.operation in {'atom_evidence_batch', 'atom_evidence'}:
                            return offer
                        return offer.model_copy(update={
                            'enabled': False,
                            'blocking_reasons': tuple(dict.fromkeys([*offer.blocking_reasons,
                                                                     'program_obligation_' + action]))})
                else:
                    evidence_actions = {'organize_evidence', 'seek_evidence', 'admit_evidence', 'assess_evidence'}
                    has_evidence_work = any(o.enabled and o.action in evidence_actions for o in offers)
                    allowed = evidence_actions if has_evidence_work else (
                        evidence_actions | {'inspect', 'request_user_input', 'conclude'}
                    )
                    def program_block(offer):
                        if offer.action in allowed and (target is None or not offer.target_version
                                                        or offer.target_version == target):
                            return offer
                        return offer.model_copy(update={
                            'enabled': False,
                            'blocking_reasons': tuple(dict.fromkeys([*offer.blocking_reasons,
                                                                     'program_obligation_' + action]))})
            offers = [program_block(offer) for offer in offers]
        offers = [offer for offer in offers
                  if offer.action != 'focus_candidate'
                  and not (offer.action == 'inspect' and (offer.parameters or {}).get('collection'))]
    if comparison and not selected:
        from .program_schedule import next_program_obligation
        obligation = next_program_obligation(view)
        if obligation and obligation.get('action') == 'seek_evidence' and obligation.get('operation') == 'novelty_search':
            novelty_ready = any(
                o.enabled and o.action == 'seek_evidence' and o.operation == 'novelty_search'
                and (o.parameters or {}).get('novelty_version_id') == obligation.get('target')
                for o in offers
            )
            if novelty_ready:
                def novelty_block(offer):
                    if (offer.action == 'seek_evidence' and offer.operation == 'novelty_search'
                            and (offer.parameters or {}).get('novelty_version_id') == obligation.get('target')):
                        return offer
                    if offer.action in {'inspect', 'admit_evidence'}:
                        return offer
                    return offer.model_copy(update={'enabled': False, 'blocking_reasons': tuple(dict.fromkeys([
                        *offer.blocking_reasons, 'program_obligation_novelty_search']))})
                offers = [novelty_block(offer) for offer in offers]
        elif obligation:
            def comparison_block(offer):
                # Evidence admission and technical recovery retain their existing authority.
                auxiliary = offer.action in {'inspect', 'seek_evidence', 'admit_evidence', 'assess_evidence', 'organize_evidence', 'request_user_input'}
                desired = offer.action == obligation['action'] and offer.target_version == obligation.get('target')
                if desired and offer.action == 'author_artifact':
                    desired = offer.artifact_kind == 'idea' and offer.operation in {'create', 'revise'}
                if desired and offer.action == 'conclude':
                    desired = offer.operation == 'inconclusive'
                if desired and offer.action == 'focus_candidate':
                    desired = offer.operation == 'activate_path'
                if auxiliary and offer.action == 'request_user_input' and not comparison.get('exhausted'):
                    return offer
                if desired or auxiliary:
                    return offer
                return offer.model_copy(update={'enabled': False, 'blocking_reasons': tuple(dict.fromkeys([
                    *offer.blocking_reasons, 'program_obligation_' + obligation['action']]))})
            offers = [comparison_block(offer) for offer in offers]
    if grounded_oversight:
        has_pagination = any(
            isinstance(page, dict)
            and (page.get('next_cursor') is not None or page.get('previous_cursor') is not None)
            for page in (view.get('pagination') or {}).values()
        )
        has_progression = any(
            offer.enabled and (
                offer.action in {'author_artifact', 'review_version', 'compare_candidates', 'select_candidate'}
                or (offer.action == 'conclude' and offer.operation in {
                    'design_ready', 'proposal_reviewed', 'plan_reviewed', 'plan_delivered', 'preparation_ready',
                })
            )
            for offer in offers
        )
        if has_progression and not has_pagination:
            offers = [offer for offer in offers if offer.action != 'inspect']
    return offers


def _bound_source_admission_work(view, offer):
    """Under scoped atom search, stale search hits without open obligations do not count as progress."""
    params = offer.parameters
    if not any(params.get(key) for key in ('hit_id', 'document_sha256', 'paper_id')):
        return False
    if params.get('document_sha256'):
        return True
    obligations = view.get('search_obligations') or {}
    scoped = view.get('research_scope') is not None or obligations.get('protocol') == 'idea-first-evidence/v3'
    if not scoped:
        return True
    core = view.get('topic_core') or {}
    if core.get('protocol') == 'topic-core-first-atom/v2' and not core.get('usable_for_idea'):
        return True
    if obligations.get('status') not in {None, 'ready', 'not_required'}:
        return True
    from .observation_projection import _need_closed
    return any(not _need_closed(need) for need in view.get('atom_evidence_needs', []))


def independent_output_work(view):
    """Concrete unblocked work; a generic search/inspect menu is not progress."""
    from .supervision import mandatory_failure
    if mandatory_failure(view):
        return False
    if view.get('preparation_task_runtime')=='preparation-task/v2' and any(t.get('wait_reason') in {'technical','unknown'} for t in view.get('preparation_tasks',[]) if t.get('effective_state')!='superseded'):
        return False
    if view.get('preparation_task_runtime')=='preparation-task/v2' and any(p.get('status')=='blocked' and p.get('decision',{}).get('action')=='implement_experiment' for p in view.get('output_pending',[])):
        return any(t.get('wait_reason')=='design' for t in view.get('preparation_tasks',[]))
    versions = {item['version_id']: item for item in view.get('research', {}).get('artifacts', [])}
    pending_scope = {identity for pending in view.get('output_pending', []) if pending.get('status') == 'blocked'
                     for identity in [pending['decision'].get('target_version'),
                                      *pending['decision'].get('parent_versions', [])] if identity}
    for offer in offers_from_view(view):
        if not offer.enabled:
            continue
        if offer.action == 'organize_evidence' and offer.operation in {'core_draft', 'core_review', 'core_exploration', 'process_core_sources'}:
            return True
        if offer.action == 'seek_evidence' and offer.operation in {'atom_evidence', 'atom_evidence_batch', 'novelty_search'}:
            return True
        from .action_contract import action_spec
        spec = action_spec(offer.action)
        if (spec.bound_work or spec.output_kind in {'artifact', 'review'}) and (offer.target_version or offer.parent_versions):
            return True
        if (offer.action == 'author_artifact' and offer.artifact_kind == 'idea'
                and view.get('search_obligations', {}).get('protocol') == 'idea-first-evidence/v3'):
            return True
        if offer.action == 'admit_evidence' and _bound_source_admission_work(view, offer):
            return True
        from .research_tree import TERMINAL_TARGETS
        if offer.action == 'conclude' and offer.operation in {'design_ready', 'proposal_reviewed', *TERMINAL_TARGETS} and offer.target_version:
            chain, remaining = set(), [offer.target_version]
            while remaining:
                identity = remaining.pop()
                if identity not in chain:
                    chain.add(identity)
                    remaining.extend(item['version_id'] for item in versions.get(identity, {}).get('dependencies', []))
            if not chain & pending_scope:
                return True
    return False


def compile_selection(offer, selection):
    offer = PolicyOffer.model_validate(offer) if isinstance(offer, dict) else offer
    selection = OfferSelection.model_validate(selection) if isinstance(selection, dict) else selection
    if selection.offer_id != offer.offer_id or not offer.enabled:
        raise FrameworkError('invalid_offer', 'Selected action is unavailable in this frozen observation')
    from .action_contract import validate_task, fail
    task = validate_task(selection.research_task, action=offer.action, operation=offer.operation,
                         kind=offer.artifact_kind, target=offer.target_version,
                         catalog=offer.catalog, input_contract=offer.input_contract_version,
                         disposition_contract=offer.disposition_contract, frozen_schema=offer.task_schema)
    def refs(names, allowed):
        result = []
        for name in names:
            item = offer.catalog.get(name)
            if item is None or item['kind'] not in allowed:
                fail('invalid_policy_selection', 'Unknown or mistyped reference: '+str(name),
                     field_path='research_task.reference', expected=sorted(alias for alias, entry in offer.catalog.items() if entry['kind'] in allowed),
                     actual=name, correctable=True, allowed_changes=('task_fields_within_original_offer',))
            if item['id'] not in result:
                result.append(item['id'])
        return tuple(result)
    problems = refs(task.get('problem_refs', []), {'problem'})
    basis = refs(task.get('evidence_refs', []), {'evidence', 'version', 'source', 'outcome'} if offer.action == 'conclude' else {'evidence'})
    params = dict(offer.parameters)
    def task_binding(path, expected, actual, message):
        fail('invalid_policy_selection',message,field_path='research_task.'+path,
             expected=expected,actual=actual,correctable=True,
             allowed_changes=('task_fields_within_original_offer',))
    def search_task(parameters, bounds, prefix=''):
        from .search_contract import validate
        try:
            validate(parameters,bounds)
        except FrameworkError:
            queries=parameters.get('queries')
            if (not isinstance(queries,(list,tuple)) or not queries or
                    not all(isinstance(q,str) and q.strip() for q in queries) or
                    len(queries)>bounds['max_queries']):
                task_binding(prefix+'queries',{'min_items':1,'max_items':bounds['max_queries'],
                    'items':'nonempty query strings'},queries,'Queries must fit the original search bounds')
            task_binding(prefix+'max_results',{'minimum':1,'maximum':bounds['max_results_per_query']},
                parameters.get('max_results'),'Result count must fit the original search bounds')
    if offer.action == 'author_artifact' and params.get('author_basis', {}).get('protocol') == 'author-basis/v1':
        readiness = params['author_basis']
        recovery = params.get('source_recovery')
        allowed_refs = (set(recovery['searched_evidence_ids'])
                        if recovery else set(readiness['ready_evidence_ids']))
        if (not recovery and readiness['blocking_reasons']) or not set(basis) <= allowed_refs:
            raise FrameworkError('invalid_policy_selection', 'Select only references whose source-atom search obligations are ready')
    prior_handoff = params.get('prior_evidence_handoff')
    if (offer.action == 'author_artifact' and prior_handoff and offer.artifact_kind != 'idea'
            and not params.get('reopen_contract') and not params.get('source_recovery')):
        supplied = set(prior_handoff.get('supplied_evidence_ids', ()))
        new_ids = set(prior_handoff.get('new_evidence_ids', ()))
        if new_ids and set(basis) <= supplied:
            new_aliases = sorted(alias for alias, entry in offer.catalog.items()
                                 if entry.get('kind') == 'evidence' and entry.get('id') in new_ids)
            old_aliases = sorted(alias for alias, entry in offer.catalog.items()
                                 if entry.get('kind') == 'evidence' and entry.get('id') in supplied)
            task_binding('evidence_refs',
                         {'include_at_least_one_new_evidence_ref_from': new_aliases, 'already_supplied_refs': old_aliases},
                         list(task.get('evidence_refs', ())),
                         'This version already returned evidence_needed with the supplied evidence refs; include at least one newly admitted evidence ref so the author receives new material')
    supp_ids = set(params.get('supplementary_evidence_ids') or ())
    if (offer.action == 'author_artifact' and supp_ids and offer.artifact_kind in {'method', 'proposal'}
            and not params.get('reopen_contract') and not params.get('source_recovery')):
        supp_aliases = sorted(alias for alias, entry in offer.catalog.items()
                              if entry.get('kind') == 'evidence' and entry.get('id') in supp_ids)
        if supp_aliases and not (set(basis) & supp_ids):
            task_binding('evidence_refs',
                         {'include_at_least_one_nearest_work_evidence_ref_from': supp_aliases},
                         list(task.get('evidence_refs', ())),
                         'Ground Method/Proposal mechanism contrast in at least one admitted supplementary literature evidence ref alongside foundational evidence')
    if offer.action == 'seek_evidence':
        if offer.operation == 'atom_evidence_batch':
            from .atom_evidence import make_target
            from .search_contract import limits as search_limits
            targets = {item['atom_id']: item for item in params.get('targets', [])}
            members = []
            seen = set()
            for index,item in enumerate(task['members']):
                field='members.'+str(index)+'.'
                reference = offer.catalog.get(item['target_ref'])
                if reference is None or reference.get('kind') != 'evidence':
                    task_binding(field+'target_ref',sorted(k for k,v in offer.catalog.items()
                        if v.get('kind')=='evidence' and v['id'] in targets),item['target_ref'],
                        'Batch target must use an evidence reference from the exact Offer')
                identity = reference['id']
                configured = targets.get(identity)
                if configured is None or identity in seen:
                    task_binding(field+'target_ref',sorted(k for k,v in offer.catalog.items()
                        if v.get('kind')=='evidence' and v['id'] in targets and v['id'] not in seen),
                        item['target_ref'],'Batch members must name distinct offered core targets')
                seen.add(identity)
                allowed = list(configured.get('available_needs', []))
                existing = {value['target']['requested_need']: value['target']
                            for value in configured.get('existing_needs', [])}
                allowed.extend(value['target']['requested_need'] for value in configured.get('existing_needs', []))
                allowed = list(dict.fromkeys(allowed))
                if item['requested_need'] not in allowed:
                    task_binding(field+'requested_need',allowed,item['requested_need'],
                        'Batch member uses a need unavailable for its exact target')
                target = existing.get(item['requested_need'])
                if target is not None:
                    if item.get('search_scope') is not None and target['search_scope'] != item['search_scope']:
                        task_binding(field+'search_scope',target['search_scope'],item['search_scope'],
                            'Continue the original frozen need and scope')
                else:
                    if not item.get('search_scope'):
                        task_binding(field+'search_scope','new need scope',None,'A new need requires its search scope')
                    target = make_target(configured['atom_binding'], item['requested_need'],
                        item['search_scope'], configured['atom_evidence_limits'])
                checks = {'queries': item['queries'], 'max_results': item['max_results']}
                contract = configured.get('query_contract')
                if contract:
                    from .research_scope import require_queries
                    require_queries(item['queries'], contract, field_path='research_task.'+field+'queries')
                search_task(checks, contract or search_limits(params),field)
                members.append({'evidence_target': target, 'queries': item['queries'],
                                'max_results': item['max_results']})
            params.pop('targets', None)
            contracts = [value['query_contract'] for value in targets.values() if value.get('query_contract')]
            if contracts and sum(len(item['queries']) for item in members) > min(c['stage_remaining'] for c in contracts):
                task_binding('members', {'max_total_queries': min(c['stage_remaining'] for c in contracts)},
                             sum(len(item['queries']) for item in members), 'Batch members share the remaining stage allowance')
            params['members'] = members
        else:
            params.update(queries=task['queries'], max_results=task['max_results'])
        if offer.operation == 'atom_evidence':
            from .atom_evidence import make_target
            if params.get('evidence_target'):
                for key in ('requested_need','search_scope'):
                    if task.get(key) is not None and task[key]!=params['evidence_target'][key]:
                        task_binding(key,params['evidence_target'][key],task[key],
                            'Continue the original frozen need and scope')
            else:
                if not task.get('search_scope'):
                    task_binding('search_scope','new need scope',None,'A new need requires its search scope')
                if task['requested_need'] not in params['available_needs']:
                    task_binding('requested_need',params['available_needs'],task['requested_need'],
                        'Use a need available within this original Offer')
                params.pop('available_needs')
                params['evidence_target'] = make_target(params.pop('atom_binding'), task['requested_need'],
                    task['search_scope'], params.pop('atom_evidence_limits'))
        if offer.operation != 'atom_evidence_batch':
            from .search_contract import limits
            search_task(params, params.get('query_contract') or limits(params))
    if offer.action == 'author_artifact':
        motivation = task.get('motivation')
        repairs = params.get('source_recovery', {}).get('dependency_repairs', [])
        if offer.artifact_kind == 'idea' and any(p['owner_kind'] == 'gap' for p in repairs) and not motivation:
            task_binding('motivation', 'An explicit revised motivation and evidence basis', motivation,
                         'The blocked source is inherited from the motivation; editing the child prose cannot repair it')
        if offer.artifact_kind == 'idea' and not offer.target_version and not motivation:
            raise FrameworkError('invalid_policy_selection', 'An initial candidate needs a scientific motivation')
        if motivation:
            params['motivation'] = {'claim': motivation['claim'], 'reason': motivation['reason'], 'rq_ids': list(refs(motivation['rq_refs'], {'rq'}))}
        if task.get('reopen_reason'):
            params['reopen_reason'] = task['reopen_reason']
        if offer.artifact_kind == 'experiment_plan':
            rqs = list(refs(task['target_rq_refs'], {'rq'}))
            if len(rqs) != len(task['target_rq_refs']) or not set(rqs) <= set(params.get('allowed_target_rq_ids', [])):
                raise FrameworkError('invalid_policy_selection', 'Plan questions must be distinct references covered by its exact Proposal')
            params['target_rq_ids'] = rqs
        if offer.operation=='reopen':
            trigger=task['reopen_basis']
            params['reopen_basis']={**trigger,'trigger_ref':refs([trigger['trigger_ref']],{'design_trigger'})[0]}
            params['reopen_source_sha256']=offer.catalog[trigger['trigger_ref']]['source_sha256']
            if trigger['trigger_kind']=='new_evidence':
                basis=tuple(dict.fromkeys([*basis,params['reopen_basis']['trigger_ref']]))
    if offer.action in {'review_portfolio', 'compare_candidates'}:
        candidate_ids = list(refs(task.get('candidate_refs', []), {'version'}))
        if len(candidate_ids) != len(set(candidate_ids)) or set(candidate_ids) != set(offer.parent_versions):
            raise FrameworkError(
                'invalid_policy_selection',
                'Candidate comparison must cover exactly the frozen Idea candidate set',
            )
        params['candidate_version_ids'] = list(offer.parent_versions)
    if offer.action == 'select_candidate' and offer.operation != 'withdraw':
        comparison = list(task['comparison'])
        concise = offer.input_contract_version == INPUT_CONTRACT
        eligible = {item['id'] for item in offer.catalog.values()
                    if item.get('kind') == 'version' and item.get('artifact_kind') == 'idea'
                    and item.get('qualification') == 'eligible'}
        single = eligible == {offer.target_version}
        if concise and not comparison:
            if not single:
                raise FrameworkError('invalid_policy_selection', 'Multiple eligible candidates need explicit comparison references and reasons')
            alias = next(key for key, item in offer.catalog.items() if item['id'] == offer.target_version)
            comparison = [{'candidate_ref': alias, 'reason': selection.reason, 'criteria': []}]
            params['comparison_scope'] = 'single_eligible_candidate'
        for item in comparison:
            entry = offer.catalog.get(item['candidate_ref']) or {}
            if entry.get('artifact_kind') != 'idea':
                raise FrameworkError('invalid_policy_selection', 'Comparison requires actual current Idea candidates')
            if concise and not item.get('reason'):
                if single and len(comparison) == 1 and entry['id'] == offer.target_version:
                    item['reason'] = selection.reason
                else:
                    raise FrameworkError('invalid_policy_selection', 'Each explicitly compared candidate needs its own reason')
        params['comparison'] = [{'version_id': refs([c['candidate_ref']], {'version'})[0], 'reason': c['reason'],
            'criteria': [{**entry, 'evidence_refs': list(refs(entry['evidence_refs'], {'evidence'}))} for entry in c['criteria']],
            **({key: c[key] for key in ('uncertainty', 'limitations', 'notes') if c.get(key)} if concise else {})}
            for c in comparison]
        params['uncertainty'] = task['uncertainty']
        if concise:
            params.update({key: task[key] for key in ('limitations', 'notes') if task.get(key)})
        compared = [c['version_id'] for c in params['comparison']]
        if len(set(compared)) != len(compared) or offer.target_version not in compared:
            raise FrameworkError('invalid_policy_selection', 'Comparison must include the selected candidate once and no duplicates')
        if task.get('portfolio_id'):
            params['portfolio_id'] = task['portfolio_id']
    if offer.action == 'conclude':
        from .science_models import conclusion_field_errors
        errors = conclusion_field_errors(offer.operation, task.get('scope'), task.get('alternatives'))
        if errors:
            raise FrameworkError('invalid_policy_selection', '; '.join(errors))
        if isinstance(task['scope'], dict) and set(task['scope']) & {'family_id', 'artifact_id', 'version_id', 'strategy_window_id', 'route'}:
            task_binding('scope',{'omit_fields':sorted(set(task['scope']) & {'family_id','artifact_id','version_id','strategy_window_id','route'})},
                task['scope'],'Conclusion identity and route are supplied by the original Offer; omit them from the task')
        params.update({k: v for k, v in task.items() if k != 'evidence_refs'})
        if offer.parameters.get('scope'):
            params['scope'] = {**(task['scope'] if isinstance(task['scope'], dict) else {'description': task['scope']}), **offer.parameters['scope']}
        params['status'] = offer.operation
        dispositions = []
        for item in task.get('search_dispositions', []):
            if 'search_refs' in item:
                expanded = []
                for alias in item['search_refs']:
                    entry = offer.catalog[alias]
                    expanded.extend(entry['member_refs'] if entry['kind'] == 'search_group' else [alias])
                binding = {'search_job_ids': list(refs(list(dict.fromkeys(expanded)), {'search'}))}
            else:
                binding = {'search_job_id': refs([item['search_ref']], {'search'})[0]}
            dispositions.append({**binding, 'outcome': item['outcome'], 'reason': item['reason'],
                                 'source_ids': list(refs(item['source_refs'], {'source'}))})
        params['search_dispositions'] = dispositions
        if offer.disposition_contract and 'search_disposition_inputs' in params:
            from .search_dispositions import report_errors
            errors = report_errors(dispositions, params['search_disposition_inputs'])
            if errors:
                from .action_contract import fail
                aliases = {entry['id']: alias for alias, entry in offer.catalog.items() if entry['kind'] == 'search'}
                errors = [{**{k: v for k, v in error.items() if k != 'missing_search_job_ids'},
                    **({'missing_search_refs': [aliases[identity] for identity in error['missing_search_job_ids']]}
                       if 'missing_search_job_ids' in error else {})} for error in errors]
                fail('invalid_policy_selection', 'Search disposition coverage or returned-source binding is incomplete',
                     field_path='research_task.search_dispositions', expected={'coverage_errors': errors},
                     actual=task['search_dispositions'], correctable=True,
                     allowed_changes=('report_dispositions_within_frozen_queries',))
    if offer.action == 'request_user_input':
        params.update(task)
    if offer.action == 'focus_candidate' and params.get('tree_operation'):
        if params['tree_operation'] == 'backtrack':
            params['scientific_basis'] = {'kind': task['basis_kind'], 'reference': task['basis_ref']}
        else:
            params['priority_version_ids'] = list(refs(task.get('candidate_refs', []), {'version'}))
    strategy = {'kind': 'scientific_revision' if offer.action in {'author_artifact', 'review_version'} else offer.action,
                'mechanism': task.get('approach') or task.get('purpose') or selection.reason}
    if offer.scientific_route:
        params['review_focus'] = {**task, 'problem_ids': list(problems)}
        strategy = offer.scientific_route['strategy']
        problems = tuple(offer.scientific_route['problem_ids'])
    return PolicyDecision(action=offer.action, artifact_kind=offer.artifact_kind,
        target=offer.target_version or params.get('identity') or params.get('hit_id') or params.get('document_sha256') or params.get('paper_id'),
        target_version=offer.target_version, expected_head=offer.expected_head, parent_versions=offer.parent_versions,
        family_id=offer.family_id, contract_version=offer.contract_version, mandate_version=offer.mandate_version,
        observation_id=offer.observation_id, expected_selection_revision=offer.expected_selection_revision,
        expected_active_path_revision=offer.expected_active_path_revision,
        transition=offer.transition, budget_microusd=offer.budget_microusd, parameters=params,
        reason=selection.reason, proposed_change=task.get('change', task.get('purpose', selection.reason)),
        expected_information_or_resolution=task.get('expected_information') or task.get('purpose') or selection.reason,
        strategy=strategy,
        problem_ids=problems, evidence_refs=basis, command_protocol=PROTOCOL,
        action_contract_version=ACTION_CONTRACT if offer.input_contract_version in SCOPED_INPUT_CONTRACTS else None,
        input_contract_version=INPUT_CONTRACT if offer.input_contract_version == INPUT_CONTRACT else None,
        review_policy_version=offer.review_policy_version)


def offer_to_decision(offer, selection=None):
    if selection is None:
        raise FrameworkError('scientific_task_required', 'A bound action alone is not a scientific instruction')
    return compile_selection(offer, selection)


def legal_action_projection(view):
    offers = offers_from_view(view)
    return [{'action': action, 'enabled': any(o.enabled for o in offers if o.action == action),
             'blocking_reasons': sorted({r for o in offers if o.action == action for r in o.blocking_reasons})}
            for action in sorted({o.action for o in offers})]
