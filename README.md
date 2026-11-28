# E-DARA · Evidence-Driven Autonomous Research Agent (v2.2)

<p align="left">
  <img src="https://img.shields.io/badge/python-3.10%2B-245fce?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/architecture-TreePipeline%20v2.2-257452?style=flat-square" alt="TreePipeline v2.2">
  <img src="https://img.shields.io/badge/storage-32%20SQLite%20Tables-1d4aa4?style=flat-square" alt="32 SQLite Tables">
  <img src="https://img.shields.io/badge/license-MIT-5e6c82?style=flat-square" alt="MIT License">
</p>

**E-DARA**（`e-dara-autoresearch`）是一个**证据受限、跨家族角色平衡独立评审驱动、可回溯可审计的科研设计智能体框架（v2.2）**。

系统采用 **有界检查点树 + 作用域受限重开 + 三档执行配置（`TreePipelineEngine`, `tree-pipeline/v2`）** 架构，将开题范围契约、多源证据准入与常驻多槽 PDF 解析、对抗性多方向构思、三席角色平衡盲审、可选有界预实验门控与分层确认性实验计划、微美元预占账本以及收敛式研究工作台解耦，在可控成本（典型 `\$0.25–\$0.40/课题`）与严格可信边界内产出人类可读、可直接交接下游实验执行器的完整科研方案（`Idea → Method → Proposal → Experiment Plan`）。

