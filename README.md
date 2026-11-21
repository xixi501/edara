# E-DARA · Evidence-Driven Autonomous Research Agent

<p align="left">
  <img src="https://img.shields.io/badge/python-3.10%2B-245fce?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/architecture-5--Layer%20Closed--Loop-257452?style=flat-square" alt="5-Layer Closed-Loop">
  <img src="https://img.shields.io/badge/workbench-FastAPI%20%2B%20Instant%20UI-1d4aa4?style=flat-square" alt="Interactive Workbench">
  <img src="https://img.shields.io/badge/license-Apache--2.0%20%2F%20See%20LICENSE-5e6c82?style=flat-square" alt="License">
</p>

**E-DARA**（`e-dara-autoresearch`）是一个**证据受限、独立评审驱动、全链路可追溯的科研设计智能体框架**。

与依赖单模型“自生成 + 自打分”的传统科研生成脚本不同，E-DARA 将**开题范围契约、文献证据准入、多方向候选对比、视野隔离的独立多评委审查、微美元级预算账本与交互式研究工作台**解耦，在可控成本与严格可信边界内自动产出人类可读、可直接交付实验执行的完整科研设计（`Idea → Method → Proposal → Experiment Plan`）。

---

## 为什么需要 E-DARA？

当前主流自主科研构思系统在实际科研落地中普遍面临四大瓶颈，E-DARA 在架构层给出了确定性解法：

| 传统科研 Agent 的常见痛点 | E-DARA 的架构级解法 |
| :--- | :--- |
| **文献幻觉与越界剧透**：随意捏造论文引用，或在历史基准评测中检索到未来目标论文 | **先准入后引用（Evidence Admission Gate）**：检索命中须经时间截止（Cutoff）、防泄漏筛查与段落切片准入，生成与评审仅允许绑定已入库 `evidence_id` |
| **自写自评（循环自证）**：同一上下文既写方案又充当审稿人，轻易放行缺少对照臂或不可证伪的方案 | **视角隔离独立评审（Scope-Projected Review）**：通过 `ReviewPacket` 隔离生成历史与费用，强制异源单评（Idea/Method）与三评委 + 仲裁员（Proposal/Plan）门控 |
| **伪新颖与局部打补丁失调**：故意漏引相近文献装新颖，或多轮局部修改导致跨章节数值阈值自相矛盾 | **全局语料对比 + 一致性预检**：比较器自动注入未被引用的已准入主题语料（`corpus_evidence`），配合 `preflight_audit` 拦截外部未核验实体与跨字段阈值冲突 |
| **黑盒运行与难以实操**：长程运行中断即作废、界面卡顿、输出充斥机器内部 JSON 难以阅读 | **极速交互工作台 + 幂等账本**：SQLite 不可变事实源 + 微美元预占账本 + 零参数启动 `edara-ui`（一键配模开题、毫秒级切页、杂志级阅读器与原文引文溯源） |

---

## 系统五层闭环架构

```mermaid
flowchart TD
    U["用户输入课题 / 种子 PDF"] --> L1["L1 开题与范围约束 (topic/)<br/>冻结 TopicContract · 独立范围审计"]
    L1 --> L2["L2 文献检索与证据准入 (scout/, p1a/, p1b/)<br/>截止时间与防泄漏过滤 · PDF/摘要切片 · 绑定 evidence_id"]
    L2 --> L3["L3 多方向候选生成与全局语料对比 (research/)<br/>Idea 组合探索 · Comparator 注入未引语料防伪新颖"]
    L3 --> L4["L4 视野隔离独立评审与返修路由 (design/, reviews.py)<br/>Stage Rubrics v9/v10 · 三评委 + Arbiter · 精确责任路由"]
    L4 -- "局部缺陷 / 缺证据 / 上游重开" --> L3
    L4 -- "通过独立评审 (eligible)" --> L5["L5 执行账本、成果阅读器与下游联调 (policy/, ui/, experiments/)<br/>Markdown 报告 · 原文引文溯源 · 下游实验 JSON 契约"]
    L5 -- "外部实验结果回传 (downstream-result-feedback/v1)" --> L3
```

