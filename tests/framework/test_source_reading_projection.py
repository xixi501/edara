"""Read-state facts must remain separate from Policy's disposition judgment."""
from copy import deepcopy
import json
import sqlite3

import pytest

from edara.framework.p1a.db import SCHEMA as P1A_SCHEMA
from edara.framework.research.store import SCHEMA as RESEARCH_SCHEMA
from edara.framework.scout.db import SCHEMA as SCOUT_SCHEMA
from edara.framework.policy.observation_projection import compact_decision_observation
from edara.framework.policy.search_dispositions import directory, check
from edara.framework.policy.source_reading import sources
from tests.framework.test_grouped_search_dispositions import queries
from tests.framework.test_research_versions import research


def insert(conn, table, **values):
    fields = ','.join(values)
    marks = ','.join('?' for _ in values)
    conn.execute(f'INSERT INTO {table} ({fields}) VALUES ({marks})', tuple(values.values()))


def paper(conn, identity, *, extracted=1, admitted=1, hits=()):
    insert(conn, 'papers', paper_id=identity, title=identity, source_path='fixture.pdf',
           raw_sha256=identity, raw_path='fixture.pdf', mode='fake', status='done', created_at='fixture')
    for index in range(3):
        section = f'{identity}:section:{index}'
        insert(conn, 'sections', section_id=section, paper_id=identity, ordinal=index,
               title=f'Section {index}', text='A bounded fixture quotation.', text_sha256=section,
               selected=int(index < extracted), atomized=int(index < extracted), created_at='fixture')
    for index in range(admitted):
        insert(conn, 'evidence', evidence_id=f'{identity}:e{index}', paper_id=identity,
               section_id=f'{identity}:section:0', kind='statement', claim='Fixture claim', payload='{}',
               quote='A bounded fixture quotation.', status='admitted', review_status='accepted_with_limits',
               created_at='fixture')
    for hit in hits:
        insert(conn, 'scout_hits', hit_id=hit, query_id='query', source='fixture', external_id=hit,
               title=identity, authors='[]', year='', url='', abstract='', status='reference',
               admitted_paper_id=identity, admission_status='admitted', dedupe_key=hit, created_at='fixture')
    insert(conn, 'meta', key='map_written:' + identity, value='1')


def version(conn, identity, payload, *, inherited=(), job='author-job'):
    insert(conn, 'research_versions', version_id=identity, artifact_id=identity, kind='proposal',
           revision_number=1, parent_version_id=None, lineage_id=identity, content_hash=identity,
           canonicalization_version='fixture', topic_contract_version='contract', payload_json=json.dumps(payload),
           dependencies_json='[]', evidence_json=json.dumps([{'evidence_id': e} for e in inherited]),
           materials_json='[]', requirements_json='[]', provenance_json='{}', job_id=job, created_at='fixture')
    insert(conn, 'research_heads', artifact_id=identity, version_id=identity)


def author_call(conn, identity, evidence, *, job='author-job'):
    packet = {'evidence': [{'evidence_id': e} for e in evidence]}
    insert(conn, 'calls', call_id=identity, job_id=job, kind='policy_author_proposal', provider='fake',
           model='fixture', phase='done', request_json=json.dumps({'user': json.dumps(packet)}),
           response_json='{}', cost_microusd=17, created_at='fixture', updated_at='fixture')


@pytest.fixture
def reading_db(tmp_path):
    path = tmp_path / 'reading.db'
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(P1A_SCHEMA + RESEARCH_SCHEMA + SCOUT_SCHEMA)
    paper(conn, 'partial', extracted=1, admitted=2, hits=('hit-0', 'hit-1'))
    paper(conn, 'parsed', extracted=0, admitted=0, hits=('hit-2',))
    paper(conn, 'cited', extracted=2, admitted=1, hits=('hit-3',))
    version(conn, 'proposal', {'evidence_ids': ['cited:e0'],
        'claims': [{'evidence_ids': ['cited:e0']}]}, inherited=('partial:e0', 'partial:e1', 'cited:e0'))
    author_call(conn, 'call-original', ['cited:e0'])
    conn.commit()
    try:
        yield conn, path
    finally:
        conn.close()


def relation(source, target='proposal'):
    return next(value for value in source['target_relations'] if value['version_id'] == target)


