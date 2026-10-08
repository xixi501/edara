"""Deterministic native artifact export with immutable continuation lineage."""
from __future__ import annotations
import html
import json
from .evidence_state import read_evidence
from .plan_state import read_plan
from .run_control import run_status
from .runtime import local_directory
from .store_v2 import ObjectRef, StateStoreError, canonical_bytes


def export_payload(store, *, reference=None):
    from .api_analysis import VALIDATORS as ANALYSIS_VALIDATORS
    from .subject_api import SUBJECT_CODECS
    from .paper_phase import PAPER_EXPORT_SCHEMA, PAPER_MANUSCRIPT_SCHEMA, PAPER_MATERIALS_SCHEMA, PAPER_REVIEW_SCHEMA
    from .native_proposal_state import PROPOSAL_VALIDATORS
    from .research_cycle import CYCLE_SCHEMA
    from .stage_checkpoints import execution_scope, continuations
    from .research_evidence_contracts import STAGE0_V2_VALIDATORS, STAGE1_VALIDATORS, STAGE2_VALIDATORS
    view = store.view(reference)
    materials = []
    for _,ref in view.references('research_artifacts'):
        stage = next((name for name,schemas in [('stage-0',STAGE0_V2_VALIDATORS),('stage-1',STAGE1_VALIDATORS),
            ('stage-2',STAGE2_VALIDATORS),
            ('paper',{PAPER_EXPORT_SCHEMA,PAPER_MANUSCRIPT_SCHEMA,PAPER_MATERIALS_SCHEMA,PAPER_REVIEW_SCHEMA}),
            ('stage-3',PROPOSAL_VALIDATORS),('collection',{codec.schema for codec in SUBJECT_CODECS}),
            ('analysis',ANALYSIS_VALIDATORS)]
            if ref.object_schema in schemas),'shared')
        if ref.kind == 'research_artifact':
            materials.append(dict(stage=stage,ref=ref.as_dict(),value=view.read_object(ref)))
    control = view.get('run_control','current')
    completion = None if control is None or control['completion_ref'] is None else view.read_object(ObjectRef.parse(control['completion_ref']))
    cycles = [dict(ref=item['ref'], value=item['value']) for item in materials
              if item['ref']['object_schema'] == CYCLE_SCHEMA]
    return dict(schema_version='edara.api-research-export/v1',state_ref=view.state_ref.as_dict(),
        execution_branch_id=execution_scope(view), checkpoint_continuations=continuations(view),
        status=run_status(view), completeness='completed' if control and control['status']=='completed' else 'incomplete',
        completion=completion,plan=read_plan(view),evidence=read_evidence(view,include_invalidated=True),
        materials=materials,research_cycles=cycles,
        pivots=[view.read_object(r) for _,r in view.references('pivot_cases')],
        output_feedback=[view.read_object(r) for _,r in view.references('output_feedback')],
        audit_references={name:[r.as_dict() for _,r in view.references(name)] for name in
            ('action_attempts','model_calls','contexts','control_events','completions','output_feedback',
             'output_receipts','output_compositions','output_reuses','method_document_recoveries','subject_calls',
             'stage_boundaries','model_recovery','model_interruptions','model_replacement_authorizations')},
        scientific_boundary=('Scientific completion requires the frozen analysis, independent recomputation and '
            'result review. Each artifact retains its failures, missing data and limitations.'))


def export_run(store, output, *, reference=None):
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
    page += '<pre>'+html.escape(json.dumps({k:v for k,v in payload.items() if k!='materials'},ensure_ascii=False,indent=2))+'</pre>'
    for item in payload['materials']:
        page += '<details><summary>'+html.escape(item['stage']+' · '+item['ref']['object_schema'])+'</summary><pre>'
        page += html.escape(json.dumps(item,ensure_ascii=False,indent=2))+'</pre></details>'
    (output/'agent-export.html').write_text(page,encoding='utf-8')
    return dict(state_ref=payload['state_ref'],completeness=payload['completeness'],
        json_path=str(output/'agent-export.json'),html_path=str(output/'agent-export.html'))
