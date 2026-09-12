"""Code-only handoffs, immutable trial snapshots and formal output collection."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import shutil

from edara.errors import ArtifactValidationError
from .container_execution import OPERATION_SCHEMA, file_manifest, relative_file, _save
from .contracts import canonical_json_bytes
from .experiment_cycle import (
    CODEX_MODEL, CODEX_REASONING_EFFORT, ISOLATED_IMPLEMENTATION_SCHEMA,
    ISOLATED_ATTEMPT_SCHEMA, ISOLATED_RESULT_SCHEMA, _content_id, _d_directory, _now,
    validate_implementation, validate_experiment_attempt, validate_experiment_result,
)
from .experiment_measurements import CHECK_SCHEMA, validate_metric_spec, recompute_metric
from .research_memory import context_query
from .store_v2 import ObjectRef, StateRef, StateStoreError, _checked_path


def validate_collected_operation(record):
    if (not isinstance(record,dict) or record.get('schema_version') != OPERATION_SCHEMA
            or record.get('state') not in {'collected','removed'}
            or not isinstance(record.get('result'),dict) or not record.get('container_id')):
        raise ArtifactValidationError('Formal execution requires a collected original container.')
    digest = hashlib.sha256(canonical_json_bytes(record['binding'])).hexdigest()
    if record['binding'].get('execution_profile') is not None:
        raise ArtifactValidationError('A coding container cannot supply trial or formal experiment measurements.')
    if record['binding_sha256'] != digest or record['container_name'] != 'edara-' + digest:
        raise ArtifactValidationError('Container operation identity differs.')
    return record


def validate_isolated_implementation(value):
    isolation = value['isolation']
    if (not isinstance(isolation,dict) or set(isolation) != {'image','input_directory','input_files','entrypoint','arguments','environment'}):
        raise ArtifactValidationError('Implementation isolation binding is incomplete.')
    relative_file(isolation['entrypoint'])
    _d_directory(Path(isolation['input_directory']))
    if value['command'] != ['python','-I','/code/'+isolation['entrypoint'],*isolation['arguments']]:
        raise ArtifactValidationError('Implementation command differs from its fixed Python entrypoint.')
    grouped = value['schema_version'] in {'edara.experiment-implementation/v3','edara.experiment-implementation/v4','edara.experiment-implementation/v5'}
    if (not grouped and not isinstance(value['metric_checks'],list)) or not isinstance(value['output_bindings'],list):
        raise ArtifactValidationError('Implementation must declare raw outputs and independent metrics.')
    metrics = [] if grouped else [validate_metric_spec(s)['metric'] for s in value['metric_checks']]
    if not grouped and (not metrics or len(metrics) != len(set(metrics))):
        raise ArtifactValidationError('Independent metrics must be explicit and unique.')
    for row in value['output_bindings']:
        if not isinstance(row,dict) or set(row) != {'path','step_ids','artifact_ids','description'}:
            raise ArtifactValidationError('Output-to-step binding differs.')
        relative_file(row['path'])
        if not isinstance(row['step_ids'],list) or not row['step_ids']:
            raise ArtifactValidationError('Output must name its execution steps.')
    paths = {r['path'] for r in value['output_bindings']}
    required_paths = {value['metrics_path']} | (set() if grouped else {s['raw_file'] for s in value['metric_checks']})
    if len(paths) != len(value['output_bindings']) or not required_paths <= paths:
        raise ArtifactValidationError('Raw measurements or aggregate output lack step bindings.')
    if not isinstance(value['coding_rounds'],list) or not value['coding_rounds']:
        raise ArtifactValidationError('Implementation must preserve its coding and trial rounds.')
    refs = value['source_artifacts']
    if not isinstance(refs,list) or {r['path'] for r in refs} != {r['path'] for r in value['files']}:
        raise ArtifactValidationError('Reviewed source bytes must be preserved in the object store.')
    expected = {r['path']:(r['sha256'],r['size_bytes']) for r in value['files']}
    for row in refs:
        ref = ObjectRef.parse(row['object_ref'])
        if (ref.kind != 'experiment_file' or (ref.sha256,ref.size_bytes)!=expected[row['path']]
                or ref.run_id!=StateRef.parse(value['source_state_ref']).run_id):
            raise ArtifactValidationError('Stored source differs from the reviewed manifest.')


def validate_isolated_result(value):
    if value['execution_validity'] not in {'valid','invalid'}:
        raise ArtifactValidationError('Execution validity is unknown.')
    if not isinstance(value['raw_artifacts'],list) or not isinstance(value['metric_checks'],list):
        raise ArtifactValidationError('Original output bytes and recalculations are required.')
    paths = set()
    for row in value['raw_artifacts']:
        if not isinstance(row,dict) or set(row) != {'path','object_ref','step_ids'}:
            raise ArtifactValidationError('Original output binding differs.')
        relative_file(row['path'])
        reference = ObjectRef.parse(row['object_ref'])
        if reference.kind != 'experiment_file' or reference.object_schema != 'edara.experiment-file/v1':
            raise ArtifactValidationError('Original output must reference experiment bytes.')
        if reference.run_id != StateRef.parse(value['source_state_ref']).run_id or row['path'] in paths:
            raise ArtifactValidationError('Original output run or path differs.')
        paths.add(row['path'])
    for row in value['metric_checks']:
        if row.get('schema_version') != CHECK_SCHEMA or row.get('status') not in {'verified','mismatch','invalid'}:
            raise ArtifactValidationError('Independent metric check is invalid.')
        validate_metric_spec(row['specification'])
    if any(type(r['value']) not in {int,float} or not math.isfinite(r['value']) for r in value['measurements']):
        raise ArtifactValidationError('Formal measurements must be finite.')
    verified = bool(value['metric_checks']) and all(r['status']=='verified' for r in value['metric_checks'])
    if value['status']=='complete' and (value['execution_validity']!='valid' or value['missing_artifacts'] or not verified):
        raise ArtifactValidationError('Incomplete or invalid execution cannot be marked complete.')


def prepare_input_snapshot(preparation, root, *, image=None, environment=None):
    binding = preparation.get('environment')
    if binding is not None:
        from .experiment_resources import validate_resource_preparation
        validate_resource_preparation(preparation)
        if (binding['image'] != image
                or binding['summary_sha256'] != hashlib.sha256(canonical_json_bytes(environment)).hexdigest()):
            raise StateStoreError('Prepared dependencies belong to another experiment environment.')
    root = _d_directory(root, create=True)
    expected = []
    for item in preparation['items']:
        if item['status'] == 'environment_available' and binding is None:
            raise StateStoreError('Installed dependency lacks its environment binding.')
        if item['status'] in {'generated_during_experiment', 'environment_available'}:
            continue
        if item['status'] not in {'reused','acquired'}:
            raise StateStoreError('An unresolved input cannot enter the experiment container.')
        source = _checked_path(Path(item['local_path']))
        name = relative_file(item['asset_id'])
        target = _checked_path(root / name)
        # The preparation records files, not arbitrary directories or mounts.
        if not source.is_file():
            raise StateStoreError('Prepared resource file is missing.')
        expected.append(dict(path=name,sha256=item['sha256'],size_bytes=item['size_bytes']))
        if not target.exists():
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,target)
    if file_manifest(root) != sorted(expected,key=lambda r:r['path']):
        raise StateStoreError('Prepared inputs differ from their frozen resource identities.')
    return root


def validate_coding_handoff(payload, previous_files, card, *, measurement_plan=None):
    """Validate candidate data before snapshots or containers acquire effects."""
    from .codex_coding import validate_coding_result, metric_specification
    validate_coding_result(payload, grouped=measurement_plan is not None)
    files = dict(previous_files)
    if payload['status'] not in {'request_trial','ready_for_review'}:
        return files
    for row in payload['files']:
        files[relative_file(row['path'])] = row['content']
    if payload['entrypoint'] not in files:
        raise StateStoreError('Coding handoff does not include its Python entrypoint; return the actual code in files.')
    if payload['status'] == 'ready_for_review':
        errors = []
        specifications = [] if measurement_plan is not None else [metric_specification(s) for s in payload['metric_checks']]
        required = set() if measurement_plan is not None else {r['metric'] for r in card['measurements']}
        supplied = {s['metric'] for s in specifications}
        missing = required - supplied
        if missing:
            errors.append('Coding handoff omits a key metric recomputation. '
                'metric_checks[].metric must bind the exact execution_card.measurements[].metric identifier; '
                f'missing={sorted(missing)!r}; supplied={sorted(supplied)!r}. '
                'Provide the corresponding raw-data recomputation, not only a descriptive metric label.')
        if measurement_plan is not None:
            from .grouped_measurements import validate_plan_card
            validate_plan_card(measurement_plan, card)
            raw_paths = {t['path'] for t in measurement_plan['payload']['raw_tables']}
            missing_paths = (raw_paths | {payload['metrics_path']}) - {r['path'] for r in payload['output_bindings']}
            if missing_paths:
                errors.append(f'Output bindings omit reviewed raw/aggregate paths: {sorted(missing_paths)!r}.')
            if payload['metrics_path'] in raw_paths:
                errors.append('Raw tables and aggregate output require separate paths.')
        steps = {r['step_id'] for r in card['procedures']}
        outputs = {r['artifact_id']:r['produced_by'] for r in card['expected_artifacts']}
        covered = set()
        for index,item in enumerate(payload['output_bindings']):
            unknown = set(item['step_ids']) - steps
            if unknown:
                errors.append(f'output_bindings[{index}] path={item["path"]!r}: '
                    f'unknown step_ids={sorted(unknown)!r}; allowed step_ids={sorted(steps)!r}. '
                    'Use execution_card.procedures[].step_id, not artifact IDs.')
            for key in item['artifact_ids']:
                if key not in outputs or outputs[key] not in item['step_ids']:
                    errors.append(f'Coding output differs from required artifact producer: {key}.')
                covered.add(key)
        if covered != set(outputs) or {r['step_id'] for r in payload['correspondence']} != steps:
            errors.append('Coding handoff omits a required artifact or execution step. '
                          f'missing_artifacts={sorted(set(outputs)-covered)!r}; '
                          f'missing_steps={sorted(steps-{r["step_id"] for r in payload["correspondence"]})!r}.')
        if errors:
            raise StateStoreError('\n'.join(errors))
    return files


def coding_draft_input(inputs, read, read_bytes):
    """Preserve earlier code as a draft, never transfer its formal qualification."""
    implementation=validate_implementation(read(inputs['previous_implementation_sha256']))
    for key in ('execution_card_sha256','experiment_plan_sha256','method_sha256','resource_preparation_sha256'):
        if implementation[key]!=inputs[key]:
            raise StateStoreError('Measurement revision draft belongs to another design or resource scope.')
    if implementation['measurement_plan_sha256']==inputs['measurement_plan_sha256']:
        raise StateStoreError('Measurement revision draft must bind the prior measurement definition.')
    return dict(implementation_sha256=inputs['previous_implementation_sha256'],
        previous_measurement_plan=read(implementation['measurement_plan_sha256']),
        qualification='draft_only; implement and review the current measurement definition',
        files=[dict(path=r['path'],content=read_bytes(r['object_ref']).decode('utf-8'))
               for r in implementation['source_artifacts']])


def coding_revision_input(inputs, read, read_bytes):
    """Return the actual independent issues and reviewed code for an engineering repair."""
    from .experiment_cycle import validate_implementation_review
    review=validate_implementation_review(read(inputs['implementation_issue_sha256']))
    if (review['verdict']=='accepted' or any(i['scientific_change'] for i in review['issues'])
            or review['execution_card_sha256']!=inputs['execution_card_sha256']):
        raise StateStoreError('Coding correction must preserve this design and its independent issues.')
    implementation=read(review['implementation_sha256'])
    if (implementation['measurement_plan_sha256']!=inputs['measurement_plan_sha256']
            or implementation['resource_preparation_sha256']!=inputs['resource_preparation_sha256']):
        raise StateStoreError('Coding correction belongs to different measurements or resources.')
    return dict(review=review,implementation=implementation,
        files=[dict(path=r['path'],content=read_bytes(r['object_ref']).decode('utf-8'))
               for r in implementation['source_artifacts']])


class IsolatedCodingAdapter:
    """Codex proposes a round; only this trusted adapter can execute a trial."""

    def __init__(self, *, coder, executor, environment, max_rounds, workspace):
        if type(max_rounds) is not int or max_rounds <= 0:
            raise StateStoreError('Coding rounds require an explicit positive budget.')
        self.coder,self.executor,self.environment,self.max_rounds = coder,executor,environment,max_rounds
        self.workspace = workspace

    def implement(self, *, work_directory, bundle, python_executable, source_state_ref):
        from .codex_coding import InvalidCodingHandoff, validate_coding_result, metric_specification, coding_usage
        root = _d_directory(work_directory,create=True)
        measurement_plan = bundle.get('measurement_plan')
        inputs = prepare_input_snapshot(bundle['resource_preparation'],root/'inputs',
                                        image=self.executor.image, environment=self.environment)
        coding_bundle = dict(bundle, environment=self.environment, experiment_image=self.executor.image,
            container_inputs=[dict(asset_id=i['asset_id'],path='/inputs/'+i['asset_id'],sha256=i['sha256'])
                              for i in bundle['resource_preparation']['items'] if i['status'] in {'reused','acquired'}])
        from .coding_contract import coding_contract, contract_files, bind_handoff, validate_trial_groups
        contract = coding_contract(bundle) if measurement_plan is not None else None
        fixed_files = contract_files(contract) if contract else {}
        if contract:
            coding_bundle['coding_contract'] = contract
            coding_bundle['provided_files'] = [dict(path=p,content=c) for p,c in fixed_files.items()]
            coding_bundle['handoff_instruction'] = (
                'The Harness supplies immutable edara_contract.py/json in each code snapshot. '
                'Load the helper using runpy.run_path(str(Path(__file__).with_name("edara_contract.py"))) '
                'under isolated Python, then call its measurements() to iterate exact result labels; convert labels to float only '
                'for computation, never to regenerate identity strings. Compute actual values from raw samples. '
                'For output_bindings choose the correct artifact_ids and paths; the Harness binds their declared '
                'producer step_ids. Describe actual code implementation in correspondence; this still needs review. '
                'Metadata corrections can return files=[] and ready_for_review; no extra trial is needed solely '
                'to change the handoff. Never modify the provided contract files.')
        files, previous, rounds = dict(fixed_files),None,[]
        if bundle.get('coding_draft'):
            files.update({r['path']:r['content'] for r in bundle['coding_draft']['files'] if r['path'] not in fixed_files})
            previous = dict(files=[dict(path=p,content=c) for p,c in files.items()],
                            imported_draft=bundle['coding_draft'], qualification='unreviewed_draft')
        output_errors = []
        versions = (bundle['resource_preparation'].get('environment') or {}).get('versions',{})
        for number in range(1,self.max_rounds+1):
            turn = root/'coding'/str(number)
            try:
                # Transport, source integrity and filesystem errors remain real
                # errors. Only validation of the received candidate is repairable.
                payload = self.coder.turn(directory=turn,bundle=coding_bundle,previous=previous)
                from edara.errors import ArtifactValidationError
                try:
                    validate_coding_result(payload, grouped=measurement_plan is not None)
                    if contract:
                        for row in payload['files']:
                            if row['path'] in fixed_files and row['content'] != fixed_files[row['path']]:
                                raise StateStoreError('Coding cannot change the frozen contract helper or labels.')
                        payload = bind_handoff(payload, contract)
                        _save(turn/'bound-handoff.json', payload)
                    known_interface=(previous or {}).get('trial') or {}
                    if (payload['status']=='ready_for_review'
                            and known_interface.get('interface_check',{}).get('valid') is False):
                        raise StateStoreError('The preserved trial has invalid result identities or metadata. '
                            'Repair the program using the frozen labels, then request_trial; changing handoff text '
                            'alone cannot establish formal readiness. '+json.dumps(known_interface['interface_check']))
                    pending_dependencies = [r for r in payload['dependency_requests']
                                            if versions.get(r['name']) != r['version']]
                    if (payload['status']=='resource_required' and payload['dependency_requests']
                            and not pending_dependencies):
                        raise StateStoreError('The requested dependencies are already installed in the frozen experiment image; return code or identify the actual missing resource.')
                    candidate_files = validate_coding_handoff(payload,files,bundle['execution_card'],measurement_plan=measurement_plan)
                except (ArtifactValidationError,StateStoreError) as error:
                    response = turn/'response.json'
                    raw = response.read_text(encoding='utf-8') if response.is_file() else canonical_json_bytes(payload).decode()
                    raise InvalidCodingHandoff(str(error),raw) from error
            except InvalidCodingHandoff as error:
                feedback = dict(schema_version='edara.coding-output-feedback/v1',
                    reason=str(error), response_sha256=hashlib.sha256(error.raw_text.encode()).hexdigest(),
                    request_sha256=hashlib.sha256((turn/'request.json').read_bytes()).hexdigest())
                _save(turn/'feedback.json',feedback)
                rounds.append(dict(round=number,codex=coding_usage(turn),
                    request_sha256=feedback['request_sha256'],response_sha256=feedback['response_sha256'],
                    source_files=[],trial=None,feedback=feedback,
                    records=[dict(path=name,object_ref=self.workspace.write_bytes((turn/name).read_bytes(),suffix='experiment'))
                        for name in ('request.json','response.json','events.jsonl','stderr.log','feedback.json','bound-handoff.json','operation-history.json') if (turn/name).is_file()]))
                _save(root/'coding-rounds.json',dict(rounds=rounds))
                output_errors.append(str(error))
                if output_errors[-3:] == [str(error)]*3:
                    raise StateStoreError('Coding repeated the same invalid handoff three times; existing feedback is preserved.') from error
                previous = dict(previous or {}, files=[dict(path=p,content=c) for p,c in files.items()],
                    invalid_handoff=error.raw_text, validation_feedback=feedback)
                continue
            if payload['status'] in {'design_revision_required','resource_required'} or pending_dependencies:
                _save(root/'coding-blocked.json',dict(round=number,handoff=payload))
                raise StateStoreError('Coding requires an explicit design/resource update: '+payload['summary'])
            files = candidate_files
            snapshot = _d_directory(root/'snapshots'/str(number),create=True)
            for path,content in files.items():
                target = _checked_path(snapshot/path)
                target.parent.mkdir(parents=True,exist_ok=True)
                data = content.encode('utf-8')
                if target.exists() and target.read_bytes()!=data:
                    raise StateStoreError('A previous code snapshot changed.')
                target.write_bytes(data)
            manifest = file_manifest(snapshot)
            row = dict(round=number,codex=coding_usage(turn),request_sha256=hashlib.sha256((turn/'request.json').read_bytes()).hexdigest(),
                response_sha256=hashlib.sha256(canonical_json_bytes(payload)).hexdigest(),source_files=manifest,trial=None,
                records=[dict(path='request.json',object_ref=self.workspace.write_bytes((turn/'request.json').read_bytes(),suffix='experiment'))])
            for name in ('response.json','events.jsonl','stderr.log','bound-handoff.json','operation-history.json'):
                if (turn/name).is_file():
                    row['records'].append(dict(path=name,object_ref=self.workspace.write_bytes((turn/name).read_bytes(),suffix='experiment')))
            previous = dict(files=[dict(path=p,content=c) for p,c in files.items()],handoff=payload,trial=None)
            if payload['status']=='request_trial':
                operation = root/'trials'/str(number)
                record = self.executor.execute(operation_directory=operation,
                    operation_id='coding-trial-'+str(number),source_directory=snapshot,source_files=manifest,
                    input_directory=inputs,entrypoint=payload['entrypoint'],arguments=payload['arguments'],
                    kind='trial',card_sha256=bundle['execution_card_sha256'])
                validate_collected_operation(record)
                row['trial'] = record
                # Keep small, declared JSON diagnostics in the existing Store
                # records. Large measurements remain original trial files.
                for item in record['result']['output_files']:
                    if not item['path'].endswith('.json') or item['size_bytes'] > 32_768:
                        continue
                    raw = _checked_path(operation/'outputs'/item['path']).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != item['sha256']:
                        raise StateStoreError('Trial diagnostic differs from its collected output.')
                    try:
                        json.loads(raw)
                    except (ValueError, UnicodeError):
                        continue
                    row['records'].append(dict(path='trial/outputs/'+item['path'],
                        object_ref=self.workspace.write_bytes(raw,suffix='experiment')))
                previous['trial'] = dict(operation=record,
                    stdout=(operation/'stdout.log').read_text(encoding='utf-8',errors='replace'),
                    stderr=(operation/'stderr.log').read_text(encoding='utf-8',errors='replace'))
                if measurement_plan is not None:
                    metrics = _checked_path(operation/'outputs'/payload['metrics_path'])
                    previous['trial']['interface_check'] = (validate_trial_groups(metrics.read_bytes(), measurement_plan)
                        if metrics.is_file() else dict(valid=False,errors=['Trial metrics output is missing.']))
            rounds.append(row)
            _save(root/'coding-rounds.json',dict(rounds=rounds))
            if payload['status']=='ready_for_review':
                specifications = [] if measurement_plan is not None else [metric_specification(s) for s in payload['metric_checks']]
                usage = None
                if all(r['codex']['usage'] is not None for r in rounds):
                    usage = {}
                    for r in rounds:
                        for key,value in r['codex']['usage'].items():
                            usage[key] = usage.get(key,0)+value
                body = dict(schema_version=ISOLATED_IMPLEMENTATION_SCHEMA,source_state_ref=source_state_ref,
                    **{name:bundle[name] for name in ('execution_card_sha256','experiment_plan_sha256','method_sha256','resource_preparation_sha256')},
                    codex=dict(model=CODEX_MODEL,reasoning_effort=CODEX_REASONING_EFFORT,session_id=row['codex']['session_id'],usage=usage),
                    work_directory=str(snapshot),command=['python','-I','/code/'+payload['entrypoint'],*payload['arguments']],
                    metrics_path=payload['metrics_path'],files=manifest,correspondence=payload['correspondence'],
                    checks=payload['checks'],status='ready_for_review',summary=payload['summary'],created_at=_now(),
                    metric_checks=specifications,output_bindings=payload['output_bindings'],coding_rounds=rounds,
                    source_artifacts=[dict(path=path,object_ref=self.workspace.write_bytes(content.encode('utf-8'),suffix='experiment'))
                                      for path,content in files.items()],
                    isolation=dict(image=self.executor.image,input_directory=str(inputs),input_files=file_manifest(inputs),
                        entrypoint=payload['entrypoint'],arguments=payload['arguments'],environment=self.environment))
                if measurement_plan is not None:
                    body['schema_version'] = 'edara.experiment-implementation/v5' if 'definition_review_sha256' in bundle else 'edara.experiment-implementation/v3' if 'checker_sha256' in bundle else 'edara.experiment-implementation/v4'
                    del body['metric_checks']
                    body.update({name: bundle[name] for name in (
                        'measurement_plan_sha256', 'definition_review_sha256' if 'definition_review_sha256' in bundle else 'measurement_review_sha256')})
                    if 'checker_sha256' in bundle:
                        body['checker_sha256']=bundle['checker_sha256']
                return validate_implementation(dict(body,implementation_id=_content_id('experiment-implementation',body)))
        raise StateStoreError('Coding round budget exhausted; existing trials and code remain available.')


def validate_formal_checker(implementation, review, read):
    """Check formal eligibility before external execution as well as during commit."""
    if implementation['schema_version']=='edara.experiment-implementation/v5':
        from .experiment_qualification import validate_collection_qualification
        validate_collection_qualification(implementation,review,read)
        return
    from .experiment_checker import validate_checker
    checker=validate_checker(read(review['checker_sha256']))
    checked=read(checker['measurement_review_sha256'])
    if (review.get('original_result_sha256')!='0'*64
            or checker['measurement_plan_sha256']!=implementation['measurement_plan_sha256']
            or checked['measurement_plan_sha256']!=implementation['measurement_plan_sha256']
            or checked['verdict']!='accepted' or not all(r['comparison']['valid'] for r in checker['validation_runs'])
            or ('checker_sha256' in implementation and implementation['checker_sha256']!=review['checker_sha256'])):
        raise StateStoreError('Formal execution lacks its matching accepted and tested checker.')


class IsolatedExperimentRunner:
    def __init__(self, executor):
        self.executor = executor

    def run(self, *, implementation, review_sha256, source_state_ref):
        value = validate_implementation(implementation)
        if value['schema_version'] not in {ISOLATED_IMPLEMENTATION_SCHEMA, 'edara.experiment-implementation/v3','edara.experiment-implementation/v4','edara.experiment-implementation/v5'}:
            raise StateStoreError('Isolated execution cannot reinterpret an old host implementation.')
        binding = value['isolation']
        if binding['image'] != self.executor.image or file_manifest(Path(binding['input_directory'])) != binding['input_files']:
            raise StateStoreError('Experiment environment or input snapshot changed.')
        root = Path(value['work_directory']).parent.parent/'formal'/review_sha256
        record = self.executor.execute(operation_directory=root,operation_id='formal-'+review_sha256,
            source_directory=Path(value['work_directory']),source_files=value['files'],
            input_directory=Path(binding['input_directory']),entrypoint=binding['entrypoint'],arguments=binding['arguments'],
            kind='formal',card_sha256=value['execution_card_sha256'])
        validate_collected_operation(record)
        result = record['result']
        stdout,stderr = (root/'stdout.log').read_bytes(),(root/'stderr.log').read_bytes()
        status = record.get('stop_reason') or ('succeeded' if result['exit_code']==0 and result['source_unchanged'] and not result['oom_killed'] else 'failed')
        body = dict(schema_version=ISOLATED_ATTEMPT_SCHEMA,source_state_ref=source_state_ref,
            implementation_sha256=hashlib.sha256(canonical_json_bytes(value)).hexdigest(),implementation_review_sha256=review_sha256,
            execution_card_sha256=value['execution_card_sha256'],command=value['command'],
            started_at=record['started_at'] or record['created_at'],finished_at=record['finished_at'],
            exit_code=result['exit_code'],status=status,stdout_sha256=hashlib.sha256(stdout).hexdigest(),
            stderr_sha256=hashlib.sha256(stderr).hexdigest(),output_files=result['output_files'],peak_memory_bytes=None,
            container_operation=record)
        attempt = validate_experiment_attempt(dict(body,attempt_id=_content_id('experiment-attempt',body)))
        return attempt,stdout,stderr


def collect_formal_result(workspace, *, implementation, attempt, source_state_ref, card):
    """Commit-worthy objects contain original bytes, not only local filenames."""
    operation = Path(implementation['work_directory']).parent.parent/'formal'/attempt['implementation_review_sha256']
    outputs = operation/'outputs'
    if file_manifest(outputs) != attempt['output_files']:
        raise StateStoreError('Formal outputs changed before scientific submission.')
    artifacts, references, raw = [],[],{}
    correspondences = {r['path']:r['step_ids'] for r in implementation['output_bindings']}
    for row in attempt['output_files']:
        data = _checked_path(outputs/relative_file(row['path'])).read_bytes()
        reference = workspace.write_bytes(data,suffix='experiment')
        if reference['sha256'] != row['sha256']:
            raise StateStoreError('Stored formal bytes differ from the collected output.')
        references.append(reference['sha256'])
        artifacts.append(dict(path=row['path'],object_ref=reference,step_ids=correspondences.get(row['path'],[])))
        raw[row['path']] = data
    return derive_formal_result(implementation=implementation,attempt=attempt,source_state_ref=source_state_ref,
                               card=card,raw=raw,artifacts=artifacts),references


def derive_formal_result(*, implementation, attempt, source_state_ref, card, raw, artifacts):
    if implementation['schema_version'] in {'edara.experiment-implementation/v3','edara.experiment-implementation/v4','edara.experiment-implementation/v5'}:
        from .grouped_measurements import derive_unverified_result
        return derive_unverified_result(implementation=implementation, attempt=attempt,
            source_state_ref=source_state_ref, raw=raw, artifacts=artifacts)
    binding = attempt['container_operation']['binding']
    correspondences = {r['path']:r['step_ids'] for r in implementation['output_bindings']}
    missing = sorted(set(correspondences)-set(raw))
    measurements,checks = [],[]
    try:
        payload = json.loads(raw[implementation['metrics_path']])
        rows = payload['measurements']
        if not isinstance(rows,list) or any(not isinstance(r,dict) or set(r)!={'metric','value','unit'}
            or not isinstance(r['metric'],str) or not isinstance(r['unit'],str)
            or type(r['value']) not in {int,float} or not math.isfinite(r['value']) for r in rows):
            raise ValueError('Invalid metric fields.')
        if len({r['metric'] for r in rows}) != len(rows):
            raise ValueError('Duplicate metrics.')
        measurements = [dict(r,source_file=implementation['metrics_path']) for r in rows]
    except (ValueError,UnicodeError,KeyError,TypeError):
        missing.append('valid_metrics_json')
        rows = []
    by_metric = {r['metric']:r for r in rows}
    for spec in implementation['metric_checks']:
        if spec['raw_file'] in raw:
            checks.append(recompute_metric(spec,raw[spec['raw_file']],by_metric.get(spec['metric'])))
        else:
            missing.append(spec['raw_file'])
    missing.extend(sorted({r['metric'] for r in card['measurements']}-set(by_metric)))
    valid = (attempt['status']=='succeeded' and binding['kind']=='formal'
             and not missing and bool(checks) and all(c['status']=='verified' for c in checks))
    body = dict(schema_version=ISOLATED_RESULT_SCHEMA,source_state_ref=source_state_ref,
        attempt_sha256=hashlib.sha256(canonical_json_bytes(attempt)).hexdigest(),
        execution_card_sha256=attempt['execution_card_sha256'],status='complete' if valid else 'incomplete' if attempt['status']=='succeeded' else 'failed',
        measurements=measurements,missing_artifacts=sorted(set(missing)),created_at=attempt['finished_at'],
        raw_artifacts=artifacts,metric_checks=checks,execution_validity='valid' if valid else 'invalid')
    return validate_experiment_result(dict(body,result_id=_content_id('experiment-result',body)))


def validate_native_isolated_execution(view, execution, batch):
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    call,result = prepared['invocation'],execution['skill_result']
    if result['status'] != 'completed':
        return
    refs = {r.sha256:r for r in batch.audit_refs}
    def read(digest):
        ref = refs.get(digest) or view.reference('research_artifacts',digest)
        if ref is None:
            raise StateStoreError('Isolated experiment input or output is outside this execution.')
        return view.read_object(ref)
    capability = call['capability_id']
    validate_experiment_review_response(view, call, result, read, batch)
    if capability.startswith('experiment.feedback.') and prepared['skill_spec']['skill_version']=='v2':
        from .experiment_feedback import build_feedback
        expected = build_feedback(view,call,read(call['inputs']['result_review_sha256']))
        if read(result['outputs']['feedback_decision_sha256']) != expected:
            raise StateStoreError('Feedback differs from the actual Policy problem, reason or parameters.')
    if capability == 'experiment.code.generate' and prepared['skill_spec']['skill_version'] in {'v2','v3','v4','v5'}:
        implementation = read(result['outputs']['implementation_sha256'])
        validate_implementation(implementation)
        expected_schema = 'edara.experiment-implementation/'+prepared['skill_spec']['skill_version']
        if implementation['schema_version'] != expected_schema or implementation['source_state_ref'] != call['source_state_ref']:
            raise StateStoreError('Code-only execution lacks its native implementation version.')
        for key in ('execution_card_sha256','experiment_plan_sha256','method_sha256','resource_preparation_sha256'):
            if implementation[key] != call['inputs'][key]:
                raise StateStoreError('Implementation differs from its reviewed coding inputs.')
        if prepared['skill_spec']['skill_version'] in {'v3','v4','v5'}:
            from .grouped_measurements import validate_plan_card, validate_measurement_review
            from .experiment_checker import validate_checker
            separated=prepared['skill_spec']['skill_version']=='v5'
            early=prepared['skill_spec']['skill_version'] in {'v4','v5'}
            if early and call['inputs']['previous_implementation_sha256']!='0'*64:
                coding_draft_input(call['inputs'],read,lambda ref:view.read_blob(ObjectRef.parse(ref)))
            for key in (('measurement_plan_sha256','definition_review_sha256') if separated else ('measurement_plan_sha256','measurement_review_sha256') if early else ('measurement_plan_sha256','measurement_review_sha256','checker_sha256')):
                if implementation[key] != call['inputs'][key]:
                    raise StateStoreError('Grouped implementation differs from its measurement or checker inputs.')
            if call['inputs']['implementation_issue_sha256']!='0'*64:
                coding_revision_input(call['inputs'],read,lambda ref:view.read_blob(ObjectRef.parse(ref)))
            plan = read(implementation['measurement_plan_sha256'])
            if separated:
                from .experiment_qualification import validate_definition_review
                review=validate_definition_review(read(implementation['definition_review_sha256']))
                if review['resource_preparation_sha256']!=implementation['resource_preparation_sha256']:
                    raise StateStoreError('Code qualification belongs to other resources.')
            else:
                review = validate_measurement_review(read(implementation['measurement_review_sha256']))
            validate_plan_card(plan, read(implementation['execution_card_sha256']))
            if review['verdict'] != 'accepted' or review['measurement_plan_sha256'] != implementation['measurement_plan_sha256']:
                raise StateStoreError('Grouped implementation lacks its accepted plan.')
            if not early:
                checker = validate_checker(read(implementation['checker_sha256']))
                if (checker['measurement_plan_sha256'] != implementation['measurement_plan_sha256']
                        or checker['measurement_review_sha256'] != implementation['measurement_review_sha256']
                        or not all(r['comparison']['valid'] for r in checker['validation_runs'])):
                    raise StateStoreError('Legacy implementation lacks its tested checker.')
            bound_paths = {r['path'] for r in implementation['output_bindings']}
            if not {t['path'] for t in plan['payload']['raw_tables']} <= bound_paths:
                raise StateStoreError('Grouped implementation omits original raw tables.')
        saved = [*implementation['source_artifacts'],*[r for turn in implementation['coding_rounds'] for r in turn['records']]]
        for row in saved:
            ref = ObjectRef.parse(row['object_ref'])
            if ref.sha256 not in result['output_artifact_sha256'] or refs.get(ref.sha256) != ref:
                raise StateStoreError('Implementation omitted its original source or coding record.')
            view.read_blob(ref)
    if capability != 'experiment.run.local' or prepared['skill_spec']['skill_version'] not in {'v2','v3','v4'}:
        return
    implementation = validate_implementation(read(call['inputs']['implementation_sha256']))
    actual = validate_experiment_result(read(result['outputs']['experiment_result_sha256']))
    attempt = validate_experiment_attempt(read(result['outputs']['experiment_attempt_sha256']))
    version = prepared['skill_spec']['skill_version']
    implementation_versions={'v2':{'edara.experiment-implementation/v2'},
                             'v3':{'edara.experiment-implementation/v3','edara.experiment-implementation/v4'},
                             'v4':{'edara.experiment-implementation/v5'}}
    if (implementation['schema_version'] not in implementation_versions[version] or actual['schema_version'] != 'edara.experiment-result/'+version
            or attempt['schema_version'] != ISOLATED_ATTEMPT_SCHEMA or attempt['source_state_ref'] != call['source_state_ref']
            or any(attempt[key] != call['inputs'][key] for key in ('implementation_sha256','implementation_review_sha256','execution_card_sha256'))):
        raise StateStoreError('Formal container execution has mismatched source identities.')
    review = read(call['inputs']['implementation_review_sha256'])
    if review['verdict']!='accepted' or review['implementation_sha256']!=call['inputs']['implementation_sha256']:
        raise StateStoreError('Formal execution does not have its own accepted implementation review.')
    if version=='v3' and (('checker_sha256' in implementation and review.get('checker_sha256')!=implementation['checker_sha256'])
                          or review.get('original_result_sha256')!='0'*64):
        raise StateStoreError('Formal execution cannot reuse a review intended only for recomputation.')
    if version in {'v3','v4'}:
        validate_formal_checker(implementation,review,read)
    operation = attempt['container_operation']
    binding = operation['binding']
    expected_binding = dict(source_directory=implementation['work_directory'],source_files=implementation['files'],
        input_directory=implementation['isolation']['input_directory'],input_files=implementation['isolation']['input_files'],
        image=implementation['isolation']['image'],entrypoint=implementation['isolation']['entrypoint'],
        arguments=implementation['isolation']['arguments'],kind='formal',card_sha256=call['inputs']['execution_card_sha256'])
    if any(binding[k]!=v for k,v in expected_binding.items()) or operation['result']['output_files']!=attempt['output_files']:
        raise StateStoreError('Collected container differs from the reviewed code and inputs.')
    process = operation['result']
    expected_status = operation.get('stop_reason') or ('succeeded' if process['exit_code']==0 and process['source_unchanged'] and not process['oom_killed'] else 'failed')
    if attempt['status']!=expected_status or attempt['exit_code']!=process['exit_code']:
        raise StateStoreError('Experiment status differs from the collected container.')
    for key in ('stdout_sha256','stderr_sha256'):
        if attempt[key]!=process[key] or attempt[key] not in result['output_artifact_sha256']:
            raise StateStoreError('Formal execution omitted its original logs.')
        view.read_blob(refs[attempt[key]])
    raw,artifacts = {},[]
    declared = {r['path']:r for r in actual['raw_artifacts']}
    if set(declared) != {r['path'] for r in attempt['output_files']}:
        raise StateStoreError('Formal result omits or adds collected output files.')
    steps = {r['path']:r['step_ids'] for r in implementation['output_bindings']}
    for item in attempt['output_files']:
        row = declared[item['path']]
        ref = ObjectRef.parse(row['object_ref'])
        if (ref.sha256!=item['sha256'] or ref.size_bytes!=item['size_bytes']
                or ref.sha256 not in result['output_artifact_sha256'] or refs.get(ref.sha256)!=ref):
            raise StateStoreError('Formal result lacks original output bytes.')
        raw[item['path']] = view.read_blob(ref)
        artifacts.append(dict(path=item['path'],object_ref=ref.as_dict(),step_ids=steps.get(item['path'],[])))
    expected = derive_formal_result(implementation=implementation,attempt=attempt,source_state_ref=call['source_state_ref'],
        card=read(call['inputs']['execution_card_sha256']),raw=raw,artifacts=artifacts)
    if actual!=expected or result['outputs']['succeeded']!=(expected['status']=='complete'):
        raise StateStoreError('Formal validity differs from independently recomputed original measurements.')


def _validate_partitioned_implementation_review(view, call, result, read, batch):
    from .experiment_review_context import (implementation_review_inputs, implementation_review_parts,
        merge_implementation_reviews, PARTITIONED_REVIEW_SCHEMA)
    from .experiment_cycle import validate_implementation_review
    from .model_recovery import active_calls
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .model_budget_state import read_model_authorization
    from .output_composition import effective_payload
    from .proposal_model_ports import _EXPERIMENT_IMPLEMENTATION_REVIEW_SYSTEM
    actual = validate_implementation_review(read(result['outputs']['implementation_review_sha256']))
    if actual['schema_version'] != PARTITIONED_REVIEW_SCHEMA:
        raise StateStoreError('Partitioned implementation review uses the wrong artifact version.')
    inputs = implementation_review_inputs(call, read, view.read_blob)
    implementation, checker = inputs['implementation'], inputs['checker']
    if (checker['measurement_plan_sha256'] != implementation['measurement_plan_sha256']
            or not all(r['comparison']['valid'] for r in checker['validation_runs'])):
        raise StateStoreError('Implementation review uses an unbound or untested checker.')
    original = call['inputs']['original_result_sha256']
    if original != '0'*64 and read(read(original)['attempt_sha256'])['implementation_sha256'] != call['inputs']['implementation_sha256']:
        raise StateStoreError('Recomputation review belongs to another implementation.')
    parts = implementation_review_parts(inputs)
    records = []
    for _, record in active_calls(view):
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        from .output_format import is_format_operation
        if request['operation_id'].startswith(call['invocation_id']+':model:') and not is_format_operation(request['operation_id']):
            records.append((record,request))
    for update in (() if batch is None else batch.updates):
        if update.collection != 'output_reuses':
            continue
        reuse = view.read_object(update.value)
        if reuse['invocation_id'] == call['invocation_id']:
            record = view.get('model_calls',reuse['call_id'])
            records.append((record,view.read_object(ObjectRef.parse(record['request_ref']))))
    records.sort(key=lambda pair:int(pair[1]['operation_id'].rsplit(':',1)[1]))
    if not records or len(records) != len(actual['review_parts']) or len(records) > len(parts):
        raise StateStoreError('Implementation review omits or adds original part responses.')
    identity = read_model_authorization(view)['roles']['scientific_reviewer']['identity']
    payloads = []
    for index, ((record,request), binding) in enumerate(zip(records,actual['review_parts'])):
        if record['phase'] not in {'received','committed'} or int(request['operation_id'].rsplit(':',1)[1]) != index:
            raise StateStoreError('Implementation review response sequence differs.')
        prompt = json.loads(context_query(request).split('\n<output_correction>\n',1)[0])
        part = parts[index]
        if (request['messages'][0]['content'] != _EXPERIMENT_IMPLEMENTATION_REVIEW_SYSTEM
                or request['model_identity'] != identity or prompt['operation'] != 'review_experiment_implementation'
                or prompt['inputs'] != part or binding['index'] != index
                or binding['input_sha256'] != hashlib.sha256(canonical_json_bytes(part)).hexdigest()
                or binding['case_ids'] != part['review_partition']['case_ids']):
            raise StateStoreError('Implementation review part differs from its scientific inputs.')
        receipt_sha = binding['receipt_sha256']
        receipt = read(receipt_sha)
        response,_ = read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
            model_id=request['model_identity']['model_id'],usage=record['usage'],view=view)
        if (receipt_sha not in result['output_artifact_sha256']
                or receipt['request_sha256'] != research_request_sha256(request['model_identity'],request['messages'])
                or receipt['response_sha256'] != hashlib.sha256(provider_response_content(response).encode()).hexdigest()):
            raise StateStoreError('Implementation review part lacks its original receipt.')
        payloads.append(effective_payload(view,record['call_id'],() if batch is None else batch.audit_refs))
    try:
        merged = merge_implementation_reviews(parts,payloads)
    except ArtifactValidationError as exc:
        raise StateStoreError(str(exc)) from exc
    if (actual['reviewer_identity'] != identity or actual['source_state_ref'] != call['source_state_ref']
            or actual['created_at'] != call['created_at']
            or any(actual[k] != call['inputs'][k] for k in ('execution_card_sha256','implementation_sha256','checker_sha256','original_result_sha256'))
            or actual['verdict'] != merged['verdict'] or actual['issues'] != merged['issues']
            or result['outputs']['accepted'] != (merged['verdict'] == 'accepted')):
        raise StateStoreError('Implementation review differs from the complete original part judgments.')


def _validate_partitioned_result_review(view, call, result, read, batch):
    from .experiment_review_context import (result_review_inputs, result_review_parts,
        result_review_summary, validate_result_review_payload, PARTITIONED_RESULT_SCHEMA)
    from .experiment_cycle import validate_result_review
    from .model_recovery import active_calls
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .model_budget_state import read_model_authorization
    from .output_composition import effective_payload
    from .proposal_model_ports import _EXPERIMENT_RESULT_REVIEW_SYSTEM
    actual = validate_result_review(read(result['outputs']['result_review_sha256']))
    if actual['schema_version'] != PARTITIONED_RESULT_SCHEMA:
        raise StateStoreError('Partitioned result review uses the wrong artifact version.')
    inputs = result_review_inputs(call, read,
        lambda sha: view.read_blob(view.reference('research_artifacts', sha)))
    parts = result_review_parts(inputs)
    records = []
    for _, record in active_calls(view):
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        from .output_format import is_format_operation
        if request['operation_id'].startswith(call['invocation_id'] + ':model:') and not is_format_operation(request['operation_id']):
            records.append((record, request))
    for update in (() if batch is None else batch.updates):
        if update.collection == 'output_reuses':
            reuse = view.read_object(update.value)
            if reuse['invocation_id'] == call['invocation_id']:
                record = view.get('model_calls', reuse['call_id'])
                records.append((record, view.read_object(ObjectRef.parse(record['request_ref']))))
    records.sort(key=lambda pair: int(pair[1]['operation_id'].rsplit(':', 1)[1]))
    expected_calls = len(parts) + (len(parts) > 1)
    if len(records) != expected_calls or len(actual['review_parts']) != len(parts):
        raise StateStoreError('Result review omits or adds independent part responses.')
    identity = read_model_authorization(view)['roles']['scientific_reviewer']['identity']
    payloads = []
    final_input = None
    for index, (record, request) in enumerate(records):
        if record['phase'] not in {'received', 'committed'} or int(request['operation_id'].rsplit(':', 1)[1]) != index:
            raise StateStoreError('Result review response sequence differs.')
        prompt = json.loads(context_query(request).split('\n<output_correction>\n', 1)[0])
        part = parts[index] if index < len(parts) else result_review_summary(inputs, parts, payloads)
        binding = actual['review_parts'][index] if index < len(parts) else dict(
            input_sha256=actual['synthesis_input_sha256'], receipt_sha256=actual['reviewer_receipt_sha256'])
        if (request['messages'][0]['content'] != _EXPERIMENT_RESULT_REVIEW_SYSTEM
                or request['model_identity'] != identity or prompt['operation'] != 'review_experiment_result'
                or prompt['inputs'] != part or binding['input_sha256'] != hashlib.sha256(canonical_json_bytes(part)).hexdigest()):
            raise StateStoreError('Result review part differs from its complete scientific inputs.')
        receipt_sha = binding['receipt_sha256']
        receipt = read(receipt_sha)
        response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
            model_id=request['model_identity']['model_id'], usage=record['usage'], view=view)
        if (receipt_sha not in result['output_artifact_sha256']
                or receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
                or receipt['response_sha256'] != hashlib.sha256(provider_response_content(response).encode()).hexdigest()):
            raise StateStoreError('Result review part lacks its original request and response receipt.')
        payload = effective_payload(view, record['call_id'], () if batch is None else batch.audit_refs)
        try:
            validate_result_review_payload(payload, execution_validity=inputs['result']['execution_validity'],
                verification_status=inputs['result'].get('verification_status'))
        except ArtifactValidationError as exc:
            raise StateStoreError(str(exc)) from exc
        payloads.append(payload)
        final_input = part
    if (actual['reviewer_identity'] != identity or actual['source_state_ref'] != call['source_state_ref']
            or actual['created_at'] != call['created_at']
            or actual['execution_card_sha256'] != call['inputs']['execution_card_sha256']
            or actual['result_sha256'] != call['inputs']['experiment_result_sha256']
            or actual['synthesis_input_sha256'] != hashlib.sha256(canonical_json_bytes(final_input)).hexdigest()
            or actual['reviewer_receipt_sha256'] != (actual['review_parts'][0]['receipt_sha256'] if len(parts) == 1 else binding['receipt_sha256'])
            or any(actual[k] != payloads[-1][k] for k in ('verdict', 'findings', 'limitations'))):
        raise StateStoreError('Result interpretation differs from its complete original judgments.')


def validate_experiment_review_response(view, call, result, read, batch=None):
    from .experiment_skills import IMPLEMENTATION_REVIEW_CAPABILITY, RESULT_REVIEW_CAPABILITY
    if call['capability_id'] not in {IMPLEMENTATION_REVIEW_CAPABILITY, RESULT_REVIEW_CAPABILITY}:
        return
    implementation_review = call['capability_id'] == IMPLEMENTATION_REVIEW_CAPABILITY
    source_key = 'implementation_sha256' if implementation_review else 'experiment_result_sha256'
    source = read(call['inputs'][source_key])
    if source['schema_version'] not in {ISOLATED_IMPLEMENTATION_SCHEMA, ISOLATED_RESULT_SCHEMA,
            'edara.experiment-implementation/v3', 'edara.experiment-implementation/v4', 'edara.experiment-result/v3','edara.experiment-result/v4'}:
        return
    prepared = view.get('skill_invocations',call['invocation_id'])
    if implementation_review and prepared['skill_spec']['skill_version'] == 'v3':
        _validate_partitioned_implementation_review(view,call,result,read,batch)
        return
    if not implementation_review and prepared['skill_spec']['skill_version'] == 'v2':
        _validate_partitioned_result_review(view,call,result,read,batch)
        return
    from edara.llm.client import parse_json_response
    from .model_transport import read_provider_delivery, provider_response_content
    from .model_budget_state import read_model_authorization
    from .proposal_model_ports import _EXPERIMENT_IMPLEMENTATION_REVIEW_SYSTEM, _EXPERIMENT_RESULT_REVIEW_SYSTEM
    records = []
    from .model_recovery import active_calls
    for _, record in active_calls(view):
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        from .output_format import is_format_operation
        if request['operation_id'].startswith(call['invocation_id']+':model:') and not is_format_operation(request['operation_id']):
            records.append((record,request))
    if len(records)!=1 or records[0][0]['phase']!='received':
        raise StateStoreError('Experiment review requires one saved independent response.')
    record, request = records[0]
    response,_ = read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
        model_id=request['model_identity']['model_id'],usage=record['usage'], view=view)
    payload,_ = parse_json_response(provider_response_content(response))
    prompt = json.loads(context_query(request).split('\n<output_correction>\n',1)[0])
    inputs = dict(execution_card=read(call['inputs']['execution_card_sha256']))
    if implementation_review:
        by_path = {r['path']:ObjectRef.parse(r['object_ref']) for r in source['source_artifacts']}
        files = []
        for row in source['files']:
            try:
                content = view.read_blob(by_path[row['path']]).decode('utf-8')
            except UnicodeDecodeError:
                continue
            files.append(dict(path=row['path'],sha256=row['sha256'],content=content))
        inputs.update(implementation=source,method=read(call['inputs']['method_sha256']),
            experiment_plan=read(call['inputs']['experiment_plan_sha256']),source_files=files)
        if source['schema_version'] in {'edara.experiment-implementation/v3','edara.experiment-implementation/v4'}:
            checker = read(call['inputs']['checker_sha256'])
            inputs.update(measurement_plan=read(source['measurement_plan_sha256']),
                measurement_review=read(checker['measurement_review_sha256']), checker=checker,
                checker_source_files=[dict(path=row['path'],sha256=row['object_ref']['sha256'],
                    content=view.read_blob(ObjectRef.parse(row['object_ref'])).decode('utf-8')) for row in checker['source_artifacts']])
        output_key, fields = 'implementation_review_sha256', ('verdict','issues')
        system, operation = _EXPERIMENT_IMPLEMENTATION_REVIEW_SYSTEM, 'review_experiment_implementation'
    else:
        attempt = read(source['attempt_sha256'])
        inputs.update(result=source,**{name:view.read_blob(view.reference('research_artifacts',attempt[key])).decode('utf-8',errors='replace')
            for name,key in (('stdout_status','stdout_sha256'),('stderr_status','stderr_sha256'))})
        if source['schema_version']=='edara.experiment-result/v3':
            inputs.update(measurement_plan=read(source['measurement_plan_sha256']),
                verification=None if source['verification_sha256'] is None else read(source['verification_sha256']))
        output_key, fields = 'result_review_sha256', ('verdict','findings','limitations')
        system, operation = _EXPERIMENT_RESULT_REVIEW_SYSTEM, 'review_experiment_result'
        if source['execution_validity']=='invalid' and payload.get('verdict')!='execution_invalid':
            raise StateStoreError('Invalid measurements cannot become a scientific result.')
    actual = read(result['outputs'][output_key])
    if implementation_review and source['schema_version']in {'edara.experiment-implementation/v3','edara.experiment-implementation/v4'}:
        if (actual.get('checker_sha256')!=call['inputs']['checker_sha256']
                or actual.get('original_result_sha256')!=call['inputs']['original_result_sha256']
                or checker['measurement_plan_sha256']!=source['measurement_plan_sha256']
                or not all(r['comparison']['valid'] for r in checker['validation_runs'])):
            raise StateStoreError('Grouped implementation review uses an unbound or untested checker.')
        original_sha=call['inputs']['original_result_sha256']
        if original_sha!='0'*64 and read(read(original_sha)['attempt_sha256'])['implementation_sha256']!=call['inputs']['implementation_sha256']:
            raise StateStoreError('Recomputation review belongs to another formal implementation.')
    if 'review_context' in prompt['inputs']:
        from .experiment_review_context import project_review_inputs
        inputs = project_review_inputs(inputs)
    reviewer = read_model_authorization(view)['roles']['scientific_reviewer']['identity']
    if (request['messages'][0]['content']!=system or prompt['operation']!=operation or prompt['inputs']!=inputs
            or request['model_identity']!=reviewer or actual['reviewer_identity']!=reviewer
            or actual['source_state_ref']!=call['source_state_ref']
            or actual['execution_card_sha256']!=call['inputs']['execution_card_sha256']
            or actual['implementation_sha256' if implementation_review else 'result_sha256']!=call['inputs'][source_key]
            or actual['reviewer_receipt_sha256'] not in result['output_artifact_sha256']
            or set(payload)!=set(fields) or any(actual[k]!=payload[k] for k in fields)):
        raise StateStoreError('Experiment review differs from its saved independent request and response.')
    if implementation_review and result['outputs']['accepted']!=(actual['verdict']=='accepted'):
        raise StateStoreError('Implementation acceptance differs from its original review.')
