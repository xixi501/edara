"""Readable experiment-first projection of fixed native artifacts."""
import html
import json

from .experiment_cycle import ISOLATED_RESULT_SCHEMA, GROUPED_RESULT_SCHEMA
from .grouped_measurements import COLLECTION_RESULT_SCHEMA
from .store_v2 import ObjectRef, StateStoreError


def experiment_pages(store, payload, output, *, result_sha256=None):
    # Explicitly use the exported state, never a later live head.
    from .store_v2 import StateRef
    view = store.view(StateRef.parse(payload['state_ref']))
    values = {item['ref']['sha256']:item['value'] for item in payload['materials']}
    refs = {item['ref']['sha256']:ObjectRef.parse(item['ref']) for item in payload['materials']}
    sections = []
    for result_sha,result in values.items():
        if result['schema_version'] not in {ISOLATED_RESULT_SCHEMA,GROUPED_RESULT_SCHEMA,COLLECTION_RESULT_SCHEMA}:
            continue
        if result_sha256 is not None and result_sha!=result_sha256:
            continue
        attempt = values[result['attempt_sha256']]
        implementation = values[attempt['implementation_sha256']]
        card = values[result['execution_card_sha256']]
        implementation_review = values[attempt['implementation_review_sha256']]
        reviews = [v for v in values.values() if v.get('schema_version') in {'edara.experiment-result-review/v1','edara.experiment-result-review/v2'} and v['result_sha256']==result_sha]
        review_ids = {k for k,v in values.items() if v in reviews}
        decisions = [v for v in values.values() if v.get('schema_version','').startswith('edara.experiment-feedback-decision/') and v['result_review_sha256'] in review_ids]
        passed = (result['status']=='complete' and result['execution_validity']=='valid'
                  and implementation_review['verdict']=='accepted')
        package = dict(schema_version='edara.experiment-delivery/v1',state_ref=payload['state_ref'],
            result_ref=refs[result_sha].as_dict(),x4_a='passed' if passed else 'verification_pending' if result['execution_validity']=='unverified' else 'invalid_execution',
            scientific_interpretation='pending' if not reviews else reviews,
            feedback_observation='pending' if not decisions else decisions,
            question=card['research_question'],non_goals=card['non_goals'],execution_card=card,
            method=values[implementation['method_sha256']],experiment_plan=values[implementation['experiment_plan_sha256']],
            implementation=implementation,implementation_review=implementation_review,attempt=attempt,result=result)
        directory = output/'experiments'/result_sha
        directory.mkdir(parents=True,exist_ok=True)
        files = []
        artifact_groups = [('source',implementation['source_artifacts']),('outputs',result['raw_artifacts'])]
        if result['schema_version'] in {GROUPED_RESULT_SCHEMA,COLLECTION_RESULT_SCHEMA}:
            verification = values.get(result['verification_sha256'])
            checker_sha=verification['checker_sha256'] if verification else implementation_review.get('checker_sha256')
            checker = values.get(checker_sha)
            package.update(measurement_plan=values[implementation['measurement_plan_sha256']],
                measurement_review=None if checker is None else values[checker['measurement_review_sha256']],checker=checker,verification=verification,
                verification_review=None if verification is None else values[verification.get('checker_review_sha256',verification['implementation_review_sha256'])],
                acceptance_scope='Grouped experiment and independent interpretation; X4-B follow-up is reported separately.')
            if result['schema_version']==COLLECTION_RESULT_SCHEMA:
                package.update(schema_version='edara.experiment-delivery/v2',
                    collection_status=result['collection_status'],verification_status=result['verification_status'],
                    definition_review=values[implementation['definition_review_sha256']])
            if checker is not None:
                artifact_groups.append(('checker-source',checker['source_artifacts']))
                for index, run in enumerate(checker['validation_runs']):
                    artifact_groups.append(('checker-tests/'+str(index),run['records']))
            if verification:
                artifact_groups.append(('verification',verification['records']))
        for kind,items in artifact_groups:
            for row in items:
                ref = ObjectRef.parse(row['object_ref'])
                if view.reference('research_artifacts',ref.sha256)!=ref:
                    raise StateStoreError('Export cannot read an uncommitted experiment file.')
                from .container_execution import relative_file
                path = directory/kind/relative_file(row['path'])
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(view.read_blob(ref))
                files.append((kind+'/'+row['path'],path.relative_to(output).as_posix()))
        for name in ('stdout','stderr'):
            ref = view.reference('research_artifacts',attempt[name+'_sha256'])
            if ref is None:
                raise StateStoreError('Experiment log is unavailable in the exported state.')
            path = directory/(name+'.log')
            path.write_bytes(view.read_blob(ref))
            files.append((name+'.log',path.relative_to(output).as_posix()))
        (directory/'experiment.json').write_text(json.dumps(package,ensure_ascii=False,indent=2),encoding='utf-8')
        section = '<section><h2>'+html.escape(card['research_question'])+'</h2>'
        section += '<p>首轮产物检查：'+html.escape(package['x4_a'])+'；独立科学解释：'+('尚未完成' if not reviews else html.escape(reviews[-1]['verdict']))+'</p>'
        if result['schema_version']==COLLECTION_RESULT_SCHEMA:
            section += '<p>数据采集：'+html.escape(result['collection_status'])+'；关键计算复核：'+html.escape(result['verification_status'])+'</p>'
        section += '<p>本次不回答：'+html.escape('；'.join(card['non_goals']))+'</p>'
        for title,value in (('实际测量与独立重算',dict(measurements=result['measurements'],checks=result['metric_checks'])),
                            ('实际运行条件',attempt['container_operation']['binding']),('结果后的选择',decisions)):
            section += '<h3>'+title+'</h3><pre>'+html.escape(json.dumps(value,ensure_ascii=False,indent=2))+'</pre>'
        section += '<h3>实际文件</h3><ul>'+''.join('<li><a href="'+html.escape(url,quote=True)+'">'+html.escape(label)+'</a></li>' for label,url in files)+'</ul>'
        section += '<details><summary>完整步骤、方法和版本绑定</summary><pre>'+html.escape(json.dumps(package,ensure_ascii=False,indent=2))+'</pre></details></section>'
        sections.append(section)
    return ''.join(sections)


def export_new_formal_result(store, execution):
    result_sha = execution['skill_result']['outputs'].get('experiment_result_sha256')
    if result_sha is None:
        return
    ref = store.view().reference('research_artifacts',result_sha)
    if ref is None or ref.object_schema not in {ISOLATED_RESULT_SCHEMA,GROUPED_RESULT_SCHEMA,COLLECTION_RESULT_SCHEMA}:
        return
    from .runtime_export import export_run
    # Each first-round delivery binds this exact state and is never overwritten
    # by a later result review, feedback action or second experiment.
    target = store.run_dir/'reports'/('x4-a-'+result_sha)
    if target.exists():
        raise StateStoreError('This formal result already has an export destination; preserve it.')
    export_run(store,target,reference=store.head(),experiment_sha256=result_sha)
