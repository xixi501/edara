# 组会汇报：E-DARA 当前项目进展（2026-10-19）

## 一页结论

- 项目目标仍是：让 E-DARA 从真实材料出发，完成检索、阅读、提取、独立来源审查、候选设计、独立评审，最终形成可交付的完整 Proposal。
- **工程进展明显**：X42 投递/摘要修复、X43 独立科研入口与材料验证、unknown 范围保护均已落地，并有绑定的离线验收。
- **真实科研已经重新独立启动**：新 workspace、新 campaign、新 A/B 身份、新预算；没有继承旧科学成果、记忆、读集或 checkpoint。
- **但尚未形成候选、assessment、comparison、Method/Plan 或完整 Proposal**。当前卡在提取阶段：一次未知提取结果占用重叠来源范围，系统已部署范围保护，pending 任务等待继续。
- 因此本轮汇报应表述为：**“工程闭环和独立科研启动已完成，科学交付尚未完成。”**

## 1. 项目目标与当前范围

目标：

- 从真实论文材料出发，形成经过独立来源审查、候选比较和独立评审的完整研究 Proposal。
- 科学接受必须经过独立 Review 和既定 Gate；不能用工程通过代替科学有效性。

当前采用两条隔离线：

1. **旧 campaign**：保留历史失败、未知费用、原始响应和既有成果；第 59 次暂停，第 60 次只完成零发送准备，未启动。
2. **新独立科研 campaign**：完全独立，新 workspace、新 campaign、新 A/B、新预算；只复用程序与原始用户输入。

旧 campaign 不参与新候选身份，也不把旧未知费用变成新预算预留。

## 2. 最新真实运行状态

最新独立 run：

```text
run_id: 4d533adbc813449ba4b5ac84aa7a598f
workspace: independent-research/20261019-01
campaign: independent-proposal-20261019-01
mode: independent_research
```

最近只读快照（2026-10-19 19:17 CST）：

- `paused=false`，`stopped=false`；
- pending task：`decision:7:method:extract`；
- legal actions：`wait`、`cancel`（cancel 指向 decision7）；
- 当前 active failures：
  - `uncertain_source`（提取模块要求可靠引用）；
  - `outcome_unknown`（worker49 ReadError，hold 540803 micro-USD，send1，未重发）；
  - `unresolved_extraction`（未知提取占用重叠来源，保护已生效）。
- 资源等待：acquire ConnectError（hold 0）、extract ReadError（hold 540803）。
- 当前没有正式 accepted science review，`science_reviews=0`。

注意：这只是最近快照；真实进程 owner 和最新状态应以只读 status 再核对，不在汇报中写成“运行完成”。

## 3. 当前科研数据进展

最近快照：

| 指标 | 数值 |
|---|---:|
| decisions | 8 |
| sources | 10 |
| documents | 9 |
| science reads | 625 |
| science artifacts | 5 |
| science reviews | 0 |
| proposal artifacts | 1（problem_anchor） |

检索：

- 5 次成功、2 次空结果、0 次失败；
- 已形成本 scope 的真实检索证据，不是继承旧 campaign；
- 五篇原始论文在新 workspace 的空 Docling 缓存中重新解析。

已到达：

- 真实检索；
- 源文档解析；
- 部分提取与读回；
- 一个问题锚点。

尚未到达：

- 正式候选；
- 候选 assessment；
- 候选比较；
- Method/Plan；
- 完整 Proposal；
- 外评。

结论：**现在是“真实科研已启动、科学链路未闭合”**，不是完整成功。

## 4. 本轮主要工程进展（其他对话完成）

### 4.1 X42：首次投递和摘要压力修复

解决的问题：

- 第 59 次暴露：73 条实际读回执中只有 62 条正文进入 18 份科学 worker 请求，11 条未首次投递就被摘要外置；
- 提取提交的投递校验存在缺口；
- Reviewer 截断反馈与首次投递、容量压力反馈需要统一。

实现：

