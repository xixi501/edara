"""Source-derived memory permissions and text pointers for native research."""
from __future__ import annotations

from .store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate
from .task_state import read_task_root
from .plan_state import read_plan

RESEARCH_ROLES = ('policy', 'proposer')
SOURCE_ROLES = ('policy', 'proposer', 'scientific_reviewer')
NEUTRAL_SCHEMAS = {
    'edara.research-topic-input/v1', 'edara.source-chunk-index/v1', 'edara.technical-atom-set/v1', 'edara.technical-atom-set/v2', 'edara.technical-atom-set/v3',
    'edara.evidence-statement/v1', 'edara.paper-candidate/v2',
    'edara.proposal-evidence-view/v2', 'edara.problem-anchor/v1', 'edara.hypothesis-candidate/v1',
    'edara.method-design/v1', 'edara.minimum-experiment-plan/v1', 'edara.minimum-experiment-plan/v2',
    'edara.diagnostic-execution-card/v2',
}
TEXT_FIELDS = frozenset({'source_text', 'text', 'topic', 'intent', 'title', 'abstract', 'statement',
    'exact_quote', 'claim', 'description', 'mechanism', 'definition', 'reason_code', 'limitation',
    'limitations', 'assumptions', 'boundary_conditions', 'mathematical_formulation', 'purpose',
    'hypothesis', 'rationale', 'question', 'expected_outcome', 'falsification_criterion', 'problem',
    'condition', 'cross_domain_hooks', 'design_rationale', 'detail_spec', 'expected_effect',
    'limitation_notes', 'priority_rationale', 'source_clause', 'technical_keyword', 'relation',
    'research_question', 'source_statement', 'source_quote', 'falsification_rule', 'observable_prediction',
    'scope', 'intervention', 'formalism', 'success_rule', 'failure_interpretation', 'rival_explanation',
    'procedure', 'aggregation', 'interpretation', 'contents', 'identity', 'basis', 'amount',
    'inconclusive_interpretation'})


def text_fields(value, prefix='', parent=''):
    if isinstance(value, dict):
        for key,item in sorted(value.items()):
            if key == 'source_quote' and item == value.get('source_clause'):
                continue  # TechnicalAtom's exact duplicate source alias; retain its authoritative clause pointer.
            escaped=key.replace('~','~0').replace('/','~1')
            yield from text_fields(item,prefix+'/'+escaped,key)
    elif isinstance(value,list):
        for index,item in enumerate(value):
            yield from text_fields(item,prefix+'/'+str(index),parent)
    elif isinstance(value,str) and value.strip() and parent in TEXT_FIELDS:
        yield prefix,value


def material_catalog(view):
    """One fixed-view projection; no workspace path or global history cache."""
    catalog={}
    for _,ref in view.references('inputs'):
        catalog[ref.sha256]=(ref,'active',SOURCE_ROLES)
    plan=read_plan(view)
    if plan is None:
        return catalog
    nodes={n['node_id']:n for n in plan['nodes']}
    owners={}
    for _,ref in view.references('executions'):
        execution=view.read_object(ref)
        prepared=view.read_object(ObjectRef.parse(execution['prepared_ref']))
        node=nodes[prepared['invocation']['plan_node_id']]
        status='active' if node['state']=='verified' else 'superseded' if node['state']=='superseded' else 'invalidated'
        for sha in execution['skill_result']['output_artifact_sha256']:
            owners.setdefault(sha,set()).add(status)
    for _,ref in view.references('research_artifacts'):
        if ref.kind != 'research_artifact':
            continue
        statuses=owners.get(ref.sha256)
        if not statuses:
            continue
        source=view.read_object(ref)
        # Raw model deliveries and evaluators are deliberately not sources.
        if not list(text_fields(source)):
            continue
        status='active' if 'active' in statuses else 'superseded' if statuses=={'superseded'} else 'invalidated'
        roles=SOURCE_ROLES if ref.object_schema in NEUTRAL_SCHEMAS else RESEARCH_ROLES
        catalog[ref.sha256]=(ref,status,roles)
    checkpoint_ref = view.reference('research_checkpoints', 'current')
    if checkpoint_ref is not None:
        checkpoint = view.read_object(checkpoint_ref)
        for item in checkpoint.get('artifacts', []):
            if not isinstance(item, dict) or not isinstance(item.get('sha256'), str):
                continue
            ref = view.reference('research_artifacts', item['sha256'])
            if ref is not None and ref.kind == 'research_artifact':
                catalog[ref.sha256] = (ref, 'active', SOURCE_ROLES)
    for collection in ('action_attempts','pivot_cases'):
        for _,ref in view.references(collection):
            catalog[ref.sha256]=(ref,'active',RESEARCH_ROLES)
    return catalog


