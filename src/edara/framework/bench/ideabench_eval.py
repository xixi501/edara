"""Frozen IdeaBench evaluation, separated from native generation workspaces."""
from __future__ import annotations

import ast
import hashlib
import json
import math
from pathlib import Path
import re
import statistics

from .ideabench import REVISION, BATCH_SCHEMA, publish, read_release, case_identity
from ..domain.contracts import FrameworkError
from ..execution.store import digest, now

OFFICIAL_BLOBS = {'evaluate_hypotheses.py':'12a3db34e61e477a9907535cfa1e9c6a2b7398d8',
                  'llm_ranking_eval.py':'20178c796962a360394bf92b74484b216ced2de3',
                  'analyze_results.py':'73c1dde1e0401ab5495b16631cc1c0f84d31732a'}
BUNDLE = 'ideabench-frozen-evaluation/v1'
COMPARISON_BUNDLE = 'ideabench-frozen-evaluation/v2'
IDEA_BUNDLE = 'ideabench-idea-evaluation/v1'
IDEA_ARMS = ('edara', 'evoscientist', 'ai-scientist-v2')
DUAL_PARSER = 'official-and-strict/v1'
MARKDOWN_PARSER = 'official-and-strict/v2'


def load_protocol(directory):
    """Read constants from pinned official sources; never import their CLI/code."""
    trees = {}
    for name, expected in OFFICIAL_BLOBS.items():
        raw = (Path(directory)/name).read_bytes()
        if hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest() != expected:
            raise FrameworkError('benchmark_revision_mismatch', 'Official evaluator source differs: '+name)
        trees[name] = ast.parse(raw.decode())
    overlap = [n.value.value for n in ast.walk(trees['evaluate_hypotheses.py'])
               if isinstance(n, ast.keyword) and n.arg == 'template' and isinstance(n.value, ast.Constant)
               and isinstance(n.value.value, str) and '{hypothesis}' in n.value.value and '{abstract}' in n.value.value]
    ranking = [n.value.value for n in ast.walk(trees['llm_ranking_eval.py'])
               if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'prefix' for t in n.targets)
               and isinstance(n.value, ast.Constant)]
    if len(overlap) != 1 or len(ranking) != 1:
        raise FrameworkError('benchmark_protocol_invalid', 'Official prompt constants are ambiguous')
    return {'revision':REVISION,'blobs':dict(OFFICIAL_BLOBS), 'overlap':overlap[0], 'ranking_prefix':ranking[0]}


def prompts(protocol, hypothesis, target_abstract, reference_hypothesis):
    result = {'idea_overlap':protocol['overlap'].format(hypothesis=hypothesis, abstract=target_abstract)}
    for criterion in ('novelty','feasibility'):
        # Same official prefix, example whitespace, order and separator. Format
        # only the template so literal braces in research text stay literal.
        result[criterion] = '\n\n'.join([protocol['ranking_prefix'].format(ranking_criteria=criterion),
            f'Hypothesis A: \n {reference_hypothesis}', f'Hypothesis B: \n {hypothesis}'])
    return result


def parse_overlap(raw):
    match = re.fullmatch(r'\s*Rating:\s*(.*?)\s*Explanation:\s*(\S[\s\S]*)\s*', raw, re.S)
    if not match:
        return {'status':'invalid','reason':'missing_unambiguous_rating_and_explanation'}
    rating = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:/\s*10)?', match[1].strip())
    if not rating:
        return {'status':'invalid','reason':'ambiguous_rating'}
    value = float(rating[1])
    if not 1 <= value <= 10:
        return {'status':'invalid','reason':'rating_out_of_range'}
    return {'status':'valid','score':value,'explanation':match[2].strip()}


def parse_ranking(raw):
    ranking = re.findall(r'Hypothesis ([A-Z]):', raw)
    if len(ranking) != 2 or set(ranking) != {'A','B'}:
        return {'status':'invalid','reason':'ranking_duplicate_missing_or_foreign_label','ranking':ranking}
    return {'status':'valid','score':ranking.index('A')/(len(ranking)-1),'ranking':ranking}


