"""Locate requirement owners only in the target's immutable dependency graph.

The caller still applies the ordinary scope projection. Neither a current head
nor a requirement's arbitrary version ID authorizes adding material to Review.
"""
from collections import deque

from ..domain.contracts import FrameworkError


def requirement_ancestors(version, get_version, *, include_definitions=False):
    needed = {item['responsible_version'] for item in version.get('requirements', [])
              if item.get('responsible_version')}
    supplied = {version['version_id'], *(d['version_id'] for d in version['dependencies'])}
    needed -= supplied
    pending = deque(version['dependencies'])
    seen = {version['version_id']}
    result = []
    while (needed or include_definitions) and pending:
        dependency = pending.popleft()
        identity = dependency['version_id']
        if identity in seen:
            continue
        seen.add(identity)
        parent = get_version(identity)
        if (not parent or parent['content_hash'] != dependency['content_hash']
                or parent['kind'] != dependency['kind']
                or parent['topic_contract_version'] != version['topic_contract_version']):
            raise FrameworkError('review_ancestor_unbound', 'Requirement context needs an exact bound ancestor')
        if identity in needed:
            result.append(parent)
            needed.remove(identity)
        elif include_definitions and identity not in supplied:
            result.append(parent)
        pending.extend(parent['dependencies'])
    return result, sorted(needed)
