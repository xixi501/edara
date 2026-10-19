"""First-run native control preview with no model invocation or admission."""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import tempfile

from langchain_core.messages import messages_to_dict
from edara.framework.domain.live import LiveRunConfig
from edara.framework.literature.parser import DoclingParser
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.blobs import canonical
from edara.framework.storage.live_binding import select_profile
from edara.framework.storage.live_repository import create_live_run
from edara.framework.storage.user_materials import prepare_user_materials
from edara.framework.storage.workspace import Workspace


class PreviewReady(Exception):
    pass


async def preview_policy(repo, config):
    class PreviewCalls(AsyncCalls):
        async def invoke(self, operation_id, task, messages, tools, send, quote=None, **options):
            purpose, profile = select_profile(config, task, options.get("model_identity"))
            if profile.capacity_policy == "max_available/v1":
                prepared = self.ledger.preview_capacity(operation_id, task, messages, tools, profile,
                                                       parameters=options.get("parameters"))
            else:
                from edara.framework.providers.live import prepare_call
                prepared = prepare_call(profile, messages, tools, output_limit=options.get("output_limit"),
                                        parameters=options.get("parameters"))
                if prepared.quote.cost_bound_microusd > config.generation_limit_microusd:
                    raise RuntimeError("Initial fixed-output request exceeds the generation budget")
            self.result = {"purpose": purpose, "task": task.model_dump(mode="json"),
                "messages": messages_to_dict(messages), "tools": tools,
                "prepared_call": prepared.model_dump(mode="json")}
            raise PreviewReady()
    calls = PreviewCalls(repo)
    async def hook(*_):
        pass
    try:
        await control_graph(repo, calls, None, hook).ainvoke({"round_index": 0})
    except PreviewReady:
        assert calls.rows() == []
        return calls.result
    raise RuntimeError("Native initial control did not produce a preview request")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "parser-config", "papers-manifest", "parser-cache", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    config = LiveRunConfig.model_validate_json(args.config.read_bytes())
    assert config.scientific_validation and config.scientific_validation.mode == "independent_research"
    parser_config = json.loads(args.parser_config.read_bytes())
    with tempfile.TemporaryDirectory(prefix="initial-wire-preview-", dir=args.output.parent) as scratch:
        workspace = Workspace.create(Path(scratch) / "workspace", mode="live")
        repo = create_live_run(workspace, "isolated-initial-preview", config, parser_config)
        pdf_parser = DoclingParser(**parser_config, workspace=args.parser_cache, workspace_lock=workspace.root)
        materials = prepare_user_materials(repo, args.papers_manifest, pdf_parser)
        if materials["status"] != "ready":
            raise RuntimeError("Fresh source parsing is not ready: " + json.dumps(materials, ensure_ascii=False))
        request = asyncio.run(preview_policy(repo, config))
        args.output.write_bytes(canonical(request))
        prepared = request["prepared_call"]
        print(json.dumps({"status": "ready", "sends": 0, "operations": 0,
            "isolated_preview_run_created": True, "preview_state_imported_at_start": False,
            "fresh_parser_documents": len(materials["items"]),
            "results": [{"purpose": request["purpose"], "output_limit": prepared["output_limit"],
                "input_bound": prepared["input_bound"], "request_fingerprint": prepared["request_fingerprint"],
                "wire_sha256": hashlib.sha256(base64.b64decode(prepared["wire_base64"])).hexdigest(),
                "quote_microusd": prepared["quote"]["cost_bound_microusd"], "sends": 0, "status": "ready"}],
            "missing": [], "boundary": "Native initial control in disposable empty preview workspace; no old request or scientific result used. Startup revalidates its own exact wire and budget."}))


if __name__ == "__main__":
    main()
