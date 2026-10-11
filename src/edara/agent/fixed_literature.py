"""Frozen reference-set ports for an explicitly adapted literature benchmark.

The normal search, selection, parsing, atom and evidence skills still execute.
These ports expose only the captured reference catalogue and PDF bytes; they
never search for additional papers or grant scientific acceptance.
"""
from copy import deepcopy
import hashlib
from pathlib import Path

from .store_v2 import StateStoreError, _checked_path
from .resources import exact

SCHEMA = 'edara.fixed-literature/v1'
ROW_FIELDS = {'provider_id', 'doi', 'arxiv_id', 'openalex_id', 'title', 'authors',
              'year', 'abstract', 'access_locations'}


def validate(value):
    exact(value, {'schema_version', 'directory', 'source_manifest_sha256', 'entries'}, 'Fixed literature')
    if value['schema_version'] != SCHEMA or not isinstance(value['directory'], str) or not Path(value['directory']).is_absolute():
        raise StateStoreError('Fixed literature needs an explicit captured directory.')
    from .proposal_contracts import _sha
    _sha(value['source_manifest_sha256'], 'Fixed reference manifest')
    entries = value['entries']
    if not isinstance(entries, list) or not 1 <= len(entries) <= 32:
        raise StateStoreError('Fixed reference set must contain one to 32 entries.')
    identities = []
    from .research_evidence_skills import _paper_from_provider_row
    for entry in entries:
        exact(entry, {'provider', 'metadata', 'fulltext', 'failure'}, 'Fixed reference entry')
        exact(entry['metadata'], ROW_FIELDS, 'Fixed reference metadata')
        paper = _paper_from_provider_row(entry['metadata'], provider=entry['provider'], query_id='fixed-catalogue')
        identities.append(paper['candidate_id'])
        fulltext = entry['fulltext']
        if fulltext is None:
            if not isinstance(entry['failure'], str) or not entry['failure'].strip():
                raise StateStoreError('Unavailable fixed fulltext requires a retained failure.')
            if entry['metadata']['access_locations']:
                raise StateStoreError('An unavailable fixed PDF cannot offer an external acquisition fallback.')
            continue
        exact(fulltext, {'path', 'sha256', 'size_bytes'}, 'Fixed fulltext')
        name = fulltext['path']
        if not isinstance(name, str) or Path(name).name != name or not name.endswith('.pdf'):
            raise StateStoreError('Fixed PDF must use a plain local filename.')
        _sha(fulltext['sha256'], 'Fixed PDF')
        if type(fulltext['size_bytes']) is not int or fulltext['size_bytes'] <= 0 or entry['failure'] is not None:
            raise StateStoreError('Fixed PDF status and size differ.')
        expected_locator = 'local-pdf/' + name
        locations = entry['metadata']['access_locations']
        if len(locations) != 1 or locations[0]['location_type'] != 'local_pdf' or locations[0]['locator'] != expected_locator:
            raise StateStoreError('Fixed reference exposes a non-frozen fulltext route.')
    if len(identities) != len(set(identities)):
        raise StateStoreError('Fixed references repeat a paper identity.')
    return deepcopy(value)


class FixedLiterature:
    def __init__(self, config):
        self.config = validate(config)
        self.providers = tuple(sorted({e['provider'] for e in config['entries']}))

    def provider_availability(self, provider):
        return 'healthy' if provider in self.providers else 'disabled'

    def available_providers(self):
        return self.providers

    def is_provider_available(self, provider):
        return provider in self.providers

    def search(self, provider, query):
        if provider not in self.providers:
            raise StateStoreError('Provider is outside the fixed reference catalogue.')
        # This small catalogue is fully enumerated for every query. Scientific
        # relevance and source quality are still decided by the native skills.
        return [deepcopy(e['metadata']) for e in self.config['entries'] if e['provider'] == provider]


class FixedFullText:
    def __init__(self, config):
        self.config = validate(config)
        from .research_evidence_skills import _paper_from_provider_row
        self.entries = [(entry, _paper_from_provider_row(entry['metadata'],
            provider=entry['provider'], query_id='fixed-catalogue'))
            for entry in self.config['entries']]

    def fetch(self, *, candidate, route, max_bytes):
        entries = [e for e, paper in self.entries if e['fulltext'] is not None
            and route in paper['access_locations']
            and all(candidate.get(key) == paper.get(key) for key in ('doi', 'arxiv_id', 'openalex_id'))]
        if len(entries) != 1:
            raise StateStoreError('Acquisition is outside the frozen reference set.')
        fulltext = entries[0]['fulltext']
        root = _checked_path(Path(self.config['directory'])).resolve(strict=True)
        path = _checked_path(root / fulltext['path']).resolve(strict=True)
        if path.parent != root:
            raise StateStoreError('Fixed PDF escaped its captured directory.')
        if fulltext['size_bytes'] > max_bytes:
            raise StateStoreError('Fixed PDF exceeds the native acquisition limit.')
        data = path.read_bytes()
        if len(data) != fulltext['size_bytes'] or hashlib.sha256(data).hexdigest() != fulltext['sha256'] or not data.startswith(b'%PDF-'):
            raise StateStoreError('Fixed PDF differs from its captured source identity.')
        return dict(data=data, media_type='application/pdf', license=route['license'])
