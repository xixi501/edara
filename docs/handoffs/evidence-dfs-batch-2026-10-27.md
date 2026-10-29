# 原子证据、DFS研究树与多Topic批次：新对话交接

> 入库整理：本机路径以 `EDARA_LEGACY_REPO`、`EDARA_LEGACY_DATA_ROOT`、`EDARA_LEGACY_LOCAL_ROOT` 代称；仅替换定位前缀，历史结论与标识保持。原文保存在仓库外整理备份中。

日期：2026-10-27，Asia/Shanghai。本文是用户明确要求的新对话入口。

**当前课题保持暂停，作为历史案例保存。新对话先做通用实现和离线验收，不恢复当前run。** 本次只核对现状、固定证据并整理文档，没有实现下述三个新增增量。

## 1. 已确定的方向与授权边界

用户选择的是按优先级做深度优先探索：不同Topic并行；同一Topic只有一个Policy推进一条路径。Policy先选最有希望的候选，其他候选保留，不提前完成所有分支。

- 普通可修订意见先在原分支处理。独立评审明确否定、既有停滞判断触发，或新证据说明路线不值得继续时，Policy记录依据并回到最近仍有候选的分叉点。
- 技术故障、缺API/算力/访问权限、预算不足和unknown走各自等待路径，不当作科学失败，不借换分支重发未知操作。
- 每个Topic找到第一条通过必要检查、达到`preparation_ready`的路线即停止；保留未探索候选，不声称全局最优，不运行正式实验。
- 回退是切换研究路线，保留原产物、响应、Review、失败和累计费用；不是回滚数据库快照。
- 原子补证 → 单Topic DFS → 跨Topic批次，按三个增量实施和验收。早期“先把各分支都推进到Proposal再比较”的建议已被DFS规则取代。
- 用户只提供API、算力和访问权限；设计细化、材料获取、环境、实现和合成验证由系统角色完成。
- 新对话默认只授权代码、固定HTTP/临时SQLite测试和离线闭环。真实小批运行另行确定Topic、资源、各项预算和授权；当前课题不默认入批次。

本次收尾不重启工作台、不apply/resume、不调用真实科研模型、不追加预算、不运行Docker/实验、不提交或push，也不自动创建新对话。跨Stage契约变更在未来实施前登记Feature Registry，复用现有机制，不另建工作流框架、科研费用账本或审核Agent。

## 2. 当前暂停案例及工程基线

### 2.1 2026-10-27收尾只读核对

| 项目 | 状态 |
|---|---|
| 当前仓库 | `${EDARA_LEGACY_REPO}` |
| 旧系统参考 | `D:/E-DARA-autoresearch`；只作参考，不修改 |
| branch / HEAD | `codex/framework-migration` / `d63d41cef37fcfdaf23bcf136b0531dc07d54536` |
| Policy run | `policy-b8cea5624bc01749` |
| execution | `exec-b77417f7ec32400ea41a287b2b7df907` |
| 控制 | `paused`，desired_control=`pause`，revision8；owner epoch44已释放，lease无效 |
| 监测 | `preparation-x90-5`已不存在；本次工具确认`deleteStatus=not_found`，未重新启用 |
| 当前Plan | v9，`rv-690936be1e5a774cd0271e090c48f0925556613e1eaf98728d07b20b1ee4aace` |
| 当前资格 | `ineligible`，核心阻断`rq:rq-3`；Review bundle `rrb-b0642ca5aabdd15504435ad18b0efa2e` |
| 原记录数量 | 148 operations /150 attempts；16科研版本 /16 Review bundles |
| 旧执行 | Topic→Proposal和Plan-only均仍completed；不恢复它们 |

工作区位于运行根`${EDARA_LEGACY_DATA_ROOT}/verification/topic-to-proposal-20261023-offers-v2`下的`研究低概率事件预测中的偏差-以及单-agent-与多智能体系统-mas-的交互是-b2cacf58`。研究库为其中的`research.db`。

金额单位USD，两层不相加，hold不是已花费用：

| scope | limit | settled | hold / unknown | available |
|---|---:|---:|---:|---:|
| Topic | 19.756578 | 4.650726 | 0 /0 | 15.105852 |
| 当前preparation execution | 5.000000 | 0.717473 | 0 /0 | 4.282527 |

原材料累计额度仍为下载1 GiB、存储4 GiB、单项512 MiB。以上余额不代表新批次已获资金或授权，不因恢复/换分支刷新。

