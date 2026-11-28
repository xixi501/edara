# E-DARA 架构决策记录（ADRs & Context）

本文件记录支撑 E-DARA 长期演进的核心架构决策（Architecture Decision Records, ADR-001..009）、系统不变量与 Git 历史档案索引。

---

## 1. 核心架构决策（ADRs）

### ADR-001：生成、排序、独立评审与确定性树调度四权分立
- **决策**：生成作者（Author）、对抗构思与排序器（ContraCrow / Proximity / Pairwise Elo）、独立审稿人与仲裁员（Reviewer / Arbiter）以及确定性检查点树调度器（`TreePipelineEngine`）各自拥有受控视野，互不越权；永久移除每步 LLM `PolicyLoop` / `Offers` / `policy_audit` 控制循环。
- **依据**：每步由 LLM 做菜单挑选与二次动作审计会带来 80–125 次调用的控制税却不增加科学质量；确定性状态机负责合法阶段与分支流转，唯有跨家族独立 Review（`require_cross_family=True`）具备授予 `eligible` 科学资格的权限。

### ADR-002：不可变制品谱系与先记账后调用账本
- **决策**：制品版本、评审选票、原始响应、操作收据、费用记录与树检查点一旦写入 SQLite 即不可覆盖（由 36 个 `BEFORE UPDATE/DELETE` `RAISE(ABORT, ...)` 触发器强制保障）；所有外部 API 调用发起前必须创建 `operation` 记录、预占额度并在写时记录 `verified_receipt_sha256`。
- **依据**：长程异步运行中，任何就地覆写或延迟 $O(N^2)$ 历史回放都会破坏可复现性、账本可核查性与单步延迟。

### ADR-003：对抗性多路漏斗构思与 `candidate-comparison/v2`
- **决策**：Stage 3 采用 `ContraCrow` 矛盾提取 → 并发发散 `P2IdeaDraft` 构思 → `Proximity` 去重（阈值 `0.82`）→ 随机位置翻转 Pairwise Elo 锦标赛 → `Evolution` 精炼的漏斗管线，并结合 `candidate-comparison/v2` 对候选对比提供结构化支撑。
- **依据**：以廉价并发初筛和成对相对排序替代固定模版单线生成与分数通胀，把算力集中到 Top 候选的深度查新与跨家族独立评审。

### ADR-004：全局未引语料可见性、内容寻址证据复用与压缩世界状态继承
- **决策**：在比较与评审视图注入未引用的已准入 `corpus_evidence`；Stage 0–2 通过 `unified-evidence/v1` 计算 `evidence_bundle_sha256` 供跨分支零成本复用；跨代 `fork` 仅继承 `<= 16 KB` 结构化 `WorldStateSummary` + `admitted_evidence_ids` + `failed_branch_constraints`。
- **依据**：防止靠漏引近邻论文伪造新颖性，同时避免回溯分叉后重复文献检索与多轮全文拼接引发的上下文漂移。

### ADR-005：Schema 压平、跨厂商消毒、有界纠错与 `panel-resilience/v1` 二分隔离
- **决策**：压平核心 Pydantic Schema，由 `execution/output_wire.py:sanitize_wire_schema` 剥离 12 个跨厂商不兼容关键词并保留本地 Pydantic 校验权威；将偶发 JSON 语法/结构偏差交由 `execution/output_contract.py`（`decode_output` 局部表示规整）与 `execution/correction.py`（`output-correction/v1`、`parse_and_validate`、`complete_validated` 与 `acomplete_validated`，含至多 1 次 `ValidationError.diagnostics` diff 修复及 `finish_reason == "length"` 有界单次缩减上下文/升配 `max_tokens` 重跑）处理，不消耗科学修订轮次；传输异常由 `providers/resilience.py`（`EndpointCircuitBreaker` + 仅对确认未发送失败的重试）与 `research/reviews.py`（`panel-resilience/v1`：确定性 `HTTP 401/403`/`output_contract_blocked`/确认未计费 `operation_not_processed` → `standby_failover` 或 2/3 `degraded_quorum`，真 `ReadTimeout`/`ReadError` → `status="unknown"` 冻结隔离）接管；科学缺陷由 `design_oversight.py` / `repair_routing.py` / `reopening.py` 按 4 级 `failure_attribution` 路由。
- **依据**：将工程噪声与科学逻辑缺陷正交分离，防止工程故障误杀好假设（`execution_infra` 严禁科学回溯），也防止用局部格式修补掩盖核心假设错误。

