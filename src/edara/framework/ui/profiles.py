"""Explicit local configuration versions, not a science or financial ledger.

Immutable publication adapts archive 104ed402 storage.blobs.publish_immutable.
One atomically replaced index commits heads and idempotency receipts together;
reads never create directories, lock files or configuration defaults.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
from typing import Any, Literal, Mapping
from urllib.parse import parse_qsl, urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..domain.live import ModelProfile
from ..execution.store import canonical, digest, now
from ..scout.sources import DEFAULT_SEARCH_SOURCES


TIER_ROLES = ("fast_extract", "author_reasoning", "arbiter")
REVIEW_PANEL_ROLE = "review_panel"
STANDBY_REVIEW_PANEL_ROLE = "standby_review_panel"
CANONICAL_EXECUTION_TIERS = ("fast_extract", "author_reasoning", "review_panel", "arbiter")
MODEL_ROLES = ("policy_model_config", "audit_model_config", "p2_model_config", "p2_critic_model_config",
               "p3_editor_model_config", "p3_reviewer_model_config", "coverage_model_config", "topic_model_config",
               "supplement_admission_model_config", "p4b_generator_model_config", "p4b_judge_model_config",
               "review_arbiter_model_config", "portfolio_review_model_config", "experiment_plan_model_config",
               "result_assessment_model_config", "study_synthesis_model_config", "implementation_model_config",
               "implementation_verifier_model_config", "reference_analyst_model_config")
LEGACY_MODEL_ROLES = MODEL_ROLES
REVIEW_ROLE = "review_model_configs"
STANDBY_REVIEW_ROLE = "standby_review_model_configs"
VERSION_PATTERN = re.compile(r"^(mp|ep)-[0-9a-f]{64}$")
ENV_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_locks = {}
_locks_guard = threading.Lock()


def _first_present(roles: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in roles and roles[key] is not None and roles[key] != "" and roles[key] != []:
            return roles[key]
    return None


def resolve_legacy_roles(roles: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize canonical 4-tier keys, Phase 2 intermediate keys, and 19+2 legacy role keys.

    Canonical 4-tier keys (fast_extract, author_reasoning, review_panel, arbiter,
    standby_review_panel) ALWAYS take precedence over legacy keys when present.
    """
    if not isinstance(roles, Mapping):
        return {}
    normalized: dict[str, Any] = {}

    if "fast_extract" in roles and roles["fast_extract"] is not None:
        normalized["fast_extract"] = roles["fast_extract"]
    else:
        val = _first_present(
            roles,
            "fast_extract_model_config",
            "coverage_model_config",
            "supplement_admission_model_config",
            "p2_critic_model_config",
            "audit_model_config",
            "verifier_model_config",
            "reference_analyst_model_config",
            "implementation_verifier_model_config",
        )
        if val is not None:
            normalized["fast_extract"] = val

    if "author_reasoning" in roles and roles["author_reasoning"] is not None:
        normalized["author_reasoning"] = roles["author_reasoning"]
    else:
        val = _first_present(
            roles,
            "author_model_config",
            "topic_model_config",
            "p2_model_config",
            "p3_editor_model_config",
            "experiment_plan_model_config",
            "policy_model_config",
            "implementation_model_config",
            "result_assessment_model_config",
            "study_synthesis_model_config",
            "p4b_generator_model_config",
        )
        if val is not None:
            normalized["author_reasoning"] = val

    if REVIEW_PANEL_ROLE in roles and roles[REVIEW_PANEL_ROLE] is not None:
        panel_val = roles[REVIEW_PANEL_ROLE]
        normalized[REVIEW_PANEL_ROLE] = list(panel_val) if isinstance(panel_val, (list, tuple)) else panel_val
    else:
        panel_val = _first_present(
            roles,
            REVIEW_ROLE,
            "alignment_model_configs",
            "alignment_model_config",
        )
        if panel_val is not None:
            normalized[REVIEW_PANEL_ROLE] = list(panel_val) if isinstance(panel_val, (list, tuple)) else [panel_val]
        elif roles.get("p3_reviewer_model_config") is not None:
            normalized[REVIEW_PANEL_ROLE] = [roles["p3_reviewer_model_config"]]

    if STANDBY_REVIEW_PANEL_ROLE in roles and roles[STANDBY_REVIEW_PANEL_ROLE] is not None:
        standby_val = roles[STANDBY_REVIEW_PANEL_ROLE]
        normalized[STANDBY_REVIEW_PANEL_ROLE] = list(standby_val) if isinstance(standby_val, (list, tuple)) else standby_val
    else:
        standby_val = _first_present(roles, STANDBY_REVIEW_ROLE)
        if standby_val is not None:
            normalized[STANDBY_REVIEW_PANEL_ROLE] = list(standby_val) if isinstance(standby_val, (list, tuple)) else [standby_val]

    if "arbiter" in roles and roles["arbiter"] is not None:
        normalized["arbiter"] = roles["arbiter"]
    else:
        arbiter_val = _first_present(
            roles,
            "review_arbiter_model_config",
            "alignment_arbiter_model_config",
            "portfolio_review_model_config",
            "p4b_judge_model_config",
        )
        if arbiter_val is not None:
            normalized["arbiter"] = arbiter_val

    return normalized


