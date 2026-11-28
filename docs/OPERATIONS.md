# E-DARA 操作、工作台与恢复手册（Operations Manual, v2.1）

本手册说明如何启动收敛后的交互式研究工作台、装配 4 层能力模型通道、使用 `edara-policy` 与 `edara-bench` 运维、对接 `/v2` 下游自动实验系统，以及在只读安全边界下处理恢复与离线诊断。

---

## 1. 交互式研究工作台（`edara-ui`）

### 1.1 启动方式

```bash
# 方式 A：零参数启动（自动创建并挂载 ./workspaces 或读取 EDARA_DATA_ROOT）
edara-ui

# 方式 B：指定自定义多课题数据根目录与端口（支持界面内一键配模与新建课题）
edara-ui --data-root /path/to/workbench_data --host 127.0.0.1 --port 8765

# 方式 C：挂载已有课题工作区（若位于 data_root 之外且未标记 .writable，自动以只读保护挂载）
edara-ui --workspace /path/to/topic_run_1 --workspace /path/to/topic_run_2
```

### 1.2 收敛后的四大主视图与工作流

工作台已从早期碎片化审计墙收敛为 **4 个主路由**（`reader`、`process`、`batches`、`resources`；历史 `#/overview`、`#/candidates`、`#/design`、`#/reviews`、`#/runtime` 自动重定向至 `#/process?tab=...`）：

1. **一键装配 4 层通道与执行档位（Quick Setup & Quickstart）**：
   点击侧边栏顶部 **「🚀 快速启动研究」**，选择预设模板（`hybrid_3family` 百炼 + AutoDL 三异构跨家族组合、`dashscope_hybrid` 双家族需通过 `additional_reviewers` 补齐第 3 真实家族而不再伪造 `-ind`/`-rev2` 后缀、OpenAI 兼容网关，或**零费用离线体验模式**；所有实弹预设默认 `structured_output.mode = "json_schema"` 与 `supplement_source = "arxiv,openalex,crossref,semantic_scholar"`），并选择 `execution_profile`：
   - **`linear_fast`**（`1/0/0` 上限）：日常单假设默认档位，在锁定 `LEGACY_POLICY`（全阶段 3 席独立盲审 + `arbiter`）与 Stage 3 定向查新下典型 `28–36` 次模型调用直达 `Proposal`（Stage 0–5 硬顶 `LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS = 64`，含 Stage 5b 额外 `6` 次总上限 `70`；历史 `24–29` / `44–48` 对应早期 `PLAN_POLICY` `1/1/3/1` 极简基线）；
   - **`tree_research`**（`6/2/2` 上限）：开启受控跨阶段 `fork` 回溯与人工设计等待（`waiting_design`）；
   - **`rsi_closed_loop`**（默认 `6/2/2`，显式授权高预算时 `10/3/2`）：开启下游实验闭环长程等待（`waiting_downstream`）。
   *(注：临时会话 API Key 仅驻留当前服务进程内存，绝不落盘；译文侧车缓存写往 `<data_root>/.workbench/translation_cache/` 或系统临时缓存，绝不污染 `<workspace>/deliveries/`。)*
2. **「研究报告（`#/reader`）」**：
   - 展示 5 阶段进度条、**认识论占比条（Epistemic Breakdown Bar：`[OBSERVED_DATA]` / `[CITED_LITERATURE]` / `[INTERPRETATION]`）**、`outcome_disposition`（含一等阴性结果标识）与新颖性验证徽章（`VERIFIED_NOVEL` / `UNVERIFIED_EXHAUSTION` / `DUPLICATE_FOUND`）；
   - 点击任意文献引用芯片即时滑出原文高亮摘录抽屉；工具栏支持导出 `.md`、独立 HTML 或 `edara.downstream-experiment-handoff/v2` JSON。
