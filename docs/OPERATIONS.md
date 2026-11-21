# E-DARA 操作、恢复与安全手册

本手册说明如何配置、运行、监控、排查及安全恢复 E-DARA 科研流程与 Benchmark 评测。

---

## 1. 环境约束与测试入口

1. **受控 Pytest 执行器**：
   仓库根目录 `conftest.py` 加载 `tools/pytest_workspace_guard.py`，禁止在工作区外无标记地直接运行 `pytest`。所有离线测试统一使用：
   ```bash
   python tools/test_runner.py run -- tests/framework/ -q
   ```
   定向测试追加具体文件路径即可；该入口会在带显式租约的临时会话目录内运行，不修改仓库外的研究数据库。
2. **运行时隔离原则**：
   - 运行数据目录（`--root` / `--workspace`）与源码仓库严格分离；不得将真实数据库、凭证、缓存或运行日志放入 `repos/framework/`。
   - PDF 解析使用独立环境（配置 `--parser-config` 或 `--parser-python`），与主推理环境隔离。

---

## 2. 配置冻结与核心参数

运行配置在启动前通过 `edara.framework.policy.runtime.freeze_runtime_config` 校验并冻结为不可变 `execution-config/v1` JSON，避免中途漂移配置污染科学溯源。核心配置项包括：

- **模型配置（Profile）**：
  分别显式绑定生成/Policy/Audit/Review/Arbiter 模型 Profile JSON，不读取隐式全局环境变量或回退到未授权模型。其中轻量模式下 Idea/Method 可配 1 个独立 Reviewer（若启用异源隔离，须与作者模型家族 `model_family` 不同），Proposal 与 Experiment Plan 默认配置 3 个 Reviewer 与 1 个 Arbiter。
- **推荐核心协议组合（当前主线）**：
  - 开题：`startup_contract` 默认 `startup-contract/v2`，`scope_audit_protocol = "minimal-scope-audit/v2"`
  - 候选与监督：`candidate-comparison/v2`（配合 `oversight_protocol = "research-design/v3"`、`supervision_protocol = "bounded-design/v2"`）或 `idea-portfolio/v1`
  - 阶段 Rubric：`stage-rubrics/v9`
  - Policy 上下文：`policy-selection-packet/v7`（触发 `bounded-decision/v2` 与 KV prefix cache 稳定键序 `order_selection_packet_for_cache`）
  - 预算护栏：`budget_microusd` 硬上限 + 可选 `control-cost/v1`（限制纯控制/审计步骤的累计占比）
- **历史兼容原则**：
  已冻结的旧配置与旧 `research.db` 保留原 `runtime_config_schema` 字节与原输出契约版本号（如 `v1..v6`），不得修改历史数据库来适配新协议。

---

## 3. CLI 常用运行与运维命令

### 3.1 Policy 状态查看与恢复（`edara-policy`）

- **只读交付导出（不调模型、不写库）**：
  ```bash
  edara-policy deliver --workspace /path/to/run_dir --output /path/to/export.json
  ```
- **开题预检与幂等启动**：
  ```bash
  edara-policy research-round-preview --workspace /path/to/run_dir --request-file req.json
  edara-policy research-round-start --workspace /path/to/run_dir --preview-file preview.json --idempotency-key <key>
  ```
- **技术故障 / 模型中断恢复（`preview` 后显式 `recover`）**：
  ```bash
  edara-policy technical-recovery-preview --workspace /path/to/run_dir --execution-id <exec_id>
  edara-policy technical-recover --workspace /path/to/run_dir --execution-id <exec_id> \
      --expected-preview-id <pid> --expected-control-revision <rev> \
      --idempotency-key <key> --reason "<explicit reason>"
  ```
- **Plan 授权预检**：
  ```bash
  edara-policy plan-authorization-preview --workspace /path/to/run_dir
  ```

### 3.2 Benchmark 准备与运行（`edara-bench`）