def parse_dual(metric, raw, *, parser_version=DUAL_PARSER):
    """Pinned official extraction plus independent bounded, unambiguous checks.

    Reproduces the pure parser operations in the blob-verified official sources;
    the unmodified reply and both results are retained, including disagreements.
    Saved requests keep v1. The opt-in v2 also accepts a bold whole rating line;
    callers must save its interpretation separately from the original result.
    """
    if parser_version not in {DUAL_PARSER, MARKDOWN_PARSER}:
        raise FrameworkError('benchmark_evaluation_invalid', 'Unknown parser version')
    if metric == 'idea_overlap':
        try:
            part = raw.split('Rating:')[1].strip()
            explanation = part.split('Explanation:')[1].strip()
            rating = part.split('Explanation:')[0].strip()
        except IndexError:
            rating, explanation = 'N/A', raw
        found = re.search(r'\d+', rating) or re.search(r'\d+', explanation)
        official = {'score': int(found[0]) if found else None, 'rating': rating, 'explanation': explanation}
        normalized = re.sub(r'\*\*(Rating|Explanation):\*\*', r'\1:', raw)
        normalized = re.sub(r'\*\*(Rating|Explanation)\*\*:', r'\1:', normalized)
        if parser_version == MARKDOWN_PARSER:
            normalized = re.sub(r'(?m)^([ \t]*)\*\*(Rating:[^\r\n*]+)\*\*[ \t]*(?=\r?$)',
                                r'\1\2', normalized)
        strict = parse_overlap(normalized)
    else:
        ranking = re.findall(r'Hypothesis ([A-Z]):', raw)
        if not ranking:
            ranking = re.findall(r'\d+\.\s\*\*Hypothesis ([A-Z])\*\*', raw)
        official = {'ranking': ranking, 'score': ranking.index('A')/(len(ranking)-1) if 'A' in ranking and len(ranking)>1
                    else 0 if ranking == ['A'] else None}
        normalized = re.sub(r'\*\*Hypothesis ([A-Z])\*\*', r'Hypothesis \1', raw)
        # The official Markdown fallback does not require a colon.
        normalized = re.sub(r'(?m)^(\s*\d+\.\s*Hypothesis [A-Z])(?![A-Z:])', r'\1:', normalized)
        strict = parse_ranking(normalized)
    score = official['score']
    bounded = isinstance(score, (float, int)) and math.isfinite(score) and (
        1 <= score <= 10 if metric == 'idea_overlap' else 0 <= score <= 1)
    result = {'parser_version': parser_version, 'official': official, 'strict': strict,
              'status': 'valid' if bounded and strict['status'] == 'valid' else 'invalid'}
    if result['status'] == 'valid':
        result['score'] = score
    else:
        result['reason'] = strict.get('reason', 'official_score_invalid')
    return result


