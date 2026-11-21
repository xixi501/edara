# E-DARA 架构决策记录（ADRs & Context）

本文件记录支撑 E-DARA 长期演进的核心架构决策（Architecture Decision Records）、系统不变量与 Git 历史档案索引。

---

## 1. 核心架构决策（ADRs）

### ADR-001：生成、比较、评审与调度四权分立
- **决策**：生成作者（Author）、候选比较器（Comparator）、独立审稿人/仲裁员（Reviewer/Arbiter）与策略控制器（Policy）各自拥有独立上下文投影，互不越权。
- **依据**：单一上下文既写方案又自评极易陷入循环自证；Comparator 负责近邻重复排查与优先级排序，唯有视角隔离的独立 Review 拥有授予阶段科学资格（`eligible`）的权限。

### ADR-002：不可变制品谱系与先记账后调用账本
- **决策**：制品版本、评审选票、原始响应与费用记录一旦写入 SQLite 即不可覆盖；所有外部 API 调用发起前必须创建 `operation` 记录并冻结预算预占。
- **依据**：长程多智能体运行中，任何就地覆写都会破坏科研可复现性与费用可核查性。

### ADR-003：按需扩展的多方向比较（`candidate-comparison/v2`）
- **决策**：保留全量三路并行 `idea-portfolio/v1` 作为可选模式，默认采用轻量级 `candidate-comparison/v2`——先生成 2 个实质区分方向做对比评审，仅当两者均与既有文献重复时才开放第 3 个方向。
- **依据**：兼顾多方向探索广度与早期 Token 预算效率。

### ADR-004：全局未引语料注入（`corpus_evidence`）与 KV 前缀对齐（`v7`）
- **决策**：在比较包中自动注入当前轮次已准入但未被候选直接引用的主题语料；同时通过 `policy-selection-packet/v7` 压缩已晋升历史卡片并固定静态前缀顺序。
- **依据**：堵死靠“故意不引最相近论文”逃避重复检查的漏洞，并大幅提升长程多步调用的 KV Cache 命中率。

### ADR-005：确定性格式修复与科学修订解耦
- **决策**：将 JSON 语法/字段引用错误交由绑定原 `raw_id` 的确定性修复或有界单次格式纠错处理，不消耗科学修订轮次；真正的科学逻辑与证据缺陷由 `design-repair-routing/v4` 精确路由至局部修订或上游重开。

### ADR-006：SQLite 指纹校验缓存与人类优先阅读视图（`edara-ui`）
- **决策**：工作台读取层采用 SQLite 文件头与 `-wal`/`-shm` 元组（辅以连接内 `PRAGMA data_version`）作为零查询缓存指纹，前端采用 Stale-While-Revalidate 瞬时切页，并提供单次聚合水合的 `edara.reader-bundle/v1` 阅读视图。
- **依据**：在不引入外部缓存组件、且保证命令行/后台线程外部写库毫秒级即时可见的前提下，彻底消除多表统计查询导致的界面点击卡顿，并让科研人员直接阅读排版清晰的方案与原文引文。

### ADR-007：通过版本化 JSON 契约解耦下游自动实验执行器
- **决策**：通过 `edara.downstream-experiment-handoff/v1` 与 `edara.downstream-result-feedback/v1` 对接外部实验执行系统，回传结果经哈希核验后登记为 `PolicyScienceService` 审计响应以解锁 `qualified-research-reopen/v1`，同时强制保留 `empirically_validated: false` 直至独立验证完成。
- **依据**：实现“构思设计系统”与“代码实验系统”的跨仓库松耦合协同，同时严守不伪造实证资格的科学边界。

---

## 2. 历史演进与 Git 归档索引

本仓库早期从传统原型迁移至模块化五层框架，并完成了百余项恢复、账本与评审加固。为保持主干仓库整洁，早期过程性交接笔记与单步快照已从 `HEAD` 工作树移除，全部完整保留在 Git 历史与归档标签中：

- **早期原型退休前快照**：Git 标签 `archive/pre-legacy-retirement-20261020`（可通过 `git show archive/pre-legacy-retirement-20261020:<path>` 查阅）。
- **历史功能基线快照**：`archive/registry-*` 系列 Git 标签与 `evaluation/manifests/migration-origin-v1.json`。
