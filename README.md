# E-DARA

## 完整 Plan 与独立评审资格

新冻结配置可选择 `research_tree.completion_target: plan_delivered`（`authorization_scope: research_plan`）。系统先按原 Policy 修订、补证、回退；只有记录了恢复耗尽、已核验的科研停滞或用户明确交付选择后，才沿当前路线补齐 Method、Proposal、Plan。完整交付与独立评审通过分开报告，原 `plan_reviewed` 仍要求严格通过。不执行实验。

必要的用户问题保留为等待状态，释放批次 worker 名额；通过原回答接口收到有效答复后续接同一执行。所有阶段共用题目累计预算上限，不按阶段预留收尾费用；每次请求仍通过原 R2 报价和占款检查。预算不会增加，已封存执行不会复活。若下一次作者请求无法支付，或调用持续失败、没有可用科研路线，保留部分成果及具体阻塞，不用空模板冒充 Plan。

新 run 默认 `startup-contract/v2`：`problem_scope` / `problem_questions` / `validation_requirements` 分离；新候选指导为 `goal-context/v6`、`stage-rubrics/v7`/`v8` 与 v1 的 `scope-calibration/v3`，仅在新冻结配置显式选择后使用；历史 v7/v2 字节、模型角色及旧指导不变。校准当前错误与待验证假设、最简单反例、反证适用范围和 proposer 的上游一致性。固定响应测试验证机制与原评审边界，尚未证明真实模型判断改善。

原生轮次目标与首步前错误的通用修复见 X151：新轮次保留显式目标，初始化失败也能导出原执行的开题成果；既有轮次权限保持。

代码与离线验收已完成，详见 [修复和补验记录](evaluation/manifests/plan-recovery-delivery-calibration-20261105.json)。四题新批已真实运行，因轮次目标传播缺陷停在首个科研步骤前，完整 Plan 0/4；见 [收尾记录](evaluation/manifests/aiib-plan-delivery-r2-closeout-20261105.json)。

## 公开来源恢复修复（2026-11-05，X146）

进一步修复任务隔离错误拦截合法下载重试的问题：仅在原任务已结束、账本无未决操作且原生回执允许重试时重新开放读取。原 3 项失败断言不变后通过，次数、到期时间和 unknown 边界保留。没有真实联网运行、付费调用或科研指导修改。详见 [X146 离线验收](evaluation/manifests/public-source-recovery-20261105.json)。

## 通用恢复修复（2026-11-05，X145）

已完成正常容量等待、观察器误封存和来源修订依赖衔接的通用修复与离线验收，复用现有 R2/BatchService/作者契约。科研指导及已封存 run 保持不变；下一步讨论新批次，尚无修复后的真实运行结果。

## AI Idea Bench 开发批次（2026-11-05，X144）

五题已收尾：5/5 明确封存，0/5 独立评审合格 Plan，账本结算 $2.340282、占款为零。真实运行暴露等待/未知状态衔接、观察器误封存疑点及来源修订依赖问题，当前入口不能视为已验证的可靠全链；本批未修复或续跑。结果与限制见 [收尾摘要](evaluation/manifests/aiib-development-closeout-20261105.json)。

新增 `edara-bench aiib-prepare`、`aiib-run-batch` 和 `aiib-export`，将 AI Idea Bench 的公开 topic 与五篇 inspiration 接到现有 Topic→Plan 主链。KDD IdeaBench 的 `ideabench-*` 入口保持原义。新批次冻结输入、源码、模型、预算和指导；最多两题活跃，失败题原生停止并导出完整已有成果，不在运行中修改系统或补跑。

Idea-level 对照使用 `ideabench-export-ideas` 冻结每题一个 terminal Idea（可为未合格草稿），并由 `ideabench-import-external --arm` 接收 EvoScientist 或 AI-Scientist-v2 候选。`ideabench-idea-report-v2` 分别报告 E-DARA/EvoScientist、E-DARA/AI-Scientist-v2 和两套外部系统配对；E-DARA 混合源码只在 exact source cohort 内汇总。`ideabench-export-maturity` 可从现有数据库只读导出 Proposal 和 Plan 成熟度敏感性，不重跑 E-DARA，也不替代终态 Idea 主比较。KDD 指标仍是官方 hypothesis 接口，GLM 外部评审只作 provisional 结果。

