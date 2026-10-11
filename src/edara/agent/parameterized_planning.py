"""One capability menu and a fixed material catalogue for native research choices."""
from __future__ import annotations

import json
import re

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .store_v2 import ObjectRef, digest


def catalogue(options):
    """Project atomic input bindings, without enumerating combinations."""
    from .discovery_planning import selected_node
    entries, capabilities = {}, {}
    for option in options:
        if option.get('action_type') == 'pause':
            capabilities['pause:' + digest({
                'capability_id': option['capability_id'],
                'plan_node_id': option['plan_node_id'],
                'description': option['description'],
            })] = {
                'action_type': 'pause',
                'capability_id': option['capability_id'],
                'plan_node_id': option['plan_node_id'],
                'description': option['description'].split(
                    '\n<node>\n', 1
                )[0],
            }
            continue
        node = selected_node(option)
        capability = option['capability_id']
        text = option['description'].split('\n<node>\n', 1)[0]
        selected = []
        if '\n<materials>\n' in option['description']:
            selected = json.loads(option['description'].split('\n<materials>\n')[1].split('\n</materials>')[0])
        binding = dict(dependencies=node['dependencies'], material_ids=selected,
                       query_index=int(node['node_id'].rsplit('-q', 1)[1]) if capability == 'literature.search' else None)
        key = 'm-' + digest(dict(capability=capability, **binding))[:16]
        entries[key] = dict(material_id=key, capability_id=capability, binding=binding, description=text)
        capabilities[capability] = dict(action_type='propose_plan_delta', capability_id=capability,
            plan_node_id='select-' + capability,
            description='Choose material_ids from the fixed catalogue for this Skill. '
                        'Search and screen take one entry; merge accepts any nonempty subset. '
                        'Reading, sections and atom focus accept compatible subsets. '
                        'The Kernel creates the selected plan node.')
    return list(capabilities.values()), tuple(entries[k] for k in sorted(entries))


def validate_materials(values):
    if not isinstance(values, list):
        raise ArtifactValidationError('Policy material catalogue must be a list.')
    seen = set()
    for item in values:
        if not isinstance(item, dict) or set(item) != {'material_id','capability_id','binding','description'}:
            raise ArtifactValidationError('Policy material fields differ.')
        if item['material_id'] in seen:
            raise ArtifactValidationError('Policy material identifiers are duplicated.')
        seen.add(item['material_id'])
        binding = item['binding']
        if not isinstance(binding, dict) or set(binding) != {'dependencies','material_ids','query_index'}:
            raise ArtifactValidationError('Policy material binding differs.')
        if any(not isinstance(binding[k], list) or any(not isinstance(v, str) for v in binding[k])
               for k in ('dependencies','material_ids')):
            raise ArtifactValidationError('Policy material references are invalid.')
        if not isinstance(item['description'], str) or not isinstance(item['capability_id'], str):
            raise ArtifactValidationError('Policy material description is invalid.')
        expected = 'm-' + digest(dict(capability=item['capability_id'], **binding))[:16]
        if item['material_id'] != expected:
            raise ArtifactValidationError('Policy material identity differs from its binding.')
    return json.loads(canonical_json_bytes(values))


def model_materials(values):
    """Expose selectable entries; the Kernel retains their internal bindings."""
    result = []
    for item in values:
        entry = {key: item[key] for key in ('material_id', 'capability_id', 'description')}
        if item['capability_id'] == 'literature.atom.focus':
            entry['compatibility_group'] = 'review-' + digest(sorted(item['binding']['dependencies']))[:16]
        result.append(entry)
    return result


