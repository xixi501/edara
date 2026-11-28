# 变更记录（CHANGELOG）

本文记录 E-DARA 架构成型过程中的关键里程碑与协议演进。详细的提交级历史记录可通过 `git log` 查看。

## 2026-11-28：v2.2 探索性预实验闭环、三席位盲审再平衡、分层主验证与无损提速

- **两阶段内嵌式预实验门控与分层主验证（`P400-X7`）**：`experiments/models.py` 新增可选 `PilotProbeSpec`（VoI 论证、`pilot_split_id` 硬隔离、`<=20%` 算力占比与定量 Go/Pivot/Kill 阈值）与 `ExperimentTiersSpec`（`Core Decisive Test` + 条件触发 `Optional Extended Ablations`）；`research/preflight.py` 升级至 `preflight-audit/v3` 实施非替代性、三段算力账本与行内引用校验；`experiments/downstream_handoff.py` 导出 `execution_phases` 并支持 `execution_phase="pilot_probe"` Go/Pivot/Kill 回流与 8 步自动分叉唤醒。
- **三席位角色化盲审与行内引用落地（`P400-X8`）**：新增 `stage-rubrics/v11`（`v1..v10` 零漂移保留）与 `review-panel-roles/v1`，为 3 席异构跨家族盲审绑定 SHA-256 冻结的 `novelty_advocate`、`rigor_falsifiability`、`feasibility_pilot_auditor` 角色透镜与对称仲裁原则；`policy/tree_engine.py:_authoring_grounding_context` 联表 `papers`/`scout_hits` 注入 `paper_directory` 与 `citation_label`，并在 `ui/human_dossier.py` 渲染预实验门控、Core/Extended 实验臂与三段算力账本。
- **常驻多槽温热 Docling 解析池（`P400-X9`）**：`p1a/docling_child.py` 与 `p1a/parser.py` 新增 `--worker` 常驻 JSONL 协议与有界多槽复用池（`p1a/ingest.py` 默认 3 槽，`EDARA_PARSER_SLOTS` 可配），消除每篇冷启动与单槽串行排队，保持 `ParserIdentity`、SHA-256 离线清单与缓存语义完全不变。

## 2026-11-27：v2.1 Stage 0 实弹稳定性、预算重标定与 VCR 回放（D0.1–D0.6）

- **Stage 2/3 实弹接线与 32 表新颖性闭环（D0.1）**：`policy/runtime.py:build_tree_engine` 显式构造并注入 `model_config`（`fast_extract`）、`parser_config`（Docling 配置）与 `AdmissionRunner`，贯通 `_run_stage_1_and_2` 与 `_default_stage_3:arun_targeted_novelty_search`（透传 `verifier_client`/`extractor_family`，绑定 `branch["lineage_id"]`，写入 `score_metrics["novelty_verified"]` 供 `experiments/downstream_handoff.py` 读取）；`policy/unified_evidence.py` 对 `model_config_required`/`parser_config_required` 等致命预检立即向上抛出，并修复 `len(selected) >= 1` 单篇异步准入工作线程调度；`research/design_oversight.py:novelty_search_count` 迁移至 32 表正式事实源（`scout_queries`/`jobs`/`events`）。
- **异构学术检索与下载加固（D0.2）**：统一 `DEFAULT_SEARCH_SOURCES = ("arxiv", "openalex", "crossref", "semantic_scholar")`；`OpenAlexClient`/`CrossrefClient` 支持 `mailto` Polite Pool；`SemanticScholarClient` 补齐 `citationCount,openAccessPdf`、`/paper/batch` 与 `x-api-key` 主机隔离；`MultiSearchClient.clone()` 共享单连接 `ArxivSearchClient` `>= 3.0s` 串行锁与线程/协程安全 `disabled_sources`（`Retry-After > 600s` 熔断，短时走 `Retry-After` + Full Jitter）；`_MetadataClient._parse` 单条故障隔离；新增 `arXiv:` ID 级联路由、`download_pdf` `gzip`/`deflate` + OA 落地页提取及 `scout/boundary.py` 年份边界修复。
- **异步有界修复与跨厂商 Schema 消毒（D0.3）**：新增 `acomplete_validated`（`execution/correction.py`，输出 `ValidationError.diagnostics`）并接入 `TreePipelineEngine._invoke_author_json`、`ideation.py`、`entailment.py`、`reviews.py`；完善 `ExperimentPlan.coherent()` 多错误聚合；移除 `_default_stage_4/5/5b` 硬编码占位默认值并在 Stage 3/4/5 前置 `validate_preflight_v2`；`execution/output_wire.py:sanitize_wire_schema` 剥离 12 个跨厂商不兼容关键词并对齐 QuickSetup `json_schema` 默认；新增 `finish_reason == "length"` 有界单次缩减上下文/升配 `max_tokens` 重跑。
- **跨家族盲审锁定、`panel-resilience/v1` 二分与 `BadScientist` 硬闸门（D0.4）**：`TreePipelineEngine` 全阶段锁定 `LEGACY_POLICY`（3 席跨家族 + `arbiter`，拒绝 `PLAN_POLICY`/空评审池/`_pick_verifier` 自审）；移除 `dashscope_hybrid` `-ind`/`-rev2` 伪家族后缀；`reviews.py` 精确区分确定性 `401/403`/`output_contract_blocked`/确认未计费 `operation_not_processed`（允许 `standby_failover`/2-of-3 降级）与真超时 `ReadTimeout`/`ReadError`（`status="unknown"` 冻结隔离）；`_apply_substance_before_style_gate` 新增 `BadScientist` 关切-结论一致性检查。
- **Level 1 VCR 回放与 `linear_fast` 预算重标定（D0.5–D0.6）**：新增离线 `tests/framework/test_stage0_vcr_replay.py`（基于 `httpx.MockTransport` 覆盖全部 ①–⑤ 场景及未打补丁 `build_tree_engine(mode="live")` 端到端）；将 `LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS` 上调至 `64`、`LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS` 上调至 `6`（全流程硬顶 `70`，典型 `28–36` 次调用，取代早期 `PLAN_POLICY` `24–29` / `44–48` 基线），同步闭集 13 篇文档与 `feature-registry-v1.json`。