def test_partial_extraction_is_not_full_reading_or_an_explicit_inherited_citation(reading_db):
    conn, _ = reading_db
    values = {value['paper_id']: value for value in sources(conn)}
    partial = values['partial']
    assert partial['reading_projection'] == 'source-reading/v1'
    assert partial['section_count'] == 3 and partial['extracted_section_count'] == 1
    assert partial['evidence_count'] == 2
    assert relation(partial)['explicit_citation_count'] == 0
    assert relation(partial)['author_input_status'] == 'recorded'
    assert relation(partial)['author_input_evidence_count'] == 0
    assert relation(partial)['author_operation_ids'] == ['call-original']
    assert relation(values['cited'])['explicit_citation_count'] == 1
    assert relation(values['cited'])['author_input_evidence_count'] == 1
    assert values['parsed']['extracted_section_count'] == 0
    assert 'unread' not in values['parsed']


@pytest.mark.parametrize('defect',[None,'failed','event_missing','url_changed','execution_changed','ambiguous'])
def test_completed_download_binds_parsed_source_before_extraction_publication(reading_db,defect):
    from edara.framework.scout.admission import source_state, downloaded_document
    conn,_=reading_db
    conn.execute('ALTER TABLE jobs ADD COLUMN execution_id TEXT')
    conn.execute('ALTER TABLE jobs ADD COLUMN parent_job_id TEXT')
    conn.execute("UPDATE scout_hits SET admitted_paper_id=NULL,admission_status=NULL,url='https://example.org/original.pdf' WHERE hit_id='hit-2'")
    conn.execute("UPDATE papers SET raw_sha256=? WHERE paper_id='parsed'",('a'*64,))
    receipt={'protocol':'public-source-http/v1','pdf_validated':True,'job_id':'download','execution_id':'exec',
             'hit_id':'hit-2','content_sha256':'a'*64,'requested_url':'https://example.org/original.pdf'}
    if defect=='url_changed':receipt['requested_url']='https://example.org/other.pdf'
    if defect=='execution_changed':receipt['execution_id']='other-exec'
    insert(conn,'jobs',job_id='download',paper_id='scout',kind='admission_download',status='failed' if defect=='failed' else 'done',
           payload=json.dumps({'url':'https://example.org/original.pdf'}),result=json.dumps({'public_source_receipt':receipt}),
           execution_id='exec',parent_job_id='original-source',created_at='fixture')
    if defect!='event_missing':
        insert(conn,'events',paper_id='scout',kind='public_source_http_receipt',reference='download',payload=json.dumps(receipt),created_at='fixture')
    if defect=='ambiguous':
        other={**receipt,'job_id':'second-download','content_sha256':'b'*64}
        insert(conn,'jobs',job_id=other['job_id'],paper_id='scout',kind='admission_download',status='done',
               payload=json.dumps({'url':receipt['requested_url']}),result=json.dumps({'public_source_receipt':other}),
               execution_id='exec',parent_job_id='original-source',created_at='fixture')
        insert(conn,'events',paper_id='scout',kind='public_source_http_receipt',reference=other['job_id'],payload=json.dumps(other),created_at='fixture')
    conn.commit();before=conn.total_changes;conn.execute('PRAGMA query_only=ON')
    hit=dict(conn.execute("SELECT * FROM scout_hits WHERE hit_id='hit-2'").fetchone())
    document_hash=downloaded_document(conn,hit,'original-source')
    assert downloaded_document(conn,hit,'unrelated-source') is None
    value=source_state(conn,source_ref='hit-2',document_sha256=document_hash,mode='fake')
    assert value['parsed'] is (defect is None)
    if defect is None:
        assert value['paper_id']=='parsed' and value['evidence_count']==0 and not value['processed']
    assert conn.total_changes==before


def test_missing_or_conflicting_author_material_is_unknown_not_an_empty_packet(reading_db):
    conn, _ = reading_db
    version(conn, 'manual', {'required_evidence': ['partial:e0']}, job='manual-job')
    author_call(conn, 'conflicting-call', ['partial:e0'])
    conn.commit()
    partial = sources(conn, paper_id='partial')[0]
    for target in ('proposal', 'manual'):
        actual = relation(partial, target)
        assert actual['author_input_status'] == 'unknown'
        assert actual['author_input_evidence_count'] is None
    assert relation(partial, 'manual')['explicit_citation_count'] == 1