### ADR-006：只读防线、指纹缓存、4 主路由工作台与 4 层能力模型路由
- **决策**：工作台读取层采用 `storage/readonly.py` + SQLite 文件头/`-wal`/`-shm` 零查询指纹缓存，侧车译文缓存写往可写 `translation_cache/` 目录；前端收敛为 `reader` / `process` / `batches` / `resources` 四大主路由（退役 `AUDIT_PAGES`），在 `process` 视图展示 **Branch Lineage Graph**，在 `human_dossier.py` 与 `reader` 视图展示 **Epistemic Breakdown Bar** 与 `outcome_disposition`/新颖性徽章；`ui/profiles.py` 收敛为 `fast_extract` / `author_reasoning` / `review_panel` / `arbiter` 4 层路由（保留 `resolve_legacy_roles()`）。
- **依据**：在保持历史库 100% 零写入只读安全的前提下，降低人类审阅认知负荷与配置复杂度。

### ADR-007：RSI `/v2` 双轨信任分级与确认性防泄漏
- **决策**：通过 `edara.downstream-experiment-handoff/v2` 与 `edara.downstream-result-feedback/v2` 对接外部实验执行系统：仅当宿主只读边界签发 `metrics_manifest.json`（含 `raw_stdout_sha256`、签章与 `domain/numeric_lock.py` `Decimal` 数值锁校验）时认定为 **Tier A（`empirically_validated=True`）** 并执行 8 步自动上游唤醒；未签章自由指标作为 **Tier B（`empirically_validated=False`、`[UNVERIFIED_EXTERNAL_FEEDBACK]`）** 写入不可变 `reopen_triggers`，须经人工 `execution_commands` 确认收据方能 `fork` 重开；所有 Tier A/B 暴露统一登记 `experiment_inventory` 与 `dataset_split_id` 防确认性数据泄漏。
- **依据**：在支撑真实实验闭环（RSI）的同时，彻底阻断 Specification Gaming 与未验真外部反馈劫持核心科学假设。

### ADR-008：有界 `fork`-Only `TreePipelineEngine`、三档配置与 `RuntimeService` 长程生命周期
- **决策**：以 `TreePipelineEngine`（`tree-pipeline/v2`）取代纯线性流水线与 v1 无界树，提供 `linear_fast`（`1/0/0`）、`tree_research`（`6/2/2`）与 `rsi_closed_loop`（`6/2/2`，显式高预算 `10/3/2`）三档配置、4 维硬熔断、DGM/LATS 分支权重、ShinkaEvolve 2-Stage 新颖性拒绝采样（豁免 `PLAN_PROTOCOL_EXEMPT_FIELDS`），并深度集成 `RuntimeService`（`claim_owner(ttl=120)`、30s 异步 `heartbeat()`、`draining`/`draining_backtrack` 排空、`waiting_design`/`waiting_downstream` 租约释放、启动前置 `reconcile()`、`superseded_by_upstream` 解除 `needs_design` 死锁与分支级 `outcome_unknown` 隔离）。
- **依据**：既通过默认 `linear_fast` 锁定日常运行 `28–36` 次典型调用（Stage 0–5 硬顶 `LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS = 64`，含 Stage 5b 额外 `LINEAR_FAST_STAGE_5B_EXTRA_MAX_CALLS = 6` 全流程硬顶 `70` 次；全阶段锁定 `LEGACY_POLICY` 3 席跨家族盲审 + Stage 3 定向查新，取代历史 `PLAN_POLICY` `1/1/3/1` 的 `24–29` / `44–48` 极简基线），又为复杂探索与跨阶段实验闭环提供无死锁、可崩溃恢复的有界回溯能力。

