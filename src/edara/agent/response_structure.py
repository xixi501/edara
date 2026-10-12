"""Pure, limited structural rules shared by authoring contracts.

This project rule dialect is not a complete JSON Schema implementation.
"""
import math
import re


def _text(limit=4096, *, pattern=None, enum=None):
    result = dict(type='string', minLength=1, maxLength=limit, trimmed=True,
                  disallow_control_characters=True)
    if pattern is not None:
        result['pattern'] = pattern
    if enum is not None:
        result['enum'] = list(enum)
    return result


def _array(items, minimum=1, maximum=None, *, unique=False, identity=None):
    result = dict(type='array', items=items, minItems=minimum)
    if maximum is not None:
        result['maxItems'] = maximum
    if unique:
        result['uniqueItems'] = True
    if identity:
        result['identity'] = identity
    return result


def _object(properties, *, required=None):
    return dict(type='object', properties=properties,
        required=sorted(properties if required is None else required), additionalProperties=False)


def _integer(minimum, maximum):
    return dict(type='integer', minimum=minimum, maximum=maximum)


def _nullable(schema):
    return dict(schema, nullable=True)


def _issue(issues, path, code, message, owner, *, kind='structural'):
    issues.append(dict(path=path or '/', code=code, message=message, owner=owner, kind=kind))


def _check(value, schema, path, owner, issues):
    if value is None and schema.get('nullable'):
        return
    if 'oneOf' in schema:
        alternatives = []
        for branch in schema['oneOf']:
            errors = []
            _check(value, branch, path, owner, errors)
            if not errors:
                return
            alternatives.append(errors)
        issues.extend(min(alternatives, key=len))
        return
    kind = schema.get('type', 'any')
    correct = {'object': isinstance(value, dict), 'array': isinstance(value, list),
        'string': isinstance(value, str), 'integer': type(value) is int,
        'number': type(value) in {int, float} and math.isfinite(value),
        'boolean': type(value) is bool, 'any': True}[kind]
    if not correct:
        _issue(issues, path, 'type', f'Expected {kind}; received {type(value).__name__}.', owner)
        return
    if 'enum' in schema and value not in schema['enum']:
        _issue(issues, path, 'enum', f"Received {value!r}; expected one of {schema['enum']!r}.", owner)
    if kind == 'object':
        properties = schema.get('properties', {})
        for name in sorted(set(schema.get('required', ())) - set(value)):
            _issue(issues, path + '/' + name, 'required', 'Required field is missing.', owner)
        if schema.get('additionalProperties') is False:
            for name in sorted(set(value) - set(properties)):
                _issue(issues, path + '/' + name, 'extra_field', 'Field is not part of this object.', owner)
        for name in sorted(set(value) & set(properties)):
            _check(value[name], properties[name], path + '/' + name, owner, issues)
    elif kind == 'array':
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', float('inf')):
            _issue(issues, path, 'count', f"Received {len(value)} items; expected {schema.get('minItems', 0)}..{schema.get('maxItems', 'unbounded')}.", owner)
        for index, item in enumerate(value):
            _check(item, schema['items'], path + '/' + str(index), owner, issues)
        values = value if schema.get('uniqueItems') else [v.get(schema['identity']) for v in value if isinstance(v, dict)] if 'identity' in schema else []
        if any(item in values[:index] for index, item in enumerate(values)):
            _issue(issues, path, 'duplicate', 'Identities or values must be unique.', owner)
    elif kind == 'string':
        valid = (schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', float('inf'))
            and (not schema.get('trimmed') or value == value.strip())
            and (not schema.get('nonblank') or bool(value.strip()))
            and (not schema.get('disallow_control_characters') or not any(ord(c) < 32 and c not in '\n\t' for c in value))
            and (not schema.get('pattern') or re.fullmatch(schema['pattern'], value) is not None))
        if not valid:
            _issue(issues, path, 'string', f"Received {value!r}; expected {schema!r}.", owner)
    elif kind in {'integer', 'number'}:
        if value < schema.get('minimum', -float('inf')) or (schema.get('maximum') is not None and value > schema['maximum']):
            _issue(issues, path, 'range', f"Received {value!r}; expected {schema.get('minimum', '-unbounded')}..{schema.get('maximum', 'unbounded')}.", owner)