def test_group_uses_all_source_facts_even_outside_metadata_samples_without_double_counting(reading_db):
    conn, _ = reading_db
    qs = queries(12)
    # The title samples contain neither the late extracted paper nor its evidence.
    paper(conn, 'late', extracted=1, admitted=1, hits=('hit-11',))
    conn.commit()
    inputs = sources(conn)
    before = deepcopy((qs, inputs))
    result = directory(qs, sources=inputs)
    group = result['query_groups'][0]
    assert result['reading_projection'] == 'source-reading/v1'
    assert len(group['metadata_samples']) == 6
    summary = group['reading_summary']
    assert summary['linked_paper_count'] == 4
    assert summary['extracted_section_count'] == 4
    assert summary['admitted_evidence_count'] == 4
    assert summary['no_extraction_record_source_count'] == 8  # parsed hit plus seven unlinked hits
    assert relation(summary)['explicit_citation_count'] == 1
    assert relation(summary)['author_input_evidence_count'] == 1
    assert any(item['paper_id'] == 'late' and item['detail_ref'] for item in group['processed_sources'])
    assert (qs, inputs) == before
    assert 'reason' not in group and 'outcome' not in group


def test_bounded_processed_examples_do_not_reduce_the_complete_group_counts(reading_db):
    conn, _ = reading_db
    for index in range(4, 13):
        paper(conn, f'extra-{index}', extracted=1, admitted=1, hits=(f'hit-{index}',))
    conn.commit()
    group = directory(queries(13), sources=sources(conn))['query_groups'][0]
    assert len(group['processed_sources']) == 6
    assert group['omitted_processed_sources'] > 0
    assert group['reading_summary']['extracted_section_count'] == 12
    assert group['reading_summary']['admitted_evidence_count'] == 12


def test_compact_input_preserves_processing_facts_and_legacy_frozen_inputs(reading_db):
    conn, _ = reading_db
    actual_sources = sources(conn)
    requirement = directory(queries(12), sources=actual_sources)
    view = {'research': {'artifacts': []}, 'source_states': actual_sources, 'run_requirements': requirement}
    before = deepcopy(view)
    compact = compact_decision_observation(view)
    assert compact['run_requirements']['query_groups'] == requirement['query_groups']
    assert compact['run_requirements']['reading_projection'] == 'source-reading/v1'
    assert all('extracted_section_count' in value and 'target_relations' in value
               for value in compact['source_states'])
    assert view == before
    # Old saved inputs are data, not a prompt to enrich their historical meaning.
    legacy = {'research': {'artifacts': []}, 'run_requirements': {'query_groups': [{
        'group_id': 'old-frozen-group', 'reading_scope': 'Returned metadata only.'}]}}
    frozen = deepcopy(legacy)
    compact_decision_observation(legacy)
    assert legacy == frozen


def test_deferred_preserves_reason_and_is_not_an_unread_verdict_or_automatic_completion(reading_db):
    conn, _ = reading_db
    qs = queries(4)
    value = {'search_job_ids': [item['job_id'] for item in qs], 'outcome': 'deferred',
        'reason': 'Retain these partly extracted results for later methodological assessment.', 'source_ids': []}
    original = deepcopy(value)
    checked, _ = check(value, {item['job_id']: item for item in qs})
    assert checked['reason'] == value['reason'] and value == original
    projected = directory(qs, sources=sources(conn))
    assert projected['disposition_coverage']['covered_queries'] == 0
    assert 'retained/unread' not in projected['disposition_guidance']
    assert 'not yet read or selected' not in projected['disposition_guidance']


def test_projection_is_read_only_and_leaves_original_calls_costs_and_versions_unchanged(reading_db):
    conn, path = reading_db
    conn.commit()
    before = path.read_bytes()
    originals = list(conn.execute('SELECT request_json,response_json,cost_microusd FROM calls'))
    changes = conn.total_changes
    conn.execute('PRAGMA query_only=ON')
    facts = sources(conn)
    directory(queries(12), sources=facts)
    assert conn.total_changes == changes
    assert list(conn.execute('SELECT request_json,response_json,cost_microusd FROM calls')) == originals
    assert path.read_bytes() == before


def test_empty_historical_database_remains_unknown_and_does_not_initialize_schema():
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    try:
        assert sources(conn) == []
        assert conn.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0] == 0
    finally:
        conn.close()


