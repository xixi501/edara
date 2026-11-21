# E-DARA 系统架构规范

E-DARA 是一个以**可审计事实、隔离独立评审与可控执行账本**为核心的科研设计 Agent 框架。系统不把单一生成模型的流利输出当作科研正确性，而是通过五层结构把“课题定义、证据准入、候选对比、独立评审与确定性执行控制”解耦。

---

## 1. 核心设计原则（不可违背的不变量）

1. **所有权分离**：生成者（Author）、独立审稿人（Reviewer / Arbiter）、比较器（Comparator）与调度控制器（Policy）各自拥有独立视角与职责边界；生成模型不得自评晋升，Policy 不得替 Reviewer 改判科学结论。
2. **不可变版本与完整谱系**：任何 Idea / Method / Proposal / Experiment Plan 一经写入 SQLite 即不可就地覆盖；修订只能生成绑定精确 `parent_versions` 的新版本，保留历史失败、投票、引用和微美元费用账本。
3. **证据先准入、后引用**：外部搜索命中的摘要/元数据（`literature_hit`）不自动构成科学证据，必须经过边界检查（含 Benchmark 时间/目标排除边界）与准入解析，形成已准入证据（`evidence_id`）后才可在科学制品或评审中引用。
4. **不确定调用不盲重发**：网络中断或超时导致的 `outcome_unknown` 必须在账本中显式保留并占计潜在成本；禁止静默重发同一付费请求，只能通过经核验的有界恢复契约继续。

---

## 2. 五层闭环架构

```text
用户课题 / Benchmark Seed
   │
   ▼
[L1 开题与范围约束]  topic/ (startup-contract/v2, minimal-scope-audit/v2, TopicContract)
   │  冻结 RQ、显式约束、非过拟合验证义务
   ▼
[L2 文献获取与证据准入]  scout/, p1a/, p1b/, policy/search_obligations.py, atom_evidence.py
   │  受边界约束的检索、PDF/摘要解析、可信语料准入
   ▼
[L3 候选生成、比较与设计监督]  research/ (candidate-comparison/v2, idea-portfolio/v1, research-design/v3, repair-routing/v4)
   │  多方向 Idea 生成、结合全局语料的对比排序、缺陷定位路由与上游重开
   ▼
[L4 独立评审、阶段 Rubric 与仲裁]  design/ (stage-rubrics/v9), research/reviews.py, policy/validation_checkpoints.py
   │  按阶段隔离输入包 (ReviewPacket)、独立单评/三评与 Arbiter 仲裁、条件继承
   ▼
[L5 执行控制、账本与工作台]  policy/ (selection-packet/v7, bounded-decision/v2), execution/ (control-cost/v1), experiments/, ui/
      持久 SQLite 状态机、KV 前缀优化、预算/控制成本上限、实验准备桥接、Workbench UI
```

### L1：开题与范围约束（`edara.framework.topic`）

- **`startup-contract/v2`（`topic/models.py`, `topic/planner.py`）**：将输入课题结构化拆分为 `problem_scope`、`problem_questions`、`validation_requirements` 与 `optional_extensions`，避免过早把具体实现机制或特定消融组件写死在范围定义里。阶段约束渐进生效：Idea 只需回应主问题，Method / Proposal 须覆盖完整问题与验证准则。
- **`minimal-scope-audit/v2`（`topic/scope_audit.py`）**：在进入生成前独立审计课题范围是否满足 claim-bound 通用性与验证义务（`validate_claim_bound_contract`、`ScopeCheck`），把通用边界问题留在开题契约层。
- **`TopicContract`（`topic/contract.py`）**：将通过开题审计的 RQ 列表、用户约束与阶段依赖冻结为不可变契约，供后续各层严格绑定（`valid_rq_ids`, `require_rq_ids`）。

### L2：文献获取与证据准入（`edara.framework.scout`, `p1a`, `p1b`, `policy`）