显式 `candidate-comparison/v2` 保留候选比较并解除强制三路：先两个候选比较，再顺序独立 Review，双重复才增加第三个，首个 eligible 沿原树到 Plan。新颖性未确认可继续评审但不宣称已确认新颖；有据重复不作为创新推荐。协议、回执和交付分别记录新颖性与 Plan 资格；当前仅离线验收，真实新 run 另行授权。详见 [架构](docs/ARCHITECTURE.md) 与 [操作](docs/OPERATIONS.md)。

实验性的 `idea-portfolio/v1` 通过显式 bootstrap/run 配置启用：三个不同 operator 的 Idea lineage 按冻结配置各最多修复一或两次，随后用一次性独立 portfolio review 计算可信 frontier 和 `Trusted Yield@3`。默认单路行为不变；portfolio reviewer 失败或 unknown 不自动重发。`edara-bench idea-portfolio-report` 只读复算 receipt。当前只有 fixed-provider 离线验收，不构成真实研究效果、SOTA 或 RSI 证明。

本批原授权为五题开发试跑，每题累计最多 $7、生成合计 $35；不执行实验或付费外评。准备、离线检查和真实完成分别记账与报告，运行结果不自动代表科学有效性或榜单成绩。协议与命令见 [evaluation/README.md](evaluation/README.md) 和 [OPERATIONS](docs/OPERATIONS.md)。


E-DARA 是一个可恢复、可回溯的科研 Agent 框架，将检索、证据处理、研究设计、独立审核和累计费用管理组织为可检查的研究流程。

```text
Topic + 种子材料 → 阅读与证据准入 → 有来源依据的 Idea
↔ 针对实际依赖补证、原子证据与反证
→ 独立 Review → Method → Proposal → ExperimentPlan → plan_reviewed
  每个研究阶段均保留独立 Review 和精确依赖绑定
```

## 项目入口

| 目录或文档 | 用途 |
|---|---|
| `src/edara/` | 框架、执行与费用、研究状态、Policy、工作台 |
| `tests/framework/` | 固定响应、临时数据库和浏览器验证 |
| `tools/` | 测试运行器、登记校验与运维检查 |
| `evaluation/` | Feature Registry、历史验收索引及必要源码快照 |
| [系统讲解与案例](docs/ARCHITECTURE.md) | 面向研究讨论的流程图、五个设计特点、成功与未完成案例，以及证据边界 |
| [共同配置冻结清单](evaluation/manifests/development-common-config-20261104-v1.json) | 下一批开发的共用配置；尚未选题或启动，不构成主 benchmark 的选择 |
| [架构](docs/ARCHITECTURE.md) / [操作](docs/OPERATIONS.md) | 系统契约、安装、配置和恢复入口 |
| [上下文](docs/CONTEXT.md) / [任务](docs/TASKS.md) | 当前决定、待办与历史边界 |
| [当前收尾与后续计划](docs/CONTEXT.md) / [路线](docs/plan.md) | 第二轮开发结论、待校准指导和未解决问题 |

## 当前交付边界（2026-11-04）

第二轮六题开发验证已收尾：完整系统获得 2 份通过原生 Review 的 Plan，直接生成获得 6 份有效假设。开发过程中有源码修复和人工恢复，不能视为统一版本的性能估计；通过 Review 的 Plan 仍发现统计一致性和计算真实性漏检。正式实验、Policy/rubrics 独立收益、RSI 与 SOTA 均未得到验证。

修正判例后的固定 DeepSeek/GLM 校准已收尾：48 个请求、44 份正文、33 份满足原生输出契约。可读判断与结构有效性分别统计；单步校准关闭了生产恢复，不能用 33／48 代表完整系统的交付率。`goal-context/v5`、`stage-rubrics/v6` 仍是显式候选，未自动替换旧配置。详细发现见 [CONTEXT](docs/CONTEXT.md) 和 [验收记录](evaluation/manifests/current-capabilities-v1.json)。