两份历史实现候选分别保留为未验收草稿：`call-b2a82a39fbbc5747242b71de`有8个文件，原结算18,333 microUSD；`call-823fde97c3f7d7b95f98998e`有2个文件，原结算16,413 microUSD。两者仍各一个原attempt，保留独立来源，不合并、覆盖或当作已合格实现。

v7/v8当时通过，但旧反馈推动重复修订；v9原RQ3拒绝保留。v8→v9仅变更估计量中的数值界限和解释规则，假说、条件、protocol及要求解释未变。旧Review没有新协议的字段引用，不能追补引用或改写其判断。详细诊断与修复见[原R5交接§32](r5-verification-2026-10-22.md#32-2026-10-26-x91当前状态统一与合格后交接离线交付)。

### 2.2 X91已完成与未验证的边界

已实现：当前任务统一投影、旧focus/任务/策略历史化、合格Plan程序交接准备、基于真实新来源的科学重开、原文要求分类、受限定义引用，以及当前Review意见和变更来源的传递。旧冻结请求仍按原契约回放；当前任务/精确依赖的原响应、控制和预算仍校验。

验收为237个不同定向案例及另1个工作台界面案例。组合运行236 passed、1个fixture失败；该fixture修正后单独1 passed，生产源码未变化。不能写成一次无失败全量回归。固定闭环已覆盖科学发现后重开、keep_plan继续原任务、原文本纠正、独立Review及`preparation_ready`，subject调用为0。

**X91是离线工程验收，不是本课题的真实准备成功。** 原恢复预览未应用，未重启加载并验证新代码。此前“下一步恢复当前preparation”的建议被本次新优先级取代；旧预览只作保留证据，不能作为新对话的启动指令。

### 2.3 源码与证据的固定位置

本次收尾前有327条分组git状态记录，其中展开后291个未跟踪文件。工作树长期未提交，包含已有工程改动和用户文件；不能用`git reset/clean`或覆盖式复制清理。

- X91源码：261个`.py/.js/.html/.css`文件，摘要`8e9ab25aa2723f0c14c2d6529d232fc5424677a83b8c6811d347d2632f4d6d96`。
- 原库本次核对前后SHA256均`7bbfed84d6e0a79a0d2a185bbfbc15e185cb9c9d8fe9a076185df8f32582d5b2`；SQLite使用`mode=ro`及`PRAGMA query_only=ON`，不使用会初始化schema的`Database`。
- 用户组会文档`docs/GROUP-MEETING-2026-10-19.md`的保护摘要为`99eb704f89e28958c491e7866075f1c08ae19cfdb4ad0a39b4efa1e0bd1d01d6`。
- 本次本地证据目录：`${EDARA_LEGACY_DATA_ROOT}/tmp/user/evidence-dfs-batch-closeout-20261027`。其中`closeout.json`记录只读状态/余额/来源事实；`source-manifest.json`记录逐文件hash；`working-tree-before.patch`、`staged-before.patch`与`untracked-before.json`固定原工作树差异；`snapshot/`保存源码、X91验收测试模块和相关索引，共286个文件。这不是Git提交或新科研执行。
- X91原证据位于运行根`current-state-x91/`：`validation.json`、`adoption-preview.json`、`saved-input-replay.json`、`v8-v9-review-diff.json`及测试XML。能力索引为`evaluation/manifests/current-capabilities-v1.json#current_state_handoff_validation`。
- 本课题来源与检索原核对位于运行根`validation-report.md`及`export-manifest.json`。第8组部分阅读的事实勘误保留，不改原处置理由。

本收尾仅变更本文、`docs/CONTEXT.md`、`docs/TASKS.md`及仓库外收尾证据。不重复跑X91测试，不改功能源码或真实研究库；完成后的文件核对见证据目录`document-check.json`。

## 3. 原子证据：已核实的迁移缺口

当前产物准确描述为**已有论文的来源证据图**，不能宣称完成了原子驱动的系统性跨论文补证。

| 能力 | 当前实现 | 本次运行 |
|---|---|---|
| 来源提取 | P1a Atomizer及精确quote/来源校验已接入 | 5篇论文，279节中16节提取；16个atom和14条statement |
| 篇内关联 | Linker按同一paper_id读取端点，提示词限定one paper | 17条边全部篇内：13 supports、3 extends、1 bounds |
| 既有语料跨论文关联 | P2 CrossLinker存在于stage pipeline，当前research Policy主线未接 | `p2_cross_edges`为空 |
| 原子驱动外部补证 | 旧系统有原子需求和缺口补搜，当前缺少贯穿任务 | `p2_supplement_requests`为空；没有可核验原子补证闭环 |

P2 CrossLinker的`admitted`仅表示边已入库，不能替代独立关系语义审核；复用时仍需接通既有Critic。

P1a的30条证据和17条关系仅有`rule-source-fidelity/v1`的`accepted_with_limits`，明确保留`semantic_support_not_reviewed`或`relation_semantics_not_reviewed`。它不是独立关系语义通过。

40/40对应40条有效查询被8组`deferred`处置覆盖；不是所有平台成功、全文阅读或科学充分性。确有3篇种子和2篇检索补充进入库，不能改说所有结果均未读。原第8组“未读”措辞已存在事实勘误，不能再沿用为当前阅读结论。

### 当前接线应从哪里看

| 入口 | 已有能力及限制 |
|---|---|
| `p1a/agents.py`：Atomizer.run / Linker.run / RuleReviewer | 提取消息只有章节标题和正文，缺目标原子/需求；每节最多一atom一statement。Linker篇内，RuleReviewer不判断科学语义 |
| `policy/action_contract.py`：SearchTask；`policy/actions.py`：_seek_evidence / _assess_evidence | 当前搜索以RQ和Topic组织；assess判断已有材料对research problems的关系，不能替代原子补证 |
| `policy/dispatch.py`；`p2/agents.py`、`p2/runner.py` | research动作直接进入ResearchActions，不隐式运行P2；CrossLinker仅链接已给语料，不能当主动外部补搜 |
| `p2/supplement.py` | 旧stage补证按Idea/Method/Proposal评审问题取一个来源，不是atom＋need循环 |
| `p1b/agents.py`：Critic.run_edges | 已有独立关系审核，但只读取单paper的relations，未审核p2_cross_edges |
| `scout/runner.py`、`scout/admission.py`、`policy/search_contract.py` | 搜索/正文准入/每批边界可复用；Topic分数主要排序，不是当前全部结果的硬拒绝 |
| `policy/run_requirements.py`、`search_dispositions.py` | 查询回执和处置覆盖，允许deferred，不检查原子证据充分性 |

以上路径均相对`src/edara/framework/`。R1的`ResearchService._evidence`仍保留机制、条件、quote和hash，不能笼统归因为底层传输丢字段；缺失的是本次补证对象及目标在各消费者间的贯穿。

### 旧系统优先复用与禁止照搬

旧代码位于`D:/E-DARA-autoresearch/src/edara/agent/`，相关主入口实际注册于runtime，并非全部都是孤立代码；代码可达不等于真实运行效果已验证。

- `research_evidence_skills.py`的EvidenceQueryPlanSkill：绑定原子集合/关注集合并规划需求；`evidence_planning.py`按atom＋need规划外部补搜或重读；`evidence_scope.py`投影单个目标原子和缺口。
- `evidence_planning.py`已有最多3轮补搜、2轮无新增及事实级进展计算。复用语义和边界，不复制旧Kernel、StateStore或预算账本。
- `evidence_pair_ranking.py`中“仅Topic重合不足”的rubric可以复用，但其当前调用方是shadow评估，不能称旧线上筛选已启用。
- 旧`research_model_ports.py`把need锁定为expected_relation，并硬拒其他关系；搜索支持遇反证可能被记insufficient。新实现必须把requested_need和actual_relation分开。
- 旧补搜仍混入Topic include/exclude，固定top3和当前P2“最早30条”也不能照搬。相关性分数只用于候选选择，不能变成科学接受或证据强度。
- 旧设计文档`plan333.md`和`docs/ARCHITECTURE.md`明确缺口驱动补证、区分空结果/获取失败/科学否定，补证不自动关闭问题。

## 4. 新对话实施顺序与验收

### 增量一：原子驱动证据闭环

1. 扩展现有委派，区分Topic搜索和atom_evidence；原子ID/内容版本、具体命题、机制/条件/测量、need、搜索范围及停止边界贯穿查询、筛选、选节/提取和关系判断。不能只在SearchTask加atom_id。
2. 第二层以原子命题为相关性对象，Topic仅作背景；迁移适用性回到Idea/Method。访问、预算和授权边界不取消。
3. 复用来源证据存储、CrossLinker端点校验及现有独立关系Critic。requested_need是搜索动机，actual_relation可以是支持/矛盾/边界/扩展/不足；反证可以构成信息进展，但不自动填平支持缺口。
4. 需求内累计查询、阅读和费用；默认最多3轮补搜、连续2轮无新增停止，可显式配置。还要约束多provider合并后的数量；新查询/job/hash/措辞不刷新计数。
5. DOI/arXiv版本/内容hash用于同源去重；同实验或数据复用不能自动算独立复现。关键反例和边界保留。证据卡展示来源/引文位置、条件/测量、实际关系、限制及审核引用，详细正文按引用展开。
6. 搜索结束、未读、获取失败、关系不足、预算停止和科学判断分别呈现；四类均允许为空。新证据影响新版本和相应Review，不追溯改旧结论，不机械重做全部阶段。

### 增量二：单Topic DFS研究树

现有多Idea候选/fork、family和版本可复用，但还不是DFS。`research/store.py`的selection是singleton；`research/service.py`要求Method依赖全局selected Idea，切换selection会产生selection_changed并递归影响Proposal。必须先解决这一语义，不能只补树形UI。

1. 分开分支自身资格、当前活跃路径及最终推荐。focus或推荐选择切换不使其他合法分支失效；确切依赖和内容变化仍正常检查。
2. 从Idea路线建立分支；Method/Plan中互斥科学方案可成子分支。普通版本修订、格式/代码纠正和工具步骤不自动变成科研分叉。
3. 持久保存当前路径、父子关系、未探索候选及处置依据。Policy选择路径，固定阶段衔接由程序执行；同Topic始终只有一个owner和一个当前推进路径。
4. 科学受阻时回到最近仍有可行候选的分叉点；沿用现有候选容量、修订停滞和预算，不新增任意全局步数限制，不通过换branch重置费用或纠错计数。
5. 真实研究树区分分支与版本历史，显示当前路径、未探索/暂停/弃置分支、资格、等待、证据来源和费用。无候选时诚实交付受阻/未得结论；首条preparation_ready即停。

相关入口：`policy/offers.py`、`policy/science.py`、`policy/actions.py`、`research/service.py`及`ui/static/views.js`。旧discovery/continuation执行节点不能直接当科研分支树搬入。

### 增量三：跨Topic批次到准备完成

现有Topic各自workspace/research.db；execution_owner及文件锁按DB/目录隔离。`ui/policy_worker.py`能为不同workspace启动线程，但内存线程表不是持久批次，也没有跨Topic共享账号和GPU容量控制。

1. 保留每Topic独立库、预算和owner。复用旧`agent/batch.py`、`account_queue.py`的启动/共享排队窄机制，接入当前正式启动与控制入口，不复制旧状态库或结算机制。
2. 增加持久批次清单、队列、重启恢复、单项控制和汇总。首版默认最多2个活跃Topic，可配置；不能继承旧实现固定1–2条/并发2的硬架构限制。
3. 跨Topic按真实账号身份公平排队、共享429冷却；对共享GPU/SSH引擎/构建资源统一容量占用。现有Effect容量记录仅在各Topic库，不能单独解决跨Topic冲突。
4. 批次额度静态分配，各Topic上限之和不超过授权；原R2负责settled/hold/unknown，首版不自动挪额度。换Topic、进程或批次不得绕过未知操作和资源责任。
5. 一项暂停/等待用户/科学受阻不阻止独立Topic推进；批次列表显示当前分支、阶段、等待、费用与交付物，可进入该Topic研究树。

### 必要验收

- 原子机制相关而Topic词不同的材料可进入；只有Topic重合的材料不能冒充直接证据。检查实际冻结消息，证明目标贯穿搜索、提取、关系判断。
- 寻找支持时发现反证仍保留；同源重复不增加独立支持；无新增停止并保留未知，不凑齐四类。
- 优先分支科学失败后回退候选，旧失败/费用保留；切换选择不破坏其他分支资格。技术、资源、预算、unknown不误触科学回退。
- 两Topic并行共享账号/计算资源不超发；一项等待时另一项推进。首版使用固定HTTP、临时SQLite、固定SSH/Backend和合成材料。
- 暂停/重启/提交后丢回执复用原事实；批次幂等恢复不重复启动，不重买原响应，不刷新额度。
- 组合离线闭环到第一条preparation_ready后该Topic停止，候选未探索状态保留，subject调用为0。
- 每增量独立验收，记录调用数、重复工作、状态一致性、费用/等待及同范围本地耗时，不只报pytest数量。测试通过后不无理由扩大重复测试。

## 5. 新对话开场指令

可直接复制下面这段，由用户自行发送到新对话：

> 请在 `${EDARA_LEGACY_REPO}` 工作，先读取 `${EDARA_LEGACY_REPO}/AGENTS.md` 和 `${EDARA_LEGACY_REPO}/docs/handoffs/evidence-dfs-batch-2026-10-27.md`，核对工作树及交接证据。当前课题保留paused/revision8历史案例，不恢复、不自动加入批次。请按交接中已确定的顺序持续完成三个增量：原子驱动证据闭环、单Topic按优先级DFS研究树、跨Topic并行批次到preparation_ready。先登记相应Feature Registry并复用已有实现；各增量独立验收，最后组合离线闭环。不同Topic并行，同Topic只推进一条路径，科学受阻才回退，第一条preparation_ready即停；不得改为先完成所有分支再比较。本次只做代码、固定HTTP/临时SQLite测试和离线验收；不调用真实科研模型、不写原研究库、不运行真实Docker/GPU/实验、不追加预算、不提交或push。保留现有用户修改、未跟踪文件、原响应/Review/失败/费用。真实小批运行后续单独授权。

旧run及X91详情按上述证据入口展开，不将本文当成科学接受、真实批次启动或旧run恢复授权。


## 6. 后续代码实施与离线交付（2026-10-27）

上述§1–5保留开场交接时的历史事实。本次在同branch/HEAD的用户工作树上，先登记P333-X92/X93/X94，随后按三个增量实施并分别验收，最后组合两个Topic到第一条preparation_ready。没有提交或push；原paused/revision8案例没有恢复或入批次。

- **X92**：目标贯穿搜索、筛选、选节、提取、跨论文关系及系统ReviewPacket构造的独立Critic。稳定atom＋need累计查询/阅读/费用；反证保留、同源去重、3轮/2轮无新增边界；不自动关闭支持缺口。独立范围153个不同案例最终通过，组合144通过/3个旧入口缺表失败后相关17例补验通过。组合阶段另发现上层validator仍强制RQ的漏接，已按精确atom绑定修正并补验。
- **X93**：分支资格与推荐分开；新任务绑定活跃路径revision和精确依赖，旧冻结任务继续原绑定。只推进一条路径，普通修订不新分支，当前科学依据才能最近分叉回退，首条准备完成即停。最终阶段组合67 passed/99.71s，含实际PolicyLoop、三处提交后丢回执、旧授权与工作台。后续全链组合又覆盖从只有Idea实际生成Method/Proposal/Plan，修复残余selected-Idea validator限制。
- **X94及组合**：批次持久清单、静态额度、显式成员、共享账号FIFO/429和engine/build/GPU容量已接正式入口。最终组合32 passed/1个浏览器fixture失败，修fixture后该例1 passed。两Topic各1execution、1补证轮、11operations/11attempts、7effects；固定HTTP响应共8次、准备下载2次，subject0、重复工作0。一个Topic等待资源期间另一个完成；重启/丢回执/继续均复用原execution。每Topic测试结算60 microUSD、hold/unknown0，测试上限100000不变；这些是fixture账本数字，不是真实花费。
- **工作台**：批次、研究树、原子证据卡和共享资源预览接入；只读事务缓存、精确Review查询、轻近期决定接口与前端请求/渲染优化保持原控制、预算、Gate。权威实现说明在ARCHITECTURE/OPERATIONS；实际当前测试及性能证据在current-capabilities-v1.json。

证据目录沿用本次仓库外 `evidence-dfs-batch-implementation-20261027`，保存各增量XML、validation和source-manifest；固定性能fixture与前后HTTP对比在 `workbench-perf-diagnostic-20261027`。Feature Registry保留未提交的in_progress状态，离线验收单独记录，不捏造实现commit。三个新增条目已按真实测试节点、源码及指标定向验证；全库validator仍遇到交接基线已有P333-X42的implementation.maintenance历史格式，未改写该历史条目来制造全库通过。

后续真实小批运行仍需单独确定Topic、资源、预算与授权。本次没有真实科研模型、Docker/GPU/subject实验，未给历史课题追加预算。


最终补充核验：已修复“旧needs_design准备任务已被新Plan精确替代，却继续挡住当前科学回退”的边界；原waiting行保留，只有既有投影/resolution证明被替代且无任何原hold时才排除，4例通过。最终终态组合11个功能案例通过，出现1个本机浏览器fixture退出错误；补齐目标页加载完成等待后该例单独通过。随后修正证据卡对既有Statement.metric的显示，实际固定HTTP与双Topic组合3例再次通过（58.65s）。各次失败和补验均留在XML/validation中，不记为一次无失败全量回归。

最终源码267个文件摘要：`6e139305de7d460139d2a485c1694268fecaade7f041dd08e1ebebebebe84b31`。原研究库摘要仍为`7bbfed84d6e0a79a0d2a185bbfbc15e185cb9c9d8fe9a076185df8f32582d5b2`，仍paused/revision8、epoch44，148 operations/150 attempts、16版本/16 Review，原Topic与execution预算逐字段一致；用户保护文档与Git HEAD/index均未变。本次18个失败测试临时目录已按marker/lease归属清理，失败XML、代码指纹、校验报告与性能复现fixture保留。真实工作台进程未重启，新界面及性能代码在下次加载服务时生效。

改动范围的 `git diff --check` 通过；全工作树检查仍报告原有AGENTS.md及受保护组会文档的EOF空行，两文件与开场摘要相同，未为清理警告改动用户内容。


## 7. 用户授权的工作台重新加载与真实库只读检查（2026-10-27）

用户另行授权重启工作台，保持课题暂停且不调用真实科研模型。按原解释器、原start_workbench.py及127.0.0.1:8781重新加载。新批次页正常且列表为空；历史课题的research-tree返回空，没有迁移或加入DFS。页头曾误选旧completed执行，现优先当前task.execution_id；真实浏览器已显示“已暂停”。

实际研究库约1.15GB，显著大于先前9.2MB性能fixture。检查暴露并修复课题列表的事务缓存边界、费用汇总读取模型全文、逐execution重复扫描job、输出等待重复扫描step及工作台不消费的Policy搜索审计重放。所有Policy/完成Gate仍默认执行原验证；未添加原库索引或跨请求权限缓存。原接口返回内容hash保持一致。课题列表从16.58秒降到1.59秒；主视图从78.51–83.04秒降到单请求8.66秒，并发检查时15.26–22.98秒。主响应仍约13.8MB历史内容，尚未实现进一步历史懒加载，不能声称真实大库已达小fixture的0.35秒。

本轮定向测试分别23、35、67、60及1例通过（存在重叠，不相加为独立案例）。原库SHA256仍为7bbfed84d6e0a79a0d2a185bbfbc15e185cb9c9d8fe9a076185df8f32582d5b2；仍paused/revision8/epoch44，148operations/150attempts、16版本/16Review，Topic和execution预算逐字段一致。没有恢复、模型调用、真实实验或Git提交/push。证据位于仓库外workbench-reload-check-20261027，能力索引workbench_reload_validation。


## 8. P333-X95：首屏当前任务、历史按需读取（2026-10-27）

用户明确要求把主页面13.8MB历史改为按需读取。已登记X95并将默认接口改为workbench/v2：首屏直接读取当前R1资格、当前Review/要求/待办、R2暂停控制及预算，版本仅摘要；不构造完整Policy progress、历史admissions/outcomes或全部实验状态。原workbench/v1通过view=full保留。当前Plan不再展示上游旧交付为“当前结论”，原结论保留在历史列表。

历史有摘要分页及精确原文入口，包含委派、动作结果、策略、结论、执行、版本、决定、operations和calls；问题/回答、契约及账本亦保留。编辑冲突先补取精确完整版本再三方合并。详情按字段懒展开，超过64Ki文本的字段分页显示并支持完整JSON下载；原文不截断，不切断Unicode代理对。真实历史观察输入约18126902字符，按277页显示，避免一次将整个超大JSON挂到DOM。

真实1.15GB库首屏最终81986字节（原13795129），减少99.4057%。读出的当前任务、Review问题、预算和资格与完整视图逐值一致，历史分页和精确原记录均实际读取。耗时仍有环境/并发波动：早期连续测量11.13/4.72/3.93秒，含详情并发时13.08–15.80秒，最终单请求序列10.45/10.76/9.68秒。只确认大包和隐式历史读取已移除，不声称稳定秒开或所有计算瓶颈已消除。

集成62例通过；随后当前结论过滤单例、closed失败不加载raw单例及最终大字段6浏览器例分别补验通过。早期旧promote首屏断言、执行归属、editor摘要合并及fixture差异的失败与补验保留。原库仍paused/revision8/epoch44，148 operations/150 attempts、16版本/16Review，原库hash和两级预算未变。未调用真实科研模型、未恢复运行、未提交或push。真实服务已加载，证据目录workbench-lazy-20261027，能力索引workbench_lazy_validation；新主页面标签保留，旧自动展开整包的只读详情标签曾失去浏览器控制连接。