3. **「树演进与过程（`#/process`）」**：
   - 顶部呈现 **分支演进谱系（Branch Lineage Graph）**，展示 `research_tree_branches` 父子分叉关系、检查点度量、`active` / `abandoned` / `invalidated` 状态与 Tier A/B `reopen_triggers`；
   - 对于 Tier B（未签章外部反馈）生成的 `reopen_triggers`，可通过「确认重开」按钮调用 `POST /api/runs/{run_id}/reopen-triggers/{trigger_id}/confirm` 落库不可变确认收据后触发重开；
   - 下方标签页分别提供候选与证据检索（`evidence`）、方案编辑（`design`）、多家族独立评审（`reviews`）与运行/预算控制（`runtime`）。
4. **「批量执行（`#/batches`）」与「模型与资源（`#/resources`）」**：
   - 统一管理多课题受控批处理调度、4 层能力角色配置组合、资源清单登记与授权范围核验。

---

## 2. 运行配置冻结、4 层路由与主线协议

每次运行经 `edara.framework.policy.runtime.freeze_runtime_config` 校验并冻结为不可变 `execution-config/v1` 快照：

- **4 层语义能力路由（`ui/profiles.py`）**：
  - `fast_extract`：检索查询规划、PDF 段落提炼与快速结构化提取；
  - `author_reasoning`：课题规划、Idea/Method/Proposal/Plan 撰写与实现生成；
  - `review_panel`（`TreePipelineEngine` 实弹默认锁定 `LEGACY_POLICY` `research-stage/v1`，Stages 3/4/5/5b 全阶段需 3 席真实异构跨家族独立模型 + `arbiter`，全阶段强制 `require_cross_family=True`，禁用 1 席 `PLAN_POLICY` 拐杖与空池放行）+ 可选 `standby_review_panel`（配合 `panel-resilience/v1` 处理确定性 `401/403`/`output_contract_blocked` 故障，真超时 `status="unknown"` 严格冻结）；
  - `arbiter`：Proposal / Plan 分歧裁决与跨家族校验后备。
  - 通过 `resolve_legacy_roles()` 自动兼容读取历史 19+2 角色键名，标准 4 层键优先级始终高于旧键。
- **主线协议组合**：
  - 开题：`startup-contract/v2` + `minimal-scope-audit/v2`
  - 证据与构思：`unified-evidence/v1`（RCS 重排 + 常驻多槽温热 Docling 解析池 `EDARA_PARSER_SLOTS=3` + `EntailmentVerifier` `p1a-entailment/v1`）+ `candidate-comparison/v2` + `preflight-audit/v3`（含预实验门控、三段预算账本与行内引用零幻觉校验）+ 3 标签认识论校验
  - 树编排与评审：`tree-pipeline/v2` + `review-panel-roles/v1` + `stage-rubrics/v11`（兼容历史 `v1..v10` 只读回放）+ `panel-resilience/v1`
  - 传输韧性与 RSI：`model-transport-recovery/v1`（`providers/resilience.py`）+ `edara.downstream-experiment-handoff/v2`（含 `execution_phases`）+ `edara.downstream-result-feedback/v2`（支持 `execution_phase="pilot_probe"` Go/Pivot/Kill 分流）

---

## 3. CLI 常用运维、离线核验与下游联调（`edara-policy`）

### 3.1 树流水线运行、状态查看与交付

```bash
# 使用 TreePipelineEngine 启动指定档位（--engine policy 已退役；默认检索源为 DEFAULT_SEARCH_SOURCES 且共享 arXiv >= 3.0s 单连接串行锁）
edara-policy run --workspace /path/to/run_dir \
  --engine tree --execution-profile linear_fast --supplement-source arxiv,openalex,crossref,semantic_scholar --execute

# 查看当前工作区状态、预算与分支快照（严格只读，不改库）
edara-policy state --workspace /path/to/run_dir

# 查看执行列表与单次运行检查点详情
edara-policy runs --workspace /path/to/run_dir
edara-policy show --workspace /path/to/run_dir --run <execution_id>

# 离线只读一致性核验（校验执行态、预算未结算预占、树分支/检查点/WorldStateSummary）
edara-policy verify-ledger --workspace /path/to/run_dir --full

# 导出内容寻址 JSON + 独立 HTML 研究交付包
edara-policy deliver --workspace /path/to/run_dir --output /path/to/export_dir
```