def native_source_text(view,item,*,catalog=None):
    catalog=material_catalog(view) if catalog is None else catalog
    ref=ObjectRef.parse(item['source_ref'])
    access=catalog.get(ref.sha256)
    if access is None or access[0]!=ref:
        raise StateStoreError('Memory source has no committed research producer in this run.')
    _,status,roles=access
    if (item['research_scope']!=read_task_root(view)['task_id'] or not set(item['roles'])<=set(roles)
            or item['status']!=status):
        raise StateStoreError('Memory permissions or validity differ from current research dependencies.')
    source=view.read_object(ref)
    fields=dict(text_fields(source))
    if item['text_field'] not in fields:
        raise StateStoreError('Memory pointer is not an allowed research text field.')
    text=fields[item['text_field']]
    if item['end']>len(text):
        raise StateStoreError('Memory source span is unavailable.')
    return text[item['start']:item['end']]


def synchronize_memory(store,*,chunk_spans):
    from .research_memory import build_memory_item
    view=store.view();scope=read_task_root(view)['task_id'];catalog=material_catalog(view)
    desired={}
    for ref,status,roles in catalog.values():
        source=view.read_object(ref)
        for pointer,text in text_fields(source):
            for start,end in chunk_spans(text):
                item=build_memory_item(source_ref=ref,text_field=pointer,source_text=text,start=start,end=end,
                    roles=roles,research_scope=scope,status=status)
                desired[item['memory_id']]=item
    # Explicit relations come only from canonical active Evidence, never an
    # embedding, summary or inferred temporal replacement.
    from .evidence_state import read_evidence
    by_source={}
    for key,item in desired.items():
        by_source.setdefault(item['source_ref']['sha256'],[]).append(key)
    for evidence in read_evidence(view):
        relation=view.read_object(ObjectRef.parse(evidence['artifact']))['relation']
        sources=by_source.get(evidence['bindings']['statement']['sha256'],[])
        atom_ref=ObjectRef.parse(evidence['bindings']['atom_set'])
        atoms=view.read_object(atom_ref)['atoms']
        index=next(i for i,a in enumerate(atoms) if a['atom_id']==evidence['target_atom_id'])
        targets=[key for key in by_source.get(atom_ref.sha256,[]) if desired[key]['text_field'].startswith('/atoms/'+str(index)+'/')]
        for source in sources:
            rows=desired[source]['relations']
            for target in targets:
                edge={'target_id':target,'relation':relation}
                if edge not in rows: rows.append(edge)
            rows.sort(key=lambda e:(e['target_id'],e['relation']))
    for key,ref in view.references('memories'):
        if key not in desired:
            old=view.read_object(ref)
            # A source remains recorded; chunks created with the frozen
            # splitter cannot disappear during ordinary synchronization.
            if old['status']=='active':
                desired[key]=old|{'status':'invalidated'}
    updates=[]
    for key,item in sorted(desired.items()):
        if view.get('memories',key)!=item:
            updates.append(StateUpdate('memories',key,store.put_object('research_memory',item)))
    if updates:
        store.commit(view.state_ref,CommitBatch(tuple(updates),reason='research_memory_synchronized'))
    return len(updates)


def validate_native_memory_transition(view,batch):
    updates=[u for u in batch.updates if u.collection=='memories']
    if not updates:return
    catalog=material_catalog(view)
    from .evidence_state import read_evidence
    evidence=read_evidence(view)
    items={key:view.read_object(ref) for key,ref in view.references('memories')}
    items.update({u.key:view.read_object(u.value) for u in updates})
    for update in updates:
        item=view.read_object(update.value)
        native_source_text(view,item,catalog=catalog)
        if not item['text_field'].startswith('/'):
            raise StateStoreError('Native memory cannot use caller-defined visibility labels.')
        expected=set()
        for record in evidence:
            if record['bindings']['statement']['sha256'] != item['source_ref']['sha256']:
                continue
            atom_ref=ObjectRef.parse(record['bindings']['atom_set'])
            atoms=view.read_object(atom_ref)['atoms']
            index=next(i for i,a in enumerate(atoms) if a['atom_id']==record['target_atom_id'])
            relation=view.read_object(ObjectRef.parse(record['artifact']))['relation']
            expected.update((key,relation) for key,target in items.items()
                if target['source_ref']==atom_ref.as_dict() and target['status']=='active'
                and target['text_field'].startswith('/atoms/'+str(index)+'/'))
        if {(edge['target_id'],edge['relation']) for edge in item['relations']} != expected:
            raise StateStoreError('Memory relationships differ from the canonical Evidence bindings.')
