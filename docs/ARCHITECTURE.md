# 架构与制品契约

当前主线为 `edara.framework`，由 `cli.py` 组装运行。本文描述当前职责与硬边界；实施顺序及运行状态见 [路线图](plan.md)，命令见 [操作说明](OPERATIONS.md)。部署与恢复授权以该 run 的冻结源码和维护回执为准，历史版本和单次运行结果不作为当前能力证明。

## 执行、事实与副作用

LangGraph 管理控制图、任务图、thread、checkpoint 和 interrupt；LangChain `create_agent` 管理模型与 typed tools 的交替执行。宿主安排已准入任务的并发等待，按完成事件推进控制图。Policy 提出工作，领域层检查权限与准入，统一提交者写入科学事实。

| 权威状态 | 保存内容 |
| --- | --- |
| 框架执行 | 每个 run 的 `checkpoints.sqlite` 保存控制、worker 消息及恢复位置 |
| 科研事实 | 工作区 `application.sqlite` 按 `run_id` 隔离任务、来源、实际读集、制品版本、Review、缺口和提交回执 |
| 调用与副作用 | 完整请求、原始响应、attempt、发送认领、预算预留、结算及消费绑定；大对象保存为不可变 blob |
| 派生记忆 | `AsyncSqliteStore` 保存有来源的检索索引与摘要，可重建，不替代原记录或科学读集 |

数据库使用短事务，锁不跨模型调用或外部等待。请求预留与发送认领原子绑定；原始响应先可靠保存，科学提交与消费回执幂等衔接。checkpoint 不是科学事实或费用的替代账本。进程所有权锁限制同一 run 的执行 owner。

任务固定研究目标、角色、材料快照、工具权限、账户及预算 scope。不同任务分别拥有消息、工具计数和读集；模型不自行生成持久身份或存储绑定。失效输入产生明确拒绝或 stale 回执，不以新状态覆盖旧结果。

## 科研信息流与核心能力归属

当前流程是：问题与材料协议 → 检索／导入 → 阅读提取 → 独立来源审查 → 证据与缺口 → 综合 → 候选评估、比较、选择 → Method／ValidationPlan → 独立终审。补证、修订和挑战回到受影响的具体对象；流程不保证科学接受。

| 职责 | 当前归属 | 使用边界 |
| --- | --- | --- |
| 问题、材料协议、模型与预算 | `domain/live.py`、`domain/materials.py`、`profiles/live.py` | 显式配置与任务目标，不以历史课题默认值代替授权 |
| 检索、全文、解析及来源位置 | `literature/`、`providers/live_literature.py`、`storage/user_materials.py` | 原文与解析身份固定；获取、解析、读取和审查分别记录 |
| 提取、证据、综合与缺口 | `runtime/science.py`、`domain/science.py`、`storage/science_repository.py` | 科学输出校验、实际读集、引用及独立来源审查共同约束提交 |
| 候选、条件、比较与 Proposal | `design/`、`domain/proposal.py`、`storage/proposal_repository.py` | 逐版本审查、依赖失效和修订，不用作者评价替代 Review |
| 上下文、摘要与长期记忆 | `context/`、`storage/research_memory.py` | 同一研究工作区内提供有来源线索；必读材料须实际送达当前任务 |
| 调用、预算、恢复和接续 | `providers/`、`storage/`、`runtime/` | 复用框架执行身份和账本，恢复判定规则位于 `providers/recovery_policy.py`，原账本与host负责执行 |
| 诊断及外评 | `evaluation/` | 只读诊断不授予科学接受；真实外评须合格交付和独立额度 |
| 实验、分析与报告 | `experiments/`、`analysis/`、`reporting/` | 已有固定 profile 工程实现，本轮冻结为后续能力 |

旧执行树和当前发行包的 `edara-agent` 入口已移除；P24-X18中仍被使用的纯判定规则迁入 `providers/recovery_policy.py`，没有复制旧调度器或状态库。原阶段恢复的科学成果语义由现有X40接续承担，原执行位置由LangGraph checkpoint承担。当前能力去向及未接通部分的验收以 [阶段 8 收敛记录](../evaluation/manifests/p333-stage8-engineering-v1.json) 为准。

## 来源、覆盖与科学 Gate

原始 PDF、解析结果、span 位置、质量标记和源码／解析器身份均保留。目录查询只说明存在什么材料；正文读取还须通过任务授权，形成精确版本的工具回执。全局读取目录、继承来源和摘要都不等于当前任务已经读过或收到正文。

材料覆盖目录可以列出尚未解析的来源。作者正式 `source_screening` 仍只接收已授权的解析来源；目录中的未解析条目不因此获得正文读取、模块提取或科学接受资格。它们继续留给补证及独立材料覆盖审查，作者的排除判断不能替代 Reviewer 的结论。

作者将冻结目录中的未解析来源以 `catalog`、空引用写进筛选稿时，原 ToolStrategy 返回精确纠正提示，由作者修稿并保留材料缺口。该提示不自动删除条目，不要求重复读取已交付正文；真正缺读仍须新增实际读取。任意外部 source、跨来源引用、伪造 document 或模块绑定继续拒绝，不能利用一个合法目录条目掩盖它们。

提取同时检查来源忠实性、相关模块覆盖和证据适用性。显式 `scientific_coverage_contract="edara.scientific-coverage/v1"` 将可核验探索、机制、实验、条件、限制、反证与候选贡献连接到原有 Review。新契约只在新冻结配置中启用，不追溯修改旧运行。

来源 accepted 不代表候选充分。候选 Review 仍须检查具体主张、最近邻差异、适用条件、反证、验证义务及十四项 Rubrics。至少一次可核验查询只是零探索底线，不设论文、原子、关系数量通过线。相关核心材料缺失不能改写为“未来实验再验证”；新的可延期假设须有明确义务和 ValidationPlan。

