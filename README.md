# E-DARA

E-DARA 是一个面向科研的可恢复、可回溯 agent 项目。目标不是“一次生成完整论文”，而是先让系统完成一条可验证的科研链：

```text
搜索论文 → 原子拆解 → 证据链 → gap → 2–3 个 idea
→ 独立评审 → Method/ValidationPlan → Proposal
```

当前处于 **P1b Decision Brief 已达到工程 gate（带限制，待用户验收）**：单篇证据图 → 2 gaps → NearestWork → 2 idea 分支 → 独立 Critic → promote/prune → Decision Brief 已跑通；P2 未启动。真实 phase4 run 已归档暂停，不再 resume；旧 `edara-framework` 仍是旧路径，P1 新入口是 `edara-p1a` + `edara-p1b`。请先读：

- [计划：做什么、怎么做](docs/plan.md)
- [上下文与决策记录](docs/CONTEXT.md)
- [可勾选任务清单](docs/TASKS.md)
- [历史文档索引](docs/history/README.md)

## 当前状态

| 项 | 状态 |
|---|---|
| 真实 run | `4ee7e52b…` 已归档暂停；0 正式 science、0 Review、0 Proposal |
| 运行源码 | M3 `a5340ca…`；M4 已准备、未激活 |
| 新架构 | P1a + P1b 薄切片已实现并跑通 live：`src/edara/framework/p1a/`、`p1b/`；旧 `edara-framework` 仍是旧路径，不应作为新科研入口 |
| 文档 | P0/P1a 已验收；P1b 交接见 `docs/handoffs/phase1b.md` |
| 测试 | 当前 199 个测试文件、约 1,292 个 `test_` 函数；旧 test-catalog 271/1,772 为历史，不作当前验收 |

## 目标架构（P1 起）

- **Policy 指挥官**：高层 `intent + target`，事件驱动；不直接调工具。
- **专家 subagents**：Scout / Atomizer / Linker / GapFinder / Ideator / Critic / Designer / Editor / Final Reviewer。
- **证据图**：claim 级属性图 + Condition 节点 + canonical Mechanism；图是 artifact 的派生索引。
- **方向树**：证据全局累积；idea/method 竞争分支；statepoint 回退，保留历史。
- **压缩**：抽取式 Evidence Card（exact quote + conditions + limitations）；不做 source 抽象摘要。
- **Review**：claim 级来源硬 Gate；覆盖软 Gate；允许 `accepted_with_limits` / `insufficient`。
- **Runtime**：薄 SQLite job queue + lease + 幂等提交；不再以 LangGraph 为核心。

详见 [ARCHITECTURE](docs/ARCHITECTURE.md)。

## 当前不要做什么

- 不要 resume 当前 phase4 run；
- 不要为它写新的 maintenance guard 或换冻结包；
- 不要把旧 test-catalog/feature-registry 的通过数当作当前能力；
- 不要把 P1a 的 fake 结果当科学结果；reviewer 只是 source-fidelity gate；
- 不要把 P1b 的 idea/Decision Brief 当成实验证据或同行评审；
- 不要把 NearestWork 查询表当成语义最近邻；
- 不要未经新 workspace/固定 profile/预算跑新的 live；
- 不要 push/merge 或覆盖用户文件。

## 开发

- 测试入口：`python tools/test_runner.py run -- ...`。
- P1a fake 单篇：`python -m edara.framework.p1a run --workspace <tmp> --paper <paper.md> --mode fake`；P1b fake：`python -m edara.framework.p1b run --workspace <p1a-workspace> --mode fake --search fake`；live 入口见 [phase1b 交接](docs/handoffs/phase1b.md)。
- 环境/操作/恢复边界见 [OPERATIONS](docs/OPERATIONS.md)。
- 证据分层见 [evaluation/README](evaluation/README.md)。
- 旧架构/旧运行说明只作历史参考，见 [history/README](docs/history/README.md)。

许可证 MIT；第三方来源见 `THIRD_PARTY_NOTICES`。
