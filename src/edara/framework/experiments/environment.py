"""Lock wheels for an isolated, offline install; never install into the host."""
import base64
import json
import re
from pathlib import PurePosixPath
from packaging.utils import canonicalize_name, parse_wheel_filename

from ..domain.contracts import FrameworkError
from ..execution.context import require_job
from ..execution.service import RuntimeService
from .resources import ResourceService
from . import store


class EnvironmentService:
    def __init__(self, conn, root):
        self.conn, self.root = conn, root

    def prepare(self, job_id, request):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        store.initialize(self.conn)
        context = require_job(self.conn, job_id)
        from .bindings import effective_config
        config = effective_config(self.conn, job_id=job_id).get("experiment", {})
        image = request.get("base_image_id")
        if image != config.get("image_id") or not re.fullmatch(r"sha256:[a-f0-9]{64}", image or ""):
            raise FrameworkError("environment_not_authorized", "Use the exact frozen local base image")
        limit = request.get("dependency_bytes_limit", 0)
        allowed = config.get("dependency_bytes_limit", 0)
        if type(limit) is not int or limit < 1 or limit > allowed:
            raise FrameworkError("environment_capacity_missing", "An explicit dependency tmpfs bound is required")
        resources = ResourceService(self.conn, self.root)
        wheels, locks, packages, size = [], [], set(), 0
        for item in request.get("wheels", []):
            filename = item["filename"]
            if PurePosixPath(filename).name != filename or "\\" in filename:
                raise FrameworkError("unsafe_path", "Wheel names cannot contain directories")
            try:
                package, version, _, _ = parse_wheel_filename(filename)
            except ValueError as error:
                raise FrameworkError("environment_wheel_invalid", str(error)) from error
            if package in packages:
                raise FrameworkError("environment_lock_conflict", "Each package needs exactly one pinned wheel")
            packages.add(package)
            raw = resources.read(item["resource_id"], "executor")
            metadata = resources.get(item["resource_id"])
            size += len(raw)
            if size > limit:
                raise FrameworkError("environment_capacity_exceeded", "Pinned dependency inputs exceed their bound")
            wheels.append({"resource_id": item["resource_id"], "filename": filename, "sha256": metadata["sha256"]})
            locks.append(f"{canonicalize_name(package)}=={version} --hash=sha256:{metadata['sha256']}")
        payload = {"base_image_id": image, "wheels": sorted(wheels, key=lambda i: i["filename"]),
                   "requirements": "\n".join(sorted(locks)), "dependency_bytes_limit": limit,
                   "prepared": True, "installation_verified": False,
                   "note": "The isolated runner must still prove installation and smoke success."}
        with store.transaction(self.conn):
            result = store.public(store.put(self.conn, "environments", "", job_id, payload))
        return result

    def prepare_recipe(self, job_id, recipe, *, backend):
        """Build and verify a selected environment; recipe text is never host code."""
        from .acquisition import preparation_policy, archive_files
        from .backend import safe_relative
        from .effects import EffectService
        policy, context = preparation_policy(self.conn, job_id)
        if backend is None:
            raise FrameworkError("experiment_backend_required", "Environment preparation needs the selected local or SSH backend")
        store.initialize(self.conn)
        resources = ResourceService(self.conn, self.root)
        materials, references = {}, []
        for item in recipe.get("materials", []):
            resource = resources.get(item["resource_id"])
            raw = resources.read(item["resource_id"], "executor")
            prefix = str(safe_relative(item["path"]))
            if item.get("extract", False):
                files = archive_files(raw, max_bytes=policy.max_storage_bytes, max_entries=policy.max_archive_entries)
                if item.get("strip_root", False):
                    roots = {path.split('/')[0] for path in files}
                    if len(roots) != 1 or not all('/' in path for path in files):
                        raise FrameworkError("resource_archive_invalid", "Cannot strip an ambiguous archive root")
                    files = {name.split('/', 1)[1]: value for name, value in files.items()}
                values = {prefix + '/' + str(safe_relative(name)): value for name, value in files.items()}
            else:
                values = {prefix: raw}
            for name, value in values.items():
                if name in materials:
                    raise FrameworkError("environment_material_conflict", "Two resources write the same build input")
                materials[name] = value
            references.append({"resource_id": resource["resource_id"], "sha256": resource["sha256"],
                               "path": prefix, "extract": bool(item.get("extract", False))})
        if sum(map(len, materials.values())) > policy.max_storage_bytes:
            raise FrameworkError("resource_capacity_exceeded", "Expanded build materials exceed authorized storage")
        files = dict(recipe.get("files", {}))
        for name, text in files.items():
            safe_relative(name)
            if not isinstance(text, str) or name in materials:
                raise FrameworkError("environment_material_conflict", "Build files require distinct text paths")
        image = backend.prepare_image(job_id, recipe["image_reference"], max_bytes=policy.max_item_bytes)
        effects = EffectService(self.conn)
        image_receipt = effects.receipt(image["effect_id"], job_id=job_id,
            request={"image_ref": recipe["image_reference"], "max_bytes": policy.max_item_bytes})
        if image_receipt["result"].get("status") != "succeeded" or not image.get("image_id"):
            raise FrameworkError("environment_pending", "Base image has no verified preparation receipt")
        frozen = {"base_image_id": image["image_id"], "files": files, "commands": recipe.get("commands", []),
                  "imports": recipe.get("imports", []), "gpu_devices": recipe.get("gpu_devices", []),
                  "input_binding": store.digest([references, files, recipe]),
                  "limits": recipe.get("limits", {}), "expected_files": recipe.get("expected_files", [])}
        # A completed build is reused by its exact backend operation. Storing
        # an environment manifest is publication and still checks current control.
        result = backend.build_environment(job_id, frozen, {k: base64.b64encode(v).decode() for k, v in materials.items()})
        proof = effects.receipt(result["effect_id"], job_id=job_id, request={"recipe": frozen})
        if (proof["result"] != result or result.get("status") != "succeeded" or not result.get("installation_verified")
                or result.get("input_binding") != frozen["input_binding"]):
            raise FrameworkError("environment_build_failed", "Environment build/import/synthetic validation has not succeeded")
        payload = {"recipe": recipe, "recipe_sha256": store.digest(recipe), "material_bindings": references,
                   "base_image_receipt": image_receipt, "build_receipt": proof,
                   "verification_effect_ids": [image["effect_id"], result["effect_id"]],
                   "image_id": result["image_id"], "environment_id": result["environment_id"],
                   "prepared": True, "installation_verified": True, "scientific_validity": "not_assessed"}
        with store.transaction(self.conn):
            require_job(self.conn, job_id, publish=True)
            for reference in references:
                resources.read(reference["resource_id"], "executor")
            return store.public(store.put(self.conn, "environments", recipe.get("plan_version_id") or "", job_id, payload))

    def materialize(self, environment_id):
        value = store.get(self.conn, environment_id)
        if value is None or "wheels" not in value:
            raise FrameworkError("environment_manifest_missing", environment_id)
        resources = ResourceService(self.conn, self.root)
        return {"requirements": value["requirements"], "size_bytes": value["dependency_bytes_limit"],
                "wheels": {w["filename"]: base64.b64encode(resources.read(w["resource_id"], "executor")).decode()
                           for w in value["wheels"]}}
