# E-DARA 系统架构规范（Architecture Specification, v2.1）

E-DARA 是一个以**不可变证据链、跨家族视角隔离独立评审、有界检查点树编排与 32 表可审计账本**为核心的科研设计智能体框架。系统采用 **Option C：有界检查点树 + 作用域受限重开 + 三配置执行（`TreePipelineEngine`, `tree-pipeline/v2`）**，将“课题定义、证据准入、构思与预检、独立审查、树形编排与实验交付”彻底解耦。

---

## 1. 四大核心不变量（System Invariants）

1. **角色与视角严格分离（Separation of Powers）**：
   生成作者（Author）、对抗构思与排序器（ContraCrow / Proximity / Pairwise Elo）、独立审稿人与仲裁员（Reviewer / Arbiter）以及确定性调度引擎（`TreePipelineEngine`）各自拥有受控视野。作者不能自评晋升，排序/比较器仅提供优先级参考，调度由确定性检查点状态机驱动（已永久移除每步 LLM `PolicyLoop` / `Offers` / `policy_audit` 控制循环），唯有 `research` 层的独立 Review 具备授予阶段科学资格（`eligible`）的权限。
2. **不可变版本谱系与 `fork`-Only 树形账本（Immutable Lineage & 32-Table Budget）**：
   新建 `research.db` 严格收敛至 **32 张物理核心表** 并受 **36 个 `BEFORE UPDATE` / `BEFORE DELETE` `RAISE(ABORT, ...)` 不可变触发器** 保护。所有 `Idea → Method → Proposal → Experiment Plan` 版本、评审选票、原始模型响应、微美元费用、树分支（`research_tree_branches`）、检查点（`research_tree_checkpoints`）与重开触发器（`reopen_triggers`）一旦写入即不可覆盖。任何跨阶段回溯必须通过非破坏性 `fork` 创建新分支，严禁 DBOS 式原地 `rewind`。
3. **证据先准入、蕴含校验与认识论分层（Admission, Entailment & Epistemic Separation）**：
   外部检索命中须经时间截止与目标防泄漏过滤，经 `unified-evidence/v1` + RCS 混合重排 + 跨家族 `EntailmentVerifier` 核验后生成 `evidence_id`。`domain/epistemic.py` 强制三标签隔离（`[OBSERVED_DATA]`、`[CITED_LITERATURE]`、`[INTERPRETATION]`），在 `idea..experiment_plan` 及重开草案中硬禁 `[OBSERVED_DATA]`；真实阴性/零效应结果通过 `outcome_disposition` 一等通道记录，严禁 `degraded_after_exhaustion` 静默放行。
4. **不确定调用与 RSI 双轨信任边界（Safe Unknown & Dual-Tier Attestation）**：
   所有外部调用遵循写时一次性收据校验（`verified_receipt_sha256`）与预占冻结；网络未知状态 `outcome_unknown` 仅隔离所属分支与未结算资金而不连坐兄弟分支，严禁盲目自动重发。下游实验反馈（`downstream-result-feedback/v2`）严格区分 **Tier A（宿主不可写签章 `metrics_manifest.json` + `Decimal` 数值锁 → `empirically_validated=True`）** 与 **Tier B（未签章指标 → 隔离为 `[UNVERIFIED_EXTERNAL_FEEDBACK]`，须经人工确认收据方可重开）**。

---

## 2. 五层闭环数据流（`tree-pipeline/v2`）