- **KDD IdeaBench**：
  - `ideabench-candidates` / `ideabench-prepare`：从官方校验过的发布数据生成隔离公开课题（仅包含经过边界检查的摘要，严格隔离目标论文）。
  - `ideabench-comparison-prepare`：准备多课题对比队列与每题预算切片。
  - `ideabench-run --case <case.json> --root <run_dir> --config <frozen_cfg.json> [--mode fake|live] [--resume]`：运行单题闭环。
  - `ideabench-direct`：运行同课题、同文献边界的无闭环直出对照臂。
  - `ideabench-import-external`：导入 `evoscientist` 或 `ai-scientist-v2` 外部基线输出。
  - `ideabench-export` / `ideabench-export-ideas` / `ideabench-freeze-evaluation` / `ideabench-freeze-idea-evaluation`：只读导出产物与冻结离线语义评测报告。
- **AI Idea Bench (`aiib`)**：
  - `aiib-prepare`：核验种子材料 SHA-256 并使用本地隔离 PDFium 进行身份筛查（无模型调用）。
  - `aiib-run-batch`：在总预算与 `max_active` 并发限制下调度批量课题。
  - `aiib-export`：导出批次研究结果与账本摘要。

---

## 4. 中断、`unknown` 与安全控制边界

1. **`outcome_unknown` 隔离规则**：
   当外部模型/检索请求因连接断开、读超时或进程终止而未获确切响应时，账本将其标记为 `unknown` 并继续计入已占额度。系统禁止自动盲目重发同一操作，避免重复计费或分裂科学状态；仅对 `not_sent` 且账本确认尚未发出 HTTP 的情形，方可在冻结恢复配置允许时做有界重试。
2. **输出语法与字段有界纠错**：
   针对模型偶发的截断或 JSON 闭合异常，系统先尝试确定性局部 JSON 语法闭合修复（`execution/json_syntax.py`）；若结构或引用字段仍不合规，在严格关联原 `raw_id` 与不改变已有科学结论的前提下执行有界单次 `output-correction` 修复尝试，耗尽上限则停止并暴露可读故障原因。
3. **协同停止与租约保护（`Pause` / `Stop`）**：
   外部并发操作、预算修订或故障排查前应先通过控制状态暂停（`runtime_paused`）或停止任务；未持有有效操作租约（lease）的写入请求会被 `RuntimeService` 拒绝。
4. **实验执行门槛**：
   默认的科研交付目标止步于经过独立审查的 Proposal 或 Experiment Plan；涉及容器/SSH/文件修改的 `experiments/` 执行动作必须有明确的授权范围与完成核验。

---

## 5. 本地研究工作台（Workbench UI）、下游实验联调与单步剖析

- **零参数启动交互式 Workbench UI**：
  ```bash
  edara-ui                                        # 默认使用 EDARA_DATA_ROOT 或 ./workspaces
  edara-ui --data-root /path/to/data --port 8765  # 挂载多课题根目录（支持向导新建与一键启动）
  edara-ui --workspace /path/to/run_dir           # 挂载单个已有课题工作区
  ```
  - 工作台提供一键模型预设装配（`/api/quick-setup/apply`，临时会话密钥仅驻留进程内存不落盘）、一键开题与首轮启动向导（`/api/quick-start-topic`）、5 阶段人类可读成果阅读器（`#/reader` / `/api/runs/{run_id}/reader-bundle`）及 `/api/events/{run_id}` SSE 实时状态流。
  - 所有读取走 SQLite 文件头 + WAL/SHM 指纹缓存校验（外部连接写入立即失效），写操作均经 `RuntimeService` 生成幂等回执。
- **下游实验系统解耦联调（`edara-policy downstream-*`）**：
  ```bash
  # 1. 导出当前合格/最新 ExperimentPlan 或 Proposal 供下游实验执行器消费
  edara-policy downstream-export --workspace /path/to/run_dir --output handoff.json

  # 2. 回传下游实验结果反馈，解锁 qualified-research-reopen/v1 修订闭环
  edara-policy downstream-feedback --workspace /path/to/run_dir \
      --feedback-file feedback.json --idempotency-key fb-001
  ```
- **Policy 单步性能剖析（不发真实网络请求）**：
  使用 `tools/framework_profile_step.py` 针对已保存 SQLite 副本做 cProfile 剖析或耗时对比，原数据库以只读方式挂载，不删除任何科研记录或触发真实模型 API。