class ExecutionSettings(Contract):
    supplement_source: str = ",".join(DEFAULT_SEARCH_SOURCES)
    min_papers: int = Field(default=3, ge=1, strict=True)
    max_papers: int = Field(default=12, ge=1, strict=True)
    @model_validator(mode="after")
    def bounds(self):
        sources = [value.strip() for value in self.supplement_source.split(",")]
        if self.max_papers < self.min_papers or not sources or not set(sources) <= {"openalex", "crossref", "arxiv", "semantic_scholar"}:
            raise ValueError("Invalid evidence source or paper bounds")
        return self


def _validate_closeout_config(config):
    policy = config.get('plan_closeout_policy')
    if policy is not None and (policy != 'budget-reserve/v1' or config.get('authorization_scope') != 'research_plan'
            or (config.get('research_tree') or {}).get('completion_target') != 'plan_delivered'
            or config.get('final_plan_review_required') is not True):
        raise FrameworkError('plan_closeout_authorization_invalid',
                             'Budget reserve closeout requires explicit complete delivery and final independent Review')


TREE_PROTOCOL = 'priority-dfs/v1'
TREE_V2_PROTOCOL = 'tree-pipeline/v2'
TREE_SCOPE = 'research_preparation'
TREE_PLAN_SCOPE = 'research_plan'
TREE_TARGETS = {TREE_SCOPE: 'preparation_ready', TREE_PLAN_SCOPE: 'plan_reviewed'}


def validate_tree_config(config: dict) -> bool:
    if 'final_plan_review_required' in config and type(config['final_plan_review_required']) is not bool:
        raise FrameworkError('research_tree_authorization_invalid', 'Final Plan Review constraint must be an explicit boolean')
    settings = config.get('research_tree')
    scope = config.get('authorization_scope')
    is_v2 = (
        config.get('protocol') == TREE_V2_PROTOCOL
        or config.get('policy_protocol') == TREE_V2_PROTOCOL
        or (isinstance(settings, dict) and settings.get('protocol') == TREE_V2_PROTOCOL)
    )
    if is_v2:
        if isinstance(settings, dict):
            exec_profile = settings.get('execution_profile')
            if exec_profile is not None and exec_profile not in {'linear_fast', 'tree_research', 'rsi_closed_loop'}:
                raise FrameworkError('research_tree_authorization_invalid', f'Unknown execution_profile: {exec_profile!r}')
            target = settings.get('completion_target')
            if scope == TREE_PLAN_SCOPE and target not in (None, 'plan_reviewed', 'plan_delivered'):
                raise FrameworkError('research_tree_authorization_invalid', 'Research Plan cannot target execution or preparation')
            if scope == TREE_SCOPE and target not in (None, 'preparation_ready'):
                raise FrameworkError('research_tree_authorization_invalid', 'Research Preparation requires preparation_ready target')
        if scope == TREE_PLAN_SCOPE and any(
            config.get(key)
            for key in ('preparation', 'experiment', 'experiment_config', 'resource_grants', 'preparation_resources', 'preparation_sources')
        ):
            raise FrameworkError(
                'research_plan_authorization_invalid',
                'Research Plan authority cannot include preparation, execution Backend or resource grants',
            )
        return True
    if settings is None and scope != TREE_PLAN_SCOPE:
        return False
    target = TREE_TARGETS.get(scope)
    if scope == TREE_PLAN_SCOPE and (settings or {}).get('completion_target') == 'plan_delivered':
        target = 'plan_delivered'
    if target is None or settings != {'protocol': TREE_PROTOCOL, 'completion_target': target}:
        raise FrameworkError(
            'research_tree_authorization_invalid',
            'DFS requires explicit research_preparation/preparation_ready or research_plan/plan_reviewed authority',
        )
    if scope == TREE_PLAN_SCOPE and any(
        config.get(key)
        for key in ('preparation', 'experiment', 'experiment_config', 'resource_grants', 'preparation_resources', 'preparation_sources')
    ):
        raise FrameworkError(
            'research_plan_authorization_invalid',
            'Research Plan authority cannot include preparation, execution Backend or resource grants',
        )
    return True