科学输出只能引用被授权、实际读取且满足来源 Gate 的材料。完整读取依据与采用证据分别保存：`dependencies` 保留读集，`span_ids` 表示实际采用证据的引用闭包。Reviewer 可以读取旧 uncertain 异议，但不能将它自动当成合格支持证据。

`resolve_gap` 可以依据已审证据独立提出解决记录，不要求先生成综合。`close_gaps` 仅消费已独立审查通过、仍与当前观察及精确版本匹配的记录；补证、综合或新制品数量本身不关闭缺口。

两个候选分别评估后才能比较和选择；选中版本展开 Method 与 ValidationPlan，并接受独立终审。候选修订、联动返修、补证和挑战保留旧版本、负评及依赖失效记录。科学拒绝通过新材料或方法修订处理，不能靠结构修复、重复提交或改状态自动通过。尚未建立完整证据时允许交付明确的不完整结果。

## 上下文、工具与反馈

任务包携带完整科学字段、来源条件、反证、未解决 finding 及必须回读的材料。`ContextBuilder` 可以用共享 `dependency_sets` 表示完全相同的依赖列表，但展开后须逐项一致；存储制品和读取工具仍返回原表示。检索目录分页和 Review 分批只控制单次输入规模，不删除必要材料。

本地只读批次先整体核对权限、参数、调用 ID、任务状态和剩余额度，再由原 ToolNode 执行；授权记录不冒充实际读取。Science 和 Proposal 的同任务本地读取在 SQLite 锁外依次执行，避免原生并行工具同时写入阅读回执；任务之间的宿主并行度不变。取消时等待已经执行的本地操作退出后才释放该任务的读取锁，不把仍在运行的线程当成已结束。Policy 的只读批次继续串行执行，最终草稿独占提交。远端获取、非 lexical 的 locate、Jev 和其他副作用保持原执行、计量及取消边界。

记忆由显式 `memory_contract` 启用。Policy、Science 和 Proposal 消费有来源的历史线索，当前必读正文、原反证及 Review 意见仍独立送达。摘要保存完整历史的引用和工具回执；首次尚未交付的正文不因已有 read receipt 被摘要替换。容量按完整 wire、端点能力、输出和累计预算一起核算，不能用隐藏裁剪通过准入。

格式、字段和来源引用错误使用绑定原稿的有界反馈与新 attempt；`max_format_repairs_per_task` 等限制来自冻结配置。重复 Review 对象、遗漏对象和越权对象分别诊断，不由程序挑选一份科学结论。结构修复不能补造科学字段、改变原判断或刷新原任务额度；科学问题继续进入作者修订及独立复审。

## 预算、未知结果与恢复

所有费用使用整数微美元，按 campaign、run、目标和任务祖先 scope 累计；账户并发与请求／token 窗口另行约束。等待限流不获得新科研身份，不刷新预算。新配置可采用金额预算控制，但调用次数与全部 attempts 仍保存。

已保存响应先幂等结算与消费，不重发。`not_sent` 只有在账本证明 HTTP 前连接失败、冻结配置启用恢复时，才沿原 operation 和 checkpoint 有界恢复。`unknown` 不能被普通 resume、换 run 或改任务 ID 当成未发送；原失败和费用预留继续存在。

P24-X18 适配复用已有恢复判定，接入 framework 的同 run 维护、attempt 账本与 checkpoint。显式授权的替代 attempt 必须绑定同一原请求、累计次数及预算；旧未知金额逐 attempt 保留，新尝试单独预留和结算。可能重复收费的上界共同参与准入；部分传输字节不构成完整模型结果。冻结包包含适配不等于该 run 已获得恢复授权，暂停的旧运行也不会因此获得继续消费资格。

整次截止与底层网络超时共用该恢复边界：传输关闭后才记录真实部分响应证据，完整响应优先保存复用。仅由精确未知失败导致的工程 stop 可经原维护预览绑定最终决策和原 checkpoint 后恢复；原停止决策、失败和预留保留，当前执行标志的变化写入不可变维护回执。科学终态和预算不足不属于该入口。

同源码优先从原 checkpoint 恢复。仅执行层的已审修复可通过暂停状态下的 `maintenance-preview/apply` 更新执行绑定；科学 schema、解析器或依赖变化须走完整兼容接续。接续按源码、配置、来源、解析、科学验证器和依赖闭包逐项核验，只复用兼容成果。原 run、响应、失败、Review、费用、unknown 及纠正次数均保留，旧 actor 和旧读集不成为新任务授权。

完全独立科研使用新空工作区、campaign 和 validation scope，无 predecessor 或 origin，只复用原始用户输入与程序；重新检索、解析、阅读和审查。它与同课题工程接续具有不同的材料继承规则，不能用独立新建绕过未知请求或刷新旧任务机会。

## 后续能力与历史

当前真实入口面向 Proposal 生成及另行授权的外评；live 账户绑定拒绝实验 job、Subject 和固定演示决策调用。Study 已有 Docker CPU、本机 HTTP、独立复算及结果反馈，报告已有引用／数值绑定、独立 fake Review、Markdown/PDF 与交付封存。它们的固定 profiles 和历史工程验收不证明通用真实实验或真实报告生成已接通，本轮不扩大该范围。

旧完整架构、逐功能沿革及阶段版本说明保存在 [固定 Git 版本](https://github.com/xixi501/E-DARA-autoresearch/blob/a025370d9b3869695df9fa363912bba8705ed516/docs/ARCHITECTURE.md)。离线查看：`git show a025370d9b3869695df9fa363912bba8705ed516:docs/ARCHITECTURE.md`。历史原文和验收继续绑定当时源码，不控制新方案的执行策略。
