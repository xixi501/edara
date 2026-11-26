"""Global workbench profile routes with no file paths or worker identity input."""
from __future__ import annotations

from fastapi import HTTPException, Request
from pydantic import Field, ValidationError

from ..domain.contracts import Contract, FrameworkError


class ProfileWrite(Contract):
    profile_id: str = Field(min_length=1, max_length=200)
    payload: dict
    expected_version: str | None
    idempotency_key: str = Field(min_length=1, max_length=200)


class ProfileValidation(Contract):
    payload: dict
    purpose: str = "policy"


async def _body(request, model):
    try:
        return model.model_validate(await request.json())
    except (ValueError, TypeError, ValidationError) as error:
        # FastAPI's default validation details include caller input. A secret
        # accidentally pasted into a profile must never be echoed in errors.
        raise HTTPException(422, {"code": "invalid_profile_request", "message": "Invalid profile request fields or JSON body"}) from error


def _failure(error):
    status = 409 if error.code in {"stale_snapshot", "idempotency_conflict"} else 422
    return HTTPException(status, {"code": error.code, "message": str(error)})


def register_profile_routes(app, store, *, read_only: bool | None = None):
    from .research_api import require_writable_app_or_workspace

    @app.get("/api/model-profiles")
    def model_profiles():
        try:
            return {"profiles": store.list_models(), "writable": False if read_only is True else store.writable}
        except FrameworkError as error:
            raise _failure(error) from error

    @app.post("/api/model-profiles/validate")
    async def validate_model(request: Request):
        body = await _body(request, ProfileValidation)
        return store.validate_model(body.payload)

    @app.post("/api/model-profiles/probe")
    async def probe_model(request: Request):
        from ..providers.probe import async_probe_structured_capability
        body = await _body(request, ProfileValidation)
        try:
            return await async_probe_structured_capability(body.payload)
        except FrameworkError as error:
            raise _failure(error) from error

    @app.post("/api/model-profiles")
    async def save_model(request: Request):
        require_writable_app_or_workspace(app_readonly=read_only)
        body = await _body(request, ProfileWrite)
        try:
            return store.save_model(body.profile_id, body.payload, expected_version=body.expected_version, idempotency_key=body.idempotency_key)
        except FrameworkError as error:
            raise _failure(error) from error

    @app.get("/api/execution-profiles")
    def execution_profiles():
        from .profiles import CANONICAL_EXECUTION_TIERS
        try:
            return {
                "schema": "execution-config/v2",
                "tiers": list(CANONICAL_EXECUTION_TIERS),
                "profiles": store.list_executions(),
                "writable": False if read_only is True else store.writable,
            }
        except FrameworkError as error:
            raise _failure(error) from error

    @app.post("/api/execution-profiles/validate")
    async def validate_execution(request: Request):
        from .profiles import CANONICAL_EXECUTION_TIERS
        body = await _body(request, ProfileValidation)
        try:
            return {
                "schema": "execution-config/v2",
                "tiers": list(CANONICAL_EXECUTION_TIERS),
                **store.validate_execution(body.payload, body.purpose),
            }
        except FrameworkError as error:
            raise _failure(error) from error

    @app.post("/api/execution-profiles")
    async def save_execution(request: Request):
        from .profiles import CANONICAL_EXECUTION_TIERS
        require_writable_app_or_workspace(app_readonly=read_only)
        body = await _body(request, ProfileWrite)
        try:
            return {
                "schema": "execution-config/v2",
                "tiers": list(CANONICAL_EXECUTION_TIERS),
                **store.save_execution(body.profile_id, body.payload, expected_version=body.expected_version, idempotency_key=body.idempotency_key),
            }
        except FrameworkError as error:
            raise _failure(error) from error