```mermaid
flowchart LR
    subgraph L1["L1 开题与范围约束 (topic/)"]
        TC["TopicContract<br/>startup-contract/v2"]
        SA["独立范围审计<br/>minimal-scope-audit/v2"]
        TC --- SA
    end

    subgraph L2["L2 文献获取、重排与蕴含核验 (scout/, p1a/, policy/)"]
        SC["AsyncMultiSearchClient + 防泄漏边界<br/>RCS 混合重排"]
        AD["Cache-First Docling + EntailmentVerifier<br/>unified-evidence/v1 (evidence_bundle_sha256)"]
        SC --> AD
    end

    subgraph L3["L3 构思演进、预检与防泄漏门禁 (research/, domain/, experiments/)"]
        ID["ContraCrow + 并发发散 Ideation<br/>Proximity + 随机翻转 Pairwise Elo + Evolution"]
        PF["preflight-audit/v2 + epistemic 3-Tag<br/>dataset_split_id + novelty_grounding_status"]
        ID --> PF
    end

    subgraph L4["L4 跨家族独立评审与归因路由 (design/, research/)"]
        PKT["ReviewPacket 视野投影 + Substance-before-Style"]
        PNL["全阶段 require_cross_family=True<br/>3-Seat 异步并发 (WAL 3-Phase) + Arbiter"]
        RT["4 级确定性 failure_attribution + repair_routing"]
        PKT --> PNL --> RT
    end

    subgraph L5["L5 树引擎、32 表账本、4 路由工作台与 RSI 闭环"]
        TE["TreePipelineEngine (linear_fast / tree_research / rsi_closed_loop)<br/>RuntimeService (30s 心跳 / draining / reconcile)"]
        ST["32 表 SQLite + 36 触发器<br/>storage/readonly.py + LegacyReadOnlyAdapter"]
        UI["4-Tier profiles.py + 4-Route Workbench UI<br/>Branch Lineage Graph + Epistemic Breakdown Bar"]
        DH["downstream-handoff/v2 & feedback/v2<br/>Tier A Decimal 锁 / Tier B 隔离确认"]
        TE --- ST --- UI --- DH
    end

    L1 --> L2 --> L3 --> L4 --> L5
    RT -- "fork-only 检查点回溯 (Stage 0-2 零重复检索)" --> L3
    DH -- "8 步 wakeup / 确认 reopen_triggers" --> L3
```

---

## 3. 分层模块与协议详解

### L1：开题与范围约束（`edara.framework.topic`）
- **`startup-contract/v2`（`topic/models.py`, `topic/planner.py`）**：将课题拆解为机制中立的 `problem_scope`、`problem_questions`、`validation_requirements` 与 `optional_extensions`。
- **`minimal-scope-audit/v2`（`topic/scope_audit.py`）**：独立审计可证伪性与泛化校验义务，通过后冻结为不可变 `TopicContract`。

### L2：证据获取、解析与语义蕴含核验（`edara.framework.scout`, `p1a`, `policy`）
- **异步多源检索与边界过滤（`scout/sources.py`, `scout/boundary.py`, `scout/query.py`, `scout/models.py`）**：`AsyncMultiSearchClient` 统一基于 `DEFAULT_SEARCH_SOURCES = ("arxiv", "openalex", "crossref", "semantic_scholar")` 并发调度（含 `OpenAlexClient` / `CrossrefClient` 的 `mailto` Polite Pool、`SemanticScholarClient` 的 `citationCount,openAccessPdf` + `/paper/batch` + `x-api-key` 严格主机隔离，以及 `arXiv:` ID 先查 arXiv API 再映射 OpenAlex 的级联路由）；`MultiSearchClient.clone()` 共享单连接 `ArxivSearchClient` 串行锁（严格 `>= 3.0s` 间隔）与线程/协程安全 `disabled_sources`（`Retry-After > 600s` 或连续耗尽重试后熔断，短时 `429`/`5xx` 走 `Retry-After` + Full Jitter）；`_MetadataClient._parse` 实现单条记录故障隔离；`scout/admission.py:download_pdf` 支持 `gzip`/`deflate` 解码及 OA 落地页元数据提取，`scout/boundary.py` 与 `scout/rerank.py` 执行发布截止日期、目标哈希剔除及 RCS 混合重排。
- **Cache-First + 常驻多槽温热解析与跨家族蕴含核验（`p1a/ingest.py`, `p1a/parser.py`, `p1a/docling_child.py`, `p1a/entailment.py`）**：`DoclingParser.parse` 先命中内容寻址缓存再按需调度常驻多槽温热 `--worker` 池（默认 `max_slots=3`，`EDARA_PARSER_SLOTS` 可配，每槽独立 OS 文件锁与离线 SHA-256 资源清单校验，单槽冷启动兼容模式仍保留）；`EntailmentVerifier`（`p1a-entailment/v1`）执行跨家族 Claim-to-Quote 语义蕴含校验（`entailed | hedged_overclaim | contradicts_quote | unsupported`）。
- **统一证据流水线（`policy/unified_evidence.py`）**：以 `unified-evidence/v1` 完成广度检索 + 并发准入（含 1 篇与多篇并发路径一致走工作线程隔离）+ 蕴含校验，并计算内容寻址 `evidence_bundle_sha256` 供下游分支零成本复用。`build_tree_engine(mode="live")`（`policy/runtime.py`）显式构造并注入 `model_config`（`fast_extract`）、`parser_config`、`AdmissionRunner`、`verifier_client`（独立异构家族，禁用自审回退）与 `extractor_family`，贯通 Stage 2 广度检索与 Stage 3 定向查新（`arun_targeted_novelty_search` 写入 `score_metrics["novelty_verified"]` 供 `downstream_handoff.py` 读取）；`_FATAL_ADMISSION_CODES`（`model_config_required`、`parser_config_required`、凭据缺失等）立即向上抛出而不被静默吞并。

