"""Deterministic native artifact export, without historical checkpoint adapters."""
from __future__ import annotations
import html
import json
from .evidence_state import read_evidence
from .plan_state import read_plan
from .run_control import run_status
from .runtime import local_directory
from .store_v2 import ObjectRef, StateStoreError, canonical_bytes


def export_payload(store, *, reference=None):
    from .experiment_cycle import EXPERIMENT_CODECS
    from .native_proposal_state import PROPOSAL_VALIDATORS
    from .research_cycle import CYCLE_SCHEMA
    from .research_evidence_contracts import STAGE0_V2_VALIDATORS, STAGE1_VALIDATORS, STAGE2_VALIDATORS
    view = store.view(reference)
    materials = []
    for _,ref in view.references('research_artifacts'):
        stage = next((name for name,schemas in [('stage-0',STAGE0_V2_VALIDATORS),('stage-1',STAGE1_VALIDATORS),
            ('stage-2',STAGE2_VALIDATORS),('stage-3',PROPOSAL_VALIDATORS),
            ('stage-4',{codec.schema for codec in EXPERIMENT_CODECS})]
            if ref.object_schema in schemas),'shared')
        if ref.kind == 'research_artifact':
            materials.append(dict(stage=stage,ref=ref.as_dict(),value=view.read_object(ref)))
    control = view.get('run_control','current')
    completion = None if control is None or control['completion_ref'] is None else view.read_object(ObjectRef.parse(control['completion_ref']))
    cycles = [dict(ref=item['ref'], value=item['value']) for item in materials
              if item['ref']['object_schema'] == CYCLE_SCHEMA]
    from .experiment_resources import RESOURCE_PREPARATION_SCHEMA, ENVIRONMENT_RESOURCE_SCHEMA, resource_handoff
    from .task_state import read_task_root
    config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    values = {item['ref']['sha256']: item['value'] for item in materials}
    handoffs = []
    for item in materials:
        if item['ref']['object_schema'] not in {RESOURCE_PREPARATION_SCHEMA, ENVIRONMENT_RESOURCE_SCHEMA}:
            continue
        preparation = item['value']
        card = values.get(preparation['execution_card_sha256'])
        if card is None:
            raise StateStoreError('Resource handoff is missing its committed execution card.')
        handoffs.append(dict(preparation_ref=item['ref'], report=resource_handoff(card, preparation,
            local_catalog=config.get('experiment', {}).get('local_catalog', {}))))
    return dict(schema_version='edara.agent-native-export/v1',state_ref=view.state_ref.as_dict(),
        status=run_status(view), completeness='completed' if control and control['status']=='completed' else 'incomplete',
        completion=completion,plan=read_plan(view),evidence=read_evidence(view,include_invalidated=True),
        materials=materials,research_cycles=cycles,resource_handoffs=handoffs,
        pivots=[view.read_object(r) for _,r in view.references('pivot_cases')],
        output_feedback=[view.read_object(r) for _,r in view.references('output_feedback')],
        audit_references={name:[r.as_dict() for _,r in view.references(name)] for name in
            ('action_attempts','model_calls','contexts','control_events','completions','output_feedback',
             'output_receipts','output_compositions','output_reuses','resource_supplies')},
        scientific_boundary=('Artifacts preserve their own review status. A recorded exploratory experiment and its '
            'review do not establish a general scientific claim or an isolated Judge score.'))


def export_run(store, output, *, reference=None, experiment_sha256=None):
    output = local_directory(output,must_exist=False)
    if output.exists() and any(output.iterdir()):
        raise StateStoreError('Export requires an empty destination; previous reports are preserved.')
    payload = export_payload(store,reference=reference)
    output.mkdir(parents=True,exist_ok=True)
    (output/'agent-export.json').write_bytes(canonical_bytes(payload))
    page = '<!doctype html><meta charset="utf-8"><title>E-DARA 原生研究报告</title>'
    page += '<style>body{font:16px system-ui;max-width:1100px;margin:40px auto;padding:0 20px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f7;padding:20px}summary{cursor:pointer}</style>'
    page += '<h1>E-DARA 原生研究报告</h1><p>'+html.escape(payload['completeness'])+'</p>'
    page += '<p>材料状态、实现评审、工程执行、实验解释和一般科学结论分别判断。本报告不提供独立 Judge 评分。</p>'
    if payload['resource_handoffs']:
        page += '<h2>Proposal 资源交接</h2><p>按原准备记录分别展示；早期缺项不代表后来仍然缺失。补齐后须由系统重检。</p>'
        for handoff in payload['resource_handoffs']:
            page += '<details open><summary>资源准备记录：'+html.escape(handoff['preparation_ref']['sha256'])+'</summary><pre>'
            page += html.escape(json.dumps(handoff['report'],ensure_ascii=False,indent=2))+'</pre></details>'
    from .experiment_export import experiment_pages
    page += experiment_pages(store,payload,output,result_sha256=experiment_sha256)
    page += '<pre>'+html.escape(json.dumps({k:v for k,v in payload.items() if k!='materials'},ensure_ascii=False,indent=2))+'</pre>'
    for item in payload['materials']:
        page += '<details><summary>'+html.escape(item['stage']+' · '+item['ref']['object_schema'])+'</summary><pre>'
        page += html.escape(json.dumps(item,ensure_ascii=False,indent=2))+'</pre></details>'
    (output/'agent-export.html').write_text(page,encoding='utf-8')
    return dict(state_ref=payload['state_ref'],completeness=payload['completeness'],
        json_path=str(output/'agent-export.json'),html_path=str(output/'agent-export.html'))