### 3.2 下游自动实验系统解耦联调（`downstream-*` v2）

```bash
# 1. 只读导出合格 ExperimentPlan / Proposal 契约 (edara.downstream-experiment-handoff/v2)
edara-policy downstream-export --workspace /path/to/run_dir --output handoff.json

# 2. 回传外部实验结果 (edara.downstream-result-feedback/v2，兼容转换 v1)
#    Tier A（宿主签章 metrics_manifest.json + Decimal 锁）自动置 empirically_validated=true 并执行 8 步唤醒；
#    Tier B（未签章指标）隔离为 [UNVERIFIED_EXTERNAL_FEEDBACK]，写入 reopen_triggers 等待人工确认
edara-policy downstream-feedback \
  --workspace /path/to/run_dir \
  --feedback-file feedback.json \
  --idempotency-key exp-feedback-001
```

### 3.3 传输恢复与预算命令

```bash
# 模型传输层故障预览与恢复（仅针对确认未发送/可恢复传输错；原 technical-recovery-* 已退役）
edara-policy model-recovery-preview --workspace /path/to/run_dir --execution-id <exec_id>
edara-policy model-recover --workspace /path/to/run_dir --execution-id <exec_id> \
  --expected-preview-id <pid> --expected-control-revision <rev> \
  --idempotency-key <key> --reason "Recover after confirmed transient provider error"

# 预算追加授权
edara-policy budget --workspace /path/to/run_dir --run <execution_id> \
  --amount-microusd 500000 --reason "Authorize ExperimentPlan review completion"
```

---

## 4. Benchmark 受控评测（`edara-bench`）

- **KDD IdeaBench**：
  - `ideabench-prepare` / `ideabench-comparison-prepare`：从校验通过的公开数据生成严格防泄漏课题包；
  - `ideabench-run` / `ideabench-direct` / `ideabench-import-external`：运行完整闭环臂、单轮直出基线或导入外部 Agent 结果；
  - `ideabench-export` / `ideabench-freeze-evaluation`：只读导出产物并冻结语义与盲评报告。
- **AI Idea Bench (`aiib`)**：
  - `aiib-prepare` → `aiib-run-batch` → `aiib-export`：校验种子文献 SHA-256，在预算帽与受控并发下批量运行并导出脱敏账本统计。

---

## 5. 只读保护、崩溃恢复边界与离线诊断

1. **历史库只读防线与 `409 Conflict`**：`storage/readonly.py` 对只读/历史目录强制 `?mode=ro` + `PRAGMA query_only=ON`（含带 `-wal`/`-shm` 历史库的零写入临时快照投影），`LegacyReadOnlyAdapter` 无写入投影 `core_v2`、`r1_policy_v1`（含 `v21..v25`）与 `legacy_p3` 数据库；向只读工作区或存在 `rubric_policy_changed` 漂移的历史库发起任何 HTTP 写请求均返回 `409 Conflict`。
2. **长程租约、安全排空与崩溃恢复**：`RuntimeService` 维持 `claim_owner(ttl_seconds=120)` + 30s 异步 `heartbeat()`；遇暂停/回溯时先进入 `draining` / `draining_backtrack` 等待在途异步 I/O 落库收据；进入 `waiting_design` / `waiting_downstream` 时释放租约；重启恢复时前置执行 `reconcile()`，`outcome_unknown` 仅冻结所属分支与未结算预占而绝不盲目重发。
3. **离线回归与特征注册表校验**：
   - Stage 0 VCR 故障载荷回放：`python tools/test_runner.py run -- tests/framework/test_stage0_vcr_replay.py -q`
   - 全量非浏览器回归：`python tools/test_runner.py run -- tests/ --ignore-glob="*browser*.py" --ignore=tests/framework/test_workbench_loading.py --ignore=tests/framework/test_workbench_quickstart_and_reader.py -q`
   - 浏览器端到端回归：`python tools/test_runner.py run -- tests/framework/test_workbench_browser.py tests/framework/test_experiment_browser.py -q`
   - 特征注册表校验：`python tools/feature_registry.py validate --repo .`