当前离线收尾重点是遇错恢复和已有成果交付。复用有界纠错、原响应重放和任务隔离；Plan 仅澄清字段含义，不增加科学 Gate。运行停下也能从工作台“导出已有成果”或 `edara-policy deliver` 取得草稿、精确依赖、证据、评审和费用，未通过内容明确保留为草稿。操作见 [交付与恢复](docs/OPERATIONS.md)。本轮没有新增付费调用或 benchmark。

Git 只包含源码、测试、文档与脱敏验收索引；真实数据库、原始响应、输入材料、凭据与日志留在仓库外。旧版本、失败、费用和独立评审继续保留；历史测试通过数不代表当前版本全量通过。

## 当前状态

| 项 | 状态 |
|---|---|
| 真实开发结果 | 第二轮 2／6 份原生合格 Plan；第 1 题本次执行无运行中外部干预，第 10 题有工程修复与原生恢复；旧 run 均保留 |
| 科研状态权威 | `research/` 在现有 `research.db` 中管理不可变版本、head、依赖、审核包和 promotion；沿用 jobs/calls/decisions/events |
| 阶段审核 | Plan 路线为 Idea／Method／Proposal／Plan 的 1／1／3／1；分阶段 rubrics 投影为 5／8／4／8，模型判断质量另行核验 |
| `eligible` | 仅表示指定版本可进入下一阶段；不表示假设已证实、实验可执行或科学有效 |
| 候选选择 | R3 Policy 提交明确候选与逐项比较依据，R1 重查资格和版本后提交；不自动 merge，不把排序当科学证明 |
| 科研调度 | 一次具体委派完成即返回 Policy；观察绑定版本、问题、证据、独立审核与技术阻塞，避免用制品数量代替进展 |
| 持续研究 | 默认最多 3 个活跃 Idea artifact，fork 也占位；family 共享历史，同一作者修订及其 Review 合计一轮，停滞按问题与策略累计 |
| 执行与费用 | R2 在同一数据库扩展 root job、operation/attempt 与累计预算；控制和恢复使用明确回执 |
| 历史数据 | 旧制品/响应/失败/费用保留；未绑定 R1 的旧 accepted 显示 `legacy_unbound`，不自动升级资格 |
| 验证 | 当前变更使用定向离线检查；旧 R4 等通过数只适用于各自冻结源码，详见 [验证记录](evaluation/manifests/current-capabilities-v1.json) |
| 未完成边界 | X92–X94 尚无获授权真实小批验收；服务器工程迁移与 Linux 离线/只读验收完成；实验 Backend 待明确可用入口，正式实验与科学有效性未验证；外部账单真实性验证器未接入，unknown 保留 hold |

## 目标架构（P1 起）

- **Policy 指挥官**：高层 `intent + target`，事件驱动；不直接调工具。
- **专家 subagents**：Scout / Atomizer / Linker / GapFinder / Ideator / Critic / Designer / Editor / Final Reviewer。
- **证据图**：claim 级属性图 + Condition 节点 + canonical Mechanism；图是 artifact 的派生索引。
- **方向树**：证据全局累积；Idea/Method/Plan 候选形成优先 DFS 路径；科学受阻切换路线，保留历史，不回滚数据库。
- **压缩**：抽取式 Evidence Card（exact quote + conditions + limitations）；不做 source 抽象摘要。
- **Review**：来源 admission 与阶段资格分开；Reviewer 审系统构造的版本绑定 packet，核心项的 `insufficient` 保持未确定，一般建议不阻断轻策略中间推进。
- **Runtime**：薄 SQLite job queue + lease + 幂等提交；不再以 LangGraph 为核心。

详见 [ARCHITECTURE](docs/ARCHITECTURE.md)。

新 Policy 使用 `research/offers-v2`：程序冻结事务绑定，模型选择 Offer 并填写科研任务，检查、检索、准入、证据评估、作者修订、版本评审、候选选择、结论或用户待办分别派发。作者不顺带评审或选择；补证不自动重评、换分支或重做方法。`edara-p2`、`edara-p3` 仍保留为用户显式启动的阶段批次，不代表自主 Policy。旧 `research/v1` 和 stage-policy 只用于冻结历史运行及明确的 fake 回归用例，新 live 不走粗粒度阶段派发旁路。