### L3：构思演进、预检、认识论与防泄漏护栏（`edara.framework.research`, `domain`, `experiments`）
- **对抗性构思与成对锦标赛（`research/ideation.py`, `research/candidate_comparison.py`）**：`ContraCrow` 从已准入证据抽取科学矛盾三元组 → 并发发散 `P2IdeaDraft` 构思（透传 `output_contract` 并以 `gather(..., return_exceptions=True)` 防单候选连坐）→ `Proximity` 去重（`DEFAULT_PROXIMITY_THRESHOLD = 0.82`）→ 随机位置翻转 Pairwise Elo 锦标赛 → `Evolution` 精炼；保留 `candidate-comparison/v2`（注入未引用 `corpus_evidence`）。
- **确定性预检、内嵌预实验门控与分层主验证（`research/preflight.py`, `research/design_oversight.py`, `experiments/models.py`）**：`preflight-audit/v3` 在 Stages 3/4/5/5b 全阶段强制前置执行 0-LLM 阻断校验，新增三组确定性硬门：(1) `PilotProbeSpec`（非替代性锁 `purpose="confirmatory"`、`pilot_split_id != dataset_split_id` 划分硬隔离、`<=20%` 算力占比与定量 Go/Pivot/Kill 判据）；(2) `ExperimentTiersSpec` 三段 GPU-hour 账本（`pilot + Core Decisive Test + Optional Extended Ablations <= 总额上限`，有扩展层时核心检验 `<=65%`）；(3) 正文行内 `ev-...` 零幻觉校验及 live 模式下跨 `>=2` 篇入库论文的第三人称具名引用校验（`_authoring_grounding_context` 联表 `papers`/`scout_hits` 注入 `paper_directory` 与 `citation_label`）。`design_oversight.py:novelty_search_count` 直接从 32 表正式事实源聚合，`ExperimentPlan.coherent()` 聚合结构与分层引用校验。
- **认识论标签与确认性防泄漏（`domain/epistemic.py`, `experiments/science.py`）**：`validate_epistemic_tags()` 硬禁 `idea..experiment_plan` 及重开草案出现 `[OBSERVED_DATA]`；`experiments/science.py` 通过 `experiment_facts` 记录谱系级 `experiment_inventory` 与 `external_exposure_receipts`，按 `dataset_split_id` 拦截跨分支确认性数据泄漏。

### L4：独立评审、三段式并发与返修路由（`edara.framework.design`, `research`）
- **分阶段准则、三席位角色再平衡与强制跨家族隔离（`design/rubrics.py`, `research/rubrics.py`, `research/policy.py`, `research/reviews.py`）**：支持 `stage-rubrics/v11`（保留 `v1..v10` 冻结定义供历史零漂移回放）与 `review-panel-roles/v1` 三席位盲审角色再平衡——在所有 3 个异构跨家族审稿席位接收完全相同 `ReviewPacket` 的前提下，按席位确定性绑定 SHA-256 冻结的角色透镜（`novelty_advocate` 守新颖度与防 `conservative_collapse`、`rigor_falsifiability` 守因果可辨识与反证、`feasibility_pilot_auditor` 守预算聚焦与反向审计 `unnecessary_pilot_shortcut`），并配对对称 `ARBITER_SYSTEM` 裁决指引；**`TreePipelineEngine` 实弹默认锁定 `LEGACY_POLICY`（`research-stage/v1` + `review-panel-roles/v1`），Stages 3/4/5/5b 全阶段强制 3 席真实异构跨家族独立评审 + `arbiter` 仲裁**；`_apply_substance_before_style_gate` 内置 `BadScientist` 关切-结论一致性硬闸门；`run_bundle` / `arun_bundle` 采用 SQLite WAL 三段式异步并发，配合 `panel-resilience/v1` 精确二分席位异常与 `outcome_unknown` 冻结隔离。
- **返修与重开约束（`research/repair_routing.py`, `policy/reopening.py`）**：区分 4 级确定性 `failure_attribution`（`execution_infra | plan_protocol | method_design | core_hypothesis`），严守 `LOCKED_FIELDS`、`authorization_scope`（如 `research_plan` 下 `deny_plan_execution`）与单触发单消费 `reopen_triggers`。