def freeze_evaluation(batch, exports, output, *, source, arm=None):
    batch, exports, output = Path(batch), Path(exports), Path(output)
    targets = {row['paperId']:row for row in read_release(source)[0]}
    manifest = json.loads((batch/'manifest.json').read_text())
    if arm not in {None, 'system', 'direct'}:
        raise FrameworkError('benchmark_evaluation_invalid', 'Unknown comparison arm')
    comparison = json.loads((batch/'comparison.json').read_text()) if arm else None
    if comparison and (comparison.get('manifest_sha256') != digest(manifest) or comparison.get('arms') != ['system', 'direct']):
        raise FrameworkError('benchmark_evaluation_invalid', 'Comparison manifest binding differs')
    if (manifest.get('schema_version') != BATCH_SCHEMA or manifest.get('revision') != REVISION
            or manifest.get('planned_denominator') != len(manifest.get('cases',[]))
            or not 1 <= len(manifest['cases']) <= 12):
        raise FrameworkError('benchmark_evaluation_invalid', 'A complete bounded development manifest is required')
    cases = []
    for entry in manifest['cases']:
        identity = entry['case_id']
        exported = json.loads((exports/(identity+'.json')).read_text())
        gold = json.loads((batch/'private'/(identity+'.json')).read_text())
        target = targets.get(gold.get('target_paper_id'))
        if (not target or case_identity(target['paperId']) != identity or
                any(gold.get(key) != target[key] for key in ('title','abstract','abstract_summary'))):
            raise FrameworkError('benchmark_evaluation_invalid','Reference answer differs from the pinned published release')
        if arm == 'direct':
            from .ideabench_direct import validate_export
            validate_export(exported, identity, entry['sha256'])
        if ((arm != 'direct' and exported.get('schema_version') != 'ideabench-reviewed-export/v1')
                or exported.get('case_id') != identity or gold.get('case_id') != identity
                or exported.get('public_case_sha256') != entry['sha256']
                or gold.get('public_case_sha256') != entry['sha256']
                or exported.get('setting') != manifest['setting']):
            raise FrameworkError('benchmark_evaluation_invalid', 'Export, private answer and public case binding differ')
        if any(e['status'] in {'running','draining'} for e in exported.get('executions',[])):
            raise FrameworkError('benchmark_generation_active', 'Freeze all generation outcomes before evaluating')
        hypotheses = exported.get('hypotheses')
        qualified = exported.get('status') == ('generated' if arm == 'direct' else 'qualified')
        if (not isinstance(hypotheses,list) or len(hypotheses) != int(qualified)
                or qualified and (not isinstance(hypotheses[0],str) or not hypotheses[0].strip())):
            raise FrameworkError('benchmark_evaluation_invalid', 'Missing cases cannot substitute another hypothesis')
        if qualified and arm != 'direct':
            plan = next((v for v in exported['lineage'] if v['version_id'] == exported['plan_version_id']),None)
            if (not plan or plan['kind'] != 'experiment_plan' or plan['content_hash'] != exported['plan_content_hash']
                    or hypotheses != [' '.join(plan['payload']['hypothesis'].split())]
                    or exported['qualification']['qualification'] != 'eligible'
                    or not exported['qualification']['review_completed']):
                raise FrameworkError('benchmark_evaluation_invalid', 'External hypothesis differs from the exact qualified Plan')
        if arm:
            exported_arm = exported.get('arm', 'system')
            if exported_arm != arm:
                raise FrameworkError('benchmark_evaluation_invalid', 'Candidate belongs to another arm')
        cases.append({'case_id':identity,'status':exported['status'],'hypotheses':hypotheses,
            'target_abstract':gold['abstract'],'reference_hypothesis':gold['abstract_summary'],
            'export_sha256':digest(exported),'gold_sha256':digest(gold),'plan_version_id':exported.get('plan_version_id'),
            'source_revision':exported.get('source_revision'),'attempt_sha256':exported.get('attempt_sha256')})
        if arm:
            cases[-1]['arm'] = arm
    cohorts = {}
    for case in cases:
        cohorts.setdefault(case['source_revision'] or 'unbound',[]).append(case['case_id'])
    result = {'schema_version':BUNDLE,'revision':REVISION,'split':'development','num_hyp':1,
        'planned_denominator':len(cases),'generation_manifest_sha256':digest(manifest),
        'budget_microusd':manifest['budget_microusd']['evaluation'],'cases':cases,
        'source_cohorts':cohorts,'aggregate_across_source_versions':False}
    if comparison:
        result.update(schema_version=COMPARISON_BUNDLE, arm=arm, comparison_sha256=digest(comparison),
            parser_version=DUAL_PARSER, per_case_cap_microusd=comparison['budgets']['judge_per_candidate'])
    publish(output/'bundle.json',result)
    return result