def test_displayed_off_page_source_has_a_real_typed_inspection_offer(research, monkeypatch):
    from edara.framework.policy import run_requirements
    from edara.framework.policy.offers import offers_from_view, offer_to_decision
    from edara.framework.policy.research_observation import _material_views, snapshot
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.selection_packet import contains_offer, selection_packet

    db, _, contract = research
    db.conn.executescript(SCOUT_SCHEMA)
    paper(db.conn, 'older-processed-paper', extracted=1, admitted=1, hits=('hit-0',))
    for index in range(15):
        paper(db.conn, f'newer-paper-{index:02}', extracted=1, admitted=1,
              hits=(f'newer-hit-{index:02}',))
    db.conn.commit()
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'])
    visible, pages = _material_views(db.conn, compact=True)
    assert 'older-processed-paper' not in pages['sources']['item_ids']
    assert 'older-processed-paper' not in {item['paper_id'] for item in visible['sources']}
    search_receipts = queries(1)
    # Isolate snapshot wiring from search execution: source facts still come from
    # the actual SQLite papers/sections/evidence and admission bindings above.
    requirement = {'required': True, 'search_completed': True, 'completed': False,
        'searches': search_receipts, **directory(search_receipts, sources=sources(db.conn))}
    monkeypatch.setattr(run_requirements, 'completion', lambda conn, mandate: deepcopy(requirement))
    before = db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    view = snapshot(db.conn, budget_microusd=100_000)
    assert 'older-processed-paper' not in view['pagination']['sources']['item_ids']
    assert 'older-processed-paper' in {item['paper_id'] for item in view['source_states']}
    frozen = offers_from_view(view)
    packet = selection_packet(frozen, view)
    inspect = next(item for item in frozen if item.action == 'inspect'
        and item.operation == 'paper' and item.parameters.get('identity') == 'older-processed-paper')
    assert inspect.enabled and contains_offer(packet, inspect.public())
    public = inspect.public()
    assert packet['references'][public['target_ref']]['kind'] == 'paper'
    assert packet['references'][public['target_ref']]['label'] == 'older-processed-paper'
    compiled = offer_to_decision(inspect, {'offer_id': inspect.offer_id,
        'reason': 'Inspect the recorded partial extraction before interpreting the group.',
        'research_task': {'purpose': 'Read the exact persisted source state.'}})
    assert compiled.action == 'inspect' and compiled.target == 'older-processed-paper'
    group_labels = [item['label'] for item in packet['references'].values() if item['kind'] == 'search_group']
    assert group_labels and all('metadata samples' in label and 'metadata only' not in label for label in group_labels)
    assert db.conn.total_changes == before


def test_frozen_legacy_group_request_replays_without_new_reading_marker():
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection
    from tests.framework.test_compact_policy_packet import large_view

    view = large_view()
    searches = queries(2)
    requirement = {'required': True, 'search_completed': True, 'completed': False,
        'searches': searches, **directory(searches)}
    requirement.pop('reading_projection')
    requirement['disposition_guidance'] = 'Use deferred for retained/unread results and explain that choice.'
    for group in requirement['query_groups']:
        for field in ('reading_summary', 'processed_sources', 'omitted_processed_sources'):
            group.pop(field)
        group['reading_scope'] = 'Returned metadata only. Samples do not establish body reading or relevance of all results.'
    view['run_requirements'] = requirement
    before = deepcopy(view)
    frozen = offers_from_view(view)
    packet = selection_packet(frozen, view)
    saved = {'user': json.dumps(packet, ensure_ascii=False)}
    labels = [value['label'] for value in packet['references'].values() if value['kind'] == 'search_group']
    assert labels and all(label.endswith('metadata only') for label in labels)
    verify_saved_selection(saved, offers_from_view(view), view)
    assert view == before

    current = deepcopy(view)
    current['run_requirements']['reading_projection'] = 'source-reading/v1'
    new_offers = offers_from_view(current)
    new_packet = selection_packet(new_offers, current)
    new_labels = [value['label'] for value in new_packet['references'].values() if value['kind'] == 'search_group']
    assert new_labels and all(label.endswith('metadata samples') for label in new_labels)
    assert [offer.offer_id for offer in new_offers] != [offer.offer_id for offer in frozen]
    with pytest.raises(FrameworkError, match='differs'):
        verify_saved_selection(saved, new_offers, current)
    assert saved['user'] == json.dumps(packet, ensure_ascii=False)
