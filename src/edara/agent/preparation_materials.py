"""Source-bound preparation handoff for authors and independent reviewers."""
from .store_v2 import StateRef, StateStoreError
from .preparation_authority import current


def source_view(view, invocation):
    source = view.at(StateRef.parse(invocation['source_state_ref']))
    return source if current(source) is not None else None


def resource_view(view, invocation):
    from .resources import snapshot
    source = source_view(view, invocation)
    return None if source is None else snapshot(source, model_visible=True)


def material_view(view, invocation, role):
    source = source_view(view, invocation)
    if source is None:
        return None
    from .preparation_planning import methods, verified_receipt
    from .preparation import artifact_sha256
    from .research_workspace_v2 import _BYTE_KINDS
    result = []
    # These are proposal/model consumers only. Subject dispatch has a separate
    # explicit material contract and never consumes this projection.
    if role not in {'proposer', 'scientific_reviewer'}:
        return []
    for ref, method in methods(source, invocation['inputs']):
        for requirement in method.get('preparation_requirements', []):
            receipt = verified_receipt(source, ref, requirement)
            if receipt is None:
                continue
            visible = requirement['visibility'] != 'reviewers_only' or role == 'scientific_reviewer'
            outputs = {o['path']: o for o in requirement['outputs']}
            files = []
            for item in receipt['files']:
                row = dict(item, format=outputs[item['path']]['format'], content_withheld=not visible)
                if visible:
                    blob_ref = source.reference('research_artifacts', item['sha256'])
                    if blob_ref is None or (blob_ref.kind, blob_ref.object_schema) != _BYTE_KINDS['experiment']:
                        raise StateStoreError('Verified preparation output is missing its original bytes.')
                    raw = source.read_blob(blob_ref)
                    if len(raw) != item['size_bytes']:
                        raise StateStoreError('Verified preparation output size changed.')
                    row['source_ref'] = blob_ref.as_dict()
                    if row['format'] in {'json', 'text'}:
                        row['content_utf8'] = raw.decode('utf8')
                    # Binary files remain exact source refs; a model may not infer
                    # their contents. A readable conversion needs its own spec.
                files.append(row)
            result.append(dict(source_design_ref=ref.as_dict(), requirement_id=requirement['requirement_id'],
                receipt_sha256=artifact_sha256(receipt), visibility=requirement['visibility'], files=files))
    return result
