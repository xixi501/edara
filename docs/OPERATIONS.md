# E-DARA 操作、工作台与运维手册（Operations Manual, v2.3）

本手册说明如何完成 Docling 权重绑定与并发槽位调优、装配实弹跨家族模型配方、启动交互式研究工作台、使用 `edara-policy` 与 `edara-bench` 运维、对接 `/v2` 下游自动实验系统（含预实验 Go/Pivot/Kill 分流），以及在只读安全边界下处理恢复与故障排查。

---

## 1. 环境初始化与交互式研究工作台（`quickstart_live.py` / `edara-ui`）

### 1.1 双虚拟环境隔离说明与 Docling 权重绑定

请先按 [`README.md`](../README.md) 步骤 1 创建独立的 `.venv-core`（核心框架与工作台：`numpy==2.1.3`、`jsonschema==4.23.0`）与 `.venv-parser`（PDF 解析器：`docling==2.113.0`、`numpy==2.5.4`），二者因依赖版本隔离不可混装。

`p1a/parser.py:DoclingParser` 运行时会强制校验 `parser-resources/resource-manifest.json` 内的本机 Python 版本、解析环境包版本字典与全部模型文件 SHA-256（且禁止目录内存在软链接）。使用 `tools/prepare_parser_resources.py` 完成绑定：

```bash
# 方式 A：使用离线权重压缩包 edara-docling-weights-v2.113.0.tar.gz（368 MB，解压后 401 MB）
mkdir -p ./parser-resources
tar -xzf /path/to/edara-docling-weights-v2.113.0.tar.gz -C ./parser-resources
.venv-core/bin/python tools/prepare_parser_resources.py \
  --parser-python ./.venv-parser/bin/python \
  --resources-dir ./parser-resources \
  --skip-download \
  --max-slots 3 \
  --write-config ./parser_config.json

# 方式 B：在线环境自动下载锁定版本模型并生成本机指纹（去掉 --skip-download）
.venv-core/bin/python tools/prepare_parser_resources.py \
  --parser-python ./.venv-parser/bin/python \
  --resources-dir ./parser-resources \
  --max-slots 3 \
  --write-config ./parser_config.json
```

> **常驻多槽解析池调优**：默认启用常驻温热 `docling_child.py --worker` 池（`warm_pool=True`、`max_slots=3`，可通过环境变量 `EDARA_PARSER_SLOTS=1..8` 调整）。内存充裕的服务器（>=16 GB 空闲内存）推荐 `EDARA_PARSER_SLOTS=3`；小内存机器可设为 `1` 或 `2`。

### 1.2 启动工作台

```bash
# 方式 A（推荐）：自动导入脱敏 4 层实弹配置、绑定 parser_config 并启动可写工作台
cp tools/live_config_template.json ./my_live_config.json
export AUTODL_API_KEY="<your-key>"        # 替换为你在 my_live_config.json 中声明的 credential_env
export OPENALEX_MAILTO="you@example.org"
export CROSSREF_MAILTO="you@example.org"
.venv-core/bin/python tools/quickstart_live.py workbench \
  --data-root ./my_research \
  --config ./my_live_config.json \
  --parser-config ./parser_config.json \
  --port 8765

# 方式 B：挂接离线示范课题工作区（自动严格只读保护，并预加载中文译文缓存）
.venv-core/bin/python tools/quickstart_live.py workbench \
  --data-root ./my_research \
  --config ./my_live_config.json \
  --parser-config ./parser_config.json \
  --demo-workspace ./demo_t1/workspace \
  --demo-translation-cache ./demo_t1/translation_cache \
  --port 8765

# 方式 C：原生 edara-ui CLI（默认挂载 ./workspaces 或 EDARA_DATA_ROOT）
edara-ui --data-root ./my_research --parser-config ./parser_config.json --p2-parser-config ./parser_config.json --port 8765

# 方式 D：内测多用户平台模式（邀请码注册 + 加密 BYOK 金库 + 跨用户隔离 + 并发排队）
export EDARA_SECRET_MASTER_KEY="<at-least-16-char-random-master-key>"
export EDARA_INVITE_CODES="EDARA-LAB-2026:25"
edara-ui \
  --host 127.0.0.1 --port 8765 \
  --data-root ./beta_data \
  --workspace ./demo_t1/workspace \
  --parser-config ./parser_config.json --p2-parser-config ./parser_config.json \
  --beta-auth \
  --max-global-runs 8 --max-user-runs 2 --max-upload-mb 30
```