def bind_selection(view, action, ids):
    from .research_capability_routing import research_node
    if (not isinstance(ids, list) or not ids or any(not isinstance(x, str) for x in ids)
            or len(ids) != len(set(ids))):
        raise ArtifactValidationError('Skill selection requires distinct material_ids.')
    available = {m['material_id']: m for m in view['materials']}
    rejected = [key for key in ids
                if key not in available or available[key]['capability_id'] != action['capability_id']]
    if rejected:
        allowed = sorted(key for key, item in available.items()
                         if item['capability_id'] == action['capability_id'])
        raise ArtifactValidationError(
            'Selected material is unavailable for this Skill in the fixed view. '
            + json.dumps(dict(capability_id=action['capability_id'],
                              rejected_material_ids=rejected, allowed_material_ids=allowed),
                         ensure_ascii=True, sort_keys=True)
            + ' Copy exact materials[].material_id values for this Skill; internal binding references are not selectable.')
    selected = [available[key] for key in sorted(ids)]
    capability = action['capability_id']
    resources=[m for m in selected if any(v.startswith('resource:') for v in m['binding']['material_ids'])]
    if resources:
        if len(selected)!=1 or len(resources[0]['binding']['material_ids'])!=1:
            raise ArtifactValidationError('Resource selection requires one frozen request.')
        binding=resources[0]['binding'];key=binding['material_ids'][0].removeprefix('resource:')
        if not re.fullmatch('[0-9a-f]{64}',key):raise ArtifactValidationError('Invalid resource material identity.')
        return dict(node_id='node-resource-'+key,capability_id=capability,dependencies=binding['dependencies'],state='pending'),binding['material_ids']
    scientific=[m for m in selected if any(v.startswith('science:') for v in m['binding']['material_ids'])]
    if scientific:
        if len(selected)!=1 or len(scientific[0]['binding']['material_ids'])!=1:
            raise ArtifactValidationError('Scientific selection requires one exact source.')
        b=scientific[0]['binding'];key=b['material_ids'][0].removeprefix('science:')
        if not re.fullmatch('[0-9a-f]{64}',key): raise ArtifactValidationError('Invalid scientific material identity.')
        return dict(node_id='node-science-'+key,capability_id=capability,dependencies=b['dependencies'],state='pending'),b['material_ids']
    preparations=[m for m in selected if any(v.startswith('preparation:') for v in m['binding']['material_ids'])]
    if preparations:
        if len(selected)!=1 or len(preparations[0]['binding']['material_ids'])!=1:
            raise ArtifactValidationError('Preparation selects exactly one frozen source binding.')
        b=preparations[0]['binding'];key=b['material_ids'][0].removeprefix('preparation:')
        if not re.fullmatch('[0-9a-f]{64}',key): raise ArtifactValidationError('Invalid preparation material identity.')
        return dict(node_id='node-preparation-'+key,capability_id=capability,dependencies=b['dependencies'],state='pending'),b['material_ids']
    successors = [m for m in selected if any(v.startswith('continuation:') for v in m['binding']['material_ids'])]
    if successors:
        if len(selected) != 1 or len(successors[0]['binding']['material_ids']) != 1:
            raise ArtifactValidationError('Continuation selects one frozen source binding.')
        binding = successors[0]['binding']
        key = binding['material_ids'][0].removeprefix('continuation:')
        if not re.fullmatch('[0-9a-f]{64}', key):
            raise ArtifactValidationError('Continuation material identity is invalid.')
        return dict(node_id='node-continuation-' + key, capability_id=capability,
            dependencies=binding['dependencies'], state='pending'), binding['material_ids']
    revisions = [m for m in selected if any(v.startswith('revision:') for v in m['binding']['material_ids'])]
    if revisions:
        if len(selected) != 1 or len(revisions[0]['binding']['material_ids']) != 1:
            raise ArtifactValidationError('Revision selects one request and its producing inputs.')
        binding = revisions[0]['binding']
        from .research_revision import bind_revision_material
        node = bind_revision_material(binding['material_ids'][0],capability,binding['dependencies'])
        return node, binding['material_ids']
    proposal = [m for m in selected if any(v.startswith('proposal:') for v in m['binding']['material_ids'])]
    if proposal:
        if len(selected) != 1 or len(proposal[0]['binding']['material_ids']) != 1:
            raise ArtifactValidationError('A Proposal choice selects one reviewed alternative.')
        binding = proposal[0]['binding']
        node_id = binding['material_ids'][0].removeprefix('proposal:')
        if not node_id.startswith('node-proposal-'):
            raise ArtifactValidationError('Proposal material does not identify a reviewed action.')
        return dict(node_id=node_id, capability_id=capability, dependencies=binding['dependencies'], state='pending'), binding['material_ids']
    repair = [m for m in selected if any(v.startswith('repair:') for v in m['binding']['material_ids'])]
    if repair:
        if len(selected) != 1 or len(repair[0]['binding']['material_ids']) != 1:
            raise ArtifactValidationError('Repair selects one failed attempt with its original inputs.')
        node = research_node(capability, repair[0]['binding']['dependencies'],
                             dict(source_state_ref=view['source_state_ref'], material_ids=ids))
        node['node_id'] = node['node_id'].replace('node-', 'node-repair-', 1)
        return {k:node[k] for k in ('node_id','capability_id','dependencies','state')}, repair[0]['binding']['material_ids']
    if capability in {'literature.search','literature.screen','literature.shortlist.verify','research.topic.frame','literature.query.plan','evidence.statement.extract'} and len(ids) != 1:
        raise ArtifactValidationError('This Skill consumes one material binding per invocation.')
    dependencies = sorted({d for m in selected for d in m['binding']['dependencies']})
    materials = sorted({d for m in selected for d in m['binding']['material_ids']})
    if capability == 'literature.atom.focus' and len(dependencies) != 1:
        raise ArtifactValidationError('One focus portfolio consumes one reviewed atom set; choose any subset within that set.')
    # An empty section selection means question ranking, not every section.
    if capability == 'literature.passage.rank' and materials and any(not m['binding']['material_ids'] for m in selected):
        raise ArtifactValidationError('Choose question ranking or explicit sections in one invocation.')
    supplement = any(value.startswith('gap:') for value in materials)
    atom = capability in {'literature.fulltext.acquire','literature.passage.rank','literature.atom.plan','literature.atom.focus','literature.pdf.parse'}
    node = research_node(capability, dependencies, dict(source_state_ref=view['source_state_ref'], material_ids=sorted(ids)))
    human_supplement = any(value.startswith('supplement:') for value in materials)
    if human_supplement and (capability != 'literature.query.plan' or len(materials) != 1):
        raise ArtifactValidationError('Human supplementation starts with one request and a query plan.')
    prefix = ('node-human-supplement-' if human_supplement else 'node-evidence-supplement-' if supplement else
              'node-atomization-' if atom else 'node-discovery-')
    node['node_id'] = node['node_id'].replace('node-', prefix, 1)
    if capability == 'literature.search':
        node['node_id'] += '-q' + str(selected[0]['binding']['query_index'])
    fields = {k:node[k] for k in ('node_id','capability_id','dependencies','state')}
    return fields, materials


def turn_node(turn):
    return turn['policy_decision']['add_nodes'][0]


def turn_materials(view, turn):
    fixed = view.read_object(ObjectRef.parse(turn['policy_view_ref']))
    return bind_selection(fixed, turn['selected_action'], turn['policy_decision']['material_ids'])[1]


def selected_sources(view, node):
    from .plan_state import read_plan
    from .research_capability_routing import outputs_by_node
    from .native_routing import native_routing_context
    context = native_routing_context(view)
    outputs = outputs_by_node(context.store)
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    kinds = {'reading':('literature.shortlist.verify','shortlist_sha256'),
             'parsed':('literature.pdf.parse','parsed_index_sha256'),
             'selections':('literature.passage.rank','selection_index_sha256'),
             'reviews':('literature.atom.review','atom_review_sha256'),
             'atoms':('literature.atom.extract','atom_set_sha256')}
    result = {}
    for kind, (capability, output) in kinds.items():
        found, seen, pending = set(), set(), list(node['dependencies'])
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            source = nodes[key]
            if source['capability_id'] == capability:
                found.add(outputs[key][output])
            else:
                pending.extend(source['dependencies'])
        result[kind] = sorted(found)
    return result
