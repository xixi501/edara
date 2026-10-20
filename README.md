# E-DARA

E-DARA 是一个面向科研的可恢复、可回溯 agent 项目。目标不是“一次生成完整论文”，而是先让系统完成一条可验证的科研链：

```text
搜索论文 → 原子拆解 → 证据链 → gap → 2–3 个 idea
→ 独立评审 → Method/ValidationPlan → Proposal
```

当前处于 **P4b 3-topic 完成（2 positive / 1 inconclusive；人工盲评 deferred）+ Scout v1 reference 检索 + S-02 evidence admission 路径**：单 topic 8/9；3-topic B1 6胜2负1平、B2 7胜2负、B3 9胜；P4a v3 仅在 sandbox；default v1；row-6215 已完成 Scout→admission→6-paper P2→P3→P4b 完整真实流程；后续 7-paper live supplement 成功；P3 v4 版本化重跑完成；auto-supplement 成功；v1/v2/v3 Proposal/P4b 保留；P4c/P5 未启动。真实 phase4 run 已归档暂停，不再 resume；旧 `edara-framework` 已删除并由 tag 保留，当前入口是 `edara-p1a`、`edara-p1b`、`edara-p2`、`edara-p3`、`edara-p4a`、`edara-p4b`、`edara-bench`、`edara-scout`、`edara-flow`、`edara-ui`。请先读：

- [计划：做什么、怎么做](docs/plan.md)
- [上下文与决策记录](docs/CONTEXT.md)
- [可勾选任务清单](docs/TASKS.md)
- [当前正式版本 v4](docs/handoffs/current-v4.md)
- [历史文档索引](docs/history/README.md)

## 当前状态

| 项 | 状态 |
|---|---|
| 历史真实 run | `4ee7e52b…` 已归档暂停；不作为当前能力证明 |
| 运行源码 | M3 `a5340ca…`；M4 已准备、未激活 |
| 当前架构 | P1a/P1b/P2/P3/P4a/P4b/bench/Scout/UI 已实现：`src/edara/framework/{p1a,p1b,p2,p3,p4a,p4b,bench,scout,ui}/`；旧 `edara-framework` 已删除 |
| 文档 | P3 交接 `phase3.md`；P4a `phase4a.md`；P4b `phase4b.md`；P4b provisional positive |
| 测试 | 当前 22 个测试文件、114 个 `test_` 函数；UI 8、Scout 5、P4b 4、bench adapter 7；P1/P2/P3/P4a/P4b/bench/Scout/P2-incremental/auto-supplement/flow-full/policy/version 定向 **195 passed** |
| 最新真实闭环 | row-6215：7-paper supplement + targeted retarget + P3 v3（11 claims）+ 三版本 P4b；工作区总费用 220,544 microUSD |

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
- P1/P2/P3/P4a/P4b 入口见各自 handoff；P4b 见 [phase4b 交接](docs/handoffs/phase4b.md)。
- UI-1 只读流程台见 [ui1 交接](docs/handoffs/ui1.md)：`edara-ui --workspace <workspace> --port 8765`。
- 环境/操作/恢复边界见 [OPERATIONS](docs/OPERATIONS.md)。
- 证据分层见 [evaluation/README](evaluation/README.md)。
- 旧架构/旧运行说明只作历史参考，见 [history/README](docs/history/README.md)。

许可证 MIT；第三方来源见 `THIRD_PARTY_NOTICES`。