> **独立容器化内测部署与统一 7 角色配置**：
> - 仓库根 `deploy/` 提供非 `root` 容器与编排模板（`deploy/Dockerfile.beta`、`deploy/docker-compose.beta.yml`、`deploy/nginx.beta.conf.example`、`deploy/.env.beta.example`），支持将内测工作台与日常开发工作区彻底物理隔离；默认开启 `EDARA_MAX_GLOBAL_RUNS=8`、`EDARA_MAX_USER_RUNS=2`、`EDARA_PARSER_SLOTS=4`。
> - 在 `--beta-auth` 内测模式下，所有模型与密钥配置收敛为左侧唯一入口 **「🔑 模型与 API 配置」**（`GET /api/role-config`、`POST /api/role-config/apply`、`POST /api/role-config/test`）：逐一列出全部 7 个系统角色（主笔、快速抽取与翻译、独立盲审 1–3、仲裁与蕴含核验、替补评审席），每个角色均可混用不同厂商的公网 HTTPS OpenAI 兼容端点与各自独立 Fernet 加密密钥（支持顶部聚合商单 Key 一键填充与单角色/全角色实时连通探测）。

### 1.3 四大主视图与工作流

工作台提供 **4 个主路由**（`#/reader`、`#/process`、`#/batches`、`#/resources`）：

1. **一键装配与开题向导（Quick Setup & Quickstart）**：
   点击侧边栏顶部 **「＋ 新建研究」**，选择预设模板或 `quickstart_live.py` 导入的 `edara-v22-verified-live` 组合，并选择 `execution_profile`：
   - **`linear_fast`**（`1/0/0` 上限）：日常单假设默认档位，全阶段锁定 3 席独立盲审 + `arbiter` 与 Stage 3 定向查新（Stage 0–5 硬顶 `LINEAR_FAST_STAGE_0_TO_5_MAX_CALLS = 100`，含 Stage 5b 额外 `20` 次总上限 `120`）；
   - **`tree_research`**（`6/2/2` 上限）：开启受控跨阶段 `fork` 回溯与人工设计等待（`waiting_design`）；
   - **`rsi_closed_loop`**（默认 `6/2/2`，显式授权高预算时 `10/3/2`）：开启下游实验闭环长程等待（`waiting_downstream`）。
   *(临时会话 API Key 仅驻留当前服务进程内存，绝不落盘；译文侧车缓存写往 `<data_root>/.workbench/translation_cache/`，绝不污染 `<workspace>/deliveries/`。)*
2. **「研究报告（`#/reader`）」**：
   - 展示 4 阶段交付进度条、**认识论占比条（Epistemic Breakdown Bar）**、`outcome_disposition` 与新颖性验证徽章（`VERIFIED_NOVEL` / `UNVERIFIED_EXHAUSTION` / `DUPLICATE_FOUND`）；
   - 呈现可选 **Pilot Probe 门控卡片**、**`Core` / `Extended` 实验臂徽章**、**3 段 GPU-hour 预算账本**与 `[1]..[N]` 正文内联引文抽屉；支持纯中文 / 中英对照 / English 一键切换，并支持导出 `.md`、独立 HTML 或 `edara.downstream-experiment-handoff/v2` JSON。
3. **「树演进与过程（`#/process`）」**：
   - 顶部呈现 **分支演进谱系（Branch Lineage Graph）**，展示 `research_tree_branches` 父子分叉关系、检查点度量与 Tier A/B `reopen_triggers`（支持工作台人工确认 Tier B 触发器）；
   - 下方标签页提供候选与证据检索（`evidence`）、方案编辑（`design`）、多家族独立评审（`reviews`）与运行/预算控制（`runtime`）。
4. **「批量执行（`#/batches`）」与「模型与资源（`#/resources`）」**：
   - 统一管理多课题受控批处理调度、4 层能力角色配置组合、资源清单登记与授权范围核验。

---

## 2. 运行配置冻结与推荐跨家族配模配方

### 2.1 当前主线协议栈（v2.2）

每次运行经 `edara.framework.policy.runtime.freeze_runtime_config` 校验并冻结为不可变 `execution-config/v1` 快照：

- **开题**：`startup-contract/v2` + `minimal-scope-audit/v2`
- **证据与构思**：`unified-evidence/v1`（RCS 重排 + 常驻多槽温热 Docling 解析池 `EDARA_PARSER_SLOTS=3` + 跨家族 `EntailmentVerifier` `p1a-entailment/v1`）+ `candidate-comparison/v2` + `preflight-audit/v3`（含预实验门控、三段预算账本与行内引用零幻觉校验）+ 3 标签认识论校验
- **树编排与评审**：`tree-pipeline/v2` + `review-panel-roles/v1`（`novelty_advocate` / `rigor_falsifiability` / `feasibility_pilot_auditor` + `ROLE_PANEL_SCHEMA_GUARD`）+ `stage-rubrics/v11` + `panel-resilience/v1` + `budget-reserve/v1`
- **传输韧性与 RSI**：`model-transport-recovery/v1`（`providers/resilience.py`）+ `edara.downstream-experiment-handoff/v2`（含 `execution_phases`）+ `edara.downstream-result-feedback/v2`（支持 `execution_phase="pilot_probe"` Go/Pivot/Kill 分流）

