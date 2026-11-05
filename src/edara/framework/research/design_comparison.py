"""Navigation over already scope-projected definitions; never a scientific judge."""
from ..domain.review_packet import _filter_artifact
from .review_changes import changed_paths

PROTOCOL = 'bound-design-comparison/v1'


def projection(target, upstream, allowed, *, target_ref='packet:/target/payload'):
    def escape(key):
        return key.replace('~', '~0').replace('/', '~1')
    current = _filter_artifact((target or {}).get('payload') or {}, set(allowed))
    definitions, differences = [], []
    for index, version in enumerate(upstream):
        payload = _filter_artifact(version['payload'], set(allowed))
        prefix = f'packet:/upstream/{index}/payload'
        definitions.append({'version_id':version['version_id'], 'kind':version['kind'],
            'content_hash':version['content_hash'],
            'field_refs':[prefix+'/'+escape(k) for k in sorted(payload)]})
        for key in sorted(set(current) & set(payload)):
            paths = changed_paths(payload[key], current[key])
            if paths:
                differences.append({'upstream_ref':prefix+'/'+escape(key),
                    'target_ref':target_ref+'/'+escape(key), 'changed_paths':paths})
    return {'protocol':PROTOCOL, 'bound_definitions':definitions,
            'target_version_id':(target or {}).get('version_id'),
            'target_field_refs':[target_ref+'/'+escape(k) for k in sorted(current)],
            'literal_differences':differences, 'scientific_verdict':None,
            'interpretation':'Exact definition references and literal same-field differences only. A new field may be elaboration, '
                'an added commitment or a conflict; assess its meaning independently. Author assertions and prior votes are not proof.'}
