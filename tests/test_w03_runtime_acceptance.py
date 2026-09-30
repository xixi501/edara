"""Offline acceptance for the real live-port assembly boundary."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json

from edara.agent import runtime
from edara.agent.campaign_budget import campaign_policy
from edara.agent.research_context import NativeResearchContext
from edara.agent.research_evidence_skills import SEARCH_CAPABILITY
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.runtime_config import template
from edara.agent.runtime_registration import CODECS, VALIDATORS
from edara.agent.store_v2 import AgentStateStoreV2
from edara.llm.client import LLMClient
from edara.stage1_docling import DOCLING_REQUESTED_VERSION, PARSER_RESOURCE_FILES
from test_agent_campaign_budget import campaign


def _configured_runtime(tmp_path):
    binding = dict(campaign(tmp_path / "campaign"), bucket="research")
    config = template("evidence-prefix")
    config["campaign"] = binding
    config["billing_policy"] = campaign_policy(
        json.loads((tmp_path / "campaign" / "campaign.json").read_bytes()),
        "research",
    )
    config["hard_budget"]["max_cost_microusd"] = config["billing_policy"]["max_cost_microusd"]
    config["memory"]["mode"] = "lexical_baseline"

    resources = tmp_path / "parser"
    resources.mkdir()
    config["parser"]["artifacts_path"] = str(resources)
    entries = []
    for name in PARSER_RESOURCE_FILES:
        path = resources / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic unused parser resource")
        entries.append({
            "path": name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    manifest = resources / "resource-manifest.json"
    manifest.write_text(
        json.dumps({
            "docling_version": DOCLING_REQUESTED_VERSION,
            "files": entries,
        }),
        encoding="utf-8",
    )
    config["parser"]["resource_manifest_sha256"] = hashlib.sha256(
        manifest.read_bytes()
    ).hexdigest()
    return config


def test_live_ports_share_cache_root_and_isolate_provider_health(tmp_path, monkeypatch):
    config = _configured_runtime(tmp_path)
    original_version = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: "2.113.0" if name == "docling" else original_version(name),
    )
    monkeypatch.setattr(
        LLMClient,
        "_require_api_key",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Offline assembly must not read credentials.")
        ),
    )

    context = NativeResearchContext(
        encoder=None,
        chunk_spans=lambda text: [(0, len(text))],
        mode="lexical_baseline",
    )
    ledger = None
    try:
        with AgentStateStoreV2.create(
            tmp_path / "run",
            codecs=CODECS,
            validators=VALIDATORS,
            source_manifest={"fixture": "w03-runtime"},
        ) as store:
            workspace = ResearchWorkspaceV2(store, input_refs=[])
            registry, policy, _models, _network = runtime.build_live_ports(
                store, workspace, config, context
            )
            ledger = getattr(policy.transport, "ledger", None)
            assert runtime.skill_specs(config) == [s.skill_spec for _, s in sorted(registry._skills.items())]
            adapter = registry.resolve(SEARCH_CAPABILITY).search_port.adapter

            assert adapter.network_cache.root == adapter.literature_index.path.parent
            assert adapter._health_journal.path.parent == adapter.network_cache.root

            adapter._mark_provider_degraded(
                "arxiv",
                category="timeout",
                operation="fulltext",
                quarantine=True,
            )
            assert adapter.provider_availability(
                "arxiv", operation="fulltext"
            ) == "quarantined"
            assert adapter.provider_availability(
                "arxiv", operation="search"
            ) == "healthy"

            snapshot = adapter.provider_health_snapshot()
            assert any(
                row["operation"] == "fulltext" and row["state"] == "quarantined"
                for row in snapshot["providers"].values()
            )
            assert not any(
                row["operation"] == "search"
                for row in snapshot["providers"].values()
            )
    finally:
        if LLMClient._budget_ledger is ledger:
            LLMClient.clear_budget()
        if ledger is not None:
            ledger.close()
        context.close()