## 2026-11-26：v2.1 架构收敛与重塑（Phases 0–4）

- **Phase 0（只读防线与自包含夹具）**：新增 `storage/readonly.py`（`open_readonly_sqlite` `?mode=ro` + `PRAGMA query_only=ON`、`is_readonly_workspace` 及 `Database(..., readonly=True)` 写保护）；人类译文缓存从 `<workspace>/deliveries/` 重定向至可写 `translation_cache/`；测试夹具全面脱敏自包含。
- **Phase 1（热路径 CPU 止血与异步并发底座）**：`OperationService` 引入写时收据校验（`verified_receipt_sha256`）消除 $O(N^2)$ 历史回放；进程内 `StateProjectionCache` 取代全局失效 `deepcopy`；`DoclingParser.parse` 实现 Cache-First；`ProviderRegistry` 启用 HTTP/2 连接池；`AsyncMultiSearchClient` + 自适应 arXiv 查询落地；`reviews.py` `run_bundle`/`arun_bundle` 采用 WAL 三段式 3 席异步并发；`SharedCapacity` 接入 `AsyncAccountLimiter`。
- **Phase 2（`TreePipelineEngine`、Schema 压平、控税删减与科学/认识论门禁）**：
  - 压平 `author_contract.py`、`candidate_comparison.py`、`experiments/models.py` 等复杂 Schema，收敛 `execution/correction.py` 为至多 1 次有界修复，新增 `providers/resilience.py`（`EndpointCircuitBreaker` + `invoke_with_resilience`），整块移除 `PolicyLoop`、`Offers`、`policy_audit` 与 7 个冗余恢复模块；
  - 上线 `TreePipelineEngine`（`policy/tree_engine.py`, `tree-pipeline/v2`）与 `policy/tree_store.py` 3 张树表，支持 `linear_fast`（`1/0/0`）/ `tree_research`（`6/2/2`）/ `rsi_closed_loop`（`6/2/2` 或高预算 `10/3/2`）三档配置、`fork`-only 检查点 DAG、Stage 0–2 `evidence_bundle_sha256` 零成本复用、4 维硬熔断、DGM/LATS 选择、ShinkaEvolve 2-Stage 新颖性拒绝采样、`<=16KB` `WorldStateSummary`，以及 `RuntimeService` 30s 心跳、`draining_backtrack`、`waiting_*` 租约释放、`reconcile()`、`superseded_by_upstream`；
  - 上线 Stage 0–6 门禁：`unified-evidence/v1`、RCS 重排、跨家族 `EntailmentVerifier`、`ContraCrow` + 并发发散 Ideation + `Proximity` + 随机翻转 Pairwise Elo + `Evolution`、`preflight-audit/v2`、`domain/epistemic.py` 三标签硬隔离、`degraded_after_exhaustion` 三态修复、`outcome_disposition` 一等阴性通道、全阶段 `require_cross_family=True` 与 `dataset_split_id` 防泄漏。
