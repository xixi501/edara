# E-DARA 系统架构规范（Architecture Specification）

E-DARA 是一个以**不可变证据链、视角隔离独立评审与可审计执行账本**为核心的科研设计智能体框架。系统不将单一生成模型的流利文本等同于科学有效性，而是通过五层正交架构将“课题定义、证据准入、候选对比、独立审查与执行交付”彻底解耦。

---

## 1. 四大核心不变量（System Invariants）

1. **角色与视角严格分离（Separation of Powers）**：
   生成作者（Author）、候选比较器（Comparator）、独立审稿人与仲裁员（Reviewer / Arbiter）以及调度控制器（Policy）各自拥有受控视野。作者不能自评晋升，Comparator 只提供重复排查与优先级参考，Policy 只调度合法动作，唯有 R1 `research` 层的独立 Review 具备授予阶段科学资格（`eligible`）的权限。
2. **不可变版本谱系（Immutable Lineage）**：
   所有 `Idea → Method → Proposal → Experiment Plan` 版本、评审选票、原始模型响应与微美元费用一旦写入 SQLite 即不可覆盖。任何修改必须创建绑定精确父版本（`dependencies`）的新修订版。
3. **证据先准入、后引用（Admission Before Citation）**：
   外部学术检索命中（`literature_hit`）必须先通过时间截止（Cutoff）与目标防泄漏检查，并经解析准入生成段落级 `evidence_id` 后，方可在制品正文或评审检查项中作为事实依据引用。
4. **不确定调用不静默重发（Safe Unknown Handling）**：
   所有外部调用在发送前先落库预占额度（`hold`）；若因网络中断或超时导致结果未知（`outcome_unknown`），系统冻结该笔预占并禁止自动盲目重发，仅允许通过有审计回执的恢复协议继续。

---

## 2. 五层闭环数据流

```mermaid
flowchart LR
    subgraph L1["L1 开题与范围约束 (topic/)"]
        TC["TopicContract<br/>startup-contract/v2"]
        SA["独立范围审计<br/>minimal-scope-audit/v2"]
        TC --- SA
    end

    subgraph L2["L2 文献获取与准入 (scout/, p1a/, p1b/)"]
        SC["多源检索 + 时间/防泄漏边界"]
        AD["段落切分与证据准入<br/>evidence_id / atom_id"]
        SC --> AD
    end

    subgraph L3["L3 候选构思与设计监督 (research/)"]
        GEN["多方向候选生成<br/>Idea / Method / Proposal / Plan"]
        CMP["全局语料比较器<br/>candidate-comparison/v2 + corpus_evidence"]
        PF["确定性预检与锚点保护<br/>preflight_audit + design-preservation/v1"]
        GEN --> CMP --> PF
    end

    subgraph L4["L4 视野隔离独立评审 (design/, reviews.py)"]
        PKT["ReviewPacket 视野投影"]
        PNL["异源单评 / 三评委 + Arbiter<br/>stage-rubrics v9 / v10"]
        RT["缺陷责任路由<br/>design-repair-routing/v4"]
        PKT --> PNL --> RT
    end

    subgraph L5["L5 账本、极速工作台与下游联调 (policy/, execution/, ui/, experiments/)"]
        PL["PolicyLoop + KV 前缀压缩 (v7)"]
        WB["edara-ui 工作台 & Reader View"]
        DH["下游实验联调契约<br/>downstream-handoff / feedback v1"]
        PL --- WB --- DH
    end

    L1 --> L2 --> L3 --> L4 --> L5
    RT -- "局部修订 / 补检索 / 受控重开" --> L3
    DH -- "qualified-research-reopen/v1" --> L3
```

---

## 3. 分层模块与协议详解

### L1：开题与范围约束（`edara.framework.topic`）
- **`startup-contract/v2`（`topic/models.py`, `topic/planner.py`）**：将用户课题拆解为机制中立的 `problem_scope`、`problem_questions`、`validation_requirements` 与 `optional_extensions`，防止在开题阶段过早写死特定实现机制。
- **`minimal-scope-audit/v2`（`topic/scope_audit.py`）**：独立审计开题契约是否满足可证伪性与泛化校验义务，通过后冻结为不可变 `TopicContract`。

### L2：文献获取与证据准入（`edara.framework.scout`, `p1a`, `p1b`, `policy`）
- **多源边界过滤（`scout/boundary.py`, `scout/sources.py`）**：支持 OpenAlex、Semantic Scholar、Crossref、arXiv 与本地种子 PDF，强制执行发布截止日期与目标论文哈希剔除。
- **段落级证据化（`p1a/ingest.py`, `policy/atom_evidence.py`）**：将核验文献切分为带原文偏移量与 SHA-256 摘要的原子证据（`evidence_id`），支持 `topic-core-first-atom/v2` 与 `idea-first-evidence/v3` 检索策略。

