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
_PREPARATION_ENVELOPE = ContextVar('edara_preparation_envelope', default=True)
_RUBRIC_PATH_ROOT = ContextVar('edara_rubric_path_root', default=None)
_PREPARED_DATA_LIMITS = ContextVar('edara_prepared_data_limits', default=None)
_METHOD_PARAMETERS = ContextVar('edara_method_parameter_bindings', default=None)
RUBRIC_PATH_ROOT = (' Return exactly the two top-level keys payload and alignment; no preparation_materials or other top-level fields. '
    'Every alignment.paths entry and claims.path is a JSON pointer relative to the payload OBJECT ITSELF, not the response envelope. '
    'For {"payload":{"scope":"..."},"alignment":[...]}, use /scope, never /payload/scope. '
    'A /payload/... binding error means the envelope prefix is wrong; do not delete scientific fields to repair that prefix. '
    'Preserve all scientific values and required fields, and map to actual authored payload fields.')
BUNDLED_RUBRIC_PATH_ROOT = RUBRIC_PATH_ROOT.replace(
    'Return exactly the two top-level keys payload and alignment; no preparation_materials or other top-level fields.',
    'Within each candidates entry, return exactly payload and alignment; paths refer to that candidate payload, never /candidates/<index>/payload.')
PREPARATION_ENVELOPE = (' Return exactly one JSON object with the single top-level key "files", whose value maps paths to complete source strings: '
    '{"files":{"prepare.py":"...complete Python source..."}}. '
    'Do not return the file map directly or an API response_format descriptor such as {"type":"json_object"}.')


def preparation_envelope_instruction():
    return PREPARATION_ENVELOPE if _PREPARATION_ENVELOPE.get() else ''


def rubric_path_instruction(enabled, *, bundled=False):
    saved=_RUBRIC_PATH_ROOT.get()
    if saved is not None:
        return saved
    return (BUNDLED_RUBRIC_PATH_ROOT if bundled else RUBRIC_PATH_ROOT) if enabled else ''


def prepared_limits_enabled(enabled):
    saved=_PREPARED_DATA_LIMITS.get()
    return enabled if saved is None else saved


def method_parameters_enabled(enabled):
    saved = _METHOD_PARAMETERS.get()
    return enabled if saved is None else saved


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
    # Two exact deterministic renderings; old saved preparation requests retain
    # their original text, while new dispatches include the explicit envelope.
    try:
        body=json.loads(prompt.split('\n<output_correction>',1)[0])
    except (TypeError,ValueError):
        body={}
    envelope=_PREPARATION_ENVELOPE.set(PREPARATION_ENVELOPE in body.get('instruction','') if isinstance(body,dict) else False)
    rubric_root=_RUBRIC_PATH_ROOT.set(next((text for text in
        (RUBRIC_PATH_ROOT, BUNDLED_RUBRIC_PATH_ROOT) if text in body.get('instruction','')), '') if isinstance(body,dict) else '')
    limits=_PREPARED_DATA_LIMITS.set('limits' in body.get('prepared_subject_data_contract',{}) if isinstance(body,dict) else False)
    parameters=_METHOD_PARAMETERS.set('method_parameter_binding_contract' in body if isinstance(body,dict) else False)
    try:
        yield
    finally:
        _PREPARATION_ENVELOPE.reset(envelope)
        _RUBRIC_PATH_ROOT.reset(rubric_root)
        _PREPARED_DATA_LIMITS.reset(limits)
        _METHOD_PARAMETERS.reset(parameters)
        _RENDER_VERSION.reset(token)