class ExecutionProfile(Contract):
    mode: str = "live"
    roles: dict[str, str | list[str]] = Field(default_factory=dict)
    execution_profile: Literal["linear_fast", "tree_research", "rsi_closed_loop"] | None = Field(default=None, exclude_if=lambda value: value is None)
    settings: ExecutionSettings = Field(default_factory=ExecutionSettings)
    evidence_search_policy: Literal["topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"] | None = Field(default=None, exclude_if=lambda value: value is None)
    resource_grants: tuple[dict, ...] = ()
    experiment: dict | None = None
    experiment_model_profiles: tuple[str, ...] = ()
    experiment_node_bindings: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    authorization_scope: Literal["preparation", "execution", "research_preparation", "research_plan"] | None = Field(default=None, exclude_if=lambda value: value is None)
    research_tree: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    idea_portfolio: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    final_plan_review_required: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    plan_closeout_policy: Literal["budget-reserve/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    wire_fallback_policy: Literal["wire-channel-downgrade/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    output_adaptation_policy: Literal["prose-format-adaptation/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    review_panel_resilience: Literal["panel-resilience/v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    policy_guidance_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    rubric_policy: str | None = Field(default=None, exclude_if=lambda value: value is None)
    preparation: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    preparation_resources: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    preparation_sources: tuple[dict, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def research_preparation_scope(self):
        from ..research.idea_portfolio import parse_config
        dumped = self.model_dump(mode='json')
        if self.idea_portfolio is not None:
            try:
                parse_config(self.idea_portfolio)
            except FrameworkError as error:
                raise ValueError(str(error)) from error
        if self.plan_closeout_policy is not None:
            try:
                _validate_closeout_config(dumped)
            except FrameworkError as error:
                raise ValueError(str(error)) from error
        if self.research_tree is not None or self.authorization_scope in {TREE_SCOPE, TREE_PLAN_SCOPE}:
            try:
                configured = validate_tree_config(dumped)
            except FrameworkError as error:
                raise ValueError(str(error)) from error
            if not configured or self.authorization_scope == TREE_SCOPE and self.preparation is None:
                raise ValueError('DFS preparation requires its explicit bounded preparation policy')
        return self

    @field_validator("preparation_sources", mode="before")
    @classmethod
    def declared_sources(cls, value):
        from ..experiments.catalog import SourceDeclaration
        sources = [SourceDeclaration.model_validate(item).model_dump(mode="json") for item in value]
        if len({item["source_id"] for item in sources}) != len(sources):
            raise ValueError("Source declarations require unique identities")
        return tuple(sources)

    @field_validator("preparation", mode="before")
    @classmethod
    def preparation_authority(cls, value):
        if value is None:
            return None
        from ..experiments.acquisition import validate_preparation_policy
        return validate_preparation_policy(value)

    @field_validator("experiment_node_bindings", mode="before")
    @classmethod
    def node_bindings(cls, value):
        if value is None:
            return None
        from ..experiments.models import ExperimentNodeBindings
        return ExperimentNodeBindings.model_validate(value).model_dump(mode="json")

    @field_validator("resource_grants", mode="before")
    @classmethod
    def resources(cls, value):
        from ..experiments.resources import validate_resource_grants
        return tuple(validate_resource_grants(value))

    @field_validator("experiment", mode="before")
    @classmethod
    def execution_backend(cls, value):
        if value is None:
            return None
        from ..experiments.backend import validate_experiment_config
        return validate_experiment_config(value)

    @model_validator(mode="after")
    def known_roles(self):
        allowed_roles = {
            *TIER_ROLES,
            REVIEW_PANEL_ROLE,
            STANDBY_REVIEW_PANEL_ROLE,
            *MODEL_ROLES,
            REVIEW_ROLE,
            STANDBY_REVIEW_ROLE,
        }
        if self.mode not in {"live", "fake"} or not set(self.roles) <= allowed_roles:
            raise ValueError("Use explicit supported runtime role names")
        for role, value in self.roles.items():
            values = value if isinstance(value, list) else [value]
            if role in {REVIEW_ROLE, REVIEW_PANEL_ROLE}:
                if not isinstance(value, list) or len(value) not in {1, 3}:
                    raise ValueError("Configure one or three reviewer profiles; the target stage checks the required count")
            elif role in {STANDBY_REVIEW_ROLE, STANDBY_REVIEW_PANEL_ROLE}:
                if not isinstance(value, list) or not value:
                    raise ValueError("Standby reviewers must be a non-empty list of model profile versions")
            elif not isinstance(value, str):
                raise ValueError("A single runtime role requires one profile version")
            if any(not re.fullmatch(r"mp-[0-9a-f]{64}", identity) for identity in values):
                raise ValueError("Roles reference stored model versions, never paths or caller-supplied clients")
        has_arbiter = bool(self.roles.get("arbiter") or self.roles.get("review_arbiter_model_config"))
        has_review = bool(self.roles.get(REVIEW_PANEL_ROLE) or self.roles.get(REVIEW_ROLE))
        if has_arbiter and not has_review:
            raise ValueError("An arbiter requires a reviewer suite")
        if len(set(self.experiment_model_profiles)) != len(self.experiment_model_profiles) or any(
                not re.fullmatch(r"mp-[0-9a-f]{64}", identity) for identity in self.experiment_model_profiles):
            raise ValueError("Experiment model nodes reference distinct immutable model profile versions")
        if self.experiment_node_bindings and any(binding["profile_version"] not in self.experiment_model_profiles
                for binding in self.experiment_node_bindings["nodes"].values()):
            raise ValueError("Node bindings must use the explicitly selected experiment model profiles")
        return self


def _error(code, field, message):
    return {"code": code, "field": field, "message": message}


def _validation_errors(error):
    return [_error(item["type"], ".".join(str(p) for p in item["loc"]),
                   "The field does not match the declared profile type or constraint.")
            for item in error.errors(include_input=False, include_context=False, include_url=False)]


def _secret_fields(value, path=""):
    forbidden = {"apikey", "accesstoken", "token", "secret", "password", "authorization", "credentials", "credential", "headers"}
    if isinstance(value, dict):
        for key, child in value.items():
            field = str(key).replace("_", "").replace("-", "").casefold()
            if field in forbidden:
                return [_error("credential_value_forbidden", path + str(key), "Store only a credential_env reference, never credential values or headers.")]
            found = _secret_fields(child, path + str(key) + ".")
            if found:
                return found
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found = _secret_fields(child, path + str(index) + ".")
            if found:
                return found
    elif isinstance(value, str) and value.startswith(("https://", "http://")):
        try:
            url = urlsplit(value)
            if url.username or url.password or any(key.replace("_", "").replace("-", "").casefold() in forbidden
                                                 for key, _ in parse_qsl(url.query)):
                return [_error("credential_value_forbidden", path.rstrip("."), "URLs must not embed credential values.")]
        except ValueError:
            pass
    return []


def validate_model(payload):
    errors = _secret_fields(payload)
    if errors:
        return {"valid": False, "ready": False, "errors": errors, "readiness_errors": [],
                "credential": {"configured": False}, "network_checked": False}
    try:
        profile = ModelProfile.model_validate(payload)
    except ValidationError as error:
        return {"valid": False, "ready": False, "errors": _validation_errors(error), "readiness_errors": [],
                "credential": {"configured": False}, "network_checked": False}
    from ..providers.live import PARAMETERS, _endpoint, _ready
    try:
        _endpoint(profile.base_url)
    except (FrameworkError, ValueError):
        errors.append(_error("invalid_provider", "base_url", "Use an explicit HTTPS endpoint without credentials, query strings or private addresses."))
    if not ENV_PATTERN.fullmatch(profile.credential_env):
        errors.append(_error("invalid_credential_reference", "credential_env", "Name exactly one environment variable."))
    if not set(profile.parameters) <= PARAMETERS:
        errors.append(_error("unsupported_model_parameters", "parameters", "One or more parameters are unsupported by the existing provider protocol."))
    from ..providers.credentials import env_fallback_allowed, resolve_credential
    if not ENV_PATTERN.fullmatch(profile.credential_env):
        configured = False
    elif not env_fallback_allowed():
        configured = bool(resolve_credential(profile.credential_env))
    else:
        configured = bool(os.getenv(profile.credential_env) or resolve_credential(profile.credential_env))
    readiness = []
    try:
        _ready(profile)
    except FrameworkError as error:
        readiness.append(_error(error.code, "capability_verified", "Execution requires verified capability metadata and pricing."))
    if profile.capacity_policy is not None:
        from ..providers.capacity import BUDGET_SCHEMA
        from ..providers.live import prepare_call
        from langchain_core.messages import HumanMessage
        try:
            # Pure capability/pricing validation. This synthetic snapshot grants
            # no money and is never used for an actual request or reservation.
            prepare_call(profile, [HumanMessage(content="Profile capability validation")], [], capacity_budget={
                "schema_version": BUDGET_SCHEMA, "operation_id": "profile-validation", "run_id": "profile-validation",
                "task_id": "profile-validation", "campaign_id": "profile-validation",
                "available_microusd": 9_223_372_036_854_775_807, "task_calls_remaining": None})
        except FrameworkError as error:
            readiness.append(_error(error.code, "capacity_policy", "The maximum-capacity profile is not ready under its declared capability and pricing."))
    if not configured:
        readiness.append(_error("credential_not_configured", "credential_env", "The explicitly referenced environment variable is not configured."))
    return {"valid": not errors, "ready": not errors and not readiness, "errors": errors,
            "readiness_errors": readiness, "credential": {"configured": configured}, "network_checked": False}


def _regular(path):
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise FrameworkError("profile_store_unsafe", "Configuration files cannot follow filesystem links")


def _publish(path, raw, *, replace=False):
    """Publish flushed bytes; immutable versions never overwrite another inode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".profile-", delete=False) as handle:
            temporary = handle.name
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if replace:
            os.replace(temporary, path)
            temporary = None
        else:
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
    finally:
        if temporary is not None:
            Path(temporary).unlink()


class ProfileStore:
    def __init__(self, data_root=None):
        self.data_root = Path(data_root).resolve() if data_root is not None else None
        self.root = self.data_root / ".workbench" if self.data_root is not None else None

    @property
    def writable(self):
        return self.root is not None

    def _index(self):
        if self.root is None:
            return {"schema_version": "workbench-profiles/v1", "heads": {"model": {}, "execution": {}}, "versions": {}, "commands": {}}
        _regular(self.root)
        path = self.root / "profiles.json"
        if not path.exists():
            return {"schema_version": "workbench-profiles/v1", "heads": {"model": {}, "execution": {}}, "versions": {}, "commands": {}}
        _regular(path)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if value["schema_version"] != "workbench-profiles/v1" or not all(isinstance(value[k], dict) for k in ("heads", "versions", "commands")):
                raise ValueError("Invalid configuration index")
            if any(not isinstance(value["heads"].get(kind), dict) for kind in ("model", "execution")):
                raise ValueError("Invalid configuration heads")
            return value
        except (ValueError, KeyError, OSError, TypeError) as error:
            raise FrameworkError("profile_store_corrupt", "The configuration index cannot be read") from error

    @contextmanager
    def _write_lock(self):
        if self.root is None:
            raise FrameworkError("no_data_root", "Configure an explicit data_root before saving workbench profiles")
        _regular(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        key = os.path.normcase(str(self.root))
        with _locks_guard:
            lock = _locks.setdefault(key, threading.Lock())
        with lock:
            path = self.root / ".profiles.lock"
            _regular(path)
            with path.open("a+b") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    handle.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read(self, version_id, kind, index=None):
        index = self._index() if index is None else index
        if not isinstance(version_id, str) or not VERSION_PATTERN.fullmatch(version_id) or index["versions"].get(version_id, {}).get("kind") != kind:
            raise FrameworkError("profile_not_found", "No stored profile has the requested version identity")
        path = self.root / ("model-profiles" if kind == "model" else "execution-profiles") / (version_id + ".json")
        _regular(path.parent)
        _regular(path)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            expected = ("mp-" if kind == "model" else "ep-") + digest({"kind": kind, "profile_id": value["profile_id"], "payload": value["payload"]})
            if (expected != version_id or value["version_id"] != version_id or value["kind"] != kind
                    or index["versions"][version_id].get("record_hash") != digest(value)):
                raise ValueError("Profile content differs from its hash")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise FrameworkError("profile_store_corrupt", "An immutable configuration version failed its content check") from error
        return value

    def _view(self, value, index):
        validation = (self.validate_model(value["payload"]) if value["kind"] == "model"
                      else self.validate_execution(value["payload"], _index=index))
        return {**copy.deepcopy(value), "current": index["heads"][value["kind"]].get(value["profile_id"]) == value["version_id"],
                "validation": validation}

    def list_models(self):
        return self._list("model")

    def list_executions(self):
        return self._list("execution")

    def _list(self, kind):
        index = self._index()
        return [self._view(self._read(identity, kind, index), index) for identity, item in index["versions"].items() if item["kind"] == kind]

    def validate_model(self, payload):
        return validate_model(payload)

    def _execution(self, payload, index):
        execution = ExecutionProfile.model_validate(payload)
        models = {}
        for role, selected in execution.roles.items():
            values = selected if isinstance(selected, list) else [selected]
            material = [self._read(identity, "model", index)["payload"] for identity in values]
            models[role] = material if isinstance(selected, list) else material[0]
        for identity in execution.experiment_model_profiles:
            self._read(identity, "model", index)
        return execution, models

    def validate_execution(self, payload, purpose="policy", *, _index=None):
        errors = _secret_fields(payload)
        index = self._index() if _index is None else _index
        requirements = {
            "policy": ("author_reasoning", "fast_extract"),
            "tree_pipeline": ("fast_extract", "author_reasoning", REVIEW_PANEL_ROLE),
            "review": (REVIEW_PANEL_ROLE,),
            "review_idea": (REVIEW_PANEL_ROLE,),
            "review_method": (REVIEW_PANEL_ROLE,),
            "review_proposal": (REVIEW_PANEL_ROLE,),
            "review_experiment_plan": (REVIEW_PANEL_ROLE,),
            "review_legacy": (REVIEW_PANEL_ROLE, "arbiter"),
            "experiment": (),
            "implementation": ("author_reasoning", "fast_extract"),
            "implementation_verifier": ("fast_extract",),
            "preparation": ("author_reasoning", "fast_extract"),
            "experiment_plan": ("author_reasoning",),
            "result_assessment": ("author_reasoning",),
            "study_synthesis": ("author_reasoning",),
        }
        if purpose not in requirements:
            errors.append(_error("invalid_profile_purpose", "purpose", "Select a supported execution purpose."))
        try:
            execution, models = self._execution(payload, index)
        except ValidationError as error:
            errors.extend(_validation_errors(error))
            execution, models = None, {}
        except FrameworkError as error:
            errors.append(_error(error.code, "roles", "Every selected role must reference an existing immutable model version."))
            execution, models = None, {}
        role_validation = {}
        for role, value in models.items():
            role_validation[role] = ([validate_model(item) for item in value] if isinstance(value, list) else validate_model(value))
        normalized_models = resolve_legacy_roles(models)
        normalized_validation = resolve_legacy_roles(role_validation)
        if execution and execution.experiment_model_profiles:
            role_validation["experiment_model_profiles"] = [validate_model(self._read(identity, "model", index)["payload"])
                                                            for identity in execution.experiment_model_profiles]
            normalized_validation["experiment_model_profiles"] = role_validation["experiment_model_profiles"]
            requirements["experiment"] = ("experiment_model_profiles",)
            normalized_models["experiment_model_profiles"] = execution.experiment_model_profiles
        if execution and (execution.research_tree or execution.execution_profile):
            from .policy_worker import research_role_requirements
            requirements['policy'] = tuple(dict.fromkeys((*requirements['policy'], *research_role_requirements(execution.authorization_scope))))
        purposes = {}
        for name, required in requirements.items():
            missing = [role for role in required if role not in normalized_models] if not execution or execution.mode == "live" else []
            unready = []
            if execution and execution.mode == "live":
                for role in required:
                    checks = normalized_validation.get(role, [])
                    checks = checks if isinstance(checks, list) else [checks]
                    if any(not check["ready"] for check in checks):
                        unready.append(role)
                if name.startswith("review_"):
                    from ..research.policy import LEGACY_POLICY, LIGHT_POLICY, PLAN_POLICY, reviewer_count
                    stage = name.removeprefix("review_")
                    count = reviewer_count("proposal" if stage == "legacy" else stage,
                                           LEGACY_POLICY if stage == "legacy" else PLAN_POLICY if stage == "experiment_plan" else LIGHT_POLICY)
                    if len(normalized_models.get(REVIEW_PANEL_ROLE, [])) < count:
                        missing.append("reviewer_slots:" + str(count))
            plan_only = bool(execution and execution.authorization_scope == 'research_plan')
            forbidden = plan_only and name in {'experiment', 'implementation', 'implementation_verifier',
                                               'preparation', 'result_assessment', 'study_synthesis'}
            requires_three_slots = (
                execution is not None
                and execution.mode == "live"
                and (plan_only or execution.execution_profile in {"tree_research", "rsi_closed_loop"})
            )
            if requires_three_slots and name in {"policy", "tree_pipeline"} and len(normalized_models.get(REVIEW_PANEL_ROLE, [])) < 3:
                missing.append('reviewer_slots:3')
            purposes[name] = {"ready": not errors and not missing and not unready and not forbidden,
                              "missing_roles": missing, "unready_roles": unready,
                              **({'scope_error': 'research_plan_only'} if forbidden else {})}
        chosen = purposes.get(purpose, {"ready": False, "missing_roles": [], "unready_roles": []})
        return {"valid": not errors, **chosen, "errors": errors, "purposes": purposes,
                "roles": role_validation, "network_checked": False}

    def save_model(self, profile_id, payload, *, expected_version, idempotency_key):
        if not self.writable:
            raise FrameworkError("no_data_root", "Configure an explicit data_root before saving workbench profiles")
        validation = self.validate_model(payload)
        if not validation["valid"]:
            raise FrameworkError("invalid_profile", "Model profile validation failed: " + ", ".join(e["code"] for e in validation["errors"]))
        normalized = ModelProfile.model_validate(payload).model_dump(mode="json")
        if normalized["profile_id"] != profile_id:
            raise FrameworkError("profile_identity_mismatch", "Profile identity must match its typed payload")
        return self._save("model", profile_id, normalized, expected_version, idempotency_key)

    def save_execution(self, profile_id, payload, *, expected_version, idempotency_key):
        if not self.writable:
            raise FrameworkError("no_data_root", "Configure an explicit data_root before saving workbench profiles")
        validation = self.validate_execution(payload)
        if not validation["valid"]:
            raise FrameworkError("invalid_profile", "Execution profile validation failed: " + ", ".join(e["code"] for e in validation["errors"]))
        return self._save("execution", profile_id, ExecutionProfile.model_validate(payload).model_dump(mode="json"), expected_version, idempotency_key)

    def _save(self, kind, profile_id, payload, expected_version, key):
        if not isinstance(profile_id, str) or not profile_id.strip() or not isinstance(key, str) or not key:
            raise FrameworkError("invalid_profile", "A profile identity and idempotency key are required")
        request = {"kind": kind, "profile_id": profile_id, "payload": payload, "expected_version": expected_version}
        with self._write_lock():
            index = self._index()
            previous = index["commands"].get(key)
            if previous:
                if previous["request_hash"] != digest(request):
                    raise FrameworkError("idempotency_conflict", "The command key already belongs to another profile write")
                return self._view(self._read(previous["version_id"], kind, index), index)
            if index["heads"][kind].get(profile_id) != expected_version:
                raise FrameworkError("stale_snapshot", "The profile head changed; reload before saving")
            if kind == "execution":
                self._execution(payload, index)
            version_id = ("mp-" if kind == "model" else "ep-") + digest({"kind": kind, "profile_id": profile_id, "payload": payload})
            value = {"schema_version": "workbench-profile/v1", "kind": kind, "profile_id": profile_id,
                     "version_id": version_id, "payload": payload, "created_at": now()}
            directory = self.root / ("model-profiles" if kind == "model" else "execution-profiles")
            _regular(directory)
            path = directory / (version_id + ".json")
            _regular(path)
            if version_id in index["versions"]:
                value = self._read(version_id, kind, index)
            elif path.exists():
                try:
                    existing = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as error:
                    raise FrameworkError("profile_store_corrupt", "An existing immutable version cannot be read") from error
                if any(existing.get(field) != value[field] for field in ("kind", "profile_id", "version_id", "payload")):
                    raise FrameworkError("profile_store_corrupt", "A content-addressed profile cannot be overwritten")
                value = existing
            else:
                _publish(path, canonical(value).encode("utf-8"))
            index["versions"][version_id] = {"kind": kind, "profile_id": profile_id, "record_hash": digest(value)}
            self._read(version_id, kind, index)
            index["heads"][kind][profile_id] = version_id
            index["commands"][key] = {"request_hash": digest(request), "version_id": version_id}
            _publish(self.root / "profiles.json", canonical(index).encode("utf-8"), replace=True)
            return self._view(value, index)

    def resolve_execution(self, version_id, purpose="policy"):
        index = self._index()
        value = self._read(version_id, "execution", index)
        validation = self.validate_execution(value["payload"], purpose, _index=index)
        if validation.get('scope_error'):
            raise FrameworkError(validation['scope_error'], 'The research_plan profile does not authorize ' + purpose)
        if not validation["valid"] or not validation["ready"]:
            raise FrameworkError("profile_not_ready", "The selected execution purpose lacks ready roles: " +
                                 ", ".join([*validation["missing_roles"], *validation["unready_roles"]]))
        execution, models = self._execution(value["payload"], index)
        normalized = resolve_legacy_roles(models)
        resolved_roles: dict[str, Any] = {}
        # 1. Preserve explicit legacy roles when present (unless overridden by canonical keys)
        for key, entry in models.items():
            resolved_roles[key] = copy.deepcopy(entry)
        # 2. Canonical 4-tier keys (+ standby_review_panel) always take precedence
        for key, entry in normalized.items():
            resolved_roles[key] = copy.deepcopy(entry)
        # 3. Emit synchronized runtime/legacy aliases for TreePipelineEngine, ExperimentService, and bench/
        if "fast_extract" in normalized:
            for alias in ("fast_extract_model_config", "coverage_model_config"):
                if "fast_extract" in models or alias not in resolved_roles:
                    resolved_roles[alias] = copy.deepcopy(normalized["fast_extract"])
        if "author_reasoning" in normalized:
            for alias in ("author_model_config", "topic_model_config", "p2_model_config",
                          "p3_editor_model_config", "experiment_plan_model_config", "policy_model_config"):
                if "author_reasoning" in models or alias not in resolved_roles:
                    resolved_roles[alias] = copy.deepcopy(normalized["author_reasoning"])
        if REVIEW_PANEL_ROLE in normalized:
            if REVIEW_PANEL_ROLE in models or REVIEW_ROLE not in resolved_roles:
                resolved_roles[REVIEW_ROLE] = copy.deepcopy(normalized[REVIEW_PANEL_ROLE])
        if STANDBY_REVIEW_PANEL_ROLE in normalized:
            if STANDBY_REVIEW_PANEL_ROLE in models or STANDBY_REVIEW_ROLE not in resolved_roles:
                resolved_roles[STANDBY_REVIEW_ROLE] = copy.deepcopy(normalized[STANDBY_REVIEW_PANEL_ROLE])
        if "arbiter" in normalized:
            for alias in ("review_arbiter_model_config", "portfolio_review_model_config"):
                if "arbiter" in models or alias not in resolved_roles:
                    resolved_roles[alias] = copy.deepcopy(normalized["arbiter"])
        if execution.authorization_scope != TREE_PLAN_SCOPE:
            if "author_reasoning" in normalized:
                for alias in ("implementation_model_config", "result_assessment_model_config", "study_synthesis_model_config"):
                    if "author_reasoning" in models or alias not in resolved_roles:
                        resolved_roles[alias] = copy.deepcopy(normalized["author_reasoning"])
            if "fast_extract" in normalized:
                for alias in ("reference_analyst_model_config", "implementation_verifier_model_config"):
                    if "fast_extract" in models or alias not in resolved_roles:
                        resolved_roles[alias] = copy.deepcopy(normalized["fast_extract"])

        has_tree = bool(execution.research_tree or execution.execution_profile)
        resolved_execution_profile = (
            execution.execution_profile
            or (execution.research_tree or {}).get("execution_profile")
            or ("tree_research" if execution.research_tree else None)
        )
        from ..policy.runtime import freeze_runtime_config
        return freeze_runtime_config({"mode": execution.mode,
                                      "policy_protocol": TREE_V2_PROTOCOL if has_tree else "research/v1",
                                      **({"execution_profile": resolved_execution_profile} if resolved_execution_profile else {}),
                                      **resolved_roles,
                                      **execution.settings.model_dump(mode="json"),
                                      **({"evidence_search_policy": execution.evidence_search_policy,
                                          "require_supplementary_search": True} if execution.evidence_search_policy else {}),
                                      "resource_grants": list(execution.resource_grants),
                                      "experiment_model_profiles": {identity: self._read(identity, "model", index)["payload"]
                                                                    for identity in execution.experiment_model_profiles},
                                      **({"experiment_node_bindings": execution.experiment_node_bindings} if execution.experiment_node_bindings else {}),
                                      **({"experiment": execution.experiment} if execution.experiment else {}),
                                      **({"preparation": execution.preparation} if execution.preparation else {}),
                                      **({"research_tree": execution.research_tree} if execution.research_tree else {}),
                                      **({"idea_portfolio": execution.idea_portfolio} if execution.idea_portfolio else {}),
                                      **({"final_plan_review_required": execution.final_plan_review_required} if execution.final_plan_review_required is not None else {}),
                                      **({"plan_closeout_policy": execution.plan_closeout_policy} if execution.plan_closeout_policy else {}),
                                      **({"wire_fallback_policy": execution.wire_fallback_policy} if execution.wire_fallback_policy else {}),
                                      **({"output_adaptation_policy": execution.output_adaptation_policy} if execution.output_adaptation_policy else {}),
                                      **({"review_panel_resilience": execution.review_panel_resilience} if execution.review_panel_resilience else {}),
                                      **({"policy_guidance_version": execution.policy_guidance_version} if execution.policy_guidance_version else {}),
                                      **({"rubric_policy": execution.rubric_policy} if execution.rubric_policy else {}),
                                      **({"authorization_scope": execution.authorization_scope} if execution.authorization_scope else {}),
                                      **({"preparation_resources": list(execution.preparation_resources)} if execution.preparation_resources else {}),
                                      **({"preparation_sources": list(execution.preparation_sources)} if execution.preparation_sources else {}),
                                      "supplement_admission_mode": execution.mode,
                                      "resource_catalog_root": str(self.data_root),
                                      "execution_profile_version": version_id})

    def resolve_resources(self, version_id):
        """Resolve a saved resource selection without granting roles or money.

        Partial or unprobed resources may be supplied; the waiting task's exact
        requirements, rather than profile save, determine whether it can resume.
        """
        index = self._index()
        value = self._read(version_id, "execution", index)
        execution, _ = self._execution(value["payload"], index)
        return {"resource_grants": list(execution.resource_grants),
                "experiment_model_profiles": {identity: self._read(identity, "model", index)["payload"]
                                              for identity in execution.experiment_model_profiles},
                "preparation_resources": list(execution.preparation_resources),
                "preparation_sources": list(execution.preparation_sources),
                **({"experiment_node_bindings": execution.experiment_node_bindings} if execution.experiment_node_bindings else {}),
                **({"experiment": execution.experiment} if execution.experiment else {})}