### L3：候选比较与设计监督（`edara.framework.research`）
- **自适应多方向比较（`candidate-comparison/v2` & `idea-portfolio/v1`）**：默认先生成两个机制实质区分的 Idea 候选并由独立 Comparator 出具对比回执；同时将当前轮次已准入但未被候选直接引用的 `corpus_evidence` 注入比较包，防止靠漏引近邻工作伪造新颖性。
- **跨阶段监督与有界查新精读门控（`research-design/v3` / `research-design/v4`, `design-repair-routing/v4`）**：将评审阻塞原因精确归类为 `plan_local`、`evidence_search`、`upstream_change`、`external_limit` 或 `user_scope`。`research-design/v4` 在选定候选前强制要求对 `unconfirmed` 候选执行有界反例 `novelty_search` 并自动全文准入最邻近开放获取 PDF（`novelty_evidence_source`），配额耗尽时携带显式限制披露优雅降级。仅在证据明确指向祖先缺陷时，才按 `qualified-research-reopen/v1` 受控重开上游已通过版本。
- **确定性预检与设计防退化护栏（`research/preflight.py`, `research/review_changes.py`, `policy/design_preservation.py`）**：提供领域无关的外部未核验命名实体扫描、跨字段定量阈值与证伪判据一致性检查、同源对照臂覆盖核验，以及修订前后的引用锚点/机制特异性保护、多文献对比挂钩与实验算力上限硬校验（`design-preservation/v1`，违约触发 `correctable=True` 有界局部补修）。

### L4：独立评审与仲裁（`edara.framework.design`, `research/reviews.py`）
- **分阶段评分准则（`stage-rubrics/v9` 及可选 `v10`）**：锁定 `grounding`、`alignment`、`constraints`、`consistency`、`falsifiability`、`experimental_design` 等核心门禁，支持非阻塞局限作为 `carried_limits` 向下游显式传递（保留 `v1..v9` 历史数据库完整回放兼容）。
- **视野投影与评审团（`ReviewPacket`）**：仅向 Reviewer 暴露当前待审版本及合法依赖范围（含包内准入 `evidence_ids`），Idea/Method 默认采用跨模型家族异源单评，Proposal/Experiment Plan 采用三独立评委加 `Arbiter` 仲裁。

### L5：执行控制、交互工作台与下游实验桥接（`policy`, `execution`, `ui`, `experiments`）
- **Policy 循环与 KV 前缀缓存优化（`policy/loop.py`, `selection_packet.py`）**：`policy-selection-packet/v7`（`bounded-decision/v2`）精简历史冗余正文并将静态/半静态上下文固定前置，最大化长程运行中的大模型 KV Cache 命中率。
- **微美元账本与有界纠错（`execution/service.py`, `operations.py`, `correction.py`）**：统一管理 `settled_cost_microusd` 与 `outstanding_hold_microusd`（含经 `retained_billing_liabilities` 核验覆盖的历史预占识别）、可配置单账号并发容量，以及绑定原 `raw_id` 的 JSON 语法/结构有界纠错。
- **极速交互式研究工作台（`ui/`）**：
  - 后端基于 SQLite 文件头与 `-wal`/`-shm` 元组构建零查询指纹缓存（外部进程写入立即失效），开启 GZip 压缩与 `/api/events/{run_id}` SSE 实时状态推送；
  - 前端提供 `0ms` Stale-While-Revalidate 瞬时切页、一键模型预设与开题启动向导（`reader_and_quickstart.py`），以及面向人类阅读的 **成果阅读器（Reader View）**（5 阶段进度条、杂志排版正文、即时原文引文抽屉与 Markdown/JSON 导出）。
- **下游实验准备与解耦联调（`experiments/`）**：既支持受控容器/SSH 实验准备桥接，也通过 `experiments/downstream_handoff.py` 提供轻量级 JSON 导出（`edara.downstream-experiment-handoff/v1`）与实验结果回传（`edara.downstream-result-feedback/v1`），无缝驱动下一轮假设修订。

---

## 4. 源码包拓扑

```text
src/edara/
├── artifacts.py / errors.py / path_utils.py   # 通用路径、异常与制品辅助
└── framework/
    ├── topic/         # L1: 开题契约、独立范围审计与 RQ 绑定
    ├── scout/         # L2: 多源学术检索与时间/防泄漏边界过滤
    ├── p1a/ p1b/ p2/  # L2: 文档解析、检索客户端与原子证据共享层
    ├── p3/ p4a/ p4b/  # 阶段基础模型与多课题对比共享组件
    ├── flow/          # 分阶段串联辅助入口
    ├── design/        # L4: stage_rubrics (v2..v10) 分阶段评审准则
    ├── research/      # L3/L4: 版本谱系、Review、Preflight、候选对比与返修路由
    ├── domain/        # 核心 Pydantic 数据契约与校验原语
    ├── policy/        # L5: PolicyLoop、Offers 投影、Selection Packet v7、恢复与 CLI
    ├── execution/     # L5: RuntimeService、操作账本、格式纠错与共享容量控制
    ├── providers/     # HTTP 模型传输与并发限流适配
    ├── experiments/   # L5: 实验准备、安全桥接与下游实验联调契约 (downstream_handoff.py)
    ├── bench/         # KDD IdeaBench、AI Idea Bench 与去偏成对评估适配器
    └── ui/            # FastAPI 极速研究工作台服务端与静态前端模块
```
