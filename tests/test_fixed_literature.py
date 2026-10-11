from copy import deepcopy
import hashlib

import pytest

from edara.agent.fixed_literature import FixedLiterature, FixedFullText, validate, SCHEMA
from edara.agent.store_v2 import StateStoreError


def config(tmp_path):
    data = b'%PDF-1.4\nsynthetic test bytes'
    (tmp_path / 'paper.pdf').write_bytes(data)
    metadata = dict(provider_id='2308.04079', doi=None, arxiv_id='2308.04079', openalex_id=None,
        title='Synthetic fixed reference', authors=['Fixture Author'], year=2023,
        abstract='One source mechanism and its stated conditions.', access_locations=[dict(
            provider='local', location_type='local_pdf', locator='local-pdf/paper.pdf',
            version='v1', license=None)])
    return dict(schema_version=SCHEMA, directory=str(tmp_path), source_manifest_sha256='a' * 64,
        entries=[dict(provider='arxiv', metadata=metadata, failure=None,
            fulltext=dict(path='paper.pdf', size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))])


def test_fixed_search_cannot_expand_reference_set(tmp_path):
    value = config(tmp_path)
    provider = FixedLiterature(value)
    assert provider.search('arxiv', {'text': 'find different papers'}) == [value['entries'][0]['metadata']]
    with pytest.raises(StateStoreError): provider.search('openalex', {})


def test_fixed_fulltext_requires_exact_identity_and_hash(tmp_path):
    value = config(tmp_path)
    row = value['entries'][0]['metadata']
    port = FixedFullText(value)
    assert port.fetch(candidate=row, route=row['access_locations'][0], max_bytes=1000)['data'].startswith(b'%PDF-')
    with pytest.raises(StateStoreError):
        port.fetch(candidate=dict(row, arxiv_id='2301.00001'), route=row['access_locations'][0], max_bytes=1000)
    (tmp_path / 'paper.pdf').write_bytes(b'%PDF-changed')
    with pytest.raises(StateStoreError, match='differs'):
        port.fetch(candidate=row, route=row['access_locations'][0], max_bytes=1000)


def test_failed_source_is_retained_without_external_fallback(tmp_path):
    value = config(tmp_path)
    entry = value['entries'][0]
    entry.update(fulltext=None, failure='HTTP 403 retained')
    entry['metadata']['access_locations'] = []
    assert validate(value)['entries'][0]['failure'] == 'HTTP 403 retained'
    invalid = deepcopy(value)
    invalid['entries'][0]['metadata']['access_locations'] = [dict(provider='arxiv',
        location_type='arxiv_pdf', locator='https://arxiv.org/pdf/2308.04079', version='v1', license=None)]
    with pytest.raises(StateStoreError, match='fallback'): validate(invalid)


def test_native_search_merge_acquires_normalized_frozen_identity(tmp_path):
    from edara.agent.research_evidence_skills import _paper_from_provider_row, merge_paper_candidates
    value = config(tmp_path)
    row = value['entries'][0]['metadata']
    row['doi'] = '10.48550/arXiv.2308.04079'
    search = FixedLiterature(value)
    found = [_paper_from_provider_row(metadata, provider='arxiv', query_id=query)
        for query in ('query-a', 'query-b') for metadata in search.search('arxiv', {'text': query})]
    candidate, = merge_paper_candidates(found)
    assert candidate['doi'] == '10.48550/arxiv.2308.04079'
    route, = candidate['access_locations']
    port = FixedFullText(value)
    assert port.fetch(candidate=candidate, route=route, max_bytes=1000)['data'].startswith(b'%PDF-')
    for changed in (dict(candidate, doi='10.48550/arxiv.2301.00001'),
                    dict(candidate, arxiv_id='2301.00001')):
        with pytest.raises(StateStoreError, match='outside'):
            port.fetch(candidate=changed, route=route, max_bytes=1000)
    with pytest.raises(StateStoreError, match='outside'):
        port.fetch(candidate=candidate, route=dict(route, version='v2'), max_bytes=1000)