> **接手人快速导航（双受众入口）**
> - **面向人类工程师 / 研究者**：从本文件下方的 **「15 分钟从零跑通首个完整闭环」** 开始，详参 [操作与实弹复现手册 (`docs/OPERATIONS.md`)](docs/OPERATIONS.md) 与 [里程碑与接手路线图 (`docs/TASKS.md`)](docs/TASKS.md)。
> - **面向 Coding Agent（Codex / Claude Code / Cursor / Antigravity）**：打开仓库后请优先阅读根目录 **[`AGENTS.md`](AGENTS.md)**（内置仓库代码地图、8 条不可触碰红线、最小验证命令矩阵与 v2.3 / 实验闭环源码坐标），再按需查阅 [`docs/CONTEXT.md`](docs/CONTEXT.md)、[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与 [`evaluation/manifests/feature-registry-v1.json`](evaluation/manifests/feature-registry-v1.json)。

---

## 为什么需要 E-DARA？（v2.2 架构级解法与实测基线）

| 传统科研 Agent 的常见痛点 | E-DARA v2.2 的架构级解法 |
| :--- | :--- |
| **文献幻觉与正文引用稀疏** | **统一证据准入 + 内联引文溯源（`unified-evidence/v1` + `preflight-audit/v3`）**：多源检索经时间截止与目标防泄漏过滤、RCS 重排与**常驻 3 槽 Docling 温热解析池**解析后，由跨家族 `EntailmentVerifier` 逐条校验；作者上下文联表注入 `paper_directory`/`citation_label`，强制零幻觉内联 `(ev-...)` 引用 |
| **审稿同质化与保守坍缩** | **三席角色平衡跨家族盲审（`review-panel-roles/v1` + `stage-rubrics/v11`）**：3 个真实独立模型家族共享完全相同的盲审 `ReviewPacket`，分别绑定 SHA-256 冻结的 `novelty_advocate`、`rigor_falsifiability`、`feasibility_pilot_auditor` 角色透镜与对称 `Arbiter` 仲裁，防止为求安全削弱核心新颖度 |
| **实验计划臃肿或滥用预实验偷懒** | **分层实验计划 + 可选有界预实验门控（`ExperimentTiersSpec` + `PilotProbeSpec`）**：将精简的 `Core Decisive Test` 与条件触发的 `Optional Extended Ablations` 解耦为 3 段 GPU-hour 账本；仅在存在高信息价值（VoI）不确定性时挂载 `<=20%` 预算且与主测试集严格隔离的 `pilot_probe`，支持 `/v2` 下游 `go` / `pivot` / `kill` 分流唤醒 |
| **盲目重跑与长程崩溃失控** | **有界 `fork`-only 检查点树（`TreePipelineEngine`）**：支持 `linear_fast` / `tree_research` / `rsi_closed_loop` 三档配置与 4 维硬熔断；`panel-resilience/v1` 与 `budget-reserve/v1` 保障实弹高完成率，`outcome_unknown` 严格冻结绝不盲重发 |
| **外部实验反馈劫持假设** | **双轨 RSI 信任边界（`downstream-handoff/v2` & `feedback/v2`）**：区分宿主签章 Tier A（`metrics_manifest.json` + `Decimal` 数值锁自动 8 步唤醒）与隔离 Tier B（`[UNVERIFIED_EXTERNAL_FEEDBACK]` 写入不可变 `reopen_triggers` 待人工确认） |

### v2.2 实测基线摘要（4 个未见课题 `T1–T4`，零重叠双外部裁判 + 本地 GPU 零 LLM 审计）
- **端到端闭环交付**：`4/4 plan_delivered`、`0 outcome_unknown`、预算与定量证伪合规率 **`4/4 (100%)`**、状态误报 **`0/485 (0%)`**；
- **新颖度与去重（ClaimNov）**：均分 **`0.6781`**（较 v2.1 `+0.1194`，五系统第 1），强重叠否决 **`0/4`**，平均强重叠声明 `0.50`；
- **可行性与引文核验**：AlphaIdeaBench 可行性 **`3.812` (`T1–T2`) / `3.875` (`T1–T4`)**（五系统第 1）；本地 GPU `programmatic_nli` 可核查引文声明 **`15` 条**（较 v2.1 提升 `3.75x`），`DeBERTa-xlarge-MNLI` 引文准确率 **`0.906`**；
- **解析与全流程速度**：常驻 3 槽 Docling 使常规课题 Stage 2 解析耗时降至 **`97s–208s`**（2.5x–5.8x 提速）；全流程示例（`T3`）耗时 **`11.4 分钟`**、成本 **`\$0.255`**、`0/12` 审稿拦截。

---

## 15 分钟从零跑通首个完整闭环

### 步骤 1：克隆仓库并创建双隔离 Python 环境（核心环境 + PDF 解析环境）

> **重要**：核心框架（`numpy==2.1.3`、`jsonschema==4.23.0`）与本地 Docling PDF 解析器（`docling==2.113.0`、`numpy==2.5.4`）存在依赖版本隔离，**必须安装到两个独立虚拟环境**。

```bash
git clone https://github.com/xixi501/edara.git
cd edara
# 如需锁定已验收基线版本：
git checkout v2.2-closed-loop-verified

# 1) 核心与工作台环境（Python 3.10+，推荐 3.12 / 3.13）
python3 -m venv .venv-core
source .venv-core/bin/activate
pip install --upgrade pip
pip install -e ".[dev,framework,ui]"

# 2) 独立 Docling PDF 解析环境（不与 core 共用）
python3 -m venv .venv-parser
.venv-parser/bin/pip install --upgrade pip
.venv-parser/bin/pip install -r requirements/framework-parser.lock.txt
```

### 步骤 2：初始化并绑定本机 Docling 权重（支持离线包 5 秒绑定 / 在线下载）

`DoclingParser` 要求 `parser-resources/resource-manifest.json` 严格绑定**本机 `.venv-parser` 的 Python 版本、包版本与全部模型文件 SHA-256**。使用仓库自带的 `tools/prepare_parser_resources.py` 一键完成：

```bash
# 方式 A（推荐）：如果你拿到了离线权重包 edara-docling-weights-v2.113.0.tar.gz（401 MB）
mkdir -p ./parser-resources
tar -xzf /path/to/edara-docling-weights-v2.113.0.tar.gz -C ./parser-resources
.venv-core/bin/python tools/prepare_parser_resources.py \
  --parser-python ./.venv-parser/bin/python \
  --resources-dir ./parser-resources \
  --skip-download \
  --write-config ./parser_config.json

# 方式 B：机器可直接访问 HuggingFace，自动拉取锁定版本模型并生成指纹
.venv-core/bin/python tools/prepare_parser_resources.py \
  --parser-python ./.venv-parser/bin/python \
  --resources-dir ./parser-resources \
  --write-config ./parser_config.json
```

运行成功后将输出 `status: "verified"`，并在 `./parser_config.json` 写出包含本机 `resources_sha256`、`max_slots: 3`、`warm_pool: true` 的就绪配置。

### 步骤 3：零费用离线回归与端到端冒烟自检（~10 秒，\$0 API 费）

```bash
# 1) 跑通新增交接工具与核心 v2.2 单测
.venv-core/bin/python tools/test_runner.py run -- \
  tests/framework/test_handover_tools.py \
  tests/framework/test_feature_registry.py \
  tests/framework/test_v22_pilot_probe_and_tiers.py \
  tests/framework/test_v22_role_balanced_review.py \
  tests/framework/test_v22_grounding_and_dossier.py \
  tests/framework/test_v22_parser_pool.py -q

# 2) 运行零费用 fake-mode 完整闭环冒烟（Stage 0->5b + 3 席盲审 + verify-ledger + /v2 交接导出）
.venv-core/bin/python tools/quickstart_live.py offline-smoke --work-dir ./.edara_smoke
```

看到 `"status": "plan_delivered"` 且 `"ledger_ok": true` 即说明核心框架安装完好。

### 步骤 4：配置 API Key 并复现真实闭环（Workbench 界面 / CLI 任选其一）

1. 复制脱敏实弹模板到仓库外或本地未跟踪路径并按你的网关修改 `base_url` / `model` / `credential_env`：
   ```bash
   cp tools/live_config_template.json ./my_live_config.json
   # 仅通过环境变量注入密钥，绝不把明文 Key 写入 JSON 或 Git
   export AUTODL_API_KEY="<your-key>"            # 或你在 my_live_config.json 中指定的 credential_env
   export SEMANTIC_SCHOLAR_API_KEY="<optional>"  # 可选，提高学术检索限额
   export OPENALEX_MAILTO="you@example.org"
   export CROSSREF_MAILTO="you@example.org"
   export EDARA_PARSER_SLOTS=3
   ```
2. **入口 A：一键拉起预配好的可写 Workbench（可选挂载 `T1` 离线示范课题预览效果）**
   ```bash
   # 如收到了示范课题包 edara-v22-demo-T1-tts.tar.gz，可先解压到 ./demo_t1
   .venv-core/bin/python tools/quickstart_live.py workbench \
     --data-root ./my_research \
     --config ./my_live_config.json \
     --parser-config ./parser_config.json \
     --port 8765
   # 如需挂载示范课题（自动只读保护并预加载中文译文缓存）：
   # 额外追加 --demo-workspace ./demo_t1/workspace --demo-translation-cache ./demo_t1/translation_cache
   ```
   浏览器打开 `http://127.0.0.1:8765`，左上角点击 **「＋ 新建研究」**，选择预置的 `edara-v22-verified-live` 配置，填入研究题目与预算上限（建议 `\$1.50`）即可全自动完成闭环并实时预览中英双语报告。
3. **入口 B：命令行直跑单题完整实弹闭环**
   ```bash
   .venv-core/bin/python tools/quickstart_live.py run \
     --workspace-root ./live_runs \
     --config ./my_live_config.json \
     --parser-config ./parser_config.json \
     --budget-usd 1.50 \
     --topic "Your concrete research topic here"
   ```
   完成后自动执行 `verify-ledger --full` 并导出 `deliverables_check/downstream_handoff_v2.json`。

---

## 系统五层闭环架构（`tree-pipeline/v2`）

```mermaid
flowchart TD
    U["用户输入课题 / 种子 PDF"] --> L1["L1 开题与范围约束 (topic/)<br/>startup-contract/v2 · minimal-scope-audit/v2"]
    L1 --> L2["L2 证据准入与蕴含核验 (scout/, p1a/, unified_evidence.py)<br/>unified-evidence/v1 · RCS 重排 · 3 槽常驻 Docling · EntailmentVerifier"]
    L2 --> L3["L3 构思演进、预检与认识论门禁 (research/, domain/)<br/>ContraCrow / Proximity / Pairwise Elo · preflight-audit/v3 · 3-Tag Epistemic"]
    L3 --> L4["L4 三席角色平衡盲审与归因路由 (design/, research/reviews.py)<br/>review-panel-roles/v1 · stage-rubrics/v11 · panel-resilience/v1 · repair_routing.py"]
    L4 -- "4 级归因 fork 回溯 (research_tree_branches)" --> L3
    L4 -- "通过独立评审 (eligible)" --> L5["L5 树引擎、32 表账本、工作台与下游闭环 (policy/, execution/, storage/, ui/, experiments/)<br/>TreePipelineEngine · RuntimeService · 4-Route UI · downstream-handoff/v2"]
    L5 -- "downstream-result-feedback/v2 (Tier A / Tier B · Pilot Go/Pivot/Kill 唤醒)" --> L3
```

---

## 与下游自动实验系统联调（AutoResearch Handoff v2 + Pilot Gate）

E-DARA 通过 `edara.downstream-experiment-handoff/v2` 与 `edara.downstream-result-feedback/v2` 实现与外部实验执行器的双轨可信闭环：

```bash
# 1. 只读导出已通过评审的 ExperimentPlan / Proposal 契约 (v2，含 execution_phases: pilot_probe & execution_tiers)
edara-policy downstream-export --workspace /path/to/topic_dir --output handoff.json

# 2. 回传下游实验结果 (v2)，支持 execution_phase="pilot_probe" (go/pivot/kill) 与 full_confirmatory
edara-policy downstream-feedback \
  --workspace /path/to/topic_dir \
  --feedback-file feedback.json \
  --idempotency-key exp-run-001
```

详细 JSON 协议、Tier A `metrics_manifest.json` 签章规则与 Pilot Go/Pivot/Kill 状态分流见 [操作与恢复手册 (`docs/OPERATIONS.md`)](docs/OPERATIONS.md#32-下游自动实验系统解耦联调downstream--v2)。

---

## 命令行与工具矩阵

| 命令 / 脚本 | 用途说明 | 典型示例 |
| :--- | :--- | :--- |
| **`tools/prepare_parser_resources.py`** | 绑定本机隔离 Docling 权重并生成 `parser_config.json` | `python tools/prepare_parser_resources.py --parser-python .venv-parser/bin/python --resources-dir ./parser-resources --skip-download --write-config ./parser_config.json` |
| **`tools/quickstart_live.py`** | 离线冒烟、预配 Workbench 与 CLI 闭环一键入口 | `python tools/quickstart_live.py offline-smoke` / `workbench` / `run` |
| **`edara-ui`** | 启动交互式研究工作台（4 主路由 + 4 层模型配置） | `edara-ui --data-root ./my_research --port 8765` |
| **`edara-policy`** | 开题引导、树引擎执行、账本离线核验、交付与 `/v2` 联调 | `edara-policy verify-ledger --workspace <dir> --full` |
| **`edara-bench`** | KDD IdeaBench / AI Idea Bench 受控评测与去偏盲评 | `edara-bench ideabench-run --case <case.json> --root <dir> --config <cfg.json>` |
| **`tools/test_runner.py`** | 受控离线回归测试入口（隔离临时目录、零真实 API 计费） | `python tools/test_runner.py run -- tests/framework/ -q` |
| **`tools/feature_registry.py`** | 校验特性注册表与权威文档映射 | `python tools/feature_registry.py validate --repo .` |

---

## 仓库目录结构与文档导航

```text
edara/
├── AGENTS.md                   # Coding Agent 首读入口：工程地图、8 条红线、验证矩阵与接手坐标
├── src/edara/framework/
│   ├── domain/                 # 核心契约、3 标签认识论校验 (epistemic.py) 与 Decimal 数值锁 (numeric_lock.py)
│   ├── topic/                  # L1: 开题契约 (startup-contract/v2) 与独立范围审计
│   ├── scout/                  # L2: 异步多源检索 (AsyncMultiSearchClient)、Query 规划与 RCS 混合重排
│   ├── p1a/                    # L2: 常驻多槽 Docling 解析池 (parser.py / docling_child.py) 与 EntailmentVerifier
│   ├── research/               # L3/L4: ContraCrow/Proximity/Elo、preflight-audit/v3、三席角色盲审与返修路由
│   ├── design/                 # L4: 分阶段评审准则 (stage-rubrics v2..v11)
│   ├── policy/                 # L5: TreePipelineEngine (tree-pipeline/v2)、author_contract.py、verify_ledger & CLI
│   ├── execution/              # L5: RuntimeService、写时收据校验、StateProjectionCache 与有界纠错
│   ├── providers/              # HTTP/2 连接池、EndpointCircuitBreaker 与传输韧性 (resilience.py)
│   ├── storage/                # 只读 SQLite 防线 (readonly.py) 与历史库兼容投影 (legacy_ro_adapter.py)
│   ├── experiments/            # L5: PilotProbeSpec/ExperimentTiersSpec、dataset_split_id 与 downstream-handoff/v2
│   ├── bench/                  # 评测适配器 (KDD IdeaBench, AIIB, decomposed-pairwise-eval/v1)
│   └── ui/                     # 4 主路由 FastAPI 工作台、4 层路由 profiles.py 与 Human Dossier 分层视图
├── docs/                       # 权威架构、运维复现、ADR 决策、路线图与待办（docset.json 13 篇闭集）
├── evaluation/                 # 评测协议说明与 feature-registry-v1.json
├── requirements/               # 锁定依赖文件（含独立 framework-parser.lock.txt）
├── tests/                      # 1,990+ 离线单元、VCR 回放、只读契约与 Playwright 浏览器测试
└── tools/                      # test_runner、feature_registry、prepare_parser_resources、quickstart_live 与配置模板
```

| 文档 | 受众与内容概览 |
| :--- | :--- |
| **[`AGENTS.md`](AGENTS.md)** | **Coding Agent 必读**：治理规则、代码模块地图、8 条红线、验证命令与 v2.3/实验接入坐标 |
| **[架构规范 (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)** | 四大核心不变量、v2.2 五层数据流、`<=32` 表收敛拓扑与门禁契约 |
| **[操作与实弹复现手册 (`docs/OPERATIONS.md`)](docs/OPERATIONS.md)** | 双环境/Docling 绑定、实测 4/4 配模配方、Workbench 运维、排错速查与 `/v2` Pilot/Confirmatory 联调 |
| **[里程碑与接手清单 (`docs/TASKS.md`)](docs/TASKS.md)** | v2.2 交付基线、四支柱 A/B 实测对照与接手双主线（实验执行器接入 + v2.3 优化） |
| **[架构决策记录 (`docs/CONTEXT.md`)](docs/CONTEXT.md)** | ADR-001..010 与稳定基线 Tag 索引（`v2.1-closed-loop-stable`、`v2.2-closed-loop-verified`） |
| **[演进路线图 (`docs/plan.md`)](docs/plan.md)** | v2.2 已就绪能力、下游实验全栈闭环计划与长期门禁 |
| **[评测协议 (`evaluation/README.md`)](evaluation/README.md)** | KDD IdeaBench / AIIB / 去偏成对盲评与 Feature Registry 校验 |
| **[贡献指南 (`CONTRIBUTING.md`)](CONTRIBUTING.md)** & **[安全策略 (`SECURITY.md`)](SECURITY.md)** | 开发测试流、只读/Tier A-B 安全边界与漏洞私下报告说明 |
| **[变更记录 (`CHANGELOG.md`)](CHANGELOG.md)** | 各版本核心协议、架构重构与稳定性修复记录 |

---

## 配套开源生态与许可证

- **[`edara-external-eval`](https://github.com/xixi501/edara-external-eval)**：将 E-DARA L3/L4 的事实核查、未核验实体拦截、混杂对照补齐与多字段协同修订提炼为零侵入外挂治理中间件（`govern_proposal()` / `edara-mvp govern`）。
- 本项目基于 [LICENSE](LICENSE) 开源发布，第三方组件与借鉴规范声明见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES)。
