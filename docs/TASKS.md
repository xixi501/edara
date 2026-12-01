# E-DARA 当前能力基线与后续任务清单（Tasks & Backlog）

## 1. 当前稳定闭环基线（E-DARA v2.3）

以下核心能力已全部落地并通过离线回归与端到端闭环验收：

- [x] **五层闭环编排与 32 表不可变账本**：`TreePipelineEngine`（`tree-pipeline/v2`，`linear_fast` / `tree_research` / `rsi_closed_loop` 三档与 4 维硬熔断）、`fork`-only 检查点 DAG、`RuntimeService` 长程租约恢复、32 表 + 36 触发器不可变 SQLite 存储、`storage/readonly.py` 零写入只读防线与 `verify-ledger --full` 离线全量核验。
- [x] **多源证据准入与常驻多槽 PDF 解析**：异步四源检索（`arxiv` / `openalex` / `crossref` / `semantic_scholar`）与防泄漏时间边界、RCS 混合重排、`docling_child.py --worker` + `_WarmDoclingPool` 常驻 3 槽温热解析池（`EDARA_PARSER_SLOTS` 可配）、跨家族 `EntailmentVerifier` 与 `evidence_bundle_sha256` 零成本复用。
- [x] **对抗构思、三席角色平衡盲审与认识论护栏**：`ContraCrow` / `Proximity` / Pairwise Elo 构思漏斗（含 Stage 3 亚军回退与三层科学韧性自动回溯）、`review-panel-roles/v1` + `stage-rubrics/v11` 三席跨家族角色盲审（`novelty_advocate` / `rigor_falsifiability` / `feasibility_pilot_auditor`）+ Rationale-First 契约与提示词 + 结构化冲突硬闸门 + 极窄元结论反转升级跨家族 `Arbiter` + `ROLE_PANEL_SCHEMA_GUARD`、`panel-resilience/v1` 确定性失败/真超时二分隔离（2/3 降级披露不阻断下游），以及 `domain/epistemic.py` 三标签硬隔离。
- [x] **可选有界预实验门控、分层实验计划与内联引文溯源**：`PilotProbeSpec`（非替代性锁、`pilot_split_id` 硬隔离、`<=20%` 预算占比与定量 Go/Pivot/Kill 判据）、`ExperimentTiersSpec`（`Core Decisive Test` + 条件触发 `Optional Extended Ablations` + 3 段 GPU-hour 账本）、`preflight-audit/v3` 确定性阻断门禁、`_authoring_grounding_context()` 第三人称内联引用与 `Human Dossier` 分层呈现。
- [x] **下游实验 `/v2` 双轨可信协议与开箱工作台**：`edara.downstream-experiment-handoff/v2` & `feedback/v2`（Tier A 宿主签章 `metrics_manifest.json` + `Decimal` 数值锁自动 8 步唤醒 vs Tier B 隔离确认，支持 `execution_phase="pilot_probe"` Go/Pivot/Kill 分流）、4 主路由工作台 + 4 层模型路由，以及 `tools/prepare_parser_resources.py`、`tools/quickstart_live.py`、`tools/live_config_template.json` 一键开箱工具链（1,990+ 项离线回归全通过）。

---

## 2. 后续优先开发任务（双主线）

### 主线 A：接入真实下游自动化实验执行器（RSI `/v2` + Pilot Gate 全栈闭环）
- [ ] **A1 · 实现 `downstream-handoff/v2` 消费端**：在外部实验沙箱/执行器中解析 `edara-policy downstream-export` 导出的 JSON（核心字段：`plan`、`execution_phases.pilot_probe`、`execution_phases.execution_tiers`、`confirmatory_dataset_split_id`、`handoff_sha256`），参见 [downstream_handoff.py](../src/edara/framework/experiments/downstream_handoff.py)。
- [ ] **A2 · 实现宿主侧 Tier A 签章产出（`metrics_manifest.json`）**：在实验容器外部只读边界计算 `raw_stdout_sha256` 与精确数值锁（对接 [numeric_lock.py](../src/edara/framework/domain/numeric_lock.py)），确保实验代码无法自签指标。
- [ ] **A3 · 联调两阶段执行与自动分叉唤醒**：
  - 若 `pilot_probe` 存在：先在 `pilot_split_id` 执行有界预实验 → 调用 `edara-policy downstream-feedback` 回传 `execution_phase="pilot_probe"` + `pilot_decision`（`go` / `pivot` / `kill`）→ 验证 `go` 解锁 Core、`pivot`/`kill` 经 `TreePipelineEngine` 自动 8 步分叉重开（参考 `tests/framework/test_v22_pilot_probe_and_tiers.py`）；
  - Core 执行完成后按 `extended_ablations.trigger_condition` 条件触发扩展消融，回传 `execution_phase="full_confirmatory"`。

### 主线 B：闭环质量、时延优化与内测平台化（已完成核心落地）
- [x] **B1 · 检索主题相关性过滤与巨型 PDF 尾延迟保护**：
  - 已在 `scout/rerank.py` 与 `policy/unified_evidence.py` 落地词法底线 + 1 次批量 `fast_extract` 摘要相关性筛选（剔除 `<3` 分离题命中，防止 backfill 补入跑题文献）；
  - 已在 `p1a/pdf_guard.py` 与 `scout/admission.py` 落地检索 PDF `25MB / 55 页` 守卫（用户主动上传种子 PDF 豁免，未修改 `docling_child.py`）。
- [x] **B2 · 精简 `Core Decisive Test` 实验臂数**：
  - 已在 `policy/tree_engine.py`（Stage 5b）、`research/preflight.py`（`audit_tiered_budget` `core_too_many_conditions` 硬门禁 `2–4` 臂）与 `research/reviews.py` 落地，次要变体自动下沉至 `Optional Extended Ablations`。
- [x] **B3 · 校准 `pilot_probe` 触发灵敏度**：
  - 已在 `policy/tree_engine.py` 与 `research/reviews.py`（`feasibility_pilot_auditor`）完成对称信息价值引导校准，同时保留全部防偷懒硬红线。
- [x] **B4 · 多用户内测隔离、加密 BYOK、统一 7 角色配置与多厂商兼容（`--beta-auth`）**：
  - 已落地 `providers/credentials.py`（`ContextVar` 凭据隔离）、`ui/beta_auth.py`（邀请码注册、`bcrypt`、`Fernet` 加密金库 `platform_auth.db`、`UserScopedProfileStore`）、`PolicyWorkerManager` 并发 FIFO 队列（默认全站 `8` / 单用户 `2`）、流式 30MB + `%PDF-` 上传守卫、静态资源缓存刷新修复与 `deploy/` 非 `root` Docker 编排模板；
  - 已收敛为全站唯一 7 角色模型/密钥配置入口（`GET/POST /api/role-config*`）与单角色/全角色并发连通探测（`POST /api/role-config/test`），并打通 OpenAI `gpt-5`/`o1`/`o3`/`o4` `max_completion_tokens` 协议与常见官方模型安全输出上限自适配。

### 主线 C：扩量评测与多轮实证收益验证
- [ ] **跨领域扩量评测与真实 RSI 多轮迭代验证**：完成主线 A/B 后，在跨领域评测集上量化验证多轮真实实验反馈（Pilot Go/Pivot/Kill + Core/Extended）相较单轮生成或盲目重跑的收敛效率增益。
