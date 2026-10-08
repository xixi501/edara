"""Explicit, disposable local audit memoization; never a run-supplied certificate.

The configured cache is trusted to have been written by this program. Checksums
detect accidental damage, not a same-user attacker forging a successful audit.
Every hit still checks the bound history, projections and object bytes.
"""
from __future__ import annotations

import hashlib
from importlib import metadata
import inspect
from types import CodeType
import os
from pathlib import Path
import sqlite3
import sys

from edara.artifacts import atomic_write_bytes
from edara.path_utils import filesystem_path
from .store_v2 import ObjectRef, StateRef, StateStoreError, _checked_path, _parse, canonical_bytes, digest

SCHEMA = 'edara.local-audit-cache/v1'
ALGORITHM = 'full-domain-prefix/v2'


def cache_directory(directory, run_dir):
    directory = Path(directory)
    if not directory.is_absolute():
        raise StateStoreError('Audit cache requires an explicit absolute local directory.')
    directory = _checked_path(directory)
    run_dir = _checked_path(run_dir)
    if directory == run_dir or run_dir in directory.parents:
        raise StateStoreError('Trusted audit cache must be outside the run directory.')
    return directory


def _code_value(value):
    """Canonical executable content, independent of marshal references/hash seeds.

    Source files remain separately bound. Debug filenames and line positions do
    not describe executable behavior and can differ with import path spelling.
    """
    if isinstance(value, CodeType):
        fields = ('co_argcount', 'co_posonlyargcount', 'co_kwonlyargcount',
            'co_nlocals', 'co_stacksize', 'co_flags', 'co_code', 'co_consts',
            'co_names', 'co_varnames', 'co_freevars', 'co_cellvars', 'co_name',
            'co_qualname', 'co_exceptiontable')
        return ['code', {name: _code_value(getattr(value, name)) for name in fields if hasattr(value, name)}]
    if isinstance(value, (tuple, frozenset)):
        items = [_code_value(item) for item in value]
        return [type(value).__name__, sorted(items, key=canonical_bytes)
                if isinstance(value, frozenset) else items]
    if isinstance(value, bytes):
        return ['bytes', value.hex()]
    if isinstance(value, float):
        return ['float', value.hex()]
    if isinstance(value, complex):
        return ['complex', value.real.hex(), value.imag.hex()]
    if value is Ellipsis:
        return ['ellipsis']
    if value is None or type(value) in (str, int, bool):
        return [type(value).__name__, value]
    raise StateStoreError('Audit cache encountered an unsupported code constant.')


def _callable_identity(function):
    code = getattr(function, '__code__', None)
    # Mutable closures/callable objects need a declared dependency contract
    # before their results can be memoized across processes.
    if code is None or getattr(function, '__closure__', None):
        raise StateStoreError('Audit cache requires source-bound functions without closures.')
    source = inspect.getsourcefile(function)
    if source is None:
        raise StateStoreError('Audit cache requires source-bound functions without closures.')
    return dict(module=function.__module__, name=function.__qualname__,
        code_sha256=digest(_code_value(code)),
        source_sha256=hashlib.sha256(Path(source).read_bytes()).hexdigest(),
        defaults_sha256=digest(dict(positional=function.__defaults__, keyword=function.__kwdefaults__)))


def implementation_identity(store):
    root = Path(__file__).resolve().parents[1]
    return dict(algorithm=ALGORITHM, python=sys.version, implementation=sys.implementation.cache_tag,
        executable=sys.executable, sqlite=sqlite3.sqlite_version,
        dependencies=sorted([distribution.metadata.get('Name', ''), distribution.version]
                            for distribution in metadata.distributions()),
        package_sources={p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in sorted(root.rglob('*.py'))},
        validators=[[name, _callable_identity(function)] for name, function in store._validators.items()],
        codecs=[[kind, schema, codec.encoding, _callable_identity(codec.validate)]
                for (kind, schema), codec in sorted(store._codecs.items())])


class LocalAuditCache:
    def __init__(self, directory, store, *, run_dir=None):
        self.run_dir = _checked_path(store.run_dir if run_dir is None else Path(run_dir))
        self.directory = cache_directory(directory, self.run_dir)
        cache_directory(directory, store.run_dir)
        self.store = store
        self.binding = dict(run_id=store.run_id,
            run_directory=os.path.normcase(str(self.run_dir)),
            metadata_sha256=digest(store._metadata), implementation=implementation_identity(store))
        self.path = _checked_path(self.directory / (digest(dict(
            run_id=store.run_id, run_directory=self.binding['run_directory'])) + '.json'))

    def load(self):
        try:
            raw = Path(filesystem_path(self.path)).read_bytes()
        except FileNotFoundError:
            return None, 'missing'
        except OSError:
            return None, 'unreadable'
        try:
            wrapper = _parse(raw)
            if set(wrapper) != {'payload', 'sha256'} or digest(wrapper['payload']) != wrapper['sha256']:
                raise StateStoreError('Cache checksum differs.')
            proof = wrapper['payload']
            if (not isinstance(proof, dict)
                    or set(proof) != {'schema_version', 'binding', 'head', 'dependencies'}
                    or proof['schema_version'] != SCHEMA or not isinstance(proof['dependencies'], list)):
                raise StateStoreError('Cache fields differ.')
            head = StateRef.parse(proof['head'])
            refs = [ObjectRef.parse(row) for row in proof['dependencies']]
            if (len(set(refs)) != len(refs) or head.run_id != self.store.run_id
                    or any(ref.run_id != head.run_id for ref in refs)):
                raise StateStoreError('Cache dependency identities differ.')
        except (StateStoreError, TypeError, ValueError, KeyError):
            return None, 'invalid_cache'
        if (isinstance(proof['binding'], dict)
                and proof['binding'].get('metadata_sha256') != self.binding['metadata_sha256']):
            raise StateStoreError('Previously audited metadata changed.')
        if proof['binding'] != self.binding:
            return None, 'binding_changed'
        return proof, 'hit'

    def write(self, head, dependencies):
        if self.binding['implementation'] != implementation_identity(self.store):
            raise StateStoreError('Audit implementation changed during verification.')
        proof = dict(schema_version=SCHEMA, binding=self.binding, head=head.as_dict(),
            dependencies=[ref.as_dict() for ref in sorted(dependencies,
                key=lambda ref: (ref.sha256, ref.kind, ref.object_schema))])
        atomic_write_bytes(self.path, canonical_bytes(dict(payload=proof, sha256=digest(proof))))
        return proof