### 2.2 推荐实弹跨家族配模配方与避坑清单

参考 [`tools/live_config_template.json`](../tools/live_config_template.json)，实现高完成率、零 `outcome_unknown` 与典型 `$0.25–$0.40/课题` 成本的关键参数如下：

| 语义角色 | 推荐模型策略 | `structured_output.mode` 与 `thinking` 建议 | 原因与避坑点 |
| :--- | :--- | :--- | :--- |
| **`author_reasoning`** | 强推理长输出模型（如 DeepSeek / Claude / GPT / Gemini 旗舰） | `thinking: enabled` + `reasoning_in_output: true` + `json_object`（`max_tokens: 24576`） | 深度思考模型在部分 OpenAI 兼容网关上与严格 `json_schema` 冲突，改用 `json_object` + 本地 Pydantic/diff 1-shot 修复稳定率最高 |
| **`fast_extract`** | 低延迟高吞吐结构化抽取模型 | `thinking: disabled` + `json_schema`（`max_tokens: 12288`） | 段落原子化（atomize/link）不需长思考，关闭 thinking 可显著提速 |
| **`verifier_model_config`** | **必须与 `fast_extract` 属于不同 `model_family`** | `thinking: disabled` + `json_object` | 严格触发跨家族蕴含核验（同家族会触发 `review_independence` 拦截） |
| **`review_panel`（3 主席）** | **3 个真实独立 `model_family`**（至少 1 个不同于作者） | `thinking: disabled` + `json_schema`（`max_tokens: 16384`） | 依次绑定 `novelty_advocate` / `rigor_falsifiability` / `feasibility_pilot_auditor`，内置 `ROLE_PANEL_SCHEMA_GUARD` 保证嵌套枚举稳定合规 |
| **`standby_review_panel`（2 替补）** | 2 个不同家族备用模型 | 配合 `review_panel_resilience: "panel-resilience/v1"` | 当任一主席触发确定性 `401/403`/`output_contract_blocked` 时自动无损替补，避免单席偶发格式波动影响整体交付 |
| **`arbiter`** | 低延迟强逻辑跨家族模型 | `thinking: disabled` + `json_schema` | 当 3 席对任一准则出现非全票分歧时执行对称仲裁 |

> **替换为任意 OpenAI 兼容公网 HTTPS 网关（OpenAI / GLM 官方 / DeepSeek 官方 / Kimi 官方 / Gemini / 百炼 / 硅基流动 / OpenRouter）**：框架完全网关无关；`providers/live.py` 已自动为 OpenAI `gpt-5`/`o1`/`o3`/`o4` 系列切换 `max_completion_tokens` 并省略不兼容的自定义 `temperature`，统一角色配置入口亦为常见官方模型（`gpt-4o`、`deepseek-chat`、旧版 `glm-4-*`、`qwen-max/plus/turbo` 等）自动收敛安全输出上限。

---

## 3. CLI 常用运维、离线核验与下游联调（`edara-policy`）

### 3.1 树流水线运行、状态查看与交付

```bash
# CLI 一键跑通单题实弹闭环（含自动 verify-ledger 与 /v2 导出）
.venv-core/bin/python tools/quickstart_live.py run \
  --workspace-root ./live_runs \
  --config ./my_live_config.json \
  --parser-config ./parser_config.json \
  --budget-usd 1.50 \
  --topic "Your research topic"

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

# 2. 回传外部实验结果 (edara.downstream-result-feedback/v2)
edara-policy downstream-feedback \
  --workspace /path/to/run_dir \
  --feedback-file feedback.json \
  --idempotency-key exp-feedback-001
```

#### 预实验门控回传示例（`execution_phase="pilot_probe"`）

当导出的 `handoff.json` 中 `execution_phases.pilot_probe` 非空时，下游执行器先在隔离的 `pilot_split_id` 上跑有界预实验，并回传以下 JSON：

```json
{
  "schema_version": "edara.downstream-result-feedback/v2",
  "handoff_sha256": "<from handoff.json>",
  "plan_version_id": "<from handoff.json>",
  "execution_phase": "pilot_probe",
  "pilot_decision": "go",
  "status": "completed",
  "dataset_split_id": "<pilot_split_id>",
  "observed_metrics": {"pilot_recall_gain": 0.024, "gate_variance": 0.08},
  "attestation": {
    "tier": "tier_a_host_manifest",
    "metrics_manifest_path": "/path/to/metrics_manifest.json"
  }
}
```

