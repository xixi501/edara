"""Export one design with its original review, using the source run's frozen runtime.

This tool intentionally imports only APIs which existed before design adoption.
It reads the source run and never resumes or changes it.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from edara.agent.contracts import canonical_json_bytes
from edara.agent.runtime import open_store
from edara.agent.store_v2 import ObjectRef, canonical_bytes
from edara.agent.task_state import read_task_root


def export_input(store, card_sha256):
    view = store.view()
    available = {r.sha256: r for _, r in view.references('research_artifacts')}
    read = lambda sha: view.read_object(available[sha])
    card = read(card_sha256)
    roots = dict(execution_card=card_sha256,
        **{k:card[k+'_sha256'] for k in ('candidate','method','experiment_plan','evidence_view')})
    roots['basis'] = read(roots['evidence_view'])['basis_sha256']
    matches = []
    for _, ref in view.references('executions'):
        execution = view.read_object(ref)
        call = view.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']
        result = execution['skill_result']
        if (call['capability_id'] == 'proposal.design.review' and result['status']=='completed'
                and all(call['inputs'][k+'_sha256']==roots[k] for k in ('candidate','method','experiment_plan','evidence_view'))
                and not read(result['outputs']['ledger_sha256'])['issues']):
            matches.append((call,result))
    if len(matches)!=1:
        raise ValueError('Expected exactly one accepted joint review for this design.')
    call, result = matches[0]
    roots['design_review'] = result['outputs']['ledger_sha256']
    calls = []
    for _, ref in view.references('model_calls'):
        record = view.read_object(ref)
        request_ref = ObjectRef.parse(record['request_ref'])
        request = view.read_object(request_ref)
        if request['operation_id'].startswith(call['invocation_id']+':model:') and record['phase']=='committed':
            calls.append((record,request))
    if len(calls)!=1:
        raise ValueError('Accepted source review does not have one consumed original call.')
    record, request = calls[0]
    response_ref = ObjectRef.parse(record['response_ref'])
    objects = {}
    pending = list(roots.values())
    while pending:
        digest = pending.pop()
        if digest in objects or digest not in available:
            continue
        ref = available[digest]
        codec = store._codecs[ref.kind,ref.object_schema]
        if codec.encoding == 'bytes':
            value = view.read_blob(ref)
            row = dict(ref=ref.as_dict(),encoding='base64',value=base64.b64encode(value).decode())
        else:
            value = read(digest)
            raw = canonical_json_bytes(value)
            if hashlib.sha256(raw).hexdigest()!=digest:
                raise ValueError('Scientific source JSON uses an unsupported byte encoding.')
            row = dict(ref=ref.as_dict(),encoding='json',value=value)
            pending.extend(re.findall(r'(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])',json.dumps(value)))
        objects[digest] = row
    objects[response_ref.sha256] = dict(ref=response_ref.as_dict(),encoding='base64',
        value=base64.b64encode(view.read_blob(response_ref)).decode())
    def capture_ref(ref):
        if ref.sha256 in objects:
            return
        codec=store._codecs[ref.kind,ref.object_schema]
        if codec.encoding=='bytes':
            raw=view.read_blob(ref)
        else:
            value=view.read_object(ref)
            raw=(canonical_json_bytes if codec.encoding=='artifact_json' else canonical_bytes)(value)
        objects[ref.sha256]=dict(ref=ref.as_dict(),encoding='base64',value=base64.b64encode(raw).decode())
        if codec.encoding!='bytes':
            def refs_in(value):
                if isinstance(value,dict):
                    if value.get('schema_version')=='edara.agent-object-ref/v2':
                        yield ObjectRef.parse(value)
                    else:
                        for item in value.values():yield from refs_in(item)
                elif isinstance(value,list):
                    for item in value:yield from refs_in(item)
            for nested in refs_in(value):capture_ref(nested)
    capture_ref(ObjectRef.parse(record['request_ref']))
    body = dict(schema_version='edara.reviewed-experiment-input/v1',source_state_ref=view.state_ref.as_dict(),
        source_code_identity=store._metadata['source_manifest'],
        topic_sha256=read(roots['basis'])['topic_sha256'], roots=roots,
        objects=[objects[k] for k in sorted(objects)],
        review_proof=dict(invocation=call,request=request,request_ref=record['request_ref'],response_ref=response_ref.as_dict(),usage=record['usage']),
        created_at=datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z'))
    return dict(body,bundle_id='reviewed-experiment-input-'+hashlib.sha256(canonical_json_bytes(body)).hexdigest())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',required=True,type=Path)
    selection=parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--card')
    selection.add_argument('--coding-directory',type=Path,
        help='Export the accepted measurement and code draft for local continuation; no control state.')
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    store=open_store(args.run)
    try:
        if args.coding_directory is None:
            bundle=export_input(store,args.card)
        else:
            # Keep the source run's installed codecs and audit logic. Only this
            # read-only exporter comes from the current checkout, explicitly.
            import importlib.util
            spec=importlib.util.spec_from_file_location('edara.agent.experiment_continuation',
                Path(__file__).parents[1]/'src/edara/agent/experiment_continuation.py')
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            audit=store.verify()
            if audit['verdict']!='passed':raise ValueError('Source audit did not pass.')
            bundle=module.export_continuation(store,args.coding_directory)
        raw=canonical_json_bytes(bundle)
        import gzip
        packed=gzip.compress(raw,mtime=0) if args.output.suffix=='.gz' else raw
        args.output.parent.mkdir(parents=True,exist_ok=True)
        with args.output.open('xb') as handle:
            handle.write(packed)
        summary=dict(output=str(args.output),sha256=hashlib.sha256(packed).hexdigest(),source_input_sha256=hashlib.sha256(raw).hexdigest(),
            source_state_ref=bundle['source_state_ref'],objects=len(bundle['objects']))
        if 'continuation' in bundle:
            draft=bundle['continuation']['coding_draft']
            summary.update(coding_source_state_ref=draft.get('source_state_ref'),
                           historical_trial_count=len(draft.get('trial_sources',[])))
        print(json.dumps(summary,ensure_ascii=False))
    finally:
        store.close()


if __name__=='__main__':
    main()
