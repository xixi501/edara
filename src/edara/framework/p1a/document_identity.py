"""Local first-page identity screening, separate from scientific PDF admission."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from ..domain.contracts import FrameworkError


def normalized(value):
    return ''.join(c for c in unicodedata.normalize('NFKC', value).casefold() if c.isalnum())


def assess(reference, observed, document_sha256):
    text = observed.get('first_page', '')
    header = re.split(r'\babstract\b|摘要', text, maxsplit=1, flags=re.I)[0][:6000]
    expected = normalized(reference['title'])
    metadata = observed.get('metadata') or {}
    title = metadata.get('Title') or metadata.get('title') or ''
    matched = bool(expected and expected in normalized(header))
    observed_title = normalized(title)
    conflict = bool(not matched and len(observed_title) > 15 and observed_title in normalized(header))
    checks = {'title_in_first_page_header': matched}
    for field, pattern in [('doi', r'10\.\d{4,9}/[^\s<>]+'), ('arxiv_id', r'\d{4}\.\d{4,5}(?:v\d+)?')]:
        identity = reference.get(field)
        found = re.findall(pattern, header, re.I)
        if identity:
            match = any(normalized(identity) == normalized(item.rstrip('.,;')) for item in found)
            checks[field] = match
            conflict |= bool(found and not match)
            matched &= match
    authors = reference.get('authors') or []
    if authors:
        checks['authors_in_header'] = all(normalized(author) in normalized(header) for author in authors)
        matched &= checks['authors_in_header']
    return {'protocol':'document-identity/v1', 'document_sha256':document_sha256,
            'status':'verified' if matched and not conflict else 'conflict' if conflict else 'needs_confirmation',
            'expected':{k:reference.get(k) for k in ('title','authors','doi','arxiv_id')},
            'observed_metadata':metadata, 'first_page_header':header, 'checks':checks,
            'boundary':'Local identity screen only; no scientific acceptance or full-text provenance claim.'}


def inspect_document(path, reference, *, python=None):
    path = Path(path).resolve()
    # Resolving a venv's Python symlink would discard its installed parser packages.
    interpreter = Path(python or sys.executable).absolute()
    try:
        result = subprocess.run([str(interpreter), '-I', str(Path(__file__).with_name('pdf_identity_child.py')), str(path)],
            capture_output=True, text=True, timeout=30, check=True,
            env={k:os.environ[k] for k in ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP') if k in os.environ})
        observed = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise FrameworkError('document_identity_unavailable',
            'Identity screening requires the explicitly configured local parser Python with pypdfium2; no model or download is used') from error
    return assess(reference, observed, hashlib.sha256(path.read_bytes()).hexdigest())


def require_verified(report):
    if report['status'] != 'verified':
        error = FrameworkError('document_identity_conflict', 'Seed document identity needs a user decision before paid startup')
        error.diagnostics = {'classification':'input_identity', 'document_identity':report,
            'next_action':'confirm_source_identity', 'automatic_replacement':False}
        raise error
    return report