### L5：树引擎、32 表存储、只读兼容、工作台与 RSI 闭环
- **`TreePipelineEngine`（`policy/tree_engine.py`, `policy/tree_store.py`, `policy/verify_ledger.py`）**：
  - 支持 3 档配置：`linear_fast`（`1/0/0` 上限，在锁定 `LEGACY_POLICY` 3 席跨家族盲审 + Stage 3 定向查新下典型 `28–36` 次模型调用，Stage 0–5 硬顶 `LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS = 64`，含 Stage 5b 额外 `LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS = 6` 全流程硬顶 `70` 次；早期 `24–29` / `44–48` 为历史 `PLAN_POLICY` `1/1/3/1` 极简基线）、`tree_research`（`6/2/2`）、`rsi_closed_loop`（默认 `6/2/2`，显式 `high_budget_authorized=True` 时 `10/3/2`）；
  - 4 维硬熔断上限（含已放弃/失效在内的总分支数、`max_backtrack_depth`、`per_lineage_reopen_limit`、预算检查）、DGM/LATS 父代选择、ShinkaEvolve 2-Stage 新颖性拒绝采样（对 `PLAN_PROTOCOL_EXEMPT_FIELDS` 数值/资源调整做结构豁免）、`<=16,384B` `WorldStateSummary` + `failed_branch_constraints` 压缩继承、基于 `stage_dependency_digest` 的 `dependency_repair()` 与 `evidence_bundle_sha256` 零成本复用；
  - `policy/verify_ledger.py` 提供严格只读离线账本与树约束核验（`edara-policy verify-ledger --full`）。
- **长程运行时、热路径性能与传输韧性（`execution/`, `providers/`）**：
  - `RuntimeService` 集成 `claim_owner(ttl_seconds=120)`、30s 异步 `heartbeat()`、`draining` / `draining_backtrack` 在途排空、`waiting_design` / `waiting_downstream` 租约释放、启动前置 `reconcile()`、`superseded_by_upstream` 解除 `needs_design` 死锁，以及 `outcome_unknown` 分支级隔离；
  - `OperationService` 落地写时一次性收据哈希（`verified_receipt_sha256`）消除 $O(N^2)$ 历史回放；进程内 `StateProjectionCache` 取代全局失效 `deepcopy`；`execution/output_wire.py:sanitize_wire_schema` 剥离 12 个跨厂商不兼容 Schema 关键词并保留本地 Pydantic 校验权威；`execution/correction.py` 提供 `acomplete_validated`（至多 1 次有界 diff 修复）以及 `finish_reason == "length"` 有界单次缩减上下文/升配 `max_tokens` 重跑；`providers/live.py` + `providers/resilience.py`（`EndpointCircuitBreaker`、`classify_transport_outcome`、`invoke_with_resilience`、`model-transport-recovery/v1`）与 `SharedCapacity`（`default_account_capacity=6` + `AsyncAccountLimiter`）保障高并发稳定传输。
- **32 表收敛与只读兼容（`storage/readonly.py`, `storage/legacy_ro_adapter.py`）**：
  - `storage/readonly.py`（`open_readonly_sqlite`, `readonly_connection`, `is_readonly_workspace`）强制 `?mode=ro` + `PRAGMA query_only=ON`，禁止对只读库初始化或写 WAL/侧车；
  - `LegacyReadOnlyAdapter` 统一只读投影 `core_v2`、`r1_policy_v1`（含 `v21..v25`）、`survey_08_*`（`historical_rubric_drift=True`，写路径严格 `rubric_policy_changed`）与 `legacy_p3`，所有写路由返回 `409 Conflict`。
- **RSI 下游联调 v2 与预实验门控回流（`experiments/downstream_handoff.py`, `domain/numeric_lock.py`）**：
  - 导出 `edara.downstream-experiment-handoff/v2`（附带可选 `execution_phases` 视图），接收 `edara.downstream-result-feedback/v2`（新增 `execution_phase` 与 `pilot_decision`：`go` 登记 `pilot_split_id` 暴露并返回 `pilot_passed_ready_for_core` 而不提前完结主假设，`pivot`/`kill` 经 `reopen_triggers` 触发 8 步自动唤醒与 `fork_branch` 并跨谱系继承已暴露的 `pilot_split_id`）；
  - Tier A 验证只读 `artifact_store_root` 下的 `metrics_manifest.json`（`raw_stdout_sha256` + HMAC/RSA-2048/Ed25519 签章 + `domain/numeric_lock.py` `Decimal` 递归数值锁）后置 `empirically_validated=True` 并触发 8 步 `TreePipelineEngine` 唤醒；Tier B 隔离为 `[UNVERIFIED_EXTERNAL_FEEDBACK]`（`empirically_validated=False`），写入 `reopen_triggers(trigger_kind='user_change')` 等待 `execution_commands(kind='reopen_trigger_confirmed')` 确认；2 次连续 `execution_infra` 触发非科学熔断。