def freeze_idea_evaluation(batch, exports, output, *, source, arm,
                           per_case_cap_microusd=500_000):
    """Freeze one Idea candidate per case, including unqualified E-DARA ideas."""
    from .ideabench_idea import validate_candidate

    batch, exports, output = Path(batch), Path(exports), Path(output)
    if arm not in IDEA_ARMS:
        raise FrameworkError('benchmark_evaluation_invalid', 'Unknown Idea comparison arm')
    if type(per_case_cap_microusd) is not int or not 0 < per_case_cap_microusd <= 1_000_000:
        raise FrameworkError('benchmark_budget_invalid', 'Idea judge cap must be positive and bounded')
    targets = {row['paperId']: row for row in read_release(source)[0]}
    manifest = json.loads((batch / 'manifest.json').read_text())
    if (manifest.get('schema_version') != BATCH_SCHEMA or manifest.get('revision') != REVISION
            or manifest.get('planned_denominator') != len(manifest.get('cases', []))
            or not 1 <= len(manifest['cases']) <= 12):
        raise FrameworkError('benchmark_evaluation_invalid', 'A complete bounded development manifest is required')
    cases = []
    for entry in manifest['cases']:
        identity = entry['case_id']
        candidate = json.loads((exports / (identity + '.json')).read_text())
        validate_candidate(candidate, case_id=identity, public_sha256=entry['sha256'], arm=arm)
        gold = json.loads((batch / 'private' / (identity + '.json')).read_text())
        target = targets.get(gold.get('target_paper_id'))
        if (not target or case_identity(target['paperId']) != identity
                or any(gold.get(key) != target[key] for key in ('title', 'abstract', 'abstract_summary'))):
            raise FrameworkError('benchmark_evaluation_invalid', 'Reference answer differs from the pinned published release')
        if candidate.get('setting') != manifest['setting'] or gold.get('public_case_sha256') != entry['sha256']:
            raise FrameworkError('benchmark_evaluation_invalid', 'Idea candidate, private answer and manifest differ')
        available = candidate['status'] == 'available'
        text = candidate['candidate_text'] if available else None
        cases.append({
            'case_id': identity,
            'status': 'available' if available else 'missing',
            'hypotheses': [text] if available else [],
            'target_abstract': gold['abstract'],
            'reference_hypothesis': gold['abstract_summary'],
            'export_sha256': digest(candidate),
            'gold_sha256': digest(gold),
            'source_revision': candidate.get('source_revision') or 'unbound',
            'candidate_source': candidate.get('candidate_source') or candidate.get('candidate_policy'),
            'candidate_text_sha256': candidate.get('candidate_sha256'),
            'word_count': len(text.split()) if available else 0,
            'model_profile': candidate.get('model_profile') or {},
            'retrieval_receipts': candidate.get('retrieval_receipts') or {},
            'missing_reason': candidate.get('missing_reason'),
            'arm': arm,
        })
    cohorts = {}
    for case in cases:
        cohorts.setdefault(case['source_revision'], []).append(case['case_id'])
    result = {
        'schema_version': IDEA_BUNDLE,
        'revision': REVISION,
        'split': 'development',
        'candidate_level': 'idea',
        'num_hyp': 1,
        'arm': arm,
        'parser_version': MARKDOWN_PARSER,
        'planned_denominator': len(cases),
        'generation_manifest_sha256': digest(manifest),
        'budget_microusd': len(cases) * per_case_cap_microusd,
        'per_case_cap_microusd': per_case_cap_microusd,
        'cases': cases,
        'source_cohorts': cohorts,
        'aggregate_across_source_versions': False,
    }
    publish(output / 'bundle.json', result)
    return result