### ADR-009：32 表 `research.db` 收敛与 `LegacyReadOnlyAdapter` 零写入兼容
- **决策**：将新建 `research.db` 从 148 张表收敛至 **32 张物理核心表**（含 3 张树与触发器表 `research_tree_branches`、`research_tree_checkpoints`、`reopen_triggers`，以及 2 张折叠实验表 `experiment_facts`、`experiment_resources`）；同时在 `storage/legacy_ro_adapter.py` 提供 `LegacyReadOnlyAdapter` 自动识别并零写入投影 `core_v2`、`r1_policy_v1`（含 `v21..v25`）、`survey_08_*`（`historical_rubric_drift=True`）与 `legacy_p3` 历史库，拦截全部写入口并返回 `409 Conflict`。
- **依据**：大幅降低 Schema 表面积与连接查询税，消除新库旧表耦合，同时保证历史研究资产可永久离线审计与复现。

### ADR-010：两阶段内嵌式预实验门控、三席位盲审再平衡与常驻温热解析池（v2.2）
- **决策**：(1) 在 `ExperimentPlan` 内嵌可选 `PilotProbeSpec` 与分层 `ExperimentTiersSpec`（`Core Decisive Test` + 条件触发 `Optional Extended Ablations`），由 `preflight-audit/v3` 硬锁非替代性（`purpose="confirmatory"`）、`pilot_split_id` 划分隔离、`<=20%` 预算占比与定量 Go/Pivot/Kill 判据，并在 `downstream-result-feedback/v2` 新增 `execution_phase="pilot_probe"` 专属分流（`go` 不提前完结主假设，`pivot`/`kill` 触发 8 步自动分叉唤醒）；(2) 引入 `review-panel-roles/v1` 与 `stage-rubrics/v11`，在不改变盲审数据包与单链拓扑的前提下，为 3 席异构盲审绑定冻结的 `novelty_advocate` / `rigor_falsifiability` / `feasibility_pilot_auditor` 角色透镜与对称仲裁原则；(3) 在 `_authoring_grounding_context()` 联表注入 `paper_directory`/`citation_label` 并启用行内引用校验；(4) `DoclingParser` / `docling_child.py` 新增有界多槽常驻 `--worker` 解析池（默认 3 槽）消除逐篇冷启动瓶颈。
- **依据**：对比评测与实测 SQLite 耗时画像表明，`v2.1` 严谨度领先但存在三类短板：缺乏自主预实验与防偷懒机制、全保守审稿导致的 `ClaimNov` 偏低、正文行内引用稀疏及单槽冷启动 Docling 占 58% 耗时；v2.2 在保持全部硬边界和 100% 闭环稳定性的前提下定点根治上述短板。

---

## 2. 历史演进与 Git 归档索引

- **v2.2 交接验收基线标记**：Git 标签 `v2.2-closed-loop-verified`（含三席角色平衡盲审、可选预实验门控与分层预算、第三人称内联引文、常驻 3 槽 Docling 解析池、Stage 5b `ROLE_PANEL_SCHEMA_GUARD` 修复以及交接开箱工具与双受众文档；`T1–T4` 实测 `4/4 plan_delivered`、`ClaimNov 0.6781 / 0 veto`、`AIB Feasibility 3.812/3.875`）。
- **v2.1 闭环稳定基线标记**：Git 标签 `v2.1-closed-loop-stable` 与保存点分支 `savepoint/v2.1-closed-loop-047c504540`（`047c504540`）。
- **v2.1 重构前基线保存点**：Git 标签 `savepoint/pre-redesign-edd33c8e2c` 与备份分支 `backup/pre-redesign-edd33c8e2c`（`edd33c8e2cc1cfb712253e843fe4ded3e91e126b`）。
- **早期原型退休前快照**：Git 标签 `archive/pre-legacy-retirement-20261020`（可通过 `git show archive/pre-legacy-retirement-20261020:<path>` 查阅）。
- **历史功能基线快照**：`archive/registry-*` 系列 Git 标签与 `evaluation/manifests/migration-origin-v1.json`。