- 常规/压力摘要只外置已在同任务真实 worker wire 中投递的完整 AI/tool 批次；
- 首次原文、制品、历史回读和错误反馈整体保留；
- Science 提交、Proposal 提交、纠错诊断共享只读投递校验；
- 来源读集与精确正文哈希、冻结包、逻辑 messages→wire 必须一致；
- 只有实际 `context_capacity` 才触发压力摘要，合法动态输出不误触发。

验收：

- X42 记录绑定 `43e0db5` 和源码指纹 `ae2ff7d…`；
- 共同最终源码两批 108 + 93 = **201 个不同节点通过**；
- 其中 32 项新增专项。

### 4.2 X43：独立科研入口和材料验证

解决的问题：

- 旧 campaign 历史成果不能直接作为新 run 的起点；
- 新 workspace 需要无前驱、新 A/B、新预算；
- 材料激活边界不能被子任务或历史祖先越界；
- Proposal 创建入口不能被“删 scope/删计划”绕过而替换 subject。

实现：

- 显式 `independent_research` 入口：空 workspace、无前驱、新 campaign、新 A/B 身份；
- 外评额度 0 标 disabled，但仍禁止实际外评发送；
- 材料模式 Reviewer 祖先遍历停在激活边界；
- 最终 Proposal 创建事务补齐完整激活校验；四种绕过均拒绝并完整回滚。

验收：

- 最终生产 `04aaa58 / c20f22e…`；
- **99 个不同定向节点通过**（74 投递/准备、11 激活/入口、13 scope/科研流程、1 底层同 scope 缺计划）；
- 独立新建专项 **76 个不同节点通过**；
- A 批 38 通过 / 2 个测试断言失败，补验 2 项通过；B 批 35 通过；双候选专项 1 项通过；
- 历史 354 项保留原版本绑定，不与最终 99 项相加。

### 4.3 unknown 提取范围保护

- 原 task4/worker49 的 `ReadError` 是真正 unknown：send1、raw0、hold 540803 micro-USD，未重发；
- 修复后，未知提取结果占用的重叠来源范围被保护，防止后续任务重复消费同一范围；
- 守护验收 **117 个记录节点**（98 + 18 + 1）；
- 第 6 轮已付费 3 次但未提交，维护预检拒绝错误 ID，记录保留；
- 约束生效后第 6 轮无新增发送；
- 第 7 轮包只包含 Gen-LangSplat 和视角依赖语义两份独立文档及模块义务，原 7 份占用范围仍不完整；
- 80 张受保护表维护前后哈希相等；
- 没有新 retry grant，原 unknown/费用/失败/checkpoint 保留。

## 5. 预算与费用

新独立 campaign 预算：

```text
generation: 30,000,000 micro-USD = $30
evaluation: 0
total: 30,000,000 micro-USD = $30
```

最近快照：

```text
spent:     1,995,048 micro-USD = $1.995048
held:      1,087,227 micro-USD = $1.087227
available: 26,917,725 micro-USD = $26.917725
```

旧 campaign（独立保留，不进入新预算）：

```text
spent:     35,015,341 micro-USD = $35.015341
held:       1,889,751 micro-USD =  $1.889751
generation available: 13,094,908 micro-USD = $13.094908
```

外评：新 campaign 额度 0，未发送；旧外评不自动启动。

## 6. 当前主要风险与阻塞

1. **unknown 提取范围占用**
   - worker49 的真正 unknown 不能盲重发；
   - 它占用重叠来源，导致第 7 轮提取范围不完整；
   - 需要继续按范围保护和正式证据决定是继续包、补证还是保持未完成。

2. **Reviewer 实际 128K 行为未验证**
   - 配置上 Reviewer 已恢复 131072 输出；
   - 端点是否真正接受、是否仍全推理无正文，尚未真实验证。

3. **科学有效性未证明**
   - 当前没有正式 candidate/review；
   - 已通过的 fake/工程测试只证明契约、投递、恢复和 Gate，不证明论文贡献、检索充分性或摘要质量。

4. **旧 campaign 的未知 B**
   - 旧 B 仍不可换 ID 重发；
   - 新独立 campaign 有自己的 A/B，不受旧 B 控制，但旧账本/unknown 仍保留在原 workspace。

