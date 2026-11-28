# E-DARA 里程碑、实测基线与接手任务清单（Tasks & Milestones）

## 1. 已完成核心里程碑

- [x] **五层闭环协议初建（2026-11-12 – 2026-11-22）**：完成 `startup-contract/v2`、`minimal-scope-audit/v2`、`candidate-comparison/v2`、`stage-rubrics/v9..v10`、`design-preservation/v1`、`decomposed-pairwise-eval/v1` 与工作台/下游 `/v1` 契约原型。
- [x] **v2.1 Phase 0–4 与 Stage 0 实弹稳定基线（tag `v2.1-closed-loop-stable` @ `047c504540`）**：
  - 落地 `storage/readonly.py` 只读防线、写时收据校验（`verified_receipt_sha256`）、`StateProjectionCache`、`ProviderRegistry` HTTP/2 连接池与 3 席 WAL 异步并发；
  - 落地 **`TreePipelineEngine`**（`tree-pipeline/v2`、`linear_fast` / `tree_research` / `rsi_closed_loop` 三档、4 维硬熔断、`fork`-only SQLite 检查点 DAG、`RuntimeService` 长程租约、`unified-evidence/v1`、`domain/epistemic.py` 三标签硬隔离、`outcome_disposition`、`dataset_split_id` 家族防泄漏）；
  - 新建 `research.db` 收敛至 **32 张物理核心表 + 36 个不可变触发器**，上线 `downstream-handoff/v2` & `feedback/v2`（Tier A/B）与 `LegacyReadOnlyAdapter`；
  - 工作台收敛为 4 主路由与 4 层能力模型路由，全链路接通 Stage 0–5b 实弹闭环与 Level 1 VCR 回放门禁（`tests/framework/test_stage0_vcr_replay.py`）。
- [x] **v2.2 新颖度再平衡、预实验门控、引文溯源与常驻解析池（tag `v2.2-closed-loop-verified`）**：
  - **可选有界预实验门控 + 分层确认性实验（`P400-X7`）**：在 `experiments/models.py` 新增 `PilotProbeSpec` 与 `ExperimentTiersSpec`（`Core Decisive Test` + 条件触发 `Optional Extended Ablations`），升级 `preflight-audit/v3` 强校验非替代性（`purpose="confirmatory"`）、`pilot_split_id != dataset_split_id`、`<=20%` 预算占比、3 段 GPU-hour 账本与定量 Go/Pivot/Kill 判据；在 `experiments/downstream_handoff.py` 扩展 `execution_phases` 与 `execution_phase="pilot_probe"` Go/Pivot/Kill 自动唤醒分流（`tests/framework/test_v22_pilot_probe_and_tiers.py` 含完整 8 步唤醒测试）；
  - **三席角色平衡盲审（`P400-X8`）**：落地 `review-panel-roles/v1` + `stage-rubrics/v11`（`novelty_advocate` / `rigor_falsifiability` / `feasibility_pilot_auditor` 共享完全相同的盲审数据包与 SHA-256 冻结角色提示 + 对称仲裁 + `ROLE_PANEL_SCHEMA_GUARD` 防止 Stage 5b `carried_limits` 枚举失误）；
  - **第三人称内联引文与 Dossier 呈现（`P400-X9`）**：`_authoring_grounding_context()` 联表 `papers`/`scout_hits` 注入 `paper_directory`/`citation_label`，`human_dossier.py` 渲染 `Pilot Probe` 卡片、`Core/Extended` 徽章与 3 段预算账本；
  - **无损常驻多槽 Docling 解析池**：`docling_child.py --worker` JSONL 常驻协议 + `parser.py:_WarmDoclingPool`（默认 3 槽并发）；
  - **交接开箱工具与双受众文档**：补齐 `tools/prepare_parser_resources.py`、`tools/quickstart_live.py`、`tools/live_config_template.json`、`tests/framework/test_handover_tools.py` 与人类/Agent 双线交接文档，全量回归 **1,990+ 项全绿**。

---

## 2. v2.2 实测基准对照（4 个未见课题 `T1–T4`，零重叠双外部裁判）

在 `survey_07_test_time_scaling`（`T1`）、`video_understanding_mllms`（`T2`）、`survey_09_llm_continual_learning`（`T3`）与 `pruning_structured_retraining`（`T4`）上，与冻结 v2.1 及 3 套开源科研系统（`AI-Scientist-v2`、`ResearchAgent`、`EvoScientist`）的公平对称盲评结论如下：

