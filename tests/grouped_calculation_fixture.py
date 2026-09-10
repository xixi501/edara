"""Hand-checkable multi-parameter calculation case; not a research result."""
import csv
import io
import math
from copy import deepcopy

RS=['0.9','1.0','1.1','1.25','1.5']
ALPHAS=[f'{n/10:.1f}' for n in range(11)]
BETAS=['0.5','0.75','0.9','1.0']
FINAL='final_rmse'
NAMES=[FINAL,'best_alpha','best_beta','relative_rmse_reduction_vs_condition2_best',
       'relative_rmse_reduction_vs_condition1','predicted_rmse_deviation_per_beta',
       'diagnostic_identity_error','paired_directional_difference_at_r09',
       'paired_directional_se_at_r09','per_step_residual_magnitude']


def cells():
    for r in RS:
        yield dict(condition='base',r=r,parameter='none')
        for a in ALPHAS:yield dict(condition='perstep',r=r,parameter=a)
        for b in BETAS:yield dict(condition='stateful',r=r,parameter=b)


def raw_bytes():
    stream=io.StringIO();w=csv.writer(stream,lineterminator='\n')
    w.writerow(['condition','r','parameter','sample','error','identity_reference'])
    for cell in cells():
        error=2.0 if cell['condition']=='base' else (1.0 if float(cell['parameter'])>=.5 else 2.0) if cell['condition']=='perstep' else (.5 if cell['parameter'] in {'0.75','0.9'} else 1.0)
        for sample,sign in enumerate([1,-1,1,-1]):
            w.writerow([cell['condition'],cell['r'],cell['parameter'],sample,error*sign,error*sign])
    return stream.getvalue().encode()


def measurement(metric,dimensions,value):
    return dict(metric=metric,component='value',dimensions=dimensions,value=value,unit='1',sample_count=4,undefined_reason=None)


def known_rows():
    # These answers use constant-magnitude hand examples. Neither implementation
    # imports this function or receives its answers through checker inputs.
    rows=[]
    for cell in cells():
        value=2.0 if cell['condition']=='base' else (1.0 if float(cell['parameter'])>=.5 else 2.0) if cell['condition']=='perstep' else (.5 if cell['parameter'] in {'0.75','0.9'} else 1.0)
        rows.append(measurement(FINAL,cell,value))
    for r in RS:
        for name,value in zip(NAMES[1:5],[.5,.75,.5,.75]):rows.append(measurement(name,{'r':r},value))
        for b in BETAS:
            error=.5 if b in {'0.75','0.9'} else 1.0
            prediction=math.sqrt(sum((float(r)-float(b))**(2*j) for j in range(3)))
            rows.append(measurement(NAMES[5],{'r':r,'beta':b},abs(error-prediction)/prediction))
            rows.append(measurement(NAMES[6],{'r':r,'beta':b},0.0))
            rows.append(measurement(NAMES[9],{'r':r,'beta':b},error))
    rows.extend([measurement(NAMES[7],{'r':'0.9'},.5),measurement(NAMES[8],{'r':'0.9'},0.0)])
    return rows