5. **不能把节点数当科学结果**
   - X42 201、X43 99、独立 76、unknown 117 都是不同源码版本、不同批次的定向测试；
   - 不能相加成一次全量回归。

## 7. 下一阶段建议（汇报口径）

1. 先保持独立 run 的 pending 状态，不在未确认 owner/最新状态时操作。
2. 以只读方式核对 decision7 的实际包、来源范围和 unknown 保护，决定：
   - 继续当前独立 run；
   - 还是按现有范围保护补证/收窄提取；
   - 不换 run ID、不重发 unknown。
3. 一旦提取完成，继续：
   - 来源独立审查；
   - 至少两个候选或符合当前 Gate 的候选路径；
   - assessment/comparison；
   - Method/Plan；
   - 完整 Proposal 和最终 Review。
4. 真实候选/Proposal 形成后，再讨论外评；新 campaign 外评额度目前为 0。
5. 汇报时明确区分：
   - 工程已通过；
   - 独立科研已启动；
   - 科学交付未完成；
   - 未调用外评。

## 8. 三分钟口头汇报稿

> 这轮的主要进展是把系统从“旧 campaign 反复卡在工程边界”推进到“独立科研 run 已真实启动，并且有可审计的投递、材料激活和 unknown 范围保护”。
>
> 工程上，X42 修复了首次投递和摘要压力下的材料丢失问题，X43 打通了无前驱的独立科研入口，并补上了 Proposal 创建事务的激活校验；unknown 提取现在会保护重叠来源范围，避免重复消费或盲重发。相关定向验收分别绑定 201、99、76 和 117 个不同节点，但它们是不同源码版本的定向结果，不能相加成全量回归。
>
> 真实科研方面，新 workspace 已重新解析五篇论文，完成 5 次成功检索、2 次空检索，形成 10 个来源、9 份文档、625 条读记录和 5 个科学制品；但还没有正式 candidate、assessment、comparison、Method/Plan 或完整 Proposal。当前最近快照是 pending 的 decision7 提取任务，受 worker49 的真实 unknown 范围影响。
>
> 费用方面，新独立 campaign 预算 30 美元，已花约 1.995 美元，held 约 1.087 美元，可用约 26.918 美元；外评额度为 0，没有发送。
>
> 所以现在的准确结论是：工程闭环和独立科研启动已完成，科学闭环尚未完成；下一步先只读核对 pending 提取和来源范围，再继续来源审查、候选和 Proposal，不会用新的 run 或换 ID 绕过 unknown。

## 9. 老师可能追问的点

**问：现在有没有完整 Proposal？**  
答：没有。当前只有 problem_anchor，未形成 candidate/assessment/Proposal。

**问：那这些测试通过说明什么？**  
答：说明投递、材料激活、恢复、Gate 和独立入口的工程契约成立；不证明科学结论正确。

**问：为什么还没有候选？**  
答：独立 run 还在提取阶段；worker49 的真实 unknown 占用重叠来源，系统选择保护范围而不是盲重发，pending decision7 尚未完成。

**问：预算是否够？**  
答：新 campaign 预算 30 美元，目前花费约 2 美元，剩余约 26.9 美元；但预算够不等于科学链路一定完成，仍需真实模型审查。

**问：旧 campaign 的失败怎么办？**  
答：旧 run/响应/失败/费用完整保留，不重写、不换 ID 重发；新独立 run 不继承旧科学成果，只复用程序和原始用户输入。

## 10. 关键文件

- 计划：`docs/plan.md`
- 操作：`docs/OPERATIONS.md`
- 架构：`docs/ARCHITECTURE.md`
- 评价与验收：`evaluation/README.md`
- latest live observation：`evaluation/manifests/p333-stage6-live-pilot-v1.json` 的 `latest_observed`
- X42：`evaluation/manifests/p333-completed-review-feedback-v1.json`
- X43：`evaluation/manifests/p333-materials-validation-v1.json`
- 独立 run 证据：`E-DARA-framework-data/runs/independent-research-20261019-01/`
- 当前 HEAD：`c949d2a0f419421056ea77ad9e799e7b31d65306`