def load_bundle(path):
    value = json.loads(Path(path).read_text()) if isinstance(path,(Path,str)) else path
    modern = value.get('schema_version') == COMPARISON_BUNDLE
    idea = value.get('schema_version') == IDEA_BUNDLE
    if (value.get('schema_version') not in {BUNDLE, COMPARISON_BUNDLE, IDEA_BUNDLE} or value.get('revision') != REVISION
            or value.get('split') != 'development' or value.get('num_hyp') != 1
            or value.get('planned_denominator') != len(value.get('cases',[]))
            or not 1 <= value['planned_denominator'] <= 12
            or len({c['case_id'] for c in value['cases']}) != value['planned_denominator']
            or not modern and not idea and value.get('budget_microusd') != 12_000_000):
        raise FrameworkError('benchmark_evaluation_invalid','Frozen evaluation bundle is invalid')
    if modern and (value.get('arm') not in {'system','direct'} or value.get('parser_version') != DUAL_PARSER
            or not re.fullmatch(r'[a-f0-9]{64}', value.get('comparison_sha256') or '')
            or type(value.get('per_case_cap_microusd')) is not int or not 0 < value['per_case_cap_microusd'] <= 1_000_000
            or value.get('budget_microusd') != value['planned_denominator'] * value['per_case_cap_microusd']):
        raise FrameworkError('benchmark_evaluation_invalid', 'Comparison arm, parser and budget must be frozen')
    if idea and (value.get('candidate_level') != 'idea' or value.get('arm') not in IDEA_ARMS
            or value.get('parser_version') not in {DUAL_PARSER, MARKDOWN_PARSER}
            or type(value.get('per_case_cap_microusd')) is not int or not 0 < value['per_case_cap_microusd'] <= 1_000_000
            or value.get('budget_microusd') != value['planned_denominator'] * value['per_case_cap_microusd']):
        raise FrameworkError('benchmark_evaluation_invalid', 'Idea arm, parser and budget must be frozen')
    for case in value['cases']:
        if (not re.fullmatch(r'ib-[a-f0-9]{24}',case['case_id'])
                or not isinstance(case.get('hypotheses'),list)
                or modern and case.get('arm') != value['arm']
                or idea and case.get('arm') != value['arm']
                or modern and value['arm'] == 'direct' and case.get('status') == 'qualified'
                or idea and case.get('status') not in {'available','missing'}
                or case.get('status') == 'generated' and (not modern or value['arm'] != 'direct')
                or len(case['hypotheses']) != int(case.get('status') in {'qualified', 'generated', 'available'})
                or not all(isinstance(h,str) and h.strip() for h in case['hypotheses'])
                or not isinstance(case.get('target_abstract'),str)
                or not isinstance(case.get('reference_hypothesis'),str)):
            raise FrameworkError('benchmark_evaluation_invalid','Invalid frozen case or candidate count')
    cohorts = {}
    for case in value['cases']:
        cohorts.setdefault(case.get('source_revision') or 'unbound',[]).append(case['case_id'])
    if value.get('source_cohorts') != cohorts or value.get('aggregate_across_source_versions') is not False:
        raise FrameworkError('benchmark_evaluation_invalid','Source cohorts must remain explicit and separate')
    return value


def validate_judge(profile, *, alternate_judge_model=None):
    accepted = lambda name: re.fullmatch(r'gpt-4o(?:-\d{4}-\d{2}-\d{2})?',name) is not None
    if alternate_judge_model is not None:
        if not isinstance(alternate_judge_model,str) or not alternate_judge_model.strip() or profile.model != alternate_judge_model:
            raise FrameworkError('benchmark_judge_invalid','Explicit alternative must match the configured judge model')
    elif not accepted(profile.model) or any(not accepted(m) for m in profile.text_response_model_aliases or ()):
        raise FrameworkError('benchmark_judge_unavailable','This frozen protocol requires GPT-4o; no automatic judge substitution')
    if profile.parameters.get('response_format') is not None:
        raise FrameworkError('benchmark_judge_invalid','Official evaluator prompts require plain text responses')


def preflight_judge(profile, *, alternate_judge_model=None):
    """Reject unconfigured new judging before creating score/attempt records."""
    import os
    from ..providers.live import _ready
    validate_judge(profile,alternate_judge_model=alternate_judge_model)
    _ready(profile)
    if not os.environ.get(profile.credential_env):
        raise FrameworkError('credential_missing','Configure the declared judge credential before starting a new evaluation')