- **`pilot_decision = "go"`**：仅记录 `pilot_split_id` 已暴露并返回 `status = "pilot_passed_ready_for_core"`，**绝不将主假设提前标记为 `empirically_validated = true`**，继续解锁 `core_decisive_test`；
- **`pilot_decision = "pivot"`**：Tier A 验真后自动 8 步唤醒上游 `method` / `experiment_plan` 分支进行受控修订（Tier B 写入 `reopen_triggers` 待人工确认）；
- **`pilot_decision = "kill"`**：Tier A 验真后直接将归因升格至 `core_hypothesis`，唤醒上游 `idea` 阶段生成替代机制分支。

*(完整端到端模拟测试见 `tests/framework/test_v22_pilot_probe_and_tiers.py` 中的 Go/Pivot/Kill 往返用例。)*

### 3.3 传输恢复与预算追加命令

```bash
# 模型传输层故障预览与恢复（仅针对确认未发送/可恢复传输错）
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

- **KDD IdeaBench**：`ideabench-prepare` / `ideabench-comparison-prepare` → `ideabench-run` / `ideabench-direct` / `ideabench-import-external` → `ideabench-export` / `ideabench-freeze-evaluation`。
- **AI Idea Bench (`aiib`)**：`aiib-prepare` → `aiib-run-batch` → `aiib-export`（校验种子文献 SHA-256，支持预算帽与受控并发）。

---

## 5. 只读保护、崩溃恢复边界与常见问题速查

### 5.1 常见部署与运行问题排查

| 报错 / 现象 | 根因 | 解决方法 |
| :--- | :--- | :--- |
| **`parser_environment_invalid` / `parser_resources_invalid`** | `resource-manifest.json` 绑定的 Python/包版本或文件 SHA-256 与当前机器不一致，或目录内存在软链接 | 重新执行 `tools/prepare_parser_resources.py --parser-python <local_parser_py> --resources-dir <dir> --skip-download --write-config ./parser_config.json` |
| **`review_independence`** | `verifier` 与 `fast_extract` 同家族，或 `review_panel` 不足 3 个独立家族 | 检查 `my_live_config.json` 中各角色的 `model_family` 字段，确保跨家族隔离 |
| **`output_contract_blocked`（审稿席）** | 部分网关在 `json_object`/`prompt` 模式下未严格约束嵌套枚举 | 确保开启 `review_panel_resilience: "panel-resilience/v1"` 并配置 2 席 `standby_review_panel`，同时为审稿席启用 `json_schema` |
| **`outcome_unknown`** | HTTP 发出后遇真超时/断连，供应商可能已扣费 | **严禁盲目重发**；系统自动冻结所属分支与未结算预占，查明上游账单后使用 `model-recovery-preview` 处置 |
| **arXiv / Semantic Scholar 检索慢或 429** | 未配置礼貌池邮箱或 S2 Key | 导出环境变量 `OPENALEX_MAILTO`、`CROSSREF_MAILTO` 与可选 `SEMANTIC_SCHOLAR_API_KEY` |
| **单篇超长综述 PDF 解析超时（600s）** | 偶发 10MB+ 多图表综述 PDF 在 CPU 上耗时极长 | 保持 `EDARA_PARSER_SLOTS=3`（其余两槽不阻塞）；若特定超大 PDF 需放宽上限可调高 `parser_config.timeout` |

### 5.2 只读保护与离线回归命令

1. **只读防线与 `409 Conflict`**：`storage/readonly.py` 强制 `?mode=ro` + `PRAGMA query_only=ON`，`LegacyReadOnlyAdapter` 零写入兼容历史工作区；对只读工作区发起写请求一律返回 `409 Conflict`。
2. **长程租约与崩溃恢复**：`RuntimeService` 维持 `claim_owner(ttl_seconds=120)` + 30s 异步 `heartbeat()`，遇暂停/回溯先 `draining` 排空，重启前置执行 `reconcile()`。
3. **离线回归与 CI 门禁命令**：
   - 开箱工具与闭集门禁：`python tools/test_runner.py run -- tests/framework/test_handover_tools.py tests/framework/test_feature_registry.py -q`
   - 离线故障载荷 VCR 回放：`python tools/test_runner.py run -- tests/framework/test_stage0_vcr_replay.py -q`
   - 全量框架回归：`python tools/test_runner.py run -- tests/framework/ -q`
   - 特征注册表校验：`python tools/feature_registry.py validate --repo .`
