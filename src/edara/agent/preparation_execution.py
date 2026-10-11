"""Independent, declarative acceptance for frozen preparation outputs."""
import hashlib
import json
import math
from pathlib import Path
from .contracts import canonical_json_bytes
from .container_execution import file_manifest
from .store_v2 import StateStoreError, _checked_path
from .preparation import validate_spec


def check_outputs(spec, output_directory, operation):
    """Do not import, execute or trust assertions made by generated source."""
    root=_checked_path(Path(output_directory))
    try:
        payload={p.relative_to(root).as_posix():_checked_path(p).read_bytes()
                 for p in root.rglob('*') if p.is_file()}
    except (OSError,StateStoreError) as error:
        return dict(passed=False,files=[],checks=[dict(rule_id='outputs.readable',passed=False,
                    detail='Output snapshot could not be verified: '+str(error))])
    return check_output_bytes(spec,payload,operation)


def check_output_bytes(spec, payload, operation):
    """Pure verification also used by history replay; never rerun generated code."""
    spec=validate_spec(spec); requirement=spec['requirement']
    checks=[];data={};files=[]
    def check(rule_id, passed, detail):
        checks.append(dict(rule_id=rule_id,passed=bool(passed),detail=detail))
    result=operation.get('result') or {}
    check('execution.terminal', operation.get('state') in {'collected','removed'}
          and result.get('exit_code')==0 and result.get('source_unchanged') is True
          and result.get('oom_killed') is False and not operation.get('stop_reason'),
          'Confirmed exit, unchanged source, no timeout or OOM are required.')
    try:
        paths=set(payload)
        expected={o['path'] for o in requirement['outputs']}
        check('outputs.coverage', paths==expected, 'Output paths must exactly match the declared set.')
        for output in requirement['outputs']:
            raw=payload.get(output['path'])
            size=len(raw) if isinstance(raw,bytes) else None
            bounded=size is not None and size<=output['max_bytes']
            check('file.'+output['path'],bounded,'Declared file must exist and fit its byte bound.')
            if not bounded: continue
            files.append(dict(path=output['path'],sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw)))
            if output['format']=='json':
                try:
                    def pairs(items):
                        values={}
                        for key,value in items:
                            if key in values: raise ValueError('duplicate JSON key')
                            values[key]=value
                        return values
                    def constant(value): raise ValueError('non-finite JSON number')
                    data[output['path']]=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant)
                except (ValueError,UnicodeError):
                    check('format.'+output['path'],False,'Output is not strict readable JSON.')
            elif output['format']=='text':
                try: raw.decode('utf8')
                except UnicodeError: check('format.'+output['path'],False,'Output is not UTF-8 text.')
        check('outputs.operation_manifest',sorted(files,key=lambda x:x['path'])==result.get('output_files'),
              'Verified output bytes must match the container collection manifest.')
        for rule in requirement['acceptance']:
            ok=False
            try:
                if rule['kind']=='sha256':
                    ok=next(f['sha256'] for f in files if f['path']==rule['path'])==rule['expected']
                else:
                    value=data[rule['path']]
                    for key in rule['pointer']: value=value[key]
                    if rule['kind']=='json_equals': ok=canonical_json_bytes(value)==canonical_json_bytes(rule['expected'])
                    elif rule['kind']=='json_count': ok=isinstance(value,(list,dict)) and len(value)==rule['expected']
                    elif rule['kind']=='json_unique':
                        ok=isinstance(value,list) and len({canonical_json_bytes(x) for x in value})==len(value)
                    elif rule['kind']=='json_range':
                        values=value if isinstance(value,list) else [value]
                        lo,hi=rule['expected']
                        ok=bool(values) and all(type(x) in (int,float) and math.isfinite(x) and lo<=x<=hi for x in values)
            except (KeyError,IndexError,TypeError,ValueError,StopIteration):
                pass
            check(rule['rule_id'],ok,'Independent '+rule['kind']+' against the frozen acceptance declaration.')
    except (OSError,StateStoreError) as error:
        check('outputs.readable',False,'Output snapshot could not be verified: '+str(error))
    return dict(passed=all(c['passed'] for c in checks),checks=checks,files=files)

def program_source(program, environment):
    source=program['files']['prepare.py']
    if environment['details']['files']:
        source=("import sys\nsys.path.insert(0, '/inputs/environment')\n"
                "exec(compile("+repr(source)+", __file__, 'exec'), globals())\n")
    return source.encode('utf8')


def manifest_entry(path, data):
    return dict(path=path,sha256=hashlib.sha256(data).hexdigest(),size_bytes=len(data))


def verify_operation_binding(operation, *, spec, operation_id, source=None, inputs, sources=None):
    from .preparation import artifact_sha256
    def same_manifest(actual,expected):
        for rows in (actual,expected):
            if (not isinstance(rows,list)
                    or any(not isinstance(row,dict) or not isinstance(row.get('path'),str) for row in rows)
                    or len({row['path'] for row in rows})!=len(rows)):
                return False
        return sorted(actual,key=lambda row:row['path'])==sorted(expected,key=lambda row:row['path'])
    binding=operation['binding'];env=spec['requirement']['environment']
    expected=dict(operation_id=operation_id,kind='preparation',purpose='preparation',
        preparation_spec_sha256=artifact_sha256(spec),image=env['image'],entrypoint='prepare.py',
        arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
        source_files=([manifest_entry('prepare.py',source)] if sources is None else
                      [manifest_entry(p,b) for p,b in sorted(sources.items())]),
        input_files=sorted(inputs,key=lambda row:row['path']),
        **{k:env[k] for k in ('cpus','memory_bytes','pids_limit','timeout_seconds')})
    manifests={'source_files','input_files'}
    if (any(binding.get(k)!=v for k,v in expected.items() if k not in manifests)
            or any(not same_manifest(binding.get(k),expected[k]) for k in manifests)
            or operation['binding_sha256']!=hashlib.sha256(canonical_json_bytes(binding)).hexdigest()):
        raise StateStoreError('Preparation operation differs from its approved code, frozen inputs or execution limits.')
