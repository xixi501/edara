# 评价与验收

> 状态：P0。当前没有新的真实科研 run；旧 run 与旧 manifest 只读保留。路线见 [plan](../docs/plan.md)，上下文/决策见 [CONTEXT](../docs/CONTEXT.md)，任务清单见 [TASKS](../docs/TASKS.md)。

## 1. 证据分层

| 层次 | 能证明什么 | 不能据此宣称什么 |
|---|---|---|
| 静态代码/文档核对 | 入口、文件、配置、引用关系存在 | 运行已触发或科学判断正确 |
| fake provider / fixture | 契约、Gate、预算、幂等、故障按输入工作 | 真实模型质量或通用科研效果 |
| 真实组件检查 | 固定解析器、Docker、编译器实际执行 | 任意实验、完整闭环或科学有效性 |
| 真实科研过程 | 某冻结源码/配置/材料/预算下实际发生的检索、调用、提交 | 数量代表充分性，或不完整 Proposal 已通过 |
| 独立 Review / 人工判断 | 对明确材料、版本、协议的正式判断 | 自动免除来源、预算、授权和确定性 Gate |

代码存在、测试通过、流程完成、科学有效分别报告。

## 2. 当前状态

- 当前 phase4 run `4ee7e52b…` 已归档暂停：8 decisions、0 science、0 Review、0 Proposal、1 problem_anchor、1,304 reads、284 model operations、202 summary operations、3,555,788 spent、477,771 held。
- 当前测试：37 个当前测试文件、162 个 `test_` 函数（旧测试已删除，tag 保留快照）。
- P1a：fake golden slice 与 LERF PDF fake run 已通过；live 03 通过（3 atom + 2 statement / 4 relation / 9 reviews / 7,217 微美元）；reviewer 仅 `rule-source-fidelity/v1`，不是独立科学 Review。
- P1b：live 03 上完成 2 gaps / 10 nearest work / 2 ideas / 2 idea + 4 edge Critic reviews / 1 compare / 1 promote / 1 prune 保留 / 1 最新 Decision Brief，8,162 微美元；P1 合计 15,379 微美元。
- P2 本地五篇 gate：5 papers / 27 evidence / 8 mechanisms / 6 cross-edges / 3 gaps / 3 ideas / 1 method / merge+promote+prune / 4 条 review batch / 4 条 recovery / 受控 stale+rollback，78,491 微美元；P2 collected 102 tests、10 CLI 命令。
- P3：中文 Proposal 1 份、12 claims 全部带 evidence ID、Final Review accepted_with_limits、14 Rubrics 全部评分、11 CLI、P3 16 tests、14,144 微美元。只验收可读性/可追溯性。
- P4a：6 个合成变体 × v1/v2/v3、24 次独立 judge；v2 被拒绝；v3 sandbox 激活；default v1；44,818 微美元。
- P4b：单 topic 8/9；3-topic 2 positive / 1 inconclusive（B1 6胜2负1平、B2 7胜2负、B3 9胜）；人工盲评 deferred；P4b 合计 164,921 微美元。
- `test-catalog-v1.json`：271 个 current path 全部不在当前树中；只作历史。
- `feature-registry-v1.json`：168 features；397 个 fixed test 文件引用中 278 个不存在；混合当前与历史，不能直接当当前验收。
- P0 基线：[p0-baseline-20261020.json](manifests/p0-baseline-20261020.json)。
- 旧运行证据 `p333-*.json` 原样保留，不改写；它们绑定原源码，不证明当前开发树能力。

## 3. 新架构的验收边界（P1 起）

P1a/P1b/P2 的验收按 [TASKS](../docs/TASKS.md) 和 [plan](../docs/plan.md) 执行，重点：

- **来源保真**：accepted claim 必须有 exact quote/span；quote 支持 claim；
- **覆盖**：缺机制/实验/限制/基线记 gap，不判死整批；
- **部分提交**：有效对象先入库；缺陷记 finding；
- **Review 独立**：Reviewer 不看作者摘要/对话；拒绝必须引用 quote；
- **恢复**：not_sent 有界；unknown 保留；崩溃/重启幂等；
- **成本**：按 operation/attempt 记录；不重置、不隐藏；
- **方向树**：promote/prune/merge/rollback 保留历史与费用。

P3 只做**可读性/可追溯性验收**，不宣称科学有效性；人工盲评/baseline 放 P4 可选。

## 4. 测试入口

```powershell
python tools/test_runner.py run -- tests/framework/test_boundaries.py tests/framework/test_version.py -q
```

测试使用仓库外隔离目录、fake provider；网络、真实模型、Docker、GPU、解析资源分别显式启用。具体命令以 P1a/P1b handoff 为准；P0 只做文档/链接/JSON 检查。

## 5. 证据与历史

