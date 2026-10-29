# E-DARA：服务器 Codex 接续交接（2026-10-29）

> 当前授权更新（2026-10-29）：用户要求整理完整项目、做好 Git 管理并推送至 [xixi501/edara](https://github.com/xixi501/edara)。这取代下文历史阶段的“不提交/push”约束；研究保持暂停，端点缺陷尚未修复，新研究轮次仍待讨论。历史运行、审核、失败和费用不改写。

> 路径约定：下文 `$EDARA_ROOT` 是部署根目录，由机器侧配置提供；`$EDARA_LEGACY_REPO` 是保留的旧本地副本。命令执行前须设置对应变量。原机器路径已参数化，原始交接副本保存在本次仓库外备份中。

> **当前优先级最高的是用户的新指令：停稳交接。** 本地对话不再推进科研，不再自动 SSH 续跑。新服务器 Codex 对话收到用户明确的继续指令后，才按本文继续。不要把旧交接中的 `running`、旧 heartbeat 或早期授权说明当作当前自动启动信号。
>
> 交接核验时间：2026-10-29T10:17:13.135356+00:00。当前目标**未完成**；不是“系统全部修好后暂停”。当前代码仍有一个已定位、尚未实施的关系端点筛选修复。

## 1. 接手先读什么

在服务器上直接工作，不再从 Windows 对本机服务器重复 SSH。活动仓库：

```text
$EDARA_ROOT/repos/framework
```

先读：

1. `AGENTS.md`（仓库规则；用户最新要求优先于历史规则）。
2. 本文。
3. `docs/CONTEXT.md`、`docs/OPERATIONS.md`、`docs/TASKS.md` 的当前入口；`docs/docset.json` 说明文档职责。
4. 本次停机事实与最后故障：
   - `$EDARA_ROOT/data/topic-core-round-20261028/new-round/server-codex-handoff-20261029/facts.json`
   - 同目录 `relation-endpoint-diagnosis.json`。
5. 修复相关代码和保存响应，不能把旧验收当作当前生产能力证明。

早期 `paused-handoff.json`、`resume-progress-01…23.json`、一次性启动脚本都是历史记录。本次停稳记录及新的 `resume-progress-24.json` 优先；接手仍须读实时 R2 状态。

## 2. 要完成的目标与授权边界

### 2.1 目标

在同一 Topic、同一当前 research round 中，继续完整研究链，直到**第一条独立审核合格的 ExperimentPlan 达到 `plan_reviewed`**，然后停止：

```text
Topic 检索/相关性筛选
→ 最多 12 篇初始核心来源选择 + 独立 Review
→ 必要正文处理、原子去重/筛选
→ 独立 CoreSet Review 并冻结核心集合
→ 每个核心分别跨论文检索、正文核对、关系审核、探索处置
→ 全核心入口检查
→ Idea → Method → Proposal（三个独立 Reviewer）
→ ExperimentPlan（独立 Review）→ plan_reviewed 停止
```

当前已经走到“CoreSet 冻结后逐核心补证”，尚未进入 Idea。不要重新 bootstrap、新建 Topic、新建 research round，或从头购买已有处理。

### 2.2 科研要求

- 初始核心来源 **最多 12 篇，可以少于 12，不凑满**。种子不自动入选；入选也计入 12。
- 相关候选 `accepted` 不等于全部必读。按相关性、技术覆盖、信息重复，由模型选择、独立审核；不能取前 12 或偏爱已处理论文。
- 12 是论文上限，**不是核心原子数，也不是之后逐核心补证的来源上限**。
- 辅助、候补、未选材料保留，但不阻塞初始核心形成。新增补证原子是证据单元，不自动成为核心。
- 已冻结的核心集合不能被后续 Idea 引用子集反向缩小。当前是 **13 个核心**，都必须完成必要探索与独立处置。
- 四类关系保持：支持、反驳、边界限定、扩展。“前世今生”是探索来源、发展和边界的深度要求，不增加第五种分类。
- 不要求每核心四类齐全、不固定跑满三轮。来源审核、检索执行完成或达到轮次上限都不等于证据充分。
- 科学缺口可在充分探索后，经独立审核作为带限制的 gap 保留；技术失败、未读相关来源、未知请求不能伪装成 gap。
- 同 Topic 只推进一条研究路径，沿既有优先 DFS；只有科学受阻才回退。不同核心是这条路径的必要证据义务，不是先完成所有 Idea 分支再比较。
- Reviewer 输入必须由系统的 ReviewPacket / ScopeProjector 构造；不手剪 prompt，不混旧科学线路、其他分支或 benchmark 私有答案。

### 2.3 不做什么

- 不进入实现、资源准备、Docker/GPU 或真实实验；不跑实验 smoke。
- 不做真实多 Topic 批次、其他系统 baseline 或完整 benchmark 外评。
- 不追加预算，不重开一个 20 美元额度。
- 不手改成功状态、Review verdict、来源指纹、费用或账本来通过检查。
- 不恢复旧 `paused/revision8` 案例，不把它加入批次。
- 不 commit、push、merge、reset、清理用户未跟踪文件或切换/删除工作树。
- 新的未知付费请求不得盲重发，也不能套用原历史未知费用的例外。

本次停机是为了交给服务器 Codex。新对话收到“按交接继续”后，普通通用工程修复、必要离线测试与原预算内科研调用已有授权，无需逐步再问；研究方向歧义、预算越界或范围扩大才询问用户。

## 3. 当前准确状态

| 项目 | 交接值 |
|---|---|
| 容器 | `root@c6a4f893ee03` |
| 分支 | `codex/framework-migration` |
| Git HEAD | `d63d41cef37fcfdaf23bcf136b0531dc07d54536` |
| 当前 Python 源码身份 | `f23f25f556981f4b3da03af72643bb370bea1cb6f03018f678e8225ba92a9d24` |
| 当前 execution | `exec-9b3def74719b4821805783ade0a8bce6` |
| Policy run | `policy-a4802235e8c60022` |
| research round | `round-03985590c5bcebacba3f0b04daf1bd10` |
| 处理策略 | `fresh-derived/v1` |
| 来源策略 | `topic-core-sources/v1`，`max_sources=12` |
| 控制状态 | **`paused / pause / revision 7`** |
| 在途 | **0** |
| owner lease | **无有效租约**；历史 epoch 32 |
| 科研后台 worker | **已退出**；研究 tmux session 不存在 |
| 工作台 | 保留 `edara-workbench`，仅监听服务器 `127.0.0.1:8781` |
| 本地自动接续 | `e-dara-plan-review` 已删除，不会自动迁移到新对话 |
| 当前阶段 | `core_exploration` |
| Idea 入口 | 仍关闭，`usable_for_idea=false` |

代码大量未提交：停机快照记录 **495 条展开 Git 状态、396 条未跟踪、0 条 staged**（添加本文后数量会增加）。HEAD 不代表当前完整源码；不能只 clone 这个 commit 就认为得到当前系统。保留全部现有改动。

### 3.1 已完成与未完成

- 本轮独立完成 Topic 规划、启动 Audit、Topic 检索与相关性筛选。
- 已有 453 个候选，其中旧相关性判断 85 个 accepted；这不是 85 篇必读。
- 初始核心来源 12 篇，经独立 Review 通过，必要处理 **12/12 完成**。
- CoreSet 从 33 个候选原子提出 13 core、16 supporting、4 context；没有 semantic merge，保留 3 个 coverage gaps。
- CoreSet 已通过正常业务 Gate 正式冻结：
  - `core-set-a17e01bc2a2ed57ce8e5ecc8a6401ab9`
  - Review record：`core-record-cfc640aeab51172f7ddd42225780c307`
- 该 Review 由原 5 项 findings + 一次补齐的 21 项组成；原判断/理由不改。不能把原不完整单份响应说成完整审核。
- **逐核心探索评估目前 0/13 完成**。快照为 pending 11、technical_wait 2、额外 evidence_units 17；这些计数不是科学通过。
- 当前 round 尚无 Idea、Method、Proposal、ExperimentPlan。库中旧轮的科学版本只作历史，不能混算。
- `plan_reviewed` 尚未达成。不要仅凭进程退出码、字符串状态或页面绿色宣称科学合格。

## 4. 预算与原责任

单位是 micro-USD；以下来自停机实时 R2，而不是估算的旧交接：

| 项目 | USD | micro-USD |
|---|---:|---:|
| 同 Topic 累计硬上限 | 20.000000 | 20000000 |
| 已结算 | 3.311860 | 3311860 |
| 保留的历史占用 | 0.771860 | 771860 |
| 新在途占用 | 0 | 0 |
| 可用 | **15.916280** | **15916280** |

历史占用对应原 DeepSeek HTTP 400、没有 usage 的请求；用户明确允许**保留占用、在原总额内继续**，不是免单，也不是允许新 unknown：

- 原 operation：`call-cfbf00d32adcbdb898835270`
- 原 provider request：`0a919179-4d81-4d73-8db3-f80cf81cf4c3`
- 原 raw：`raw-ecfbfa39ae648051a5da8887a2f7f199`
- 原 execution：`exec-21fe5225d4f34afea63df1c78a1d6805`
- 授权记录：`$EDARA_ROOT/data/topic-atom-gates-20261028/live-repairs/06-carried-liability/user-authorization.json`

不得重发这笔原超限请求。所有启动、Policy、作者、Reviewer、失败、补缺和工程恢复都共享本 Topic 账本。新 unknown、预算不足或必要权限缺失时停稳保留证据，不能沿用旧例外。

## 5. 最后一个尚未修复的问题——接手先做这里

### 5.1 现象与已确认原因

step 13 的 `seek_evidence` 停在：

```text
Every relation endpoint must be admitted source evidence
code = evidence_target_invalid
```

这是**关系输入清单未按后续来源审核结果收口**，不是服务器缺内存，也不是需要开放权限。不要修改 CrossLinker 的严格端点 Gate。

实际链路：

1. `scout/admission.py::AdmissionRunner._run_sections` 从 Atomizer 收集本次 `target_evidence`。
2. 之后运行 `RuleReviewer`；其中一个 Statement 被拒绝。
3. 返回 source result 时仍含审核前全部 12 个 ID。
4. `policy/atom_evidence.py` 复用这个已完成的 source result，把 12 个 ID 原样送入关系模型。
5. `p2/agents.py::CrossLinker.run_target` 正确拒绝那个非 admitted 端点，且尚未发送这一步的关系模型请求。

主要位置（以函数和实际内容为准，行号会变化）：

- `src/edara/framework/scout/admission.py`，约 778–810，尤其 RuleReviewer 后的返回清单。
- `src/edara/framework/policy/atom_evidence.py`，约 480–507，旧 done source 复用及 relation 调用。
- `src/edara/framework/p2/agents.py::CrossLinker.run_target`，约 253–258，**保持 Gate 不变**。
- 可复用测试入口：`tests/framework/test_atom_evidence_sources.py`。

### 5.2 精确现场

| 对象 | ID |
|---|---|
| 当前 target atom | `ev-a679b531300b8eb416fed52a` |
| need | `aen-e50b810ada7ceb684214b5915bcd640d` |
| target paper | `paper-live-ded7b20b5149-4a691b3788e371bc` |
| 已完成 source job | `job-10ff098336ee44cca0d6739b08bf8d4e` |
| source paper | `paper-live-95267f09b6fa-4a691b3788e371bc` |
| 被拒的 Statement | `ev-5eb295848ba929bf285130d8` |
| 其 Atomizer job | `job-71797304a9554abb9f1e6d5a60cbfbc2` |
| 其原 model call | `call-140ac1c7e6822503ada82cb4` |
| 后续 RuleReviewer job | `job-cf98635d579f4674b42967dd1cb0c02b` |
| 拒绝 review | `rev-4d8ee3b4a814091179566b0c` |

- source job 为 done，原结果保存 12 个 ID。
- 其中 **11 个当前 admitted**；上述 Statement 是 rejected/review_status=rejected。
- 拒绝者是 `rule-source-fidelity/v1`，原因 `quote_not_support / caption_fragment`：引文是不可用的图注片段。
- 原 atomize job 的 done/admitted3/rejected0 发生在后续 RuleReviewer 之前，**不能改写为 admitted2 来掩盖过程**。
- target atom 当前 admitted/accepted_with_limits，source/target 来自不同论文。缺陷是输入筛选，没有证据支持放宽端点资格。
- 详情、每个 ID 状态和拒绝原文在本次 `relation-endpoint-diagnosis.json`。

### 5.3 建议最小通用修复（尚未编码）

1. **新 producer 结果**：RuleReviewer 后，从本次提取 IDs 派生“当前仍合法的 admitted 子集”。必须保持同 paper、所选 sections、原来源/目标绑定。
2. **旧 done 结果复用**：进入 relation 前同样按当前原始审核回执派生合法输入；不能只改 producer，否则当前保存的 12-ID 结果仍会卡住。
3. 保留旧 source job/result、Atomizer response、审核拒绝、费用；在新消费/处置回执中解释排除哪个 ID、依据哪条审核，而不是修改旧清单或状态。
4. 明确区分“已明确拒绝的项”与“未知 ID、跨来源 ID、尚未审核、丢失记录”。后者不能静默过滤后假装成功。
5. 全部候选被拒绝时不调用 relation 模型；保存零合法端点与拒绝原因，继续既有有界流程。**不得自动关闭 need、写 sufficient/gap，或把提取失败当科学无结果**。
6. 保留 source≠target paper、所有端点 admitted、独立关系 Critic、四类关系及全核心入口的检查。

必要定向验收：混合合法/拒绝时只有合法者进入关系模型；全拒绝不发送；旧 done source 可复用且不重做提取/重买原响应；缺失/外来/未审端点仍拒；原 raw/拒绝/费用保持。通过后先只读核对实际 12→11 投影，再按正常入口恢复原 run。

**此修复尚未实施，也未为它运行测试。** 本对话最后只做了只读定位和安全暂停，避免新对话误以为已经修好。

## 6. 运行文件分布

| 用途 | 位置 |
|---|---|
| 活动代码 | `$EDARA_ROOT/repos/framework` |
| 当前真实研究 workspace | `$EDARA_ROOT/data/live-testtime-3234-20261028/topics/the-topic-of-this-paper-is-scaling-test--c17d1c87` |
| 数据库 | 上述 workspace 的 `research.db`（通常有 WAL，读取用 mode=ro，不用 immutable=1） |
| 原始输入 | `$EDARA_ROOT/data/live-testtime-3234-20261028/input/topic-input.json` |
| 五篇原始 PDF 与 manifest | `$EDARA_ROOT/data/live-testtime-3234-20261028/materials/` |
| 本轮解析/来源数据 | workspace 内 `research-rounds/round-03985590c5bcebacba3f0b04daf1bd10/sources/` |
| 大部分历史工程证据 | `$EDARA_ROOT/data/topic-core-round-20261028/new-round/` |
| Core 来源上限/接续证据 | `new-round/core-source-limit12/` |
| Core Review 补缺证据 | `new-round/core-review-completion/` |
| 原子字段恢复证据 | `new-round/atomize-field-recovery/` |
| 本次停机交接 | `new-round/server-codex-handoff-20261029/` |
| Core Python | `$EDARA_ROOT/runtime/core/bin/python`，3.13.5 |
| PDF parser Python | `$EDARA_ROOT/runtime/parser/bin/python`，使用已冻结 CPU 解析配置 |
| 操作入口 | `$EDARA_ROOT/runtime/ops/` |
| 服务/研究日志 | `$EDARA_ROOT/runtime/logs/` |
| 测试临时目录 | `$EDARA_ROOT/data/test-sessions-linux/` |
| Playwright 浏览器 | `$EDARA_ROOT/runtime/playwright` |

本机 Windows 的 `$EDARA_LEGACY_REPO` 是保留的本地副本，不是后续活动开发位置；不要把它覆盖回服务器。现有本地数据尚未清理，本次也未归档或删除它们。

## 7. Topic、模型、检索与凭据

- Topic：AI Idea Bench 2025 的 test-time compute scaling，`source_index=3234`，物理行 341。
- 使用原题及五篇启发论文；不向研究/Reviewer提供 benchmark 目标答案。
- 本轮用多平台、较新文献和公开完整正文，属于流程稳定性验证；不能声称与原榜单完全同条件。
- 文献优先 2024 年至运行日，基础技术/补证可更早。
- DeepSeek Flash：Topic、Policy、Idea/Method/Proposal/Plan作者。
- GLM-5.3-Flash：Audit、证据处理、相关 Critic。Proposal沿用三个独立 Reviewer槽位，Plan一个；以冻结 config 为准，不临时替换模型。
- 检索：Semantic Scholar、OpenAlex、arXiv；Crossref用于元数据/DOI核对。已有部分成功和平台失败，必须分别保留；不能把 partial 原查询改成完整成功。
- 实际 launch：
  `$EDARA_ROOT/data/topic-core-round-20261028/new-round/core-source-limit12/launch-core-sources.json`
- 它引用的 runtime config：同目录 `runtime-config-core-sources.json`。**执行自身的 `execution_state.config_json` 才是冻结权威**，不要因修改模板就认为旧 execution 配置改变。
- 凭据文件：`$EDARA_ROOT/runtime/ops/research-credentials.json`，权限 0600。仅存 DeepSeek、AutoDL、Semantic Scholar 的明确环境变量值。
- 不打印/复制密钥到 Git、文档、命令行、日志或聊天。复用 launcher 的显式凭据装载。

## 8. 已做修复和证据索引——避免重做

以下代码存在、定向测试通过、真实阶段完成是不同事实；历史失败也完整保留。

| 项目 | 当前事实与证据 |
|---|---|
| X92/X93/X94/X95 | 原子证据链、同Topic优先DFS、跨Topic批次、工作台按需加载的基础实现已在迁移仓库；真实多Topic本轮未授权 |
| X98/X103–X106 | Topic先检索、实际引用闭包；保存引用解释；同Topic round隔离；核心集合前置；fresh-derived完整重算。仅原PDF跨旧轮保留，本轮已经完成的派生结果可复用 |
| X107 | 初筛缺项C2与保存结果消费；263→补1、351→补2等调用与失败分别留证，不重复购买已保存判断 |
| X108 | 保存JSON响应的有界、唯一结构解释；不改科学字段/判决，原费用不变 |
| X109 | 必要读取窗口、Core阶段优先顺序、原查询/选中Offer回执验证；旧菜单变化不能抹掉已发生事实 |
| X110 | 公共PDF等待限定为来源。挑战/权限不自动重试；明确Retry-After按既有最多3次边界。旧3个非核心等待保留但不能阻塞当前核心 |
| X111 | 最多12篇核心来源+独立Review+同轮材料复用。`core-source-limit12/` 下有源码前后、定向、单题离线、真实恢复和UI证据 |
| X111后续 | 运行身份不能复用旧Policy run；queued未启动替换；Policy理由长度契约一致；source_identity字典规范化；coverage与剩余gap共存；发布前双方同validator规范化；partial合法子项精确复用/必要来源等待过滤。分别见该目录下 `run-binding-repair/`、`policy-reason-recovery/`、`source-draft-consumer-recovery/`、`source-draft-publication-recovery/`、`selected-source-wait-recovery/` |
| X112 | 来源Review使用同一arXiv work的另一ID：强原PDF/同轮解析制品证明后，仅解释声明引用位置，0调用。**只证明文献work，不证明版本/bytes相同，不给正文/原子缓存复用权**。`core-source-limit12/source-review-reference-recovery/`；消费者集成原证据另在 `new-round/source-review-reference-recovery/` |
| 读取性能 | 一次只读profile 114.671s，其中约97.6s是重复allows_paper/source_admission_receipts；复用现有read_scope缓存，5测试+28论文许可矩阵一致，CoreReview packet字节/hash相同。`new-round/snapshot-profile-20261029/`。未声称所有运行耗时都解决 |
| X113 | CoreSet独立Review漏2语义+11条件+8非核心结构覆盖检查。专属冻结补缺授权、原Reviewer profile、单child；不把旧Reviewer文本送给补充模型。原5findings锁定，新增21，任一负评组合needs_revision；原CoreReview Gate未改。真实一次 `$0.046824`。`new-round/core-review-completion/` |
| X54当前维护 | atomize的`limitation`→声明但缺省的`limitations=[原字符串]`，保留全部限制；冲突/错类型/schema不符拒。23项首次通过，实际0调用恢复。新同类无歧义响应会自动本地投影。`new-round/atomize-field-recovery/`；当前索引在 `evaluation/manifests/current-capabilities-v1.json#atomize_field_recovery`，不改X54旧冻结验收 |

关键已完成响应（不要再次购买）：

- 来源草稿：`call-8bee5eca2139a4710d2f837f`，12篇，原一次 `$0.088554`。
- 来源Review：`call-a114961aa8905fe83988155f`，原一次 `$0.033738`；强身份解释后正式 accepted。
- CoreSet草稿：`call-c37c8511f896ee47f851a3fe`，33候选/13 core。
- CoreSet原Review：`call-bc4e9351871fd7bdea94dd55`，原5findings；单看原raw缺项是预期历史事实。
- 补缺：`call-c6f2145cdfcb970c17c28842`，execution `exec-86177a57a14a44d2b561527a869aecd2`，新增21，已结算46824μUSD。组合正常发布后CoreSet已冻结，不要再补一次。
- 字段恢复：`call-d8a5d21171fc4f10111a3431`，`raw-ee57aa91c75ee87d93914b3ee050bb25`，原406μUSD，已0发送解释；原3 atoms/1 statement完整。

Registry当前228条；X111/X112/X113仍 `in_progress`、`commits=[]`、`result=null`，不能因代码/试跑已有进展就编造提交或历史验收。X54维护与旧baseline/result分开。

旧完整framework回归是某一冻结源码的 **2419 passed / 7 failed / 1 skipped**，后续分次补验保留；不能称“一次全绿”。本轮之后只做与变更相称的定向测试，不重跑整套来消耗时间。最终真正达到目标时再合并一次必要终态审计/保存证据重放。

## 9. 接手后的最短操作顺序

1. 读取AGENTS/本文；核对host、目录、branch/HEAD、源码身份、未提交/未跟踪改动。
2. 只读核对主execution仍pause、没有worker/有效lease/在途；读实时预算。不要把日志中旧 `result_summary.needs_resources` 当作后续运行时的当前状态，优先看R2 `status/desired_control/inflight/lease` 和当前step。
3. 按第5节修复“审核后端点清单”producer和旧done consumer，保留严格CrossLinker Gate及原拒绝。
4. 运行必要定向测试；再用真实库 mode=ro 做12-ID原结果→11合法端点的派生核对，确认原拒绝/费用没变。不要重买P1提取。
5. 保存前后source identity/补丁/测试证据，更新现有责任文档与相关Registry维护引用。普通bug无需另造Feature；确有新跨阶段契约才先登记。
6. 用户在新对话明确让继续后，用原run的正常resume入口，动态核对control revision。不要造失败、不要新开Topic/round/budget。
7. 监控首个target关系提议和独立Critic是否正常完成。然后继续各核心搜索/读取/审核/处置；全部核心合格或独立认可gap后才进入Idea。
8. 第一条合格PlanReview即停。保留未探索研究候选；不做实现/实验。终态核对预算、原占用、旧暂停案例、所有核心义务、原评审与失败历史，并生成交付材料入口。

### 9.1 只读检查示例（服务器本地执行）

```bash
cd $EDARA_ROOT/repos/framework
git branch --show-current
git rev-parse HEAD
git status --short

PYTHONPATH=$EDARA_ROOT/repos/framework/src \
$EDARA_ROOT/runtime/core/bin/python -B \
  $EDARA_ROOT/runtime/ops/research_observe.py \
  --workspace $EDARA_ROOT/data/live-testtime-3234-20261028/topics/the-topic-of-this-paper-is-scaling-test--c17d1c87 \
  --execution-id exec-9b3def74719b4821805783ade0a8bce6 \
  --log $EDARA_ROOT/runtime/logs/research-atomizer-field-resume-20261029.log \
  --worker-entry $EDARA_ROOT/runtime/ops/run_research_plan.py
```

要查库，使用 `sqlite3.connect('file:/绝对路径/research.db?mode=ro', uri=True)` 并 `PRAGMA query_only=ON`；不要对真实库做checkpoint/VACUUM/批量路径替换或手工状态UPDATE。不要输出完整 request_json/jobs.payload/observation_json，里面可能很大；按字段/哈希取最小诊断。

### 9.2 必要测试示例

```bash
cd $EDARA_ROOT/repos/framework
EDARA_TEST_ROOT=$EDARA_ROOT/data/test-sessions-linux \
PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 \
$EDARA_ROOT/runtime/core/bin/python -B tools/test_runner.py run -- \
  tests/framework/test_atom_evidence_sources.py -q
```

新增测试用fake provider/固定HTTP与仓库外临时SQLite。不要自己给pytest加`--basetemp`，runner会管理。只有新增失败/疑点才扩大或重复测试。无必要不装依赖、不造worktree、不重跑wheel/全量回归。

### 9.3 修复验收后才使用的真实恢复命令

**以下不是只读命令，会继续真实科研调用。** 它不应在仅阅读交接时执行。先确认用户新对话要求继续、修复已完成、无另一worker，且实时revision仍为7；如变了，重新核对而不是盲用。

```bash
cd $EDARA_ROOT/repos/framework
PYTHONPATH=$EDARA_ROOT/repos/framework/src \
PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
TMPDIR=$EDARA_ROOT/runtime/tmp \
XDG_CACHE_HOME=$EDARA_ROOT/runtime/cache \
HF_HOME=$EDARA_ROOT/runtime/cache/huggingface \
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 \
$EDARA_ROOT/runtime/core/bin/python -B \
  $EDARA_ROOT/runtime/ops/run_research_plan.py resume \
  --launch $EDARA_ROOT/data/topic-core-round-20261028/new-round/core-source-limit12/launch-core-sources.json \
  --workspace $EDARA_ROOT/data/live-testtime-3234-20261028/topics/the-topic-of-this-paper-is-scaling-test--c17d1c87 \
  --execution-id exec-9b3def74719b4821805783ade0a8bce6 \
  --expected-control-revision 7
```

正式运行放进**一个**服务器tmux session，例如沿用 `edara-live-testtime-3234-fresh`，并用新的日志文件保留旧日志。先 `tmux has-session -t edara-live-testtime-3234-fresh` 确认不存在；如果已存在或R2有有效owner，检查现有worker而不是再启动。

不要用 `run` / `round-start` 代替 `resume`。旧 `continue-policy-*.py`、`run_source_*_3234.py` 和各次one-shot补缺脚本有具体来源/旧revision前提，不能当最新一键启动器。若以后确需工程后继，必须走已有有前驱协议，保留配置/费用/轮次，不能手改failed状态制造资格。

## 10. 工作台与模型材料入口

- 工作台入口仍由 `$EDARA_ROOT/runtime/ops/workbench_service.py` 管理，配置同目录 `workbench.json`。
- `status/stop/start` 仅管理工作台；`allow_batch_recovery=false`，服务启动不恢复暂停研究。
- 服务器端 `http://127.0.0.1:8781`；当前run：`#/overview?run=run-d625bf016e`。
- 本机可继续原SSH隧道的 `http://127.0.0.1:8782/#/overview?run=run-d625bf016e`，也可VS Code端口转发。浏览器在本机渲染，代码和服务在服务器。
- Python代码变更后工作台可能需通过helper重载；别顺手恢复研究。
- 当前首屏约16KB，历史和大字段按需；实测若干次约9–16秒，不是秒开。用户已说速度差不多即可，优先把真实流程跑稳。
- 服务器本地Codex能省去本地每次SSH握手，但模型响应、PDF处理及数据库查询仍有耗时；不要把执行位置变化当作已修复业务bug。

## 11. 必须保持暂停的旧案例

这是另一份被保护的历史case，不是当前新Topic：

- DB：`$EDARA_ROOT/data/verification/topic-to-proposal-20261023-offers-v2/研究低概率事件预测中的偏差-以及单-agent-与多智能体系统-mas-的交互是-b2cacf58/research.db`
- execution：`exec-b77417f7ec32400ea41a287b2b7df907`
- 状态：`paused / pause / revision 8`，在途0。

不要恢复、不入批次、不把其Idea/Method/Review传入当前研究。当前Topic库内的旧轮科学输出同样只作历史；当前round仍用fresh-derived隔离。

## 12. 本次交接保存的证据与验证边界

`server-codex-handoff-20261029/` 包含：

- `facts.json`：当前执行、预算、13核心、旧case、自动化删除状态。
- `relation-endpoint-diagnosis.json`：最后尚未修复问题的真实source结果、12端点及拒绝依据。
- `git-status.txt`、`worktrees.txt`：未提交/未跟踪与工作树登记。
- `working-tree.patch.gz`、`index.patch.gz`：当前Git diff证据（未提交/未应用任何补丁）。
- `runtime-entry-hashes.json`：运行脚本摘要，不含凭据内容。
- `resume-progress-24.json`：本次用户要求停稳交接的最终索引。

最近完整Python源码冻结在 `new-round/atomize-field-recovery/freeze/source.zip` 及manifest；其源码身份仍匹配本次f23f25f。文档/当前维护索引可能在随后更新，本次交接另留摘要。研究DB、blobs、原PDF、parser-cache、模型响应与费用仍留在原持久化目录，不移除。

本次收尾没有真实模型调用，没有重跑完整科学终态审计，因为目标尚未完成；没有为最后端点bug编造测试通过。Git diff出现原文件CRLF提示是读取差异提示，本次未做全库换行转换。

后续最终验收需要分别说明：代码实现、定向测试、真实流程完成、科学资格；不要把补验改写成一次全绿。到目标后再合并终态审计与保存证据重放一次，保留原所有失败和费用。

## 附录：当前冻结的13个核心（仅导航，不替代DB原文/条件/指纹）

| atom_id | 导航主题 | RQ |
|---|---|---|
| `ev-f7b4565f38e13399dcee03b3` | Tree of Thoughts的thought搜索 | rq-1 |
| `ev-40de2ff9e18cd19ebd173cd8` | 过程监督与结果监督比较 | rq-1, rq-2 |
| `ev-f524a1ec0d63293dc290cbfc` | MATH-SHEPHERD自动过程监督 | rq-1, rq-2 |
| `ev-2c396f39a4a2980a050f3c93` | 按问题难度自适应分配推理计算 | rq-2, rq-3 |
| `ev-a679b531300b8eb416fed52a` | 低生成预算下难度条件搜索的4倍计算效率主张 | rq-2 |
| `ev-34cb000fecd3851f6f49b118` | TTS策略不存在跨条件统一最优 | rq-1, rq-3 |
| `ev-2b1cddc0e597f674ca337707` | knockout/league算法的扩展规律 | rq-1, rq-2 |
| `ev-4c39927cee1ddb8563083f05` | PRM引导的迭代轨迹生成与选择 | rq-2 |
| `ev-75ec41837c84069ad74a8ba9` | SOLVE-THEN-LEARN预算约束分配 | rq-2 |
| `ev-166fdc0107e2237550ef56e4` | 推理预算增加的边际收益/过度思考 | rq-3 |
| `ev-81b1a4dfc275297d340de23b` | 噪声评分器下beam选择过估计偏差 | rq-3 |
| `ev-bc12a3d2dcc5661cf403783d` | 不同推理机制不能压成单一预算解释 | rq-1, rq-3 |
| `ev-4b848208294061c12ada7715` | GRACE-Adapt优势随问题难度变化 | rq-2, rq-3 |

这些是待逐一探索的技术命题；“被选作核心”不等于命题已由跨论文证据充分确证。请从原DB读取条件、来源、need与完整指纹，不能依据此导航表修改科学输入。

## 给服务器新Codex对话的开场指令

```text
请在 $EDARA_ROOT/repos/framework 工作，先读取 AGENTS.md 和 docs/handoffs/server-codex-continuation-2026-10-29.md，核对实际branch/HEAD/未提交改动、源码、R2状态、租约、在途和预算。
按交接继续同一Topic/round：先修复最后定位的关系端点清单问题，保留被拒证据及原响应/费用，不放宽CrossLinker Gate、不重买已完成提取；必要定向测试和真实只读复用核验后，恢复原execution，持续推进到首条独立审核合格的plan_reviewed。
沿用原累计20美元和0.771860美元历史占用，不另开预算；不恢复旧paused/revision8，不做实验/资源准备/真实多Topic，不commit或push。普通通用修复和预算内调用自主推进，不需要逐步问我。旧本地自动化已删除，不要重复启动第二个同Topic worker。
```
