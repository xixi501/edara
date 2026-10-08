"""Versioned repair diagnostics derived only from the exact saved model response."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json

from edara.llm.client import parse_json_response
from .store_v2 import StateStoreError

LEGACY = 'edara.output-correction-context/v1'
CURRENT = 'edara.output-correction-context/v2'
_RENDER_VERSION = ContextVar('edara_output_correction_version', default=CURRENT)


def rendering_version():
    return _RENDER_VERSION.get()


def syntax_diagnostic(text):
    """Coordinates refer to the parser's document, which may have removed fences."""
    try:
        parse_json_response(text)
    except json.JSONDecodeError as error:
        start = max(0, error.pos - 96)
        end = min(len(error.doc), error.pos + 97)
        return dict(
            message=error.msg, pos=error.pos, lineno=error.lineno, colno=error.colno,
            coordinate_source='parser_document', position_unit='unicode_characters',
            position_base=0, line_column_base=1,
            parser_document_sha256=hashlib.sha256(error.doc.encode('utf8')).hexdigest(),
            parser_document_matches_raw=error.doc == text,
            excerpt_start=start, excerpt=error.doc[start:end])
    return None


def saved_version(prompt):
    """A saved correction without a version retains its original rendering."""
    _, marker, tail = prompt.rpartition('\n<output_correction>\n')
    if not marker:
        return LEGACY
    body, end, _ = tail.partition('\n</output_correction>')
    if not end:
        raise StateStoreError('Saved output correction has no closing boundary.')
    try:
        value = json.loads(body)
    except (TypeError, ValueError) as error:
        raise StateStoreError('Saved output correction is not a JSON object.') from error
    if not isinstance(value, dict):
        raise StateStoreError('Saved output correction is not a JSON object.')
    version = value.get('context_version', LEGACY)
    if version not in {LEGACY, CURRENT}:
        raise StateStoreError('Unknown saved output correction context version.')
    return version


@contextmanager
def replay_version(prompt):
    """Scope only deterministic reconstruction; never changes persisted requests."""
    token = _RENDER_VERSION.set(saved_version(prompt))
    try:
        yield
    finally:
        _RENDER_VERSION.reset(token)
