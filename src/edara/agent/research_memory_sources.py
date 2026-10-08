"""Source-derived memory permissions and text pointers for native research."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .store_v2 import ObjectRef, StateStoreError
from .task_state import read_task_root
from .plan_state import read_plan
from .store_v2 import StateRef, canonical_bytes

RESEARCH_ROLES = ('policy', 'proposer')
SOURCE_ROLES = ('policy', 'proposer', 'scientific_reviewer')
NEUTRAL_SCHEMAS = {
    'edara.research-topic-input/v1', 'edara.source-chunk-index/v1', 'edara.technical-atom-set/v1', 'edara.technical-atom-set/v2', 'edara.technical-atom-set/v3',
    'edara.evidence-statement/v1', 'edara.paper-candidate/v2',
    'edara.proposal-evidence-view/v2', 'edara.problem-anchor/v1', 'edara.hypothesis-candidate/v1',
    'edara.method-design/v1', 'edara.method-design/v2', 'edara.method-design/v3', 'edara.minimum-experiment-plan/v1', 'edara.minimum-experiment-plan/v2', 'edara.minimum-experiment-plan/v3',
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
        # Eligibility follows the producing execution. Actual fragments are
        # checked against text_fields when indexed or admitted to a request.
        status='active' if 'active' in statuses else 'superseded' if statuses=={'superseded'} else 'invalidated'
        roles=SOURCE_ROLES if ref.object_schema in NEUTRAL_SCHEMAS else RESEARCH_ROLES
        catalog[ref.sha256]=(ref,status,roles)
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


class DerivedMemorySources:
    """Rebuildable local source/chunk index; never commits research history."""

    collections = ('inputs', 'research_artifacts', 'executions', 'plan', 'plan_nodes', 'evidence',
                   'action_attempts', 'pivot_cases')

    def __init__(self, path=None):
        if path is not None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(':memory:' if path is None else path)
        version = self.connection.execute('PRAGMA user_version').fetchone()[0]
        existing = self.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
        if version != 1 and (version != 0 or existing is not None):
            self.connection.close()
            raise StateStoreError('Research index format differs; run research rebuild-index.')
        self.connection.executescript('''
            CREATE TABLE IF NOT EXISTS source_state (singleton INTEGER PRIMARY KEY, payload BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS sources (sha TEXT PRIMARY KEY, ref BLOB NOT NULL,
                origin TEXT NOT NULL, status TEXT NOT NULL, roles BLOB NOT NULL, indexed INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS owners (execution TEXT NOT NULL, node TEXT NOT NULL, sha TEXT NOT NULL,
                PRIMARY KEY(execution, sha));
            CREATE INDEX IF NOT EXISTS owner_source ON owners(sha);
            CREATE INDEX IF NOT EXISTS owner_node ON owners(node);
            CREATE TABLE IF NOT EXISTS chunks (memory_id TEXT PRIMARY KEY, source_sha TEXT NOT NULL,
                payload BLOB NOT NULL, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS chunk_source ON chunks(source_sha);
            CREATE VIRTUAL TABLE IF NOT EXISTS fragments USING fts5(memory_id UNINDEXED, terms);
            CREATE TABLE IF NOT EXISTS embeddings (encoder TEXT NOT NULL, text_sha TEXT NOT NULL,
                vector BLOB NOT NULL, PRIMARY KEY(encoder, text_sha));
            CREATE TABLE IF NOT EXISTS evidence_links (evidence_id TEXT PRIMARY KEY, payload BLOB NOT NULL);
            PRAGMA user_version=1;
        ''')

    def close(self):
        self.connection.close()

    @property
    def state_ref(self):
        row = self.connection.execute('SELECT payload FROM source_state WHERE singleton=1').fetchone()
        return None if row is None else StateRef.parse(json.loads(row[0]))

    def synchronize(self, view, *, chunk_spans):
        from .research_memory import build_memory_item, lexical_terms
        previous = self.state_ref
        if previous == view.state_ref:
            return 0
        if previous is not None and (previous.run_id != view.state_ref.run_id
                                     or previous.sequence > view.state_ref.sequence):
            raise StateStoreError('Historical retrieval requires a separate temporary index.')
        changes = ([(collection, key) for collection in self.collections for key, _ in view.references(collection)]
                   if previous is None else view.changed_keys(previous, self.collections))
        scope = read_task_root(view)['task_id']
        count = 0
        with self.connection:
            dirty = set()
            changed_nodes = {key for collection, key in changes if collection == 'plan_nodes'}
            for collection, key in changes:
                ref = view.reference(collection, key)
                if collection == 'executions':
                    execution = view.read_object(ref)
                    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
                    dirty.update(sha for sha, in self.connection.execute(
                        'SELECT sha FROM owners WHERE execution=?', (key,)))
                    dirty.update(execution['skill_result']['output_artifact_sha256'])
                    self.connection.execute('DELETE FROM owners WHERE execution=?', (key,))
                    self.connection.executemany('INSERT INTO owners VALUES (?,?,?)',
                        [(key, prepared['invocation']['plan_node_id'], sha)
                         for sha in execution['skill_result']['output_artifact_sha256']])
                elif collection in {'inputs', 'research_artifacts', 'action_attempts', 'pivot_cases'}:
                    if collection == 'research_artifacts' and ref.kind != 'research_artifact':
                        continue
                    roles = (SOURCE_ROLES if collection == 'inputs' or ref.object_schema in NEUTRAL_SCHEMAS
                             else RESEARCH_ROLES)
                    self.connection.execute('INSERT OR IGNORE INTO sources(sha,ref,origin,status,roles) VALUES (?,?,?,?,?)',
                        (ref.sha256, canonical_bytes(ref.as_dict()), collection, 'invalidated', canonical_bytes(list(roles))))
                    dirty.add(ref.sha256)
            if changes:
                for node in changed_nodes:
                    dirty.update(sha for sha, in self.connection.execute('SELECT sha FROM owners WHERE node=?', (node,)))
                nodes = {}
                def node_state(key):
                    if key not in nodes:
                        record = view.get('plan_nodes', key)
                        nodes[key] = None if record is None else record['node']['state']
                    return nodes[key]
                for sha in sorted(dirty):
                    row = self.connection.execute('SELECT * FROM sources WHERE sha=?', (sha,)).fetchone()
                    if row is None:
                        continue
                    _, raw, origin, old, raw_roles, indexed = row
                    states = {node_state(node) for node, in self.connection.execute(
                        'SELECT node FROM owners WHERE sha=?', (sha,))}
                    statuses = {'active' if state == 'verified' else 'superseded' if state == 'superseded'
                                else 'invalidated' for state in states}
                    status = ('active' if origin != 'research_artifacts' or 'active' in statuses
                              else 'superseded' if statuses == {'superseded'} else 'invalidated')
                    if not indexed and (origin != 'research_artifacts' or statuses):
                        ref = ObjectRef.parse(json.loads(raw))
                        for pointer, text in text_fields(view.read_object(ref)):
                            for start, end in chunk_spans(text):
                                item = build_memory_item(source_ref=ref, text_field=pointer, source_text=text,
                                    start=start, end=end, roles=json.loads(raw_roles), research_scope=scope, status=status)
                                fragment = text[start:end]
                                self.connection.execute('INSERT INTO chunks VALUES (?,?,?,?)',
                                    (item['memory_id'], sha, canonical_bytes(item), fragment))
                                self.connection.execute('INSERT INTO fragments VALUES (?,?)',
                                    (item['memory_id'], lexical_terms(fragment)))
                                count += 1
                        self.connection.execute('UPDATE sources SET indexed=1 WHERE sha=?', (sha,))
                    elif old != status:
                        for key, payload in self.connection.execute('SELECT memory_id,payload FROM chunks WHERE source_sha=?', (sha,)).fetchall():
                            item = json.loads(payload)
                            item['status'] = status
                            self.connection.execute('UPDATE chunks SET payload=? WHERE memory_id=?', (canonical_bytes(item), key))
                    if old != status:
                        self.connection.execute('UPDATE sources SET status=? WHERE sha=?', (status, sha))
                self._relations(view, [key for collection, key in changes if collection == 'evidence'],
                                dirty, changed_nodes, node_state)
            self.connection.execute('INSERT OR REPLACE INTO source_state VALUES (1,?)',
                                    (canonical_bytes(view.state_ref.as_dict()),))
        return count

    def _relations(self, view, changed_evidence, dirty, changed_nodes, node_state):
        # Cache only committed relation metadata. Unchanged sources and PDF
        # bindings need not be reread to reconnect derived fragments.
        affected = set()
        for key in changed_evidence:
            old = self.connection.execute('SELECT payload FROM evidence_links WHERE evidence_id=?', (key,)).fetchone()
            if old is not None:
                affected.add(json.loads(old[0])['statement_sha'])
            evidence = view.get('evidence', key)
            self.connection.execute('DELETE FROM evidence_links WHERE evidence_id=?', (key,))
            if evidence['status'] != 'active':
                continue
            atom_ref = ObjectRef.parse(evidence['bindings']['atom_set'])
            atoms = view.read_object(atom_ref)['atoms']
            position = next(i for i, atom in enumerate(atoms) if atom['atom_id'] == evidence['target_atom_id'])
            link = dict(atom_sha=atom_ref.sha256, atom_pointer='/atoms/' + str(position) + '/',
                statement_sha=evidence['bindings']['statement']['sha256'],
                relation=view.read_object(ObjectRef.parse(evidence['artifact']))['relation'],
                dependency_node_ids=evidence['dependency_node_ids'])
            self.connection.execute('INSERT INTO evidence_links VALUES (?,?)', (key, canonical_bytes(link)))
            affected.add(link['statement_sha'])
        links = [json.loads(raw) for raw, in self.connection.execute('SELECT payload FROM evidence_links ORDER BY evidence_id')]
        for link in links:
            if ({link['atom_sha'], link['statement_sha']} & dirty
                    or set(link['dependency_node_ids']) & changed_nodes):
                affected.add(link['statement_sha'])
        links = [link for link in links if link['statement_sha'] in affected]
        sources = affected | {link['atom_sha'] for link in links}
        items = {key: json.loads(raw) for sha in sorted(sources) for key, raw in self.connection.execute(
            'SELECT memory_id,payload FROM chunks WHERE source_sha=?', (sha,))}
        by_source = {}
        desired = {key: [] for key, item in items.items() if item['source_ref']['sha256'] in affected}
        for key, item in items.items():
            if item['status'] == 'active':
                by_source.setdefault(item['source_ref']['sha256'], []).append(key)
        for link in links:
            if any(node_state(key) in {'invalidated', 'superseded', None} for key in link['dependency_node_ids']):
                raise StateStoreError('Active Evidence depends on retired or missing work.')
            targets = [key for key in by_source.get(link['atom_sha'], [])
                       if items[key]['text_field'].startswith(link['atom_pointer'])]
            for key in by_source.get(link['statement_sha'], []):
                for target in targets:
                    edge = {'target_id': target, 'relation': link['relation']}
                    if edge not in desired[key]:
                        desired[key].append(edge)
        for key, rows in desired.items():
            item = items[key]
            edges = sorted(rows, key=lambda row: (row['target_id'], row['relation']))
            if edges != item['relations']:
                item['relations'] = edges
                self.connection.execute('UPDATE chunks SET payload=? WHERE memory_id=?', (canonical_bytes(item), key))

    def catalog(self):
        return {sha: (ObjectRef.parse(json.loads(ref)), status, tuple(json.loads(roles)))
                for sha, ref, status, roles in self.connection.execute(
                    'SELECT sha,ref,status,roles FROM sources')}

    def records(self, *, role, source_sha256s):
        result = {}
        for sha in sorted(source_sha256s):
            for key, raw, text in self.connection.execute(
                    'SELECT memory_id,payload,text FROM chunks WHERE source_sha=?', (sha,)):
                item = json.loads(raw)
                if item['status'] == 'active' and role in item['roles']:
                    result[key] = (item, None, text)
        return result
