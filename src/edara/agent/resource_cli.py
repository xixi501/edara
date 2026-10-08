"""Operator-facing resource commands; mutations use one durable inbox."""
import json
from . import resources, operator_commands
from .store_v2 import StateConflict, StateStoreError


def add_parsers(commands):
    for group, choices in (
            ('resources', ('show', 'import', 'probe', 'grant', 'revoke', 'export', 'discover')),
            ('requests', ('list', 'show', 'respond'))):
        p = commands.add_parser(group, help='Persistent resources and operator requests')
        p.add_argument('operation', choices=choices)
        from pathlib import Path
        p.add_argument('--run-dir', type=Path, required=True)
        p.add_argument('--input', type=Path)
        p.add_argument('--resource-id')
        p.add_argument('--request-id')
        p.add_argument('--expected-request-sha256')
        p.add_argument('--output', type=Path)
        p.add_argument('--command-id')
    p = commands.add_parser('preparation', help='Enable the registered preparation capability pack')
    p.add_argument('operation', choices=('enable-preview', 'enable-apply'))
    p.add_argument('--run-dir', type=Path, required=True)
    p.add_argument('--input', type=Path)
    p.add_argument('--output', type=Path)
    p.add_argument('--expected-state-ref')
    p.add_argument('--reason')
    p.add_argument('--auto-resume-resources', action='store_true')


def handle(args):
    from . import runtime
    from edara.artifacts import atomic_write_json
    group, op = args.research_command, args.operation
    resource_wakeup=False
    if group == 'preparation':
        from . import preparation_authority as authority
        if op == 'enable-preview':
            with runtime.open_store(args.run_dir, audit_on_open=False) as store:
                result = authority.preview(store.view(),sources=runtime.package_sources(),
                    authorization=args.reason,created_at=runtime.now(),auto_resume_resources=args.auto_resume_resources)
        else:
            if not args.input or not args.expected_state_ref:
                raise StateStoreError('Enable apply requires its saved preview and exact StateRef.')
            with runtime.open_store(args.run_dir,writable=True,audit_on_open=False) as store:
                preview = json.loads(args.input.read_bytes())
                if preview['package_sources'] != runtime.package_sources():
                    raise StateStoreError('Preparation implementation changed since preview.')
                combined = runtime.skill_specs(runtime.stored_config(store))
                ref = authority.apply(store,preview,expected_state_ref=json.loads(args.expected_state_ref),all_specs=combined)
                result = dict(authorization_ref=ref.as_dict(),state_ref=store.head().as_dict())
    else:
        with runtime.open_store(args.run_dir, audit_on_open=False) as store:
            view = store.view()
            if group == 'resources' and op == 'discover':
                result=resources.discovered_profile(view)
            elif group == 'resources' and op in {'show','export'}:
                result = resources.snapshot(view) if op == 'show' else dict(schema_version=resources.PROFILE,
                    resources=[resources.get(view,'resources',key) for key,_ in view.references('resources')])
            elif group == 'requests' and op in {'list','show'}:
                if op == 'show':
                    result = dict(request=resources.get(view,'resource_requests',args.request_id),
                        ref=None if view.reference('resource_requests',args.request_id) is None
                        else view.reference('resource_requests',args.request_id).as_dict())
                else:
                    result = resources.snapshot(view)['requests']
            else:
                expected = {}
                if group == 'requests':
                    if not args.input or not args.request_id or not args.expected_request_sha256:
                        raise StateStoreError('Response requires input, request ID and expected request hash.')
                    payload = json.loads(args.input.read_bytes()) | dict(request_id=args.request_id)
                    expected['resource_requests/' + args.request_id] = args.expected_request_sha256
                    for rid in payload.get('resource_ids', []):
                        for collection in ('resources', 'resource_grants', 'resource_verifications'):
                            ref = view.reference(collection, rid)
                            if ref is not None:
                                expected[collection + '/' + rid] = ref.sha256
                    operation = 'request.respond'
                else:
                    operation = 'resource.' + op
                    if op in {'import','grant'}:
                        if not args.input:
                            raise StateStoreError('Resource import/grant requires --input.')
                        payload = json.loads(args.input.read_bytes())
                        ids = ([r['resource_id'] for r in resources.validate_profile(payload)['resources']]
                               if op == 'import' else [payload['resource_id']])
                    else:
                        if not args.resource_id:
                            raise StateStoreError('Resource probe/revoke requires --resource-id.')
                        payload = dict(resource_id=args.resource_id); ids=[args.resource_id]
                    for rid in ids:
                        for collection in ('resources','resource_grants'):
                            ref = view.reference(collection,rid)
                            if ref is not None:
                                expected[collection + '/' + rid] = ref.sha256
                cmd = operator_commands.command(view,operation,payload,expected_refs=expected,command_id=args.command_id)
                operator_commands.submit(args.run_dir,cmd)
                result = dict(command_id=cmd['command_id'],status='queued')
        if isinstance(result,dict) and result.get('status') == 'queued':
            try:
                with runtime.open_store(args.run_dir,writable=True,audit_on_open=False) as store:
                    operator_commands.consume_pending(store)
                    result = store.view().get('operator_receipts',cmd['command_id'])
                    from .preparation_resources import reconcile, may_resume
                    reconcile(store)
                    resource_wakeup=may_resume(store.view())
            except StateConflict:
                pass  # The live native writer consumes the already durable command.
    if resource_wakeup:
        # Reacquire the native writer and recheck the pause inside resume_run.
        # No parallel scheduler or background shell is created.
        try:
            with runtime.resume_run(args.run_dir,resource_resume=True) as task:
                from .cooperative_pause import interrupt_scope
                with interrupt_scope(args.run_dir,run_id=task.store.run_id) as stop_requested:
                    state=task.loop.run(clock=runtime.now,policy_model=task.policy,stop_requested=stop_requested)
                result=dict(result,resumed_state=state)
        except StateConflict:
            result=dict(result,resume='native_writer_already_active')
    if args.output:
        atomic_write_json(args.output,result)
    return result, 0