| 记录 | 用途 |
|---|---|
| [p0-baseline-20261020.json](manifests/p0-baseline-20261020.json) | P0 基线：run/账本/计数/文档对账 |
| [p1a-slice-20261020.json](manifests/p1a-slice-20261020.json) | P1a fake + live 证据；机械 Review；非科学接受 |
| [p1b-decision-brief-20261020.json](manifests/p1b-decision-brief-20261020.json) | P1b live gaps/ideas/branches/brief；带限制 |
| [p2-local-five-paper-20261020.json](manifests/p2-local-five-paper-20261020.json) | P2 本地五篇 gate；带限制 |
| [p3-proposal-20261020.json](manifests/p3-proposal-20261020.json) | P3 中文 Proposal + 14 Rubrics；可读性/可追溯性 |
| [p4a-rubric-evolution-20261020.json](manifests/p4a-rubric-evolution-20261020.json) | P4a 自动 rubric 演化；v3 sandbox 激活 |
| [p4b-baseline-20261020.json](manifests/p4b-baseline-20261020.json) | P4b 单 topic baseline；8/9 |
| [p4b-multitopic-20261020.json](manifests/p4b-multitopic-20261020.json) | P4b 3-topic；2 positive / 1 inconclusive |
| [ui-flow-console-20261020.json](manifests/ui-flow-console-20261020.json) | UI-1/UI-2；Proposal HITL + audit |
| [scout-v1-20261020.json](manifests/scout-v1-20261020.json) | Scout v1；arXiv reference-only；0 evidence |
| [scout-admission-20261020.json](manifests/scout-admission-20261020.json) | reference→PDF→P1a；live admitted 4 evidence |
| [full-flow-row-6215-20261020.json](manifests/full-flow-row-6215-20261020.json) | 6-paper 真实闭环；Proposal accepted_with_limits；P4b positive |
| [p2-incremental-20261020.json](manifests/p2-incremental-20261020.json) | P2 supplement；live 7-paper 归档/重建 |
| [p2-impact-20261020.json](manifests/p2-impact-20261020.json) | P2 targeted impact；检测/apply |
| [p3-versioned-20261021.json](manifests/p3-versioned-20261021.json) | P3 版本化重跑；v1–v4 保留；新旧对比 |
| [current-v4-20261021.json](manifests/current-v4-20261021.json) | 当前正式版本 v4；8 papers/9 claims |
| [flow-existing-20261021.json](manifests/flow-existing-20261021.json) | existing P2 → P3/P4b 一条命令；fake |
| [flow-full-20261021.json](manifests/flow-full-20261021.json) | raw row → P2→P3→P4b；auto 路径未全验证 |
| [out-of-scope-20261021.json](manifests/out-of-scope-20261021.json) | 误入硬件论文审计隔离 |
| [query-planner-offline-20261021.json](manifests/query-planner-offline-20261021.json) | query planner 离线样本 |
| [policy-live-v4-20261021.json](manifests/policy-live-v4-20261021.json) | Policy v4 stop；无 dispatch |
| [policy-live-shadow-20261021.json](manifests/policy-live-shadow-20261021.json) | Policy shadow p3→p4b→stop |
| [policy-roles-20261021.json](manifests/policy-roles-20261021.json) | p2 fake shadow / supplement fake unit |
| [policy-roles-live-20261021.json](manifests/policy-roles-live-20261021.json) | p2 live shadow / supplement live dispatch |
| [topic-intake-20261021.json](manifests/topic-intake-20261021.json) | topic → scout → admit live shadow |
| [topic-planner-20261021.json](manifests/topic-planner-20261021.json) | topic brief + coverage judge live |
| [policy-p2-gate-20261021.json](manifests/policy-p2-gate-20261021.json) | 3+ papers but coverage blocked P2 |
| [budget-v2-20261021.json](manifests/budget-v2-20261021.json) | pause → grant → resume live |
| [clean-topic-run-20261021.json](manifests/clean-topic-run-20261021.json) | clean 11-paper P2→P3→P4b |
| [topic-alignment-replay-20261021.json](manifests/topic-alignment-replay-20261021.json) | system leakage proposal blocked by 3-reviewer topic gate |
| [p2-topic-gate-replan-20261021.json](manifests/p2-topic-gate-replan-20261021.json) | P2 replan blocked before promotion |
| [p2-targeted-retarget-20261021.json](manifests/p2-targeted-retarget-20261021.json) | P2 targeted retarget；live 重评 2 ideas |
| [p2-auto-supplement-20261021.json](manifests/p2-auto-supplement-20261021.json) | Policy auto-supplement；fake + live OpenAlex 成功 |
| [legacy-test-audit-20261020.json](manifests/legacy-test-audit-20261020.json) | 旧 ScienceRepository 测试债 bounded audit；5 failed/1 passed |
| [legacy-archive-20261020.json](manifests/legacy-archive-20261020.json) | 旧路径已删除；tag 保留快照 |
| [p4b-benchmark-adapter-20261020.json](manifests/p4b-benchmark-adapter-20261020.json) | AI Idea Bench public row adapter；未跑真实多 row |
| [current-capabilities-v1.json](manifests/current-capabilities-v1.json) | 当前 P1–P4b/bench 能力清单；旧 feature registry 仅历史 |
| [p333-stage6-live-pilot-v1.json](manifests/p333-stage6-live-pilot-v1.json) | 真实 pilot 停点/费用/失败；历史 |
| [p333-materials-validation-v1.json](manifests/p333-materials-validation-v1.json) | M3/M4 维护证据；历史 |
| [feature-registry-v1.json](manifests/feature-registry-v1.json) | 历史功能索引；当前状态需重建 |
| [test-catalog-v1.json](manifests/test-catalog-v1.json) | 历史测试目录；当前路径已失效 |

历史索引见 [docs/history/README.md](../docs/history/README.md)。历史结果只证明其绑定版本；不同源码的通过项不合称最终验收。

## 6. 维护规则

- 每阶段结束更新本文件"当前状态"和证据表。
- 新真实验收写独立 manifest，不改写旧 manifest。
- 不把测试数、fake node 数、artifact 数、内部 accepted 数当科研价值。
- 失败、skip、未运行项单列；不把"未运行"写成"通过"。