| 指标 | E-DARA v2.1 | **E-DARA v2.2** | AI-Scientist-v2 | ResearchAgent | EvoScientist |
|---|---:|---:|---:|---:|---:|
| 闭环交付 (`T1–T4`) | `4/4` (`0 unk`) | **`4/4` (`0 unk`)** | `4/4` | `4/4` | `4/4` |
| **ClaimNov 新颖度 `N`** ↑ | `0.5587` | **`0.6781` (#1)** | `0.6341` | `0.6281` | `0.6102` |
| **ClaimNov 否决数 (Veto)** ↓ | `2/4` | **`0/4` (#1 并列)** | `0/4` | `1/4` | `2/4` |
| **AIB 可行性 (`T1–T2` / `T1–T4`)** ↑ | `3.625` / — | **`3.812` / `3.875` (#1)** | `3.750` | `3.625` | `3.750` |
| **AIB 综合 (`T1–T2` / `T1–T4`)** ↑ | `3.833` / — | `3.771` / `3.750` | `3.667` | `3.688` | `3.771` |
| **可核查内联引文声明数** ↑ | `4` | **`15` (#1)** | `6` | `9` | `12` |
| **DeBERTa-MNLI 引文准确率** ↑ | `0.750` | **`0.906`** | `1.000` | `1.000` | `0.938` |
| **预算 + 定量证伪双合规** ↑ | `4/4` | **`4/4` (#1)** | `0/4` | `2/4` | `2/4` |
| **Lit2Test 4 路替代 LC-WR** ↑ | `70.6%` | `32.6%`（`T1` 2–0 胜 v2.1；`T2/T4` 受离题检索与 Core 臂数拖累） | `86.0%` | `30.6%` | `42.3%` |

---

## 3. 接手人下一步核心任务（双主线）

### 主线 A：接入真实下游自动化实验执行器（RSI `/v2` + Pilot Gate 全栈闭环）
- [ ] **A1 · 对接 `downstream-handoff/v2` 读取器**：在外部实验沙箱/Agent 中消费 `edara-policy downstream-export` 导出的 JSON（核心字段：`plan`、`execution_phases.pilot_probe`、`execution_phases.execution_tiers`、`confirmatory_dataset_split_id`、`handoff_sha256`），参见 [downstream_handoff.py](../src/edara/framework/experiments/downstream_handoff.py)。
- [ ] **A2 · 实现宿主侧 Tier A 签章产出（`metrics_manifest.json`）**：在实验容器外部只读边界计算 `raw_stdout_sha256` 与精确数值锁（对接 [numeric_lock.py](../src/edara/framework/domain/numeric_lock.py)），禁止实验代码自签指标。
- [ ] **A3 · 联调两阶段执行与自动分叉唤醒**：
  - 若 `pilot_probe` 存在：先在 `pilot_split_id` 执行有界预实验 → 调用 `edara-policy downstream-feedback` 回传 `execution_phase="pilot_probe"` + `pilot_decision`（`go` / `pivot` / `kill`）→ 验证 `go` 解锁 Core、`pivot`/`kill` 经 `TreePipelineEngine` 自动 8 步分叉重开（参考 `tests/framework/test_v22_pilot_probe_and_tiers.py`）；
  - Core 执行完成后按 `extended_ablations.trigger_condition` 条件触发扩展消融，回传 `execution_phase="full_confirmatory"`。

### 主线 B：v2.3 三项数据驱动优化（基于本次 `T1–T4` 盲评真实短板）
- [ ] **B1 · Stage 2/3 检索主题相关性过滤与巨型 PDF 尾延迟保护**（最高收益）：
  - **现状证据**：`T4` 开放检索引入离题统计/测试论文导致 `context_grounding = 2.5` 与 `Lit2Test` 落败；`T2` 单篇 12 MB 综述 PDF 与 `T4` 单篇竞品 PDF 分别耗时 `507s` / `600s` 拉长总耗时。
  - **改造坐标**：`src/edara/framework/scout/`（入库前主题相关性阈值/重排过滤，优先锚定种子论文邻域）+ `src/edara/framework/p1a/ingest.py` & `parser.py`（增加单 PDF 体积/页数守卫或超长综述摘要截断策略，严禁影响常规论文精度）。
- [ ] **B2 · 收紧 `Core Decisive Test` 实验臂数（兼顾严谨度与极简性）**：
  - **现状证据**：`T1`/`T3` 的 `core_decisive_test` 含 5–7 个条件臂，导致偏好极简单步测试的 `Lit2Test` 扣分。
  - **改造坐标**：`src/edara/framework/policy/tree_engine.py`（Stage 5b 提示词）与 `src/edara/framework/research/preflight.py`（`audit_tiered_budget`），引导核心层聚焦 **2–4 个决定性对照臂**（其余敏感性/变体下沉至 `extended_ablations`）。
- [ ] **B3 · 校准 `pilot_probe` 触发灵敏度（当前 `0/4` 偏保守）**：
  - **现状证据**：防偷懒护栏生效（0 滥用），但外部裁判在 `T3` 上明确标出 `no_pilot_run` 与 `unverified_gpu_throughput_assumption`。
  - **改造坐标**：`src/edara/framework/policy/tree_engine.py`（Stage 5b `pilot_probe` 引导条款）与 `src/edara/framework/research/reviews.py`（`feasibility_pilot_auditor` 角色提示），在存在无法由文献推断的算力吞吐或数据构造悬崖时更明确建议挂载 `5–15%` 预算预实验探针，使实测触发率落在健康的 `25–50%` 区间。

### 长期评测与验收
- [ ] **跨领域扩量评测（Benchmark-50）与真实 RSI 多轮迭代收益实证**：完成 v2.3 优化并接入真实实验沙箱后，量化评估多轮实证反馈相比盲目重跑的收敛效率增益。