- **来源与边界过滤（`scout/boundary.py`, `scout/sources.py`, `p1b/search.py`）**：支持 OpenAlex、Semantic Scholar、Crossref、arXiv 与本地冻结语料；支持显式文献截止时间、目标论文剔除（防 Benchmark 泄漏）与上传材料摘要固定。
- **解析与段落级证据化（`p1a/ingest.py`, `p1a/docling_child.py`, `policy/atom_evidence.py`）**：将来源正文切片并绑定 `evidence_id` / `atom_id`；区分文献检索轮次（`topic-core-first-atom/v2` 与 `idea-first-evidence/v3`）并执行单阶段/单方向搜索预算限制。

### L3：候选比较与设计监督（`edara.framework.research`）

- **`candidate-comparison/v2`（`research/candidate_comparison.py`）**：默认先产出两个实质区分的 Idea 候选并调用独立 Comparator 生成不可变比较回执（`PairComparison`, `ContrastBasis`, `Priority`）；仅当两个候选相对已知工作均被判定存在有据 `duplicate` 时开放第三个方向。比较回执只输出优先排序与判据对照，不代替独立 Review 授资格。
  - **全局语料可见性**：`build_packet` 除冻结候选卡片与直接引用外，还会将当前轮次已准入、非排除且尚未被候选直接引用的主题语料注入 `corpus_evidence`，使 Comparator 能核查候选是否与语料库既有工作实质重复。
- **`idea-portfolio/v1`（`research/idea_portfolio.py`）**：支持三方向组合并行搜索与确定性收敛规则（`bottleneck-then-novelty/v1`），围绕 `NOVELTY_FIELDS`（`problem_reframing`, `mechanism_distinctiveness`, `nearest_work_contrast`, `grounded_information_gain`）与 `ACTIONABILITY_FIELDS`（`decisive_test`, `metric`, `dependency_path`, `falsifier`）计算确定性 frontier 与 `Trusted Yield@3`。
- **`research-design/v3` 与 `design-repair-routing/v4`（`research/design_oversight.py`, `research/repair_routing.py`）**：监督跨阶段缺陷责任归属，将 Review 阻塞项精确路由为 `user_scope`、`upstream_change`、`plan_local`、`evidence_search` 或 `external_limit`。仅当存在明确字段与依据指向的 `upstream_change` 时才允许按 `qualified-research-reopen/v1` 重开上游已通过版本；对于仅受外部资源限制且已完成检索、作者确认不变的情况，支持按 `plan_delivered` 收尾同时严格标明非经验性实证资格。
- **确定性 Preflight 与修订结构保护（`research/preflight.py`, `research/review_changes.py`）**：在 `stage-rubrics/v10` / `design-preservation/v1` opt-in 下提供领域无关的未入库外部实体扫描（`unverified_entities`）、跨字段数值阈值与退化证伪一致性检查（`consistency_issues`）、`alternative_explanations` 同源对照覆盖检查（`confound_gaps`），以及修订锚点保留校验和耦合字段组建议（`coupled_revision_fields`）。

### L4：独立评审、阶段 Rubric 与仲裁（`edara.framework.design`, `research/reviews.py`）

- **`stage-rubrics/v9` 与 opt-in `stage-rubrics/v10`（`design/stage_rubrics_v9.py`, `stage_rubrics_v10.py`）**：分阶段冻结评分准则（基础准则 `grounding`, `alignment`, `constraints`, `consistency`，以及阶段特定准则 `falsifiability`、`identifiability`、`fidelity`、`experimental_design` 等）。`v9` 锁定各阶段核心 Gate 门禁并支持非核心项 `carried_limits`；`v10` 保持 `v1..v9` 不可变，显式启用时为 `experiment_plan` 锁定 `att-02`（替代解释鉴别）并将 `preflight_audit` 注入 `ReviewPacket`。
- **隔离评审与仲裁（`research/reviews.py`）**：通过 `ReviewPacket` 仅向 Reviewer 暴露当前版本与合法上游范围，隔离历史投票、费用与生成者身份；支持单评（Idea/Method 轻策略）与三评加 `Arbiter` 裁决（Proposal/Experiment Plan），确保独立评判与条件追溯（`research-validation/v1`）。

### L5：执行控制、预算账本、实验准备与 UI（`policy`, `execution`, `experiments`, `ui`）

