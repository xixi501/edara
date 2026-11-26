# E-DARA 操作、工作台与恢复手册（Operations Manual）

本手册说明如何启动交互式研究工作台、配置模型通道、使用命令行运维与 Benchmark 工具、对接下游自动实验系统，以及安全处理中断恢复。

---

## 1. 交互式研究工作台（`edara-ui`）

### 1.1 启动方式

```bash
# 方式 A：零参数启动（推荐新用户，自动创建并挂载 ./workspaces 或读取 EDARA_DATA_ROOT）
edara-ui

# 方式 B：指定自定义多课题数据根目录与端口（支持在界面内一键配模与新建课题）
edara-ui --data-root /path/to/workbench_data --host 127.0.0.1 --port 8765

# 方式 C：只读查看/管理单个或多个已有课题工作区
edara-ui --workspace /path/to/topic_run_1 --workspace /path/to/topic_run_2
```

### 1.2 工作台核心工作流

1. **一键装配模型通道（Quick Setup）**：
   点击侧边栏顶部 **「🚀 快速启动研究」**，在步骤 1 中选择预设模板：
   - **阿里云百炼 DashScope 推荐组合**：使用 `DASHSCOPE_API_KEY` 自动装配跨模型家族的生成作者与三独立评委；
   - **通用 OpenAI 兼容网关**：支持自定义 `Base URL` 与主/评委模型名；
   - **离线快速体验模式（Fake 夹具）**：无需任何 API 密钥、零费用秒级体验完整五阶段流程。
   *(注：若服务器未预先导出环境变量，可在向导中填入临时会话 API Key，该密钥仅驻留当前服务进程内存，绝不落盘。)*
2. **一键开题与自动推进（Quick Start）**：
   填写研究主题、可选实验约束、预算上限（USD）及可选种子 PDF，勾选自动推进后点击启动。系统自动完成 `bootstrap（开题契约与范围审计）→ research_round_start（首轮初始化）→ PolicyLoop 后台探索`，并跳转至 **「成果阅读（`#/reader`）」** 实时展示进度。
3. **阅读与导出成果（Reader View）**：
   - 顶部展示 5 阶段可视化进度条（文献证据 → Idea → Method → Proposal → Experiment Plan）；
   - 正文以人类友好的结构化章节呈现各阶段核心假说、方法协议、最小对照实验与证伪判据，点击任意文献引用芯片即可即时打开原文摘录抽屉；
   - 工具栏支持一键下载完整 `.md` 研究报告、复制全文或导出下游实验联调 `.json` 契约。

---

## 2. 运行配置冻结与推荐协议

通过 CLI 或工作台发起的每次正式运行都会经 `edara.framework.policy.runtime.freeze_runtime_config` 校验并冻结为不可变 `execution-config/v1` 快照：

- **角色模型隔离**：显式绑定 Policy、Topic Planner、Audit、Author、Reviewer 与 Arbiter 的冻结 Profile，禁止隐式回退到未声明模型。Idea/Method 轻量评审要求异源模型家族（`model_family`），Proposal 与 Experiment Plan 要求 3 名独立 Reviewer + 1 名 Arbiter。
- **主线协议组合**：
  - 开题：`startup-contract/v2` + `minimal-scope-audit/v2`
  - 候选探索与监督：`candidate-comparison/v2`（含 `corpus_evidence`）+ `research-design/v4`（有界反例查新与最邻近开放 PDF 自动全文准入，向下兼容 `v1..v3`）+ `design-repair-routing/v4`
  - 评审与写作防退化准则：`stage-rubrics/v10`（含 `preflight_audit`、辅助算力全量核算、交互模态兼容与指标非循环门禁，兼容 `v1..v9`）+ `design-preservation/v1` + `goal-context/v7`
  - 模型无关传输与评审韧性：`wire-channel-downgrade/v1` + `prose-format-adaptation/v1` + `output-correction/v13` / `output-correction/v14` + `panel-resilience/v1`
  - 上下文与预算护栏：`policy-selection-packet/v7`（KV 前缀缓存对齐）+ `budget_microusd` 硬上限 + `budget-reserve/v1` + 可选 `control-cost/v1`

---

## 3. CLI 常用运维与下游联调（`edara-policy`）

### 3.1 只读进度交付与状态检查

```bash
# 查看当前工作区状态摘要（不调模型、不改库）
edara-policy state --workspace /path/to/run_dir

# 导出内容寻址的 JSON + 独立 HTML 研究交付包
edara-policy deliver --workspace /path/to/run_dir --output /path/to/export_dir
```

### 3.2 下游自动实验系统解耦联调（`downstream-*`）

```bash
# 1. 导出当前合格/最新 ExperimentPlan 或 Proposal 为标准 JSON 契约 (edara.downstream-experiment-handoff/v1)
edara-policy downstream-export --workspace /path/to/run_dir --output handoff.json

# 2. 回传外部实验结果反馈 (edara.downstream-result-feedback/v1)，登记 R1/R2 审计回执并解锁受控重开
edara-policy downstream-feedback \
  --workspace /path/to/run_dir \
  --feedback-file feedback.json \
  --idempotency-key exp-feedback-001
```

### 3.3 中断恢复与预检命令

```bash
# 技术故障或连接中断恢复（先只读 preview，核对无误后显式 recover）
edara-policy technical-recovery-preview --workspace /path/to/run_dir --execution-id <exec_id>
edara-policy technical-recover --workspace /path/to/run_dir --execution-id <exec_id> \
  --expected-preview-id <pid> --expected-control-revision <rev> \
  --idempotency-key <key> --reason "Recover after transient provider timeout"

# 预算追加授权
edara-policy budget --workspace /path/to/run_dir --run <policy_run_id> \
  --amount-microusd 500000 --reason "Authorize ExperimentPlan review completion"
```

---

## 4. Benchmark 受控评测（`edara-bench`）

- **KDD IdeaBench**：
  - `ideabench-prepare` / `ideabench-comparison-prepare`：从校验通过的公开数据生成严格防泄漏课题包；
  - `ideabench-run` / `ideabench-direct` / `ideabench-import-external`：运行完整闭环臂、单轮直出基线或导入外部 Agent（`evoscientist`、`ai-scientist-v2`）结果；
  - `ideabench-export` / `ideabench-freeze-evaluation`：只读导出产物并冻结语义与盲评报告。
- **AI Idea Bench (`aiib`)**：
  - `aiib-prepare` → `aiib-run-batch` → `aiib-export`：校验种子文献 SHA-256，在预算帽与受控并发下批量运行并导出脱敏账本统计。

---

## 5. 安全恢复边界与性能诊断

1. **`outcome_unknown` 预占保护**：请求超时或进程异常退出产生 `unknown` 状态时，系统保留该笔费用预占并禁止自动盲目重发同一付费操作；若经核验由后续恢复契约（`retained_billing_liabilities`）合法覆盖，计划交付收尾检查会自动识别而不篡改原始账本。
2. **输出格式有界纠错**：偶发 JSON 截断先由 `execution/json_syntax.py` 做确定性语法闭合；若字段或引用仍不满足契约，在严格绑定原 `raw_id` 的前提下最多执行一次有界格式纠错。
3. **离线测试与单步剖析**：
   - 受控回归测试：`python tools/test_runner.py run -- tests/framework/ -q`
   - SQLite 单步性能剖析：`python tools/framework_profile_step.py`（针对只读副本做零网络开销耗时诊断）。