def plan_payload():
    rows=known_rows()
    metrics=[]
    definitions=['Root mean square error per condition and parameter group; four paired samples.',
        'Select minimum perstep RMSE, break ties by smaller numeric alpha.',
        'Select minimum stateful RMSE, break ties by smaller numeric beta.',
        '(best perstep RMSE - best stateful RMSE) / best perstep RMSE.',
        '(base RMSE - best stateful RMSE) / base RMSE.',
        'abs(measured stateful RMSE - sqrt(sum((r-beta)**(2*j), j=0..2))) / predicted RMSE; sigma=1, K=3.',
        'Maximum absolute error minus identity_reference; exact zero expected.',
        'At r=0.9, mean paired difference of absolute error, best perstep minus best stateful.',
        'Sample standard deviation (ddof=1) of the paired absolute differences divided by sqrt(n).',
        'Descriptive final-step mean absolute residual per stateful parameter.']
    for name,definition in zip(NAMES,definitions):
        metrics.append(dict(metric=name,component='value',unit='1',
            purpose='descriptive' if name==NAMES[9] else 'execution_validity' if name==NAMES[6] else 'decision',
            definition=definition,groups=[dict(dimensions=r['dimensions'],expected_count=4) for r in rows if r['metric']==name],
            depends_on=[] if name in {FINAL,NAMES[6],NAMES[9]} else [FINAL+'::value'],
            absolute_tolerance=1e-10,relative_tolerance=1e-10,undefined_reason=None))
    condition_grids=[dict(condition=c,r=RS,parameter=params) for c,params in
        [('base','none'),('perstep',ALPHAS),('stateful',BETAS)]]
    metrics[0]['groups']=[dict(dimensions=d,expected_count=4) for d in condition_grids]
    for metric in metrics[1:]:
        dimensions=metric['groups'][0]['dimensions']
        metric['groups']=[dict(dimensions={k:sorted({r['dimensions'][k] for r in metric['groups']}) for k in dimensions},expected_count=4)]
    return dict(raw_tables=[dict(path='raw.csv',columns=[dict(name=k,meaning=k,unit='1',kind='measurement' if k in {'error','identity_reference'} else 'parameter')
        for k in ('condition','r','parameter','sample','error','identity_reference')],sample_key=['condition','r','parameter','sample'],
        groups=[dict(where=d,expected_count=4) for d in condition_grids],pairing=[])],metrics=metrics,
        decision_rules=[dict(rule_id='fixture-calculations',kind='claim',statement='Hand-check every key result without asserting empirical success.',
            required_metrics=[n+'::value' for n in NAMES[:-1]])])


def review_payload():
    return dict(verdict='accepted',issues=[],validation_cases=[dict(case_id='signed-constant-errors',
        explanation='Four signed values have constant magnitude. Alpha 0.5 and beta 0.75 win smaller-parameter ties. Improvements are 1/2 and 3/4; paired difference is constant 1/2, so SE is zero. K=3 theoretical prediction is sqrt(1+(r-beta)^2+(r-beta)^4).',
        raw_files=[dict(path='raw.csv',content='\n'.join(line for i,line in enumerate(raw_bytes().decode().splitlines()) if i==0 or line.split(',')[1]=='0.9')+'\n')],
        expected_measurements=[r for r in known_rows() if r['dimensions']['r']=='0.9'])])


CHECKER_SOURCE='''import argparse,csv,json,math
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()
m=json.loads(Path(a.input).read_text());root=Path(a.input).parent
with (root/'raw.csv').open() as f: data=list(csv.DictReader(f))
def errors(c,r,param): return [float(x['error']) for x in data if (x['condition'],x['r'],x['parameter'])==(c,r,param)]
def rms(xs): return math.sqrt(math.fsum(x*x for x in xs)/len(xs))
def optimum(c,r):
    ps={x['parameter'] for x in data if x['condition']==c and x['r']==r}
    return min(ps,key=lambda p:(rms(errors(c,r,p)),float(p)))
out=[]
for q in m['queries']:
    d=q['dimensions'];r=d['r'];name=q['metric'];alpha=optimum('perstep',r);beta=optimum('stateful',r)
    base=rms(errors('base',r,'none'));per=rms(errors('perstep',r,alpha));state=rms(errors('stateful',r,beta))
    if name=='final_rmse': value=rms(errors(d['condition'],r,d['parameter']))
    elif name=='best_alpha': value=float(alpha)
    elif name=='best_beta': value=float(beta)
    elif name=='relative_rmse_reduction_vs_condition2_best': value=(per-state)/per
    elif name=='relative_rmse_reduction_vs_condition1': value=(base-state)/base
    elif name=='predicted_rmse_deviation_per_beta':
        prediction=math.sqrt(math.fsum((float(r)-float(d['beta']))**(2*j) for j in range(3)))
        value=abs(rms(errors('stateful',r,d['beta']))-prediction)/prediction
    elif name=='diagnostic_identity_error': value=max(abs(float(x['error'])-float(x['identity_reference'])) for x in data if (x['condition'],x['r'],x['parameter'])==('stateful',r,d['beta']))
    elif name=='per_step_residual_magnitude':
        xs=errors('stateful',r,d['beta']);value=math.fsum(abs(x) for x in xs)/len(xs)
    else:
        avalues=errors('perstep',r,alpha);bvalues=errors('stateful',r,beta)
        diffs=[abs(x)-abs(y) for x,y in zip(avalues,bvalues)];mean=math.fsum(diffs)/len(diffs)
        if name=='paired_directional_difference_at_r09': value=mean
        elif name=='paired_directional_se_at_r09': value=math.sqrt(math.fsum((x-mean)**2 for x in diffs)/(len(diffs)-1)/len(diffs))
        else: raise ValueError('unknown metric')
    out.append(dict(q,value=value,undefined_reason=None))
Path(a.output).write_text(json.dumps(dict(schema_version='edara.grouped-measurements/v1',measurements=out)))
'''