- **Policy 状态机与上下文前缀优化（`policy/loop.py`, `policy/selection_packet.py`, `policy/observation_projection.py`）**：
  - `PolicyLoop` 在每步只从当前观察投影（`Offer` 目录）中择一合法动作执行，严格区分策略建议与程序确定性裁决。
  - `policy-selection-packet/v7`（触发 `bounded-decision/v2` 与 `order_selection_packet_for_cache`）：裁剪已晋升/已复核历史 artifact 的冗余正文、精简 `atom_evidence_needs` 与 `atom_history` 卡片体积，并将静态/半静态上下文字段固定前置排列以最大化 LLM KV Prefix Cache 命中率。
- **执行权威、成本账本与恢复（`execution/service.py`, `execution/operations.py`, `execution/control_cost.py`, `execution/correction.py`）**：
  - 所有远程/本地动作先记账后派发；以 `microusd` 精确核算已耗、未决预占与 `control-cost/v1` 控制类开销上限。
  - 输出契约失败时通过 `output-correction/*` 与 `json_syntax.py` 执行有界、绑定原 `raw` 响应的确定性或单次纠错恢复；传输或租约中断保留 `operation_id` 以便安全续接。
- **实验准备、下游联调契约与交互式 Workbench（`experiments/`, `ui/`）**：
  - 支持通过 `Research` / `Execution` 权威桥接资源预检、环境准备与实验 Plan 执行绑定（默认课题停在 Proposal 或 Experiment Plan 审查，需显式授权才开放实验执行）。
  - 提供解耦的下游实验系统联调适配器（`experiments/downstream_handoff.py`）：将合格/最新研究设计导出为 `edara.downstream-experiment-handoff/v1` JSON，并将外部实验结果回传（`edara.downstream-result-feedback/v1`）经 `PolicyScienceService` 记录为不可篡改的 `qualified-research-reopen/v1` 触发源（不伪造实证通过资格）。
  - `edara-ui` 提供基于 SQLite 文件头/WAL-SHM 指纹缓存的极速工作台、一键模型装配与开题向导、SSE 实时进度流及人类可读的 **Reader View（成果阅读器）**。

---

## 3. 源码包结构

```text
src/edara/
├── artifacts.py / errors.py / path_utils.py   # 通用路径规范、错误与制品辅助
└── framework/
    ├── topic/         # 开题契约、范围审计、RQ 绑定 (L1)
    ├── scout/         # 多源学术检索与边界过滤 (L2)
    ├── p1a/           # PDF/文档解析、切分与基础 DB 模型 (L2/共享层)
    ├── p1b/           # 检索客户端与跨篇关联批处理 (L2/共享层)
    ├── p2/            # 证据、方向门控与补充逻辑 (共享层)
    ├── p3/            # 早期 Proposal 结构模型 (共享层)
    ├── p4a/ p4b/      # 阶段实验验证与多课题基线对比辅助 (共享层)
    ├── flow/          # 端到端阶段串联入口
    ├── design/        # stage_rubrics (v2..v10) 与核心评价规范 (L4)
    ├── research/      # 版本树、Review、Preflight、Candidate Comparison、Idea Portfolio、Design Oversight、Repair Routing (L3/L4)
    ├── domain/        # Pydantic 数据契约、错误码、输出/评审模式定义
    ├── policy/        # PolicyLoop、Offers 投影、Selection Packet (v1..v7)、恢复与 CLI (L5)
    ├── execution/     # RuntimeService、操作账本、control-cost、语法与格式纠错、Batch 调度 (L5)
    ├── providers/     # Live / Single-Action / Capacity HTTP 传输适配
    ├── experiments/   # 受控实验准备、资源绑定、SSH/Docker 执行桥接
    ├── bench/         # AI Idea Bench (aiib)、KDD IdeaBench (ideabench) 与分解 Pairwise 评估 (decomposed_eval)
    └── ui/            # FastAPI Workbench 服务端与工作区只读/操作接口
```

> 注：`p1a`–`p4b` 与 `flow` 目前仍被 `scout`、`policy`、`research`、`ui` 及 `bench` 复用底层 DB schema、模型与搜索客户端，属于在役共享组件而非死代码。