def judge_case(case, protocol, profile, root, *, budget_microusd=1_000_000, alternate_judge_model=None, parser_version=None):
    """Three official text calls; parsing failure never starts another attempt."""
    from ..execution.context import execution_scope, job_scope
    from ..execution.service import RuntimeService
    from ..p1a.db import Database
    from ..p1a.client import LiveModelClient
    from ..policy.entrypoints import start_job, finish_job
    validate_judge(profile,alternate_judge_model=alternate_judge_model)
    root = Path(root)/case['case_id']
    available = case['status'] in {'qualified', 'available'} or case.get('arm') == 'direct' and case['status'] == 'generated'
    if parser_version not in {None, DUAL_PARSER, MARKDOWN_PARSER}:
        raise FrameworkError('benchmark_evaluation_invalid', 'Unknown parser version')
    if available and not (root/'request.json').exists():
        preflight_judge(profile,alternate_judge_model=alternate_judge_model)
    request = {'schema_version':'ideabench-judge-request/v1','case':case,'protocol_sha256':digest(protocol),
               'profile':profile.model_dump(mode='json'),'budget_microusd':budget_microusd}
    if alternate_judge_model is not None:
        request['judge_override'] = {'model':alternate_judge_model,'official_judge':'gpt-4o'}
    if parser_version:
        request['parser_version'] = parser_version
    if type(budget_microusd) is not int or not 0 < budget_microusd <= 1_000_000:
        raise FrameworkError('benchmark_budget_invalid','Each judge case has at most one dollar of the external pool')
    publish(root/'request.json',request)
    result_path = root/'result.json'
    if result_path.exists():
        prior_result = json.loads(result_path.read_text())
        if prior_result.get('request_sha256') != digest(request):
            raise FrameworkError('benchmark_evaluation_invalid','Saved judge result binding differs')
        return prior_result
    result = {'case_id':case['case_id'],'request_sha256':digest(request),'requested_model':profile.model,
              'parameters':profile.parameters,'date':now(),'scores':{},'num_hyp':1,
              'source_revision':case.get('source_revision')}
    if 'judge_override' in request:
        result['judge_override'] = request['judge_override']
    if not available:
        result.update(status='missing_generation')
        publish(result_path,result)
        return result
    if len(case['hypotheses']) != 1:
        raise FrameworkError('benchmark_evaluation_invalid','Exactly one frozen candidate is required')
    questions = prompts(protocol,case['hypotheses'][0],case['target_abstract'],case['reference_hypothesis'])
    db = Database(root/'research.db')
    try:
        runtime = RuntimeService(db.conn);runtime.initialize()
        key = 'ideabench-judge:'+case['case_id']
        prior = db.fetchone('SELECT execution_id FROM execution_commands WHERE idempotency_key=?',(key,))
        if prior:
            saved = runtime.get_execution(prior['execution_id'])
            if saved['status'] == 'completed' and saved['result']:
                publish(result_path,saved['result'])
                return saved['result']
        with execution_scope(db,kind='ideabench_evaluation',source='cli',actor='ideabench-external',
                config={'mode':'live','model':profile.model_dump(mode='json'),'request_sha256':digest(request)},
                budget_microusd=budget_microusd,idempotency_key=key,
                execution_id=prior['execution_id'] if prior else None) as execution:
            stopped = None
            for metric, prompt in questions.items():
                if stopped:
                    result['scores'][metric]={'status':'not_attempted','reason':stopped}
                    continue
                job = start_job(db,kind='ideabench_'+metric,phase='external_evaluation',
                    payload={'metric':metric,'prompt':prompt,'case_id':case['case_id']},reuse_terminal=True)
                client = LiveModelClient(db,profile,budget_microusd=budget_microusd,phase='external_evaluation')
                try:
                    with job_scope(db,job):
                        raw = client.complete_text('',prompt,job_id=job,kind='ideabench_'+metric)
                        parsed = (parse_dual(metric, raw, parser_version=parser_version) if parser_version else
                                  parse_overlap(raw) if metric == 'idea_overlap' else parse_ranking(raw))
                        result['scores'][metric] = {**parsed,'raw':raw,'call_id':client.last_call_id,
                            'response_model':client.last_output_receipt['response_model'], 'prompt_sha256':digest(prompt)}
                        finish_job(db,job,result=result['scores'][metric])
                except FrameworkError as error:
                    result['scores'][metric] = {'status':'invalid','reason':error.code,'call_id':client.last_call_id,
                                                'prompt_sha256':digest(prompt)}
                    finish_job(db,job,status='blocked',error=error,result=result['scores'][metric])
                    if error.code in {'outcome_unknown','budget_exceeded','credential_missing','execution_paused','execution_stopped'}:
                        stopped = error.code
            result.update(status='evaluated',execution_id=execution['execution_id'],budget=runtime.budget())
            runtime.finish(execution['execution_id'],result=result)
            publish(result_path,result)
            return result
    finally:
        db.close()