已有资源预检、上传材料的不可变字节快照与 P1a 准入、绑定原响应的统一输出契约与本地格式恢复，以及已提交动作的精确回执恢复。资源缺失不占科研动作准入次数；轻策略下 metadata 被拒来源由真实 Policy 决定和程序授权检查后读取；旧策略仍保留原审计要求，读取不授予科学资格。撤销选择使用禁止网络发送的维护边界，保留版本、审核和累计费用。各次冻结验收见能力索引，操作细节见 [OPERATIONS](docs/OPERATIONS.md) §6。

`design_ready` 仅表示指定 Proposal 及精确父链具备进入 ExperimentPlan 设计的资格，仍标记 `empirically_validated=false`。实验设计、资源协商、执行和结果审计属于 R5。

## 运行与证据边界

- 已收尾的开发批次及旧暂停案例保持只读；新源码不自动恢复它们；
- 不要把旧 test-catalog、Registry 历史条目或 P4b 文本偏好当作当前科学能力；
- 不要把 P1a 的 fake 结果当科学结果；reviewer 只是 source-fidelity gate；
- 不要把 P1b 的 idea/Decision Brief 当成实验证据或同行评审；
- 不要把 NearestWork 查询表当成语义最近邻；
- 不要未经明确授权、固定 workspace/profile/预算跑新的 live；
- 当前开发分支使用普通 fast-forward 同步；保留用户文件与共享历史，不合并或发布 release。

## 开发

- 测试入口：`python tools/test_runner.py run -- ...`。
- 本次 Linux 环境固定 Python 3.13.5，框架与 PDF parser 使用独立环境；安装与远程访问见 [OPERATIONS](docs/OPERATIONS.md#linux-远程开发与迁移2026-10-27工程验收完成)。迁移验收完成后，服务器工作树是活动开发副本，本地保留为备份。
- P1/P2/P3/P4a/P4b 入口见各自 handoff；P4b 见 [phase4b 交接](docs/handoffs/phase4b.md)。
- 本地控制台：`edara-ui --workspace <workspace> --port 8765`；R1 GET 只读，写命令须提供精确版本和幂等键。
- live 阶段审核按实际阶段配置独立 Reviewer：轻策略 Idea/Method 使用单评，Proposal 使用三评，仲裁按所选策略配置；缺必要配置阻断，不回退 fake。参数和 API 见 [OPERATIONS](docs/OPERATIONS.md)。
- 环境/操作/恢复边界见 [OPERATIONS](docs/OPERATIONS.md)。
- 证据分层见 [evaluation/README](evaluation/README.md)。
- 旧架构/旧运行说明只作历史参考，见 [history/README](docs/history/README.md)。

许可证 MIT；第三方来源见 `THIRD_PARTY_NOTICES`。


### 原子证据、研究树与批次（离线工程验收）

批次按静态预算和共享账号/计算容量运行，工作台支持预览、单项控制、研究树及原子证据入口。首屏为 `workbench/v2`，只返回当前任务必要信息；完整历史分页和精确原文按需读取，超大字段按 64 Ki 文本翻页并可下载完整 JSON。原 `workbench/v1` 通过 `view=full` 保留。

X92–X94 使用固定 HTTP、临时 SQLite 及合成 Backend 验收；历史暂停课题未恢复、未入批次。X95 对真实约 1.15 GB 库只读检查：首屏从 13,795,129 降到 81,986 字节，当前任务、资格和预算与完整视图一致。最终单请求序列为 9.68–10.76 秒，并发详情读取更慢；先前 9.2 MB fixture 的 0.353 秒不代表真实库或服务器速度。实现边界见[架构](docs/ARCHITECTURE.md)，操作规则见[运行手册](docs/OPERATIONS.md)，实际失败/补验及源码绑定见[交接](docs/handoffs/evidence-dfs-batch-2026-10-27.md#8-p333-x95首屏当前任务历史按需读取2026-10-27)和 `current-capabilities-v1.json#workbench_lazy_validation`。
