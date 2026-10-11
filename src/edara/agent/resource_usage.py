"""Fixed execution instrumentation for native resource engineering tasks."""
import json

PREFIX='EDARA_RESOURCE_USAGE:'


def enabled(spec):
    return spec is not None and spec['source_ref']['object_schema']=='edara.resource-preparation-requirement/v1'


def wrap(source):
    # This fixed wrapper is bound in the immutable container source manifest.
    return '''import sys as _ed_sys, json as _ed_json, importlib.metadata as _ed_metadata
_ed_calls={};_ed_read_inputs=set()
def _ed_audit(event,args):
    if event=='open' and args and isinstance(args[0],str) and args[0].startswith('/inputs/data/'):
        _ed_read_inputs.add(args[0])
def _ed_profile(frame,event,arg):
    if _ed_read_inputs and event in ('call','c_call'):
        name=frame.f_globals.get('__name__','')
        path=frame.f_globals.get('__file__','')
        if event=='c_call':
            name=getattr(arg,'__module__',None) or type(getattr(arg,'__self__',None)).__module__
            path=getattr(_ed_sys.modules.get(name),'__file__','') or ''
        if path.startswith('/inputs/environment/'):
            _ed_calls[name]=_ed_calls.get(name,0)+1
_ed_sys.addaudithook(_ed_audit)
_ed_sys.setprofile(_ed_profile)
try:
    exec(compile('''+repr(source)+''',__file__,'exec'),globals())
finally:
    _ed_sys.setprofile(None)
    _ed_packages=[]
    for _ed_dist in _ed_metadata.distributions(path=['/inputs/environment']):
        _ed_roots={str(f).split('/')[0].removesuffix('.py') for f in (_ed_dist.files or []) if '.dist-info/' not in str(f)}
        _ed_modules={k:v for k,v in _ed_calls.items() if k.split('.')[0] in _ed_roots}
        _ed_packages.append({'name':_ed_dist.metadata['Name'],'version':_ed_dist.version,'calls_after_input_open':sum(_ed_modules.values()),'modules':sorted(_ed_modules)})
    print('EDARA_RESOURCE_USAGE:'+_ed_json.dumps({'input_paths':sorted(_ed_read_inputs),'packages':sorted(_ed_packages,key=lambda p:p['name'])},sort_keys=True))
'''


def check(spec,operation,read_bytes):
    if not enabled(spec):return None
    from packaging.utils import canonicalize_name
    raw=read_bytes(operation['result']['stdout_sha256']).decode('utf8',errors='replace')
    rows=[line[len(PREFIX):] for line in raw.splitlines() if line.startswith(PREFIX)]
    ok=False;detail='Missing or ambiguous fixed-harness package usage observations.'
    if len(rows)==1:
        try:
            value=json.loads(rows[0]);wheels={canonicalize_name(w['name']):w['version'] for w in spec['requirement']['environment']['wheels']}
            packages=value['packages']
            ok=(set(value['input_paths'])=={'/inputs/data/'+f['path'] for f in spec['requirement']['inputs']}
                and any(p['calls_after_input_open']>0 and p['modules'] and wheels.get(canonicalize_name(p['name']))==p['version'] for p in packages)
                and all(wheels.get(canonicalize_name(p['name']))==p['version'] for p in packages))
            detail=json.dumps(value,sort_keys=True)
        except (ValueError,KeyError,TypeError):pass
    return dict(rule_id='resource.actual_package_use',passed=bool(ok),detail=detail)