- **收敛式工作台与 4 层路由（`ui/`）**：
  - `ui/profiles.py` 将模型槽位收敛为 `fast_extract`、`author_reasoning`、`review_panel`、`arbiter`（加可选 `standby_review_panel`），并通过 `resolve_legacy_roles()` 兼容历史 19+2 键；
  - `ui/reader_and_quickstart.py` QuickSetup 默认 `structured_output.mode = "json_schema"` 与统一 `DEFAULT_SEARCH_SOURCES`（`dashscope_hybrid` 移除 `-ind`/`-rev2` 伪家族后缀，要求 3 席真实异构家族或使用 `hybrid_3family`），直接对接 `TreePipelineEngine`（支持 `execution_profile`）；`ui/server.py`、`ui/current.py`、`ui/policy_api.py` 与静态前端收敛为 **4 个主路由**（`reader`、`process`、`batches`、`resources`），退役旧 `AUDIT_PAGES` 与历史写入口，在 `process` 视图落地 **Branch Lineage Graph** 与 `POST /api/runs/{run_id}/reopen-triggers/{trigger_id}/confirm`，在 `human_dossier.py` 与 `reader` 视图落地 **Epistemic Breakdown Bar** 与 `outcome_disposition`/新颖性徽章（译文缓存重定向至可写 `translation_cache/` 目录）。

---

## 4. 32 表存储拓扑与源码包结构

新建 `research.db` 严格保持 **32 张物理核心表**（含 **36 个不可变触发器** 与 `idx_ckpt_unique_trigger` 部分唯一索引）：
- **`p1a/db.py` (7)**：`meta`, `papers`, `sections`, `evidence`, `relations`, `jobs`, `events`（`events` 不可变）
- **`scout/db.py` (2)**：`scout_queries`, `scout_hits`
- **`research/store.py` & `reviews.py` (9)**：`research_contracts`, `research_heads`, `research_versions`, `research_selection`, `research_promotions`, `research_commands`, `research_rollbacks`, `research_review_bundles`, `research_review_attempts`（其中 7 张账本/版本/评审表不可变）
- **`execution/store.py` & `operations.py` (9)**：`execution_state`, `execution_commands`, `execution_scopes`, `execution_grants`, `execution_owner`, `execution_control_events`, `execution_operations`, `execution_attempts`, `execution_raw_responses`（其中 5 张收据/授权/控制事件/操作/原文表不可变）
- **`policy/tree_store.py` (3)**：`research_tree_branches`, `research_tree_checkpoints`, `reopen_triggers`（3 张全部不可变）
- **`experiments/store.py` & `resources.py` (2)**：`experiment_facts`, `experiment_resources`（2 张全部不可变）

```text
src/edara/
├── artifacts.py / errors.py / path_utils.py   # 通用路径、异常与制品辅助
└── framework/
    ├── domain/         # 核心 Pydantic 契约、epistemic.py 3 标签校验、numeric_lock.py
    ├── topic/          # L1: 开题契约、独立范围审计与 RQ 绑定
    ├── scout/          # L2: 异步多源检索、Query 规划、RCS 混合重排与防泄漏边界
    ├── p1a/            # L2: Cache-First Docling 解析、段落准入与 EntailmentVerifier
    ├── research/       # L3/L4: 版本谱系、ContraCrow/Elo 构思、Preflight v2、Review 与返修路由
    ├── design/         # L4: stage_rubrics (v2..v10) 分阶段评审准则
    ├── policy/         # L5: TreePipelineEngine (tree-pipeline/v2)、3 表 DAG、unified_evidence、verify_ledger & CLI
    ├── execution/      # L5: RuntimeService、OperationService、StateProjectionCache、correction & SharedCapacity
    ├── providers/      # HTTP/2 连接池、EndpointCircuitBreaker 与 resilience.py
    ├── storage/        # readonly.py 只读原语与 legacy_ro_adapter.py 历史库只读兼容
    ├── experiments/    # L5: experiment_facts/resources、dataset_split_id 防泄漏与 downstream_handoff v2
    ├── bench/          # KDD IdeaBench、AI Idea Bench 与去偏成对评估适配器
    └── ui/             # 4 主路由 FastAPI 服务端、4 层 profiles.py、Branch Lineage Graph & Epistemic Bar
```