各层核心模块职责详见 [系统架构规范 (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)。

---

## 30 秒快速上手（交互式研究工作台 `edara-ui`）

### 1. 安装环境

需要 Python `3.10+`，推荐使用独立虚拟环境安装核心框架与工作台依赖：

```bash
git clone https://github.com/xixi501/edara.git
cd edara
pip install -e ".[dev,framework,ui]"

# 可选扩展：本地 PDF 深度解析 / 容器化实验桥接
pip install -e ".[pdf]"
pip install -e ".[experiments]"
```

### 2. 零参数启动工作台

```bash
edara-ui
```

默认在本地 `http://127.0.0.1:8765` 启动，并自动使用 `./workspaces`（或环境变量 `EDARA_DATA_ROOT`）作为工作区目录。

### 3. 三步完成一次端到端科研设计

1. **一键装配模型通道**：点击左上角 **「🚀 快速启动研究」**，选择预设模板（支持阿里云百炼 DashScope 推荐组合、任意 OpenAI 兼容网关，或**零费用的离线快速体验模式**）。临时填入的会话 API Key 仅驻留当前进程内存，**绝不写入磁盘或数据库**。
2. **输入课题并一键开题**：填写研究方向、资源约束与预算上限（可选上传种子论文 PDF），系统自动在后台串联 `开题契约审计 → 首轮范围初始化 → Idea/Method/Proposal/Plan 闭环演进`，并通过 SSE 实时推送进度。
3. **阅读人类友好产出与溯源**：在 **「成果阅读（Reader View）」** 页面查看 5 阶段可视化进度轨道与杂志级排版的完整研究提案/实验计划；点击任意文献引用芯片即可 `0ms` 滑出原文高亮摘录抽屉，并支持一键下载 `.md` 报告或下游实验 JSON 契约。

---

## 与下游自动实验系统联调（AutoResearch Handoff）

E-DARA 原生支持与外部自动代码实验执行器构建 **「构思与实验计划 → 自动实验执行 → 实证结果回传 → 受控重开修订」** 的解耦闭环，无需共享内部数据库：

```mermaid
sequenceDiagram
    participant E as E-DARA (Idea -> Plan)
    participant X as 外部自动实验系统 (Executor)
    E->>X: 导出 handoff.json (edara.downstream-experiment-handoff/v1)
    Note over X: 沙箱代码生成 · 对照与消融运行 · 统计汇总
    X->>E: 回传 feedback.json (edara.downstream-result-feedback/v1)
    Note over E: 校验 handoff_sha256 · 登记 R1/R2 审计回执<br/>解锁 qualified-research-reopen/v1 下一轮迭代
```

```bash
# 1. 只读导出已通过评审的 ExperimentPlan / Proposal 契约
edara-policy downstream-export --workspace /path/to/topic_dir --output handoff.json

# 2. 回传下游实验观测指标与结论，解锁下一轮受控修订（严格保留“未宣称自动实证通过”硬边界）
edara-policy downstream-feedback \
  --workspace /path/to/topic_dir \
  --feedback-file feedback.json \
  --idempotency-key exp-run-001
```

---

## 命令行工具矩阵（CLI Reference）

| 命令入口 | 用途说明 | 典型示例 |
| :--- | :--- | :--- |
| **`edara-ui`** | 启动极速本地交互式研究工作台 | `edara-ui` 或 `edara-ui --data-root ./my_research --port 8765` |
| **`edara-policy`** | 开题引导、Policy 闭环执行、故障恢复、只读交付与下游联调 | `edara-policy deliver --workspace <dir> --output <out>` |
| **`edara-bench`** | KDD IdeaBench / AI Idea Bench 受控评测与去偏成对评估 | `edara-bench ideabench-run --case <case.json> --root <dir> --config <cfg.json>` |
| **`edara-scout` / `p1a`–`p4b`** | 独立调用学术检索、PDF 解析切分或分阶段研究流水线 | `edara-flow --help` |
| **`tools/test_runner.py`** | 受控离线回归测试入口（隔离临时目录、零真实 API 计费） | `python tools/test_runner.py run -- tests/framework/ -q` |

---

## 仓库目录结构

```text
edara/
├── src/edara/framework/
│   ├── topic/          # L1: 开题契约 (startup-contract/v2) 与独立范围审计
│   ├── scout/          # L2: 多源学术检索 (OpenAlex/S2/Crossref/arXiv) 与防泄漏边界
│   ├── p1a/ p1b/ p2/   # L2: 文档解析、段落级证据准入与方向补充共享层
│   ├── research/       # L3/L4: 不可变版本树、全局语料候选对比、Preflight 预检与返修路由
│   ├── design/         # L4: 分阶段评审规范 (stage-rubrics v2..v10)
│   ├── policy/         # L5: PolicyLoop 决策循环、KV 前缀压缩包 (v7)、恢复与 CLI
│   ├── execution/      # L5: RuntimeService、微美元预占账本、JSON 语法/契约纠错与并发容量
│   ├── experiments/    # L5: 实验环境准备、安全桥接与下游实验联调契约 (downstream_handoff.py)
│   ├── bench/          # 评测适配器 (KDD IdeaBench, AIIB, decomposed-pairwise-eval/v1)
│   └── ui/             # 极速交互式研究工作台服务端、指纹缓存、Reader View 与一键启动向导
├── docs/               # 权威架构规范、运维恢复手册、ADR 决策记录与演进路线
├── evaluation/         # 评测协议说明、功能注册表校验器与外部技能来源许可清单
├── tests/              # 全套离线单元、契约回放与 Playwright 真实浏览器自动化测试
└── tools/              # 受控测试运行器 (test_runner.py) 与单步性能剖析工具
```

---

## 配套开源生态

- **[`edara-external-eval`](https://github.com/xixi501/edara-external-eval)** —— **可信与组合新颖性外挂治理中间件（Trustworthy & Novelty Middleware）**  
  将 E-DARA L3/L4 的核心事实核查、未核验实体拦截、同源混杂对照补齐与多字段协同修订提炼为零侵入独立 Python/CLI 包（`govern_proposal()` / `edara-mvp govern`），可即插即用挂载于 `AI-Scientist`、`EvoScientist` 或任意自定义科研 Agent 之后。

---

## 文档导航

| 文档 | 内容概览 |
| :--- | :--- |
| **[架构规范 (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)** | 四大核心不变量、五层数据流、评审门禁与模块职责边界 |
| **[操作与恢复手册 (`docs/OPERATIONS.md`)](docs/OPERATIONS.md)** | 工作台使用、配置冻结、CLI 运维、`outcome_unknown` 安全边界与下游联调 |
| **[评测协议 (`evaluation/README.md`)](evaluation/README.md)** | KDD IdeaBench / AIIB / 去偏成对盲评协议与离线验证规范 |
| **[架构决策记录 (`docs/CONTEXT.md`)](docs/CONTEXT.md)** | 核心 ADR（所有权分离、微美元账本、全局语料可见性、指纹缓存与下游解耦） |
| **[演进路线图 (`docs/plan.md`)](docs/plan.md)** & **[任务清单 (`docs/TASKS.md`)](docs/TASKS.md)** | 已完成里程碑与多宿主实证评测推进计划 |
| **[贡献指南 (`CONTRIBUTING.md`)](CONTRIBUTING.md)** & **[安全策略 (`SECURITY.md`)](SECURITY.md)** | 开发测试流、文档治理、安全边界与漏洞私下报告说明 |
| **[变更记录 (`CHANGELOG.md`)](CHANGELOG.md)** | 关键协议、工作台与稳定性修复版本记录 |

---

## 许可证（License）

本项目基于 [LICENSE](LICENSE) 开源发布，第三方组件与借鉴规范声明见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES)。