def judge_bundle(bundle, protocol, profile, root, *, alternate_judge_model=None):
    bundle = load_bundle(bundle)
    validate_judge(profile,alternate_judge_model=alternate_judge_model)
    if any(c['status'] in {'qualified','generated','available'} and not (Path(root)/c['case_id']/'request.json').exists() for c in bundle['cases']):
        preflight_judge(profile,alternate_judge_model=alternate_judge_model)
    cap = bundle.get('per_case_cap_microusd', 1_000_000)
    batch = {'bundle_sha256':digest(bundle),'protocol_sha256':digest(protocol),
        'profile':profile.model_dump(mode='json'),'per_case_cap_microusd':cap,'total_cap_microusd':bundle['budget_microusd']}
    if bundle.get('arm'):
        batch.update(arm=bundle['arm'], parser_version=bundle['parser_version'])
    if alternate_judge_model is not None:
        batch['judge_override'] = {'model':alternate_judge_model,'official_judge':'gpt-4o'}
    publish(Path(root)/'batch.json',batch)
    return [judge_case(case,protocol,profile,root,budget_microusd=cap,
            alternate_judge_model=alternate_judge_model,parser_version=bundle.get('parser_version')) for case in bundle['cases']]


def semantic_scores(bundle, output, *, scorer=None, python=None):
    """Run in the separate evaluation environment; importing this module is light."""
    bundle = load_bundle(bundle)
    output = Path(output)
    publish(output/'semantic-request.json',{'bundle_sha256':digest(bundle),'model':'microsoft/deberta-xlarge-mnli',
        'reference':'published_target_abstract','device':'cpu','num_hyp':1})
    if (output/'semantic-results.json').exists():
        return json.loads((output/'semantic-results.json').read_text())
    from .ideabench_metrics import score_cases
    if python is None:
        scores = score_cases(bundle['cases'],scorer)
    else:
        import subprocess
        import tempfile
        request = {**json.loads((output/'semantic-request.json').read_text()), 'cases':bundle['cases']}
        publish(output/'semantic-input.json',request)
        with tempfile.TemporaryDirectory(prefix='metric-worker-',dir=output) as temporary:
            reply = Path(temporary)/'reply.json'
            subprocess.run([str(python),str(Path(__file__).with_name('ideabench_metrics.py')),
                '--input',str(output/'semantic-input.json'),'--output',str(reply)],check=True)
            scores = json.loads(reply.read_text())
            if scores.pop('input_sha256') != hashlib.sha256((output/'semantic-input.json').read_bytes()).hexdigest():
                raise FrameworkError('benchmark_evaluation_invalid','Metric worker input binding differs')
    if [r['case_id'] for r in scores['cases']] != [c['case_id'] for c in bundle['cases']]:
        raise FrameworkError('benchmark_evaluation_invalid','Metric worker changed the frozen denominator')
    result={'bundle_sha256':digest(bundle),'planned_denominator':bundle['planned_denominator'],
        'source_cohorts':bundle['source_cohorts'],'aggregate_across_source_versions':False,**scores}
    publish(output/'semantic-results.json',result)
    return result


def metric_summary(values, planned):
    values = sorted(values)
    if not values:
        return {'valid':0,'planned':planned,'missing_or_invalid':planned,'mean':None,'median':None,'p80':None}
    position = (len(values)-1)*.8
    left,right=math.floor(position),math.ceil(position)
    return {'valid':len(values),'planned':planned,'missing_or_invalid':planned-len(values),
            'mean':statistics.mean(values),'median':statistics.median(values),
            'p80':values[left]+(values[right]-values[left])*(position-left)}