- **Phase 3（32 表存储收敛、RSI `/v2` 闭环与 `LegacyReadOnlyAdapter`）**：
  - 新建 `research.db` 收敛至 **32 张物理核心表**（含 **36 个不可变触发器**），迁移全部直查旧表 SQL，删除 `p1b..p4b/flow/` 与退役模块；
  - 上线 `edara.downstream-experiment-handoff/v2` 与 `edara.downstream-result-feedback/v2`（Tier A 宿主签章 `metrics_manifest.json` + `domain/numeric_lock.py` `Decimal` 锁 vs Tier B `[UNVERIFIED_EXTERNAL_FEEDBACK]` 隔离确认 + 8 步自动唤醒）；
  - 上线 `LegacyReadOnlyAdapter` 零写入兼容 `core_v2`、`r1_policy_v1`（含 `v21..v25`）与 `legacy_p3` 历史库，拦截写路由返回 `409 Conflict`。
- **Phase 4（Workbench UI 收敛、4 层能力路由与闭集文档/工具清理）**：
  - `ui/profiles.py` 收敛为 `fast_extract` / `author_reasoning` / `review_panel` / `arbiter` 4 层路由（保留 `resolve_legacy_roles()`），Quickstart 直连 `TreePipelineEngine` 并支持 `execution_profile` 选择；
  - 前端收敛为 `reader` / `process` / `batches` / `resources` 4 主路由（退役 `AUDIT_PAGES`），在 `process` 新增 **Branch Lineage Graph** 与 Tier B 触发器确认接口（`POST /api/runs/{run_id}/reopen-triggers/{trigger_id}/confirm`），在 `human_dossier.py` / `reader` 新增 **Epistemic Breakdown Bar** 与 `outcome_disposition`/新颖性徽章；
  - 更新 `docs/docset.json` 闭集 13 篇文档与 `evaluation/manifests/feature-registry-v1.json`，清理 `pyproject.toml` 6 个失效控制台入口与 `tools/` 4 个废弃脚本。

---

## 2026-11-22：极速交互式研究工作台、闭环交付稳健性与下游实验解耦联调（v1 历史）

- **交互式研究工作台重构（`edara-ui`）**：支持无参数启动默认 `./workspaces`；新增 SQLite 文件头与 WAL/SHM 零查询指纹缓存、GZip 压缩、前端 Stale-While-Revalidate 瞬时切页与 `/api/events/{run_id}` SSE 实时流；新增一键模型通道预设装配、一键开题启动向导与 **成果阅读器（Reader View）**。
- **`ExperimentPlan` 闭环稳定性修复**：对齐 Reviewer `source:*` 检查项引用域与 `plan_completion` 覆盖预占识别；支持可配置单账号并发上限 `default_account_capacity`。
- **下游实验系统解耦联调契约初版（`experiments/downstream_handoff.py`）**：上线 `/v1` 导出与回传原型（现已升级为 `/v2` Tier A/B 契约）。

## 2026-11-15：KV 前缀对齐、全局语料对比与仓库收敛（v1 历史）

- **Policy 上下文压缩与 KV 前缀缓存优化（`policy-selection-packet/v7` / `bounded-decision/v2`）**：引入静态/半静态前缀排序（相关决策循环与 `selection_packet.py` 已在 v2.1 Phase 2 随 `PolicyLoop` 退役，由 `WorldStateSummary` 替代）。
- **Comparator 全局语料可见性**：在 `research/candidate_comparison.py` 注入当前轮次已准入但未被候选直接引用的 `corpus_evidence`。
- **首条完整闭环交付记录（r40）**：公开课题 `ib-f86a56859279460a3c012c51` 在 62 步运行中达成 `plan_delivered`（结算 `$0.885508`）。

## 2026-11-12 – 2026-11-14：多维度闭环定型（v1 历史）

- **`stage-rubrics/v9`、`research-design/v3` 与 `design-repair-routing/v4`**：建立锁核心 Gate、允许非核心 `carried_limits` 继承的分阶段评判规范与返修路由机制。
- **`startup-contract/v2` 与 `minimal-scope-audit/v2`**：解耦开题范围与实现机制。
- **`candidate-comparison/v2`**：上线自适应候选比较模式。

## 2026-11-05 – 2026-11-11：恢复韧性、Idea Portfolio 与预算账本完善（v1 历史）

- 引入 `idea-portfolio/v1`、确定性 JSON 闭合符恢复（已在 v2.1 Phase 2 退役并收敛至 `execution/output_contract.py` 与 `execution/correction.py`）、`control-cost/v1` 及 `outcome_unknown` 隔离。

## 2026-10-13 – 2026-11-04：五层框架重构与核心基准集成（v1 历史）

- 完成由早期单一脚本向模块化框架的结构迁移（旧版迁移快照归档于 Git 标签 `archive/pre-legacy-retirement-20261020`），上线 `aiib` 与 `ideabench` 适配器及本地 FastAPI Workbench UI。
