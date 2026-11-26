"""Explicit workbench batches reuse the normal Policy start validation."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..domain.contracts import FrameworkError
from .research_api import _http_error


class BatchEntryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    entry_id: str = Field(min_length=1, max_length=120)
    run_id: str
    allocation_microusd: int = Field(gt=0, strict=True)
    mode: Literal['fake', 'live']
    execution_profile_version: str | None = None


class BatchCreateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    batch_id: str = Field(min_length=1, max_length=120)
    idempotency_key: str = Field(min_length=1, max_length=200)
    authorized_total_microusd: int = Field(gt=0, strict=True)
    max_active_topics: int = Field(default=2, ge=1, strict=True)
    entries: list[BatchEntryRequest] = Field(min_length=1)
    accounts: list[dict] | None = None
    resources: list[dict] | None = None


class BatchControlRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['pause', 'resume', 'stop']
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3)


def register_batch_routes(
    app,
    get_workspace,
    policy_start_inputs,
    *,
    read_only: bool | None = None,
    readonly_checker=None,
):
    app.state.batch_service = None
    def service(*, required=True):
        if app.state.data_root is None:
            if required:
                raise HTTPException(422, {'code': 'data_root_required', 'message': 'Configure a data root for persistent batches'})
            return None
        from ..execution.batch import BatchService
        if app.state.batch_service is None:
            app.state.batch_service = BatchService(
                app.state.data_root/'batch-registry.db',
                worker_manager=app.state.policy_workers,
                readonly_checker=readonly_checker,
            )
        return app.state.batch_service

    def recover_batch_queue():
        if read_only is True:
            return
        root = app.state.data_root
        if root is not None and (root/'batch-registry.db').is_file():
            service().start()

    def close_batch_queue():
        if app.state.batch_service is not None:
            app.state.batch_service.close()

    previous_lifespan = app.router.lifespan_context
    @asynccontextmanager
    async def batch_lifespan(application):
        async with previous_lifespan(application) as state:
            recover_batch_queue()
            try:
                yield state
            finally:
                close_batch_queue()
    app.router.lifespan_context = batch_lifespan

    def links(value):
        if isinstance(value, dict):
            value = {key: links(item) for key, item in value.items()}
            if value.get('workspace'):
                from .server import _run_id
                from pathlib import Path
                value['run_id'] = _run_id(Path(value['workspace']))
        elif isinstance(value, list):
            value = [links(item) for item in value]
        return value

    @app.get('/api/batches')
    def list_batches():
        root = app.state.data_root
        if root is None or not (root/'batch-registry.db').is_file():
            return {'batches': [], 'writable': root is not None}
        try:
            return {'batches': links(service().list()), 'writable': True}
        except FrameworkError as error:
            raise _http_error(error) from error

    @app.get('/api/batches/{batch_id}')
    def batch_detail(batch_id: str):
        try:
            return links(service().snapshot(batch_id))
        except FrameworkError as error:
            raise _http_error(error) from error

    def prepare_manifest(request):
        from ..storage.readonly import is_readonly_workspace
        entries = []
        for item in request.entries:
            ws = get_workspace(item.run_id)
            ws_checker = getattr(ws, "is_readonly", None)
            ws_ro = (
                ws_checker()
                if callable(ws_checker)
                else bool(getattr(ws, "read_only", False) or is_readonly_workspace(ws.path))
            )
            if ws_ro:
                raise HTTPException(409, detail="Workspace is read-only")
            workspace, config = policy_start_inputs(item.run_id, {'mode': item.mode, 'execute': True,
                'budget_microusd': item.allocation_microusd, 'allow_new_version': True,
                'execution_profile_version': item.execution_profile_version,
                'idempotency_key': 'batch:'+request.batch_id+':'+item.entry_id})
            checker = getattr(workspace, "is_readonly", None)
            is_ro = (
                checker()
                if callable(checker)
                else bool(getattr(workspace, "read_only", False) or is_readonly_workspace(workspace.path))
            )
            if is_ro:
                raise HTTPException(409, detail="Workspace is read-only")
            from ..policy.runtime import freeze_runtime_config
            config = freeze_runtime_config(config)
            entries.append({'entry_id': item.entry_id, 'workspace': str(workspace.path.resolve()),
                'allocation_microusd': item.allocation_microusd, 'config': config})
        from ..execution.shared_capacity import defaults_for_configs
        defaults = defaults_for_configs([entry['config'] for entry in entries])
        return {'batch_id': request.batch_id, 'authorized_total_microusd': request.authorized_total_microusd,
            'max_active_topics': request.max_active_topics, 'entries': entries,
            'accounts': defaults['accounts'] if request.accounts is None else request.accounts,
            'resources': defaults['resources'] if request.resources is None else request.resources}, defaults

    @app.post('/api/batches/preview')
    def preview_batch(request: BatchCreateRequest):
        from .research_api import require_writable_app_or_workspace
        require_writable_app_or_workspace(app_readonly=read_only)
        try:
            manifest, defaults = prepare_manifest(request)
            normalized = service()._normalize(manifest)
            return {'batch_id': normalized['batch_id'], 'accounts': normalized['accounts'],
                'resources': normalized['resources'], 'unresolved': defaults['unresolved'],
                'allocated_microusd': sum(e['allocation_microusd'] for e in normalized['entries']),
                'authorized_total_microusd': normalized['authorized_total_microusd'],
                'max_active_topics': normalized['max_active_topics'],
                'entries': [{'entry_id': entry['entry_id'],
                    'completion_target': entry['config']['research_tree']['completion_target'],
                    'authorization_scope': entry['config']['authorization_scope'],
                    'allocation_microusd': entry['allocation_microusd']} for entry in normalized['entries']],
                'started': False}
        except FrameworkError as error:
            raise _http_error(error) from error

    @app.post('/api/batches', status_code=202)
    def create_batch(request: BatchCreateRequest):
        from .research_api import require_writable_app_or_workspace
        require_writable_app_or_workspace(app_readonly=read_only)
        try:
            manifest, _ = prepare_manifest(request)
            for item in manifest.get('entries') or []:
                ws_path = Path(item['workspace'])
                require_writable_app_or_workspace(
                    app_readonly=(readonly_checker(ws_path) if readonly_checker is not None else None),
                    workspace=ws_path,
                )
            batches = service()
            result = batches.create(manifest, idempotency_key=request.idempotency_key)
            batches.tick(request.batch_id)
            batches.start()
            return links(result)
        except FrameworkError as error:
            raise _http_error(error) from error

    @app.post('/api/batches/{batch_id}/entries/{entry_id}/control')
    def control_entry(batch_id: str, entry_id: str, request: BatchControlRequest):
        try:
            if read_only is True:
                raise HTTPException(409, detail='Workspace is read-only')
            batches = service()
            entry_ws = batches.entry_workspace(batch_id, entry_id)
            if entry_ws is not None:
                from ..storage.readonly import is_readonly_workspace
                from .server import _run_id
                ws_path = Path(entry_ws)
                ws_ro = bool(
                    is_readonly_workspace(ws_path)
                    or (readonly_checker is not None and readonly_checker(ws_path))
                )
                if not ws_ro:
                    run_id = _run_id(ws_path)
                    try:
                        ws = get_workspace(run_id)
                        checker = getattr(ws, 'is_readonly', None)
                        ws_ro = checker() if callable(checker) else bool(getattr(ws, 'read_only', False))
                    except HTTPException:
                        pass
                if ws_ro:
                    raise HTTPException(409, detail='Workspace is read-only')
            result = batches.control(batch_id, entry_id, **request.model_dump())
            batches.tick(batch_id)
            batches.start()
            return links(result)
        except FrameworkError as error:
            raise _http_error(error) from error