def candidate_source():
    # Separately written NumPy aggregation, not the checker's metric function.
    return '''import json,csv,io
from pathlib import Path
import numpy as np
out=Path('/outputs')
raw='''+repr(raw_bytes())+'''
(out/'raw.csv').write_bytes(raw)
data=list(csv.DictReader(io.StringIO(raw.decode())))
queries='''+repr([{k:v for k,v in r.items() if k not in {'value','undefined_reason'}} for r in known_rows()])+'''
groups={}
for x in data: groups.setdefault((x['condition'],x['r'],x['parameter']),[]).append(float(x['error']))
rv={k:float(np.sqrt(np.mean(np.square(v)))) for k,v in groups.items()}
rows=[]
for q in queries:
    d=q['dimensions'];r=d['r'];name=q['metric']
    pa=sorted([(value,float(k[2]),k[2]) for k,value in rv.items() if k[0]=='perstep' and k[1]==r])[0]
    pb=sorted([(value,float(k[2]),k[2]) for k,value in rv.items() if k[0]=='stateful' and k[1]==r])[0]
    if name=='final_rmse': value=rv[(d['condition'],r,d['parameter'])]
    elif name=='best_alpha': value=pa[1]
    elif name=='best_beta': value=pb[1]
    elif name=='relative_rmse_reduction_vs_condition2_best': value=1-pb[0]/pa[0]
    elif name=='relative_rmse_reduction_vs_condition1': value=1-pb[0]/rv[('base',r,'none')]
    elif name=='predicted_rmse_deviation_per_beta':
        theory=float(np.linalg.norm(np.power(float(r)-float(d['beta']),np.arange(3))))
        value=abs(rv[('stateful',r,d['beta'])]/theory-1)
    elif name=='diagnostic_identity_error': value=float(np.max([abs(float(x['error'])-float(x['identity_reference'])) for x in data if (x['condition'],x['r'],x['parameter'])==('stateful',r,d['beta'])]))
    elif name=='per_step_residual_magnitude': value=float(np.mean(np.abs(groups[('stateful',r,d['beta'])])))
    else:
        delta=np.abs(groups[('perstep',r,pa[2])])-np.abs(groups[('stateful',r,pb[2])])
        value=float(np.mean(delta)) if name=='paired_directional_difference_at_r09' else float(np.std(delta,ddof=1)/np.sqrt(len(delta)))
    rows.append(dict(q,value=value,undefined_reason=None))
(out/'metrics.json').write_text(json.dumps(dict(schema_version='edara.grouped-measurements/v1',measurements=rows)))
'''


def experiment_fields():
    import proposal_fixture as p
    fields=p._complete_experiment_payload()
    fields['metrics']=NAMES
    definition=deepcopy(fields['measurements'][0])
    fields['measurements']=[dict(definition,metric=name) for name in NAMES]
    fields['claim']='Check grouped calculations on a deterministic, hand-checkable synthetic fixture; no empirical research claim.'
    return fields
