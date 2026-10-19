# 架构与制品契约

## P333-X42：已结算截断响应的原范围反馈

当前 framework 的独立 Reviewer 若收到已结算的完整 HTTP 响应，但 provider 明确以 `length` 结束且没有完整正式稿，沿原 `review_corrections` 延续同一评审机会。程序核验原 task、wire、raw fingerprint、计量及精确输入版本，反馈引用原 raw 和交付统计，不将私有推理伪装成正式稿或重新注入。纠正仍使用原模型、完整必读材料及输出上限；正式提交经过原科学 Gate。相同科学快照及同一截断缺陷共用原 grant，不能因 operation、run、统计或诊断措辞变化刷新机会；unknown、未结算及正式科学负评不进入此入口。

相邻上下文和 X41 模块修复继续使用原消费者：重复的依赖、读集、来源候选与原审查列表按完整列表哈希共享，恢复时检查顺序、嵌套引用及内容；工作历史的容量压力通过原记录摘要和完整 AI/tool 批次外置处理，必需材料独立保留。模块映射校验区分真正缺读与已读对象被映射到不相交模块；后者由原 ToolStrategy 返回具体定位，模型自行修订，不要求无意义的新读取，也不由程序删改科学声明。

第59次暴露的首次投递缺口已进入本轮维护：压力只由实际context_capacity触发，合法动态输出不触发摘要。常规及压力摘要都只外置已在同任务真实worker wire中投递的完整AI/tool批次，首次原文、制品、历史回读和错误反馈整体保留。Science提交、Proposal提交和纠错诊断共享只读投递校验：来源读集与精确正文哈希、制品内容/条件/版本、冻结包及逻辑messages→wire必须一致；summary、格式修复引文、Policy、私有外评、未发送和unknown不作科研阅读证明。可累计此前真实投递，pending请求始终复用原输入。原201项证据继续绑定原源码，不冒充本次验收。

## P333-X43：独立科研起点与材料接续

P24-X18的framework适配直接复用`edara.agent.model_recovery`的AUTOMATIC_POLICY、validate_policy和retryable；source_version同时绑定旧策略及transfer_diagnostics源码。旧调用替代链映射到原operation的attempt序号，旧billing_uncertain语义映射到现有metadata中的不可变逐尝试预留凭证。AsyncCalls、ResourceLedger和LangGraph仍是唯一执行与资金入口。显式维护授权绑定原未知操作、原请求、原任务及原checkpoint，可启用同run后续已记录网络中断的有界恢复；两次替代及5/30秒退避沿用旧v2规则，不能通过restart或再次维护续额。Subject/外评、完整响应、HTTP拒绝及科学负评不获得此授权。

operation.hold是旧未知尝试预留与当前发送预留之和，原预算SQL因此仍覆盖全部潜在费用；新响应只结算当前尝试，旧attempt保持unknown与独立预留。未发送失败只释放本次新预留；完整原响应若在替代发送前找回，可对其原尝试结算；已接受替代响应之后不得用另一原始响应覆盖。逻辑请求收到结果可以恢复科学流程，不等于旧费用已对清；观测单列uncertain_model_attempts。提取范围约束只允许持有精确恢复授权的原任务继续，其他任务不能冒领；同任务存在未知待恢复操作时不得另建模型或摘要请求。未来断流保存响应headers/partial bytes及故障类别，部分正文不进入科学输出。

提取的未知发送范围从现有operation、原task package和精确文档推导，不建重试账本。相同研究谱系内的`outcome_unknown` model/summary持有原PDF哈希、解析正文哈希及parser身份对应的提取范围；取消任务、改task/run/document标签或增加别的论文均不能解除。菜单只提供独立未处理文档；新提取包剔除被占用文档及其模块义务，原全局未提取列表和缺口仍保留，不能据此宣称综合完成。若必需证据依赖被占用范围，则明确阻断而不删材料。任务创建、模型准入/claim和正式submit再次检查；旧版本已派的重叠任务仍保留，但不能发送或提交替代结果。已有科学提交可按原回执读取，unknown的费用预留与原响应状态不改变。

X40的`execution-maintenance/v1`在现有metadata记录不可变维护回执、同操作一次性未发送恢复授权及精确已结算工具反馈恢复依据。原LangGraph checkpoint和AsyncCalls直接继续，未创建新run、调度器或尝试账本。`runs.source_version`在显式暂停维护事务中作为活动执行绑定切换；原版本留在原冻结目录和回执链，旧包会被既有source guard阻止。整份预览绑定原数据库/checkpoint、Python/依赖、配置与逐文件执行兼容性；科学契约变化不适用这一窄维护入口。confirmed-unsent grant不更改send_count、原request或attempt，未知及费用预留保持。已保存远程批次失败在验证新handler后恢复原任务；原failures行保留，后续失败追加metadata并恢复阻断。科学结果仍只能由原正式submit和独立Review产生。


`scientific_validation.mode=independent_research`是用户明确授权的新科研运行：只允许在空workspace、无前驱时创建，原Proposal事务生成新的问题谱系和两个subject。配置不允许origin_run_id；现有metadata将稳定scope绑定第一次新run，自己的后续工程接续才沿X40保留该scope成果。新workspace没有旧科学记录、记忆、读集、checkpoint、操作或费用。旧工作区unknown仍按原记录处理，但不是新候选的身份约束；不能将此独立模式作为同工作区自动刷机会的入口。

原输入PDF在本次空parser-cache重新解析。准备工具用可丢弃的空预览workspace执行本次导入及原生control到首个AsyncCalls边界，复用ResourceLedger的纯容量预览；不prepare/claim模型操作、不发模型请求。只保留精确首轮wire证据和本次新生成的解析缓存，预览run/记忆/读集不导入实际新run。实际运行重新创建自己的原生身份并重新做实时准入。外评额度为0时配置预览标disabled，技术容量仍校验，真实费用准入仍被0额度拒绝。

以下`materials_only_validation`仍用于显式继承原问题/subject的工程场景，与独立科研起点分开：

默认关闭的`scientific_validation`通过原X40计划和创建事务启用，包含`mode=materials_only_validation`、精确`origin_run_id`与稳定`validation_scope`。scope由本次授权目的、原问题谱系、起点及来源原文/解析身份计算，不含后继run_id、源码或容量。第一次激活仅复制兼容来源和精确文档/span，以及控制用的原公共ProblemAnchor和A/B subject；旧原子、语句、关系、筛选、审查、综合、补证结论和候选留作历史，不激活，也不因此标成失效。旧未提交任务只作历史，不能成为新纠正入口；Reviewer祖先遍历在该材料激活边界终止，不能继续进入更早祖先重新发现旧候选反馈。之后的工程后继必须保留同scope的新成果，不能再次清空科学状态；创建中断沿原原子交接和launch intent恢复。

现有metadata保存一次性激活证明，现有EvidenceGap/AcquisitionRequest/SourceWork承载本scope的启动检索义务。即使有本地PDF，先开放该义务的external_search；真实已收到、结算和消费的ok/empty搜索才满足执行底线。旧搜索仅作审计和去重基线，失败和unknown不满足；空结果不等于充分探索。菜单、任务包及正式提交都检查同一scope。检索结束后沿原提取、独立来源审查、综合、候选A、六维覆盖与十四项rubrics推进。具体问题、最近邻、机制、可检验差异及边界由新的阅读与综合形成，主题归属不能替代贡献。

原Proposal创建事务在initialize回调后、提交前检查前驱scope与目标scope一致，并核实已应用的X40计划、原subject及授权链。即使直接调用底层创建接口、同时省略配置与计划，也不能交接成无scope的新subject；拒绝时整个新分支及前驱绑定回滚。

新任务读集为空；scope外生成内容在任务包、memory索引、检索、精确读取和摘要入口均不可作为答案返回。Store历史和缓存不删除。原累计预算、纠错scope、原subject及unknown仍生效；原B未知请求不因新run或新模式获得替代发送。候选A与独立合法工作可推进，双候选比较标准不降低。原scope相同证据的初始候选准入幂等，工程接续不刷新机会。新模式是原X40的显式激活策略，不是另一套恢复或科研事实系统。

## P333-X41：补接原有科研覆盖和贡献审查

新环境须显式启用 `edara.scientific-coverage/v1`；缺省不改变旧包、旧输出、原接受范围和旧恢复契约。继续使用 LangGraph、现有来源账本、提取、补证、六维 `MaterialCoverageReview`、`CandidateAssessment`、`RubricJudgment`、独立盲挑战和 Proposal manifest，不新增评分、科研 Agent 或评审账本。

提取作者以具体 `module_id` 声明相关机制和实验：`extracted/excluded/pending/parsing_limited`、理由、原文 span 和新对象键或已授权当前对象 ID。程序保存精确来源、文档、解析器、哈希、实际读集及 receipt；这只是作者声明，不是“全文充分提取”。没有每篇固定模块或原子数量。独立覆盖 Reviewer 须检查声明，并可从实际读取提出作者漏列的具体模块。实质模块结论须检查该模块映射的当前已审对象，不能借用同篇其他模块的泛化原子；未提取的现成实验不能延期为未来验证。模块缺口沿原 gap、增量 extract、source review、独立覆盖复审推进；作者补回执不能关闭科学 gap。不可读来源保留不足，不能为流程推进伪造反证。

同 campaign、同问题和 target 的历史真实检索以原 run/search/operation、授权 query/provider、原响应、归一化结果、消费和哈希证明提供目录。只读引用不复制 operation、费用或来源授权。`ok/empty` 可证明一次完成查询；failed、unknown 和未结算操作不能。空结果不能自动证明无先例；已有相关文献、明确范围和有依据的独立审查仍可支持判断，不强迫制造非空结果。执行时间不等于论文发布时间或全库覆盖保证，时效及适用范围由 Reviewer 明确说明。完整原记录保留，纯执行身份或重复同内容请求不算新科学进展。

历史task请求与原始存储JSON比较，不用当前类型补默认值后的重新序列化结果替换原授权；当前类型/权限校验仍执行。成功检索复核原HTTP地址、完整字节、payload及原候选快照。仅在两份原候选快照同时缺少后加的`record_type`时，允许从原HTTP单列派生类型，原候选列表及其哈希不改；标题、身份、顺序、数量和已有类型必须精确一致。类型元数据不算新检索进展，也不把peer-review、component或资助记录统称论文；原失败不能因新解析器可读而升级为探索证明。

候选评估提前结构化记录原十四项 rubric 的阶段相对判断。`prb-01/02`、`bas-01/02`、`dat-01/02`、`att-02` 是当前核心职责；材料已有明确 adaptation/claim 时也必须审 `att-01`，不能改研究标签或把迁移写成 fact 来逃逸。Reviewer 可以说明保持原条件、无需跨材料交互；程序不会为单材料造自环或强制新组合。其余可延期项必须关联完整 `ValidationObligation`，后续 `ValidationPlan` 保留其三类结果和后果。新机制研究不必发明新组件，但重命名、堆组件或重复已知消融本身不等于知识增量。

主张审查覆盖候选 mechanism、各 prediction 和每项材料 claim/adaptation 的真实字段路径，区分 fact、inference、hypothesis，携带来源证据、条件、实验口径、限制、同源依赖和验证义务。最近邻对比记录共同点、具体差异及知识增量。程序核对精确版本、已读当前证据和实际来源归属；理由是否科学充分仍由 Reviewer 判断。同论文多个原子不是多份独立来源，`bounds` 不等于实证反证，新假设引用文献不等于其效果已被验证。

任务 schema、实际提交、菜单的评审状态、比较/选择、manifest 和外评资格共用原门槛及同一新增检查。当前候选及其采用材料的重要开放gap，必须走原独立 resolution/关闭流程后才能选择；新adequate评审不直接改写旧gap。合法负面评审可以保留 gap/finding 并继续补证或修订；它不等于工程提交失败。候选版本、来源模块或实际探索范围变化后重新核验适用性。原 topic 保留为问题身份，新初始 gap 表达材料方法、实验和基线准备需求；关闭主题归属 gap 不能替代候选贡献评审。旧历史不重写，来源审查不被扩大成新环境的候选通过结论。

## P333-X40：兼容成果接续，沿用现有事务与谱系

旧 `edara.agent.stage_checkpoints` 已提供 `parsed`、`atoms_reviewed`、`evidence_ready` 等阶段及语句、关系图处理边界，按源码影响保留不可变前缀。它的版本化状态库不能直接当作 framework 科学表使用。framework 的 `AsyncSqliteSaver` 负责同一冻结源码下的执行恢复；科学制品的文档head、问题/证据revision及依赖负责当前性；`research_progress` 的交接负责执行所有权和累计科研身份。四者职责不同，记忆索引不能替代正式成果接续。

新入口在既有 `create_science_run → initialize_proposal → initialize_live` 同一事务内重核封存兼容计划，并投影当前前驱已经正式提交的来源阶段成果。计划绑定完整前后源码与运行依赖清单、逐项变更影响说明、实际配置/来源/解析器，以及原行、blob、读集、receipt、响应、消费绑定和科学顺序。只换源码总hash或run_id不构成科学失效理由；未声明或损坏的证据不能静默降级为重新生成。

科学内容和原读证据保留真实来源，source/document/span/artifact/review ID有精确映射；本地外键使用不可执行的provenance actor，并明确原作者/Reviewer。新任务的 `science_reads` 初始为空，独立Reviewer仍须实际读取。审查只有在原对象、来源、验证器和独立性范围复核通过后继续有效；原负评和未解决gap不会因失效而丢弃。局部失效沿实际依赖传播，兼容文档与成果继续保留；原始记录、operations、consumption和checkpoint不复制成新的执行或计费。

首版仅适配第55次的来源阶段。后段扩展复用同一计划、谱系和创建事务，核验正式anchor、gap_resolution及精确candidate的原响应、receipt、读集、材料条件、问题身份和依赖。resolved gap须保留原独立来源审查及适用范围；按实际提交顺序验证依赖，不假定综合必然先于补证结论。候选保留原ID、family、version和内容哈希，新的X41覆盖与贡献资格仍须独立评估。已有失效不因新投影复活，尚未适配的更后阶段仍明确拒绝。

执行要求可更新，但不改原ProblemAnchor的谱系身份。未提交Reviewer稿只延续其精确失败、原纠错机会和剩余scope；新纠正任务使用当前契约包，旧read仅成为必读义务，不冒充新任务已读。原unknown保留真实operation和subject范围限制，换run或task不能重采样；独立合法工作可继续。再次工程接续沿原始owner证明回溯，不依赖复制旧operations、费用或checkpoint。

显式X41目标的兼容计划在零发送阶段核验历史检索目录并绑定范围、目录指纹和精确search证明，创建时重新核验。`identity_conflict`可记录为工程阻断以支持已验证修复后的交接，但仍属于Reviewer的输入完整性错误，不获得模型重提权限；真实不一致的原始记录继续被兼容和科学校验拒绝。

授权本地只读批次中的参数结构错误通过原ToolNode反馈：完整保留原AI调用及费用，整批零执行，不替模型补ID。权限、身份、资源或输入完整性错误不会包装成普通参数纠错。已保存旧失败可进入原Reviewer反馈链；没有新的恢复账本、调度器或科学接受通道。

`read_working_history`属于本地只读批次：原`admit_batch`先核验每条task专属引用、完整blob和总工具额度，再由ToolNode实际返回原历史；越权引用使整批零执行。历史回读保持advisory，不创建source/artifact读集或科学证据。后续不同操作出现已保存的同类批次工程失败时，X40可追加独立维护回执恢复原任务，旧回执及每次失败都保留；相同失败操作不能重复领取恢复。维护预检只核对引用，不登记工具执行或触发模型摘要。

原生 acquire 任务同时返回多个 search/acquire 调用时，先核验整批授权、参数、唯一调用ID及任务依赖；整批不执行，通过原ToolNode为每个调用返回单调用要求，由同任务在原预算内纠正。越权或不完整参数仍拒绝，不执行合法前缀。该维护不允许远程并发，也不解除已耗尽的传输重试或赋予旧失败新发送权限。

## P333-X39：首次来源审查与历史失败

`evidence_work.reviewable` 继续限制当前任务的未解决提交失败，复用原反馈与来源范围。历史任务没有正式审查结论且发送状态已确认时，失败包不再成为新对象首次独立审查的永久来源锁；判断依实际操作、原响应及活动状态，不列举可放行的错误码。未知发送仍保留范围限制，已保存响应但费用未确认不会解除其费用预留。

正式审查结论、来源可靠性、实际读取、精确版本和依赖可采用性仍由现有验证器决定。该变化不复制旧accepted，不重置SourceWork补证机会，不新建任务调度或恢复系统。第55次6个accepted relation因statement未审而不可采用，仍属于正确Gate。

## P333-X36—X38：在现有执行链修复上下文交接

`RecordedSummarization` 对派生摘要的严格 schema 失败使用原 `AsyncCalls` 发起有界反馈。原历史、失败响应和诊断引用进入纠正请求，未完成的 AI/tool 对不会作为活动对话回放。操作 ID 由原摘要 ID 与纠正序号决定，恢复读取保存请求与响应；原稿和全部纠正操作进入最终消费。该机制只替换非科学权威的工作笔记，不把不完整科学稿纳入内容保持修复，也不放宽 `_summary_notes`。次数取所属任务的冻结 `max_format_repairs_per_task`。

Policy 保留原完整 AI 工具批次，在执行前核对工具名及唯一 ID。每个授权 `search_memory`/`read_memory` 通过现有 ToolNode 串行调用，保持原顺序和单独回执；最终请求包含完整原 AI 与各 ToolMessage。`active_call` 不并发共享，原 `validate_observation` 继续逐回执核对。混合 DecisionDraft 或越权工具不能执行；错误 JSON 参数通过原审计反馈，真正授权/完整性异常仍拒绝。

来源补读复用 Science ToolStrategy。实际任务读集与草稿的缺读引用在原生校验中比较；`SourceReadFeedbackMiddleware` 将程序生成的缺项和读集基线写入原 Agent checkpoint。MandatoryContext 每次再交付动态义务，工作摘要不能把它变成仅可选历史。全运行 `actual_read_span_ids` 仍是覆盖目录。首个缺读可以反馈，后续必须有严格增加的实际读取；无进展不能靠改名续费。最终读取检查、来源权限、schema 和独立 Review 均保留。没有新建 Store、恢复账本或调度器。

## P333-X35：复用现有执行链的连接恢复

新的可选冻结策略只针对账本明确记录的 HTTP 前 `ConnectError` / `ConnectTimeout`。host 使用原 task graph、checkpoint、operation 及 attempts 恢复，并通过现有资源等待安排退避；不会创建另一套调度器或重试账本。计数使用原 `send_count`，截止时间附于原失败诊断和 attempt；重启不刷新额度，其他任务完成不能提前触发。未启用的新策略字段不进入旧配置序列化。

provider整次调用截止时间超时属于 `outcome_unknown`，不获得连接重试资格。`live_calls` 只将包围 `send_raw` 的 `wait_for` 所抛 `TimeoutError` 转为既有 `FrameworkError(outcome_unknown)`，保留cause，再由原账本路径保存未知状态及hold。host按任务记录阻断，独立授权工作可以继续；capture及故障注入中的其它异常不被泛化。已有unknown重入在发送前拒绝，已收到响应仍复用。该修复不增加重试、超时上限或恢复框架，也不热改旧冻结环境。

暂停交接继续由 `predecessor_eligibility`、旧 owner 锁和同一创建事务负责。没有 failure 的已确认连接等待直接引用原 operation 事实；普通健康暂停、活跃发送及未知结果不因此获得资格。旧 run 不继承新策略，也不接管旧 pending task。

## P333-X34：原生函数参数的根对象

`PolicyOutputContract.schema` 顶层增加 `type=object`，完整保留 oneOf 及所有分支约束。原 Policy 校验器继续核对合法菜单、对象身份和当前状态，不通过函数 schema 签发科学接受。

最低原生接口检查位于既有 `ResourceLedger._prepare` 的新 operation 分支、请求发布及 claim 之前：已声明 `parameters` 必须是根类型为 object 的 schema，省略参数的无参函数仍允许。只检查实际 native wire；single-action JSON 的逻辑 schema 保持原协议。历史 operation 先按原身份返回，不用新规则重判旧 wire，`prepare_call` / `verify_prepared_call` 仍能核验原失败。

该检查使用既有 `invalid_model_tool` 工程分类，失败不产生 operation、blob、预留或传输。它只保证确定的最低接口要求，不能代表供应商支持全部 JSON Schema 关键词或模型输出必然合规。

## P333-X33：暂停工程分支的显式交接

`handoff_paused_predecessor` 缺省关闭。启用时沿用 `research_progress` 的前驱资格、原生所有权锁及当前/历史绑定，不增加恢复控制器。前驱必须是同一 campaign、同一问题的当前暂停工程分支，且无所有者、在途发送或活跃作业。允许保留可核验原响应的 `received_unsettled`，费用与预留不因此改变；`outcome_unknown` 不能被解释为已完成。

准备通过工具既有 `ReadOnlyWorkspace` 使用普通 `mode=ro`、`query_only` 和一致性读事务，仅保存资格证据；只读对象拒绝应用写事务，SQLite 协调文件按正常读锁机制管理，空 WAL 不能用来推断数据库不可变。实际创建重新核验，并在原创建事务中保存证明、把前驱执行绑定改为历史、建立新当前绑定以及必要 live 配置和预算 scopes；失败一起回滚。前驱的暂停状态、任务、失败、响应、checkpoint 和费用均不改写，未完成操作不转交给后继。历史运行不再获准发送，新 run 仍独立生成和审查自己的科学制品。

记忆工具所返回的本 workspace 授权研究历史可以作为背景；它不包含隐藏目标或私有外评，也不替代当前科学准入。澄清通过新运行提示完成，不更改既有问题正文、哈希或谱系身份。

## P333-X32：原生长期记忆与冻结上下文

沿用 LangGraph `StateGraph`、`ToolNode`、`AsyncSqliteSaver`，以及 LangChain `create_agent`、`SummarizationMiddleware`。新增的是 E-DARA 的来源/权限适配，跨线程索引使用现有依赖提供的 `AsyncSqliteStore`；不另建执行、恢复或重试控制器。原科学记录、不可变 blob、依赖、审查和费用仍由原仓库负责，workspace 内的 `memory.sqlite` 是可重建的派生索引。

记忆共享范围是同一个 framework Workspace 内的研究 run/task，可跨 campaign 和课题。它不跨 workspace 扫描，不是 Codex/DeepSeek 开发聊天记忆，也不自动导入旧项目。

新预览显式冻结 `memory_contract="edara.research-memory/v1"`。缺省字段为 `None` 且序列化省略，旧配置/任务包保留原契约。当前工具接入 Science/Proposal 任务；未授予回读能力的其他角色继续使用原工作历史表示。私有外评不纳入生成侧记忆。

- `search_memory` 使用原生 namespace/filter、对象/研究谱系关联与确定性关键词匹配；角色过滤先于匹配、排序及计数，结果排序后分页。索引保留精确 workspace/run/对象版本/hash/原源码身份，旧源码仅作为未重新核验的历史读取，不用当前实现重新判断其科学有效性。
- `read_memory` 只回读已向该任务授予的精确引用；不增加科学读集或当前证据资格。普通任务可看到源作者内容和历史来源审查的原异议；新增接受判断不会删除旧拒绝理由。盲挑战不匹配审查关键词，也不读取审查正文或复用普通任务的摘要缓存。
- `read_memory(summarize=true)` 按需通过既有 `AsyncCalls` 和冻结 summary profile 生成派生工作摘要。模型只写 notes，程序绑定原引用；缓存依原内容、状态、模型配置和可见域区分，所有者、原响应和费用可重放。新任务可复用已完成摘要，但不能接管未完成或 unknown 请求。
- Policy 收到当前控制事实、活跃反馈和来源目录，原完整 Observation 保存为 snapshot。模型可在同一图轮中检索、读回、接受结构纠正，再提交实际 `DecisionDraft`。请求链、工具结果及最终菜单精确绑定；篡改拒绝，正常并发事实变化记录 stale 决策并重新观察，不伪装成工程失败。
- 新 Proposal 包保留 `artifact_ids` 授权全集，同时冻结 `mandatory_artifact_ids`。当前对象、task inputs、旧 finding/反证/义务及其依赖闭包仍必读；确定无关的旧背景才展示目录并按需读取。提交按同一冻结契约核对实际交付和读集，目录或 memory 回读不能冒充科学证据。
- 新工作摘要先保存完整原消息和真实 ToolMessage，再携带内容地址引用。`read_working_history` 核对 task/run、引用 ID、blob hash 和类型；结构化未完成义务独立固定，短工作事项不按新旧直接丢弃。原文可回读不等于无限上下文，容量不足仍明确报告。

设计参考 RD-Agent 的相关经验检索、AI-Scientist-v2 的节点谱系和选择性输入，以及 Deep Agents 的外置回读；这些模式不替代本项目的科研 Gate。[RD-Agent](https://github.com/microsoft/RD-Agent/blob/main/rdagent/components/coder/CoSTEER/knowledge_management.py)、[AI-Scientist-v2](https://github.com/SakanaAI/AI-Scientist-v2/blob/main/ai_scientist/treesearch/journal.py)、[LangGraph Store](https://github.com/langchain-ai/docs/blob/main/src/oss/langgraph/stores.mdx)。

## P333-X31：有界重复 format repair

`format_repair` 按冻结配置 `max_format_repairs_per_task`（1–8，默认 5）尝试多次 correction：每次新 operation，旧失败/响应保留；内容保持且通过任务实际输出契约的 correction 才 accepted，内容或 schema 改变被拒绝并进入下一次。恢复对已存在 attempt 复用其保存的 request messages，并记录 attempt/operation/code/diagnostic；后续 operation 可回溯原任务/原请求。restart 返回已接受结果，不重发。该循环只在同一 task 内，不创建新 task。

原始响应必须先通过格式修复资格检查。后续纠正响应若不是完整 JSON，记录为该 attempt 的 `invalid_model_output`，继续对同一原稿在剩余次数和预算内反馈；不把坏纠正当成新原稿，也不补写科学内容。Policy 的 `illegal_action` 已落库后，恢复重抛其实际 operation 并接回原 Policy 反馈；即使格式次数已用完，也不另开一次格式修复。已发送的非法 attempt 仍保留费用和历史，不能称为免费机会。

候选 Reviewer 的后续失败反馈保留原稿、原 operation、原诊断和机会身份，并交付有效后续格式 attempt 的 response/payload 及全部失败历史。Policy 派发的完整 Reviewer 重提继承父 scope 的剩余资源；父任务失败操作及费用作为历史保留，子任务 receipt 只消费自身操作。离线集成覆盖响应已保存未结算、worker 已完成未提交两个中断点，重开持久化工作区后恢复正式 assessment 提交。

## P333-X30：裸 CandidateAssessment 的无损包装

`proposal_output.validate_draft` 在 `check_candidate` 且缺少 `assessment` 时，只接受**完整通过 `CandidateAssessment` 校验**的裸对象，并补上 `kind="check_candidate"`、一个非科学 text 占位和原 assessment。缺失 candidate_id/conditions/interactions/reason 仍被拒绝；其他 ProposalDraft kind 不变；科学字段不修改。29 项输出契约测试通过。

## 契约演进原则

旧契约和旧验收是历史证据，不是永久目标。科学 Gate、旧 run/响应/失败/费用、`unknown`/`not_sent`、预算和用户文件是硬边界；一次修复上限、失败后不再派发、固定 batch/输出上限等是可随运行证据更新的历史设计。更新历史设计时必须保留旧失败与审计链，同步修改权威文档、Feature Registry 和失效测试，不能用新任务静默绕过旧契约。

## P333-X29：候选检查 feedback 投影（已撤回）

X29 曾把 `check_candidate` 的 `review_submission_feedback` 从模型 package 移除；审计发现该字段正是候选 Reviewer 自身的纠正反馈/原稿绑定，删除会破坏纠正路径。因此 X29 已 retired：候选检查保留该反馈；只有 `acquisition_outcomes` 作者工作记录仍可投影。第 46 次的 635k/599k 上下文下降不再作为正确性证据；review-loop 候选纠正测试是撤回依据。

## P333-X28：source review 上下文的 acquisition 投影

source review 和 candidate check 的模型可见 package 排除 `acquisition_outcomes` 作者工作记录；来源材料、required spans、`source_author_reports`、review checklist、反馈、rubrics 和存储 package 全部保留。第 45 次 review12 上下文 748,884 bytes，其中 acquisition_outcomes 505,548；投影后为 481,694 bytes。`source_author_reports` 从**存储的不可变 package** 派生，不因模型可见 acquisition 投影而不可达；来源反馈消费者解析后续 format-repair attempt 时保留原绑定。

## P333-X27：summary 工作历史容量边界

`RecordedSummarization` 的 summary 调用只引用最多 700,000 bytes 的最新完整工作历史；超出部分用 `omitted_message_count` 或 `omitted_working_message` 元数据表示。checkpoint 中的 `summary_tool_results` 仍完整保留，科学任务上下文、required spans、候选证据和普通 agent messages 不变。第 44 次 acquire summary 从 44,343 bytes 增长到 1,382,466 bytes 并超限；该修复仅约束 summary 的引用历史。

## P333-X26：候选检查上下文的 acquisition 投影

`context/builder.py` 对 `check_candidate` 的模型可见 package 做唯一投影：去掉 `acquisition_outcomes` 作者工作记录，因为它们是采集过程说明，不是候选检查所需的科学证据。存储 package、候选、证据、条件、反证、review findings、rubrics 和全部 Gate 不变；`candidate`、`review_proposal` 和 evidence worker 继续保留 acquisition 记录。

第 42 次两个 check 任务原上下文 611,245／724,230 bytes，投影后在同一 saved package 上重建为 376,365／489,350 bytes。该结果只是离线容量证据；新 live attempt 仍需预算授权。

## P333-X25：候选修订范围反馈与科学阻断分类

`domain/failures.py` 新增 `SCIENTIFIC_SUBMISSION_CODES`；attempt classifier 在当前失败全部属于该集合且存在 `scientific_blockers` 时归为 `scientific_rejection`，不再把 `unbound_source`/`revision_scope` 误报成 `indeterminate`。这不改变 run 终态或科学判断。

`runtime/proposal.py` 对 `revise_candidate` 草稿预检唯一授权原候选：`revision.original_ids` 必须精确等于 package/task input 中的那一个 candidate。首次不符时，在同一 worker/checkpointer 中发送一次精确反馈，列出允许的 candidate ID 与收到的 IDs；第二次仍错才 `revision_scope`。反馈不改变候选内容、finding、证据或 Gate，只修正 revision 范围。

## P333-X24：科学 worker 的精确未读来源反馈

`runtime/science.py` 在 acquire/extract worker 返回草稿后，先用 `_unread_screening_context()` 对照本任务实际 `science_reads`、package authorized sources 和 required spans；若存在未读 screening span、未授权 source 或缺失 required span，则在同一 worker/checkpointer 中发送一次仅含精确 ID 的反馈，要求调用 `read_span` 后重交，不添加事实、不改变判断。第二次仍不完整才 `unread_source`；原 `record_screenings` Gate、逐对象判断和预算不变。

反馈不是接受未读来源，也不是删除 screening；它只让模型看到自己的具体读取缺口并完成同一任务。该修复对 acquire/extract 通用，不针对特定 topic 或字段。attempt38 的 extract 任务曾各漏一个 span，五次任务仍无科学制品；新 attempt 是真实验证。

## P333-X23：完整输入的 review 批次

`storage/science_repository.py` 只把最多 `review_batch_objects`（默认 4，范围 1–20）个独立、current、not_reviewed 的 review 对象放入一个 review task，按 `artifact_id` 确定性排序；其余对象保持 not_reviewed，由后续 Policy review dispatch 处理。该限制只约束一个任务的独立对象数量，不裁剪来源正文、required spans、counterevidence、来源绑定或对象内容，也不改变 Reviewer 的逐对象判断 Gate。批次是容量适配，不是科学范围的缩减。

`review_batch_objects` 属于 `LiveRunConfig` 并进入冻结 question settings 和 execution preview；旧配置使用默认 4。一个批次对应一次独立 Review；批次之间不能互相替代判断，未处理对象仍在 observation 中可见。第 37 次因完整 wire input 无正输出额度停止；新批次是否足够需新冻结 attempt 验证。

## P333-X22：完整 review 重提的格式纠正（历史 per-task 上限）

`storage/format_repair.py` 的 `_feedback_lineage_exhausted()` 区分“完整 review 重提”和原任务/纠正任务。`review_shape` 反馈、`correction_of=null` 的完整重提是新的独立 Review 机会，可对自己的**一个**保存响应使用一次格式纠正；原任务已用的格式纠正仍保持 consumed，不刷新；中间 ancestor 已用的纠正仍阻断；`correction_of`、synthesis/extract 路径保持原 lineage 规则。格式纠正仍必须通过内容保持校验，不能补写缺失的 verdict 或改变科学内容。

上述“一个 task 一次纠正”是**历史 per-task 上限**，不再被解释为整个对象只能修一次。对象级重复自修复应进入新的有界 attempt（目标上限 5，X30 迁移中）：新 task/operation、带 lineage、旧失败/费用保留；科学内容改变仍由 Gate 拒绝，不能靠重复提交自动通过。第 36 次的任务 6 是 `review_shape` 完整重提，已被只读验证可从 exhausted 改为可评估；实际纠正是否内容保持仍由新冻结 attempt 验证。

## P333-X21：settled 工程暂停的显式前驱交接

`domain/failures.py` 统一 attempt 分类与 predecessor 资格使用的工程失败集合：`engineering_protocol`、`engineering_capacity`、`engineering_provider`，并保留 `engineering_menu_collapse` 分类。`storage/research_progress.py` 的 `settled_engineering_predecessor()` 只读核验 paused 非 stopped、root Policy 工程失败、无 pending task、无 hold/slot/unknown、operation/attempt 已结算、job 已终态、无未处理 child failure；旧 run 的响应、费用、审查和科学制品不变。`bind` 用它和原截断证明共同构成唯一资格入口；`tools/framework_live_attempt.py::prepare` 调用同一证明，不再只接受 stopped 前驱。

截断 `model_output_truncated` 仍走更强的原始响应/metering 证明，不能被通用 settled 分支绕过。科学拒绝、`scientific_no_action`、`indeterminate`、未结算操作、active owner 和 `outcome_unknown` 不获得交接。成功交接只在新 run 的事务中把旧 run 绑定标为 historical、把新 run 标为 current，并写入 `settled-control-predecessor:<new_run>`；不把旧 run 改成 stopped，也不把旧科学制品导入新 run。

## P333-X20：Policy 结构错误的同范围反馈与进展历史

`domain.workspace.decision_conflicts()` 是 `DecisionDraft.coherent` 的唯一结构化约束来源；`coherent` 仍按原顺序抛出首条 `ValueError`，字段类型校验、`PolicyOutputContract` 的动态菜单形状与授权不变。`PolicyOutputContract.structural_defects()` 汇总 Pydantic 字段错误、合同形状错误与同一 `decision_conflicts`，供 Policy 结构诊断和进展签名使用；它不参与准入。

`runtime/control.py` 对 live Policy 的完整 JSON 结构错误（`invalid_model_output`）在 `review_loop_contract` 下直接进入 `policy_feedback.correct(shape_signature=...)`，不先尝试格式修复；`illegal_action` 仍走原反馈车道，解析/截断/工具调用/非对象/授权/传输错误仍阻断或走原路径。进入 B 后，malformed 或非对象纠正不再回退到格式修复；完整合法的新稿仍由原 `PolicyOutputContract` 与 `decide` 观察绑定准入。

`storage/policy_feedback.py` 在同一事务中写 `policy-selection-feedback`、`policy-correction-operation` 和 `edara.policy-shape-history/v1`（按 run + 原观察摘要）。历史只比较同一 action 内的严格结构缩小；action 缺失/未知可修复为合法 action，已有合法 action 不得换取另一个 action 来刷新；未知字段名、`reason`/`expected_change` 措辞和诊断顺序不进入签名。新尝试沿 `policy-correction-operation` 与 `format_repairs` 的实际绑定链查找最近 B 基线，跨过非法动作/格式修复等中间车道但不重置；同 operation 同内容为重放，不同内容或不同签名、断链、循环报 `identity_conflict`。无任意调用次数上限；`not_sent` 纠正只经新的显式宿主调用重发该未发送操作，已收到原响应重放不重发；unknown 禁止盲重发，金额预算与预留语义不变。该功能不恢复第 35 次，也不改变 A 的别名方案。

## P333-X19：评审提交错误的反馈分类

`domain.review_failures` 统一登记可重提的未提交评审错误及不可重提原因。除 schema、覆盖和 finding 路径外，也涵盖来源 screening 声明、接收材料条件引用、无交互声明冲突、比较绑定、证据实际读取与处置冲突。校验器错误清单测试要求新增错误码明确归类；只读收集器从运行冻结版本导出同一清单供单轮分类消费。

重提仍须满足 Reviewer 身份、原任务对象、已收到原响应、未产生正式回执、原包与源读集、原纠错机会及剩余金额。共享的 `unbound_condition` 在候选来源绑定本身损坏时不授予重提；历史版本的当前性仍由既有 current/superseded 判断处理。评审自己的处置冲突使用 `review_resolution_conflict`，与存储或盲挑战完整性的 `review_conflict` 分开。合法负评、越权、响应绑定损坏、过期依赖和未知发送不因此获得新抽样。 `artifact_delivery`／`source_delivery` 专门表示程序未将已登记的制品或原文完整送入模型请求，保留原拒绝检查并作为工程阻断；模型自己引用未读材料的 `unread_artifact`／`unread_source` 才进入原范围重提。

补充诊断逐项列出 screening 声明和接收材料条件引用错误，保持原首个准入错误、原稿、科学判断及 `_grant_key`。来源正文与完整 schema 保留，正式重提仍经过全部原 Gate。

## P333-X18：新 live 运行按金额预算控制调用

新 live Policy、科学任务、摘要及外评任务的 `ResourceScope.max_model_calls`／`max_tool_calls` 为 `null`，表示没有任意次数硬上限。计数仍完整入账；模型适配器、工具准入、容量预检、祖先作用域和纠错继承不再按这些计数拒绝新 live 工作。新建 live run 专属作用域用 `call_limit=0` 表示不设计数上限；历史共享行不改写，其旧计数上限不约束新 unlimited-by-count 任务。

金额约束仍由原整数账本逐请求检查，生成／外评／总额分账、已有费用和 unknown 预留不刷新。每次请求仍须满足完整输入与输出容量、实际费用预留、权限、来源与供应商速率限制。明确 not_sent 仅能显式恢复，unknown 禁止重发，不新增自动重试。科研修订和重复缺陷的无进展规则与调用次数上限分开。

纠错子任务继承 `null` 计数上限及剩余金额，不重新获得资金或缺陷机会。原生 LangGraph 对这些任务使用无次数上界的递归配置，依靠既有图终止、暂停、预算和进展边界退出；没有第二套循环控制器。旧冻结实现和显式有限次数的工程 fixture 保持原语义。外评仍由既有六个任务和唯一不可替换的评分记录定义，不因取消通用次数上限增加评分任务。

## P333-X17：候选评审结构诊断与当前运行分类

候选 Reviewer 的 `review_checklist` 给出材料数量、完整合法有向组合与候选 `data` 的真实 JSON pointer 路径。单材料要求 `interactions=[]`；同一材料内部组件的问题由 Reviewer 写入条件判断、finding 或验证义务。`bound_materials` 是来源绑定信息，不是 finding 的定位根。完整 schema、原文、科学对象与失败稿继续交付。

`review_submission_feedback.structural_diagnostics` 是只读补充诊断：在可独立解析的部分同时指出 schema、候选版本、材料／组合覆盖及路径错误，不猜测缺失字段。原 `diagnostics`、提交准入错误及 `_grant_key` 不变，补充诊断的增删或排序不刷新纠错机会、调用次数或预算。程序不改写模型输出，正式提交仍经过原有全部 Gate。

单轮分类通过对应冻结解释器执行固定只读收集器，验证运行与源码身份、当前纠错后继及制品。历史错误与当前阻断分开呈现；完整成功复用 `project_proposal` 的精确版本、独立终审与挑战资格检查。新增 `proposal_complete`、`in_progress`、`indeterminate`；缺少冻结环境、源码不匹配或读取期间状态变化不能被报告为成功或科学终止。收集器以只读 SQLite 连接运行，不加载私有外评答案。

## P333-X14：按条入账、菜单不塌缩与并发配置化

科学提交改成**按条判定**。`Receipt` 的 `status` 新增 `partial`，并携带逐条结果 `items`（key、status、code）。review 与 extract 提交在同一事务内逐条校验：合法条目立即入账，缺陷条目只是自己不成立，缺裁决的被指派对象进入待办；事务不再因为一条瑕疵而整体回滚。`runtime/graph.py` 把 `partial` 当作已入账继续推进，缺陷集合写入既有 failure 记录，原 Policy 纠错通道据此只对"仍无正式裁决的被指派对象"开放：`source_review_feedback` 接受 `partial` 回执，`artifact_bindings` 与后继 package 的 `review_artifact_ids` 都收缩到该集合。整批条件保持不变：角色与工作类型边界、read_set 相等、package／来源绑定、必读交付、synthesize 的证据采用、格式修复语义与账本额度仍整批拒绝；整批条目全坏时也仍按原样整批拒绝。程序从不为未指派或 uncertain 的对象写入正式结论，也不改写 verdict 或刷新重复缺陷机会。

并发改为**配置驱动**。`LiveRunConfig.account_limits` 与 `max_parallel_tasks` 决定各账号限额与 host 并行任务上限，缺省等价于旧常量，旧冻结配置仍可校验；模型账号的 429/503 冷却只延迟下一次 claim，不新增自动重发。`account-limits` 子命令只读列出限额与占用中的槽，泄漏槽的释放必须显式指定账号、操作与理由并留下 before／after 记录；已存在的账号限额绝不静默改写。

Policy 菜单不再因为 `no_progress` 而在某个 target 上整体塌缩：只要还存在合法的 acquire、resolve_gap 或修订动作就继续提供，回退类派发继续使用既有准入边界。启用 `edara.proposal-review-loop/v1` 的 Proposal 分支通过 `filter_actions` 在有可准入工作时移除普通 `stop`，提交时拒绝菜单外选择；基础 Science 分支保留原 stop 行为。被阻塞或被拒的任务默认不重新变成普通可派发；但格式/schema/容量等可自我修复失败可以按有界 repair attempt 重新提供新 task，旧失败和费用保留，科学 Gate 不变。

## P333-X13：缺结构的来源审查完整重提

`edara.source-review-submission-feedback/v2` 将 text-only 或其他缺字段的来源审查接入原 Policy review 入口。若有格式记录，原稿只能选其 original_operation_id；失败格式稿单独保存并实际交付。没有格式记录时，要求唯一完整终稿，拒绝截断、歧义及执行工具混入。原请求须实际送达完整冻结包、对象和原文；结构错误不放宽对象、来源、权限或版本检查，已有正式结论不能重抽。

程序只报告字段路径和错误类型，不从文字推导 verdict、理由或引用。Reviewer 在原机会内独立完整重提；旧模型、摘要、格式调用、工具、费用和未知预留继续累计，已用的纯格式机会不重置。结构缺陷身份按对象、字段和类型绑定，数组位置及措辞不刷新机会；严格缩小的缺陷可继续。正式来源 Gate 与逐对象整批提交保持。旧反馈字段缺省不写入新字段，旧记录不改写。

第30次暴露的直接分类缺口也归入同一提交闭环：误审 `artifact_ids` 中可读、却不在 `review_artifact_ids` 中的来源对象，给出 `review_coverage/not_assigned` 精确诊断；完全不在可读授权内的对象仍为 `review_scope`，未送达引用仍拒绝。程序既不裁剪原稿，也不给额外对象任何正式结论，子任务范围仍为原审核清单。实际工具契约枚举该清单；原必要 uncertain 引用的质量门槛照常逐项检查。

原审查回读复用必读材料已有的唯一正文与 `context_span_ids` 表示。`original_reading_span_ids` 保留原读取顺序，`readings_encoding=unique-span-bodies/v1` 说明还原方法；只作为邻居出现的正文也完整保留。完整 ref、质量标记、字符映射、原回复和诊断不变；同一不可变段落出现正文、引用或邻接冲突时拒绝交付。它只消除重提输入的重复表达，不改存储记录、来源 Gate、容量估算或端点上限。

## P333-X12：来源视图与补证任务契约

`edara.evidence-work/v1` 在新 live run 显式启用。原 Docling spans、字符、位置和质量标记保留；通过完整位置覆盖、全数字 cells、置信度和行列几何证明后，追加 `verified_digital_cells` 来源视图。视图保留原 cell 字符及连字符，记录原项、cell 坐标、字符映射和差异，仍经 locate/read_span 实际读取。公式重叠、OCR、表格或位置证据不足不能通用放行。wrapper 哈希改变缓存身份；旧缓存不能充当新解析。

Policy 的 acquire 必须绑定缺口、方式（reread/external_search/reliable_view）、目标和预期变化；决策理由、原意见和失败历史冻结在任务包中。执行者提交逐缺口结果，程序核对真实搜索、获取、明确回读和新可靠内容映射。完整执行报告送回 Policy 和后续作者，属于工作记录，不是科学证据。外搜未执行不能用本地全文代替；read_span 不等于重新解析或 OCR。不完整报告在原 Agent 工具循环和原调用额度内收到诊断并完整重提，程序不补科学说明。

再提取只采用明确的缺口—证据映射；重复不可靠文本、已消费的相同可靠视图、无关论文、换措辞和换 ID 不刷新旧工作。未提交的失败审查按同科研谱系的来源内容、位置和质量指纹锁定原范围；正式后继提交解除对应提交锁。失败不封锁独立缺口补证或实质换源后的新审核。Reviewer 实际请求含逐对象清单、完整必要引用、来源约束及作者工作说明（不是独立证据），整批原子提交和独立科学判断不变。关系直接引用旧已审端点、整个读集带来的关系依赖膨胀继续后置。

上下文只对相同的完整依赖和审查读集做可逆共享；原任务包、原意见、原文和存储记录不删改。发送前验证器还原后仍逐字段核对冻结任务包，不能用编码绕过来源送达。历史失败的引用子集不应屏蔽已实质补源的对象：作者冻结包中已验证的逐缺口来源映射，且被新对象实际采用的新增必要引用，才可区分新审核范围；任意新增引用、换 ID 或文字改写不刷新旧机会。进入审核不表示来源或科学内容已通过。

## P333-X11：审查提交纠正与科研修订闭环

新 live 任务使用 `edara.proposal-review-loop/v1`。候选、比较和 Proposal 审查的无效提交通过 `review_submission_feedback` 绑定原响应、失败格式纠正、对象、Rubrics 和诊断，由 Policy 选择同种 Reviewer 任务完整重提。原稿实际进入任务上下文，不能只交付 blob 引用；它不构成来源或正式 verdict。来源审查同样从原响应派生完整交付，保持历史反馈结构不变。

重提采用一条 `correction_of` 链，继承原机会的剩余模型调用、工具和资金，记录规范化输入及缺陷的准入指纹。正式有效的负评不能重抽。纠正挑战仍属于原盲审机会；初审纠正链中的失败意见不进入随后的盲挑战。历史失败保留，有效后继只解除对应工作项。

单候选的正式阻断意见立即开放绑定原问题的修订，不依赖另一候选或比较先完成。关键条件矛盾通过 `judgment_keys` 关联明确 finding；比较的 revise／supplement 建议必须指出受影响候选和最低处理要求。修订和再审继续使用已有问题键、版本依赖、独立处置和挑战资格。

Policy 分别观察提交失败、科研阻断、待审处置及待挑战制品。有可准入工作时不提供普通 stop；越界选择经已保存响应的精确反馈，在原 Policy 额度内重新选择。科研动作由模型决定。来源工作以 campaign 谱系、实际材料和未解决缺口准入，取代本闭环中的固定无进展轮数；预算及未知预留仍由原账本控制。`open_issues` 记录审核结果，不代表当前阻断项已解决或本轮完整过审。

本地只读参数反馈沿用LangChain ToolNode与现有middleware：`P333-X7-W3` 在返回模型原响应前对整批作只读分类，每个工具执行前重核同一批次；只对授权文档内不存在的段落ID返回ToolMessage error，整批不执行。它不增加科研状态、独立重试循环或新的权限，原调用额度与来源资格继续有效。

第29次的冻结版本只支持可解析 ScienceDraft 的三类来源提交错误，因此在 text-only 原稿处停止。此缺口由本页 P333-X13 补齐，旧第29次及其原回复、费用不改；失败纠正稿仍不构成正式审查。

## P333-X10：最大容量适配到统一发送与账本

`P333-X10-W1` 增加显式授权的上游依据：`upstream_documented_authorized` 及非空 `capability_authorization` 共同冻结于模型档案、请求指纹和容量决议，不能误标为endpoint已验证。未获授权的旧 `upstream_documented` 仍不准入最大容量；未设置新增字段的历史档案序列化不变。

旧 `agent/model_capacity.py`、`model_budget_state.py` 的有效 `max_available/v1` 决策迁入 `framework/providers/capacity.py`：在完整协议投影后搜索最大可用输出，联合上下文、端点能力和整数美元预算，保存可重算的决议，并按输出空间确定超时。旧 v1/v2 的初始小额度、翻倍扩容和最低额度不迁入；旧原生 StateStore、分支授权链和编排器不接入新框架。

`storage/capacity.py` 从现有累计账本读取快照，`ResourceLedger.maximum_call` 在单个事务内完成新请求规划、权限检查和费用预留；没有第二套预算数据库。`AsyncCalls` 是全部 live 角色及格式纠正的共同发送入口，摘要、作者／Reviewer 的 `ScienceRecordedModel` 和 Policy／外评的 `ConcurrentRecordedModel` 均复用它。任务包中的历史限额不能重新压低该模式的输出；单任务调用、工具、身份、私有外评隔离和科学 Gate 保留。

保存请求的指纹包含容量决议，验证与重放读取原预算快照，不从新余额改变旧请求。HTTP 和总等待超时取自同一决议；计费先保存原响应再结算。已收到截断、未知发送和未知费用的处置不变。旧固定配置的新可选字段不输出，历史 wire／指纹兼容。只读容量预览不创建 run、操作、scope 或预留。具体约束及能力未核实的阻塞见 [操作说明](OPERATIONS.md#p333-x10完整请求后的统一最大容量)。

## P333-X9：真实 Proposal 完成路径

首个组件已补齐 Proposal 作者、Reviewer 和 Policy 的完整 Rubrics 输入：任务包包含冻结规范全文、评分锚点、阶段规则和内容哈希；实际请求继续由 MandatoryContext 重注入，不能用摘要替代。源审查保持原质量 Gate 和整批原子提交，精确区分未送达原文、声明漏项及 uncertain 引用的非法接受。来源纠正只对已经保存且有明确诊断的响应开放，继承祖先剩余额度；同一实际缺陷不能靠增加其他错误、重排输出或新建任务获得另一次机会。

`review_pairs` 在现有任务类型内绑定初审及一次盲挑战，任务包、制品版本、来源读集和完整规范均进入资格检查；挑战看原始依据和历史问题，不看同轮初审结论。当前选择、修订、Method／Plan、manifest 与外评共用配对资格，不增加递归审核节点。各Reviewer同名问题和未知义务经带来源的投影交给作者，原判断不改写。补证使受影响依赖失效，未受影响候选保留。

`research_progress/v1` 是 v6 的显式附加结构，记录 campaign 级研究身份、历史/当前run绑定及动作准入和结果。指纹绑定实质内容、原问题及实际候选证据；换 run、标题、ID 或无关候选证据不能刷新动作。Proposal 与 Study 统一读取新旧修订记录，已有操作账本继续负责调用、工具、费用及未知预留。P333-X11 用同一谱系上的附加准入记录替换本闭环的来源任务固定无进展门槛，不改变旧冻结环境或扩大实验流程。

`storage.synthesis_feedback` 保留历史模块名，共用作者纠正生命周期；新包写 `author_feedback`，旧综合反馈只读解释。当前仅覆盖综合误采纳证据和完整提取稿的顶层额外字段两类已观察问题。新任务包区分 readable context 和 eligible evidence；原稿、原意见和版本绑定完整保留。纠正沿用 `synthesize` 工种与图入口，新增版本化附加结构只保存稳定缺陷准入，不另建执行循环。原科学缺口不因综合稿成功而关闭。

本轮验收分组件与主树集成记录于 [Proposal 完成路径记录](../evaluation/manifests/p333-review-completion-engineering-v1.json)。通用逐问题讨论裁决和在线 Rubrics 升级尚未完成。fake 闭环、真实过审结果和六项外评分别报告；标准演化和扩展效果评测排在真实 Proposal 主路径之后。

## plan333 阶段 8：工程职责与当前能力边界

当前 v6 的执行入口为 `cli.py → runtime/host.py`。LangGraph 管理控制与 worker 的独立 thread、checkpoint、恢复位置和 interrupt；LangChain `create_agent` 管理模型与 typed tools 的交替执行。宿主保留已准入任务的并发等待和先完成先处理，应用数据库保留科学事实、实际读集、版本依赖、预算与外部副作用。两者通过稳定操作身份和提交回执衔接，不由 checkpoint 代替账本或科学审查。

源码与消费者核对见 [阶段 8 工程记录](../evaluation/manifests/p333-stage8-engineering-v1.json)。framework 不导入旧 `edara.agent` 或 `NativeLoop`，不调用旧恢复授权链或完整控制历史重放。`pending_task_ids` 是从当前任务、提交、取消和阻塞事实推导的观察；`pending_operation_id` 是单个 worker checkpoint 内的一次模型操作身份，两者均不是旧全局 pending 控制器。保留的阶段 1 模块仍有历史测试消费者，本次不按文件数量删除。

新增普通只读工具沿现有 typed input、`StructuredTool`、任务能力登记、领域权限与工具实现接入；不修改 checkpoint 或调用账本协议。`locate` 的分页与授权 document 检查是现有例子。涉及新的外部副作用或科学制品时，仍须增加对应预算、来源或提交契约；不能把“普通工具扩展”解释为绕过领域检查。

当前真实入口只开放 Proposal 生成与外评，`live_binding.operation_account` 拒绝 `job`、`subject` 和 `decisions`。Study 和报告演示仍由固定 profiles 初始化；报告作者和 Reviewer 在 `runtime/reporting.py` 显式使用 `ReportFakeModel`。真实实验工程只验证过 Docker CPU 和本机 HTTP 夹具，资源上限为 1 CPU、512 MiB、64 进程和 120 秒；独立分析仅支持 MSE／Brier、单元内平均损失、配对比较和 normal 95% 区间。已有工程验收不能证明任意研究实验或真实报告写作已接通。

本阶段已在 `26dd697` 冻结源码上完成工程验收：148 个 framework Python 文件的职责检查，以及第 16 次新终态的一次一致性核对与零新增发送重放。来源绑定、原始响应、费用、读集、检查点与未处理的审查拒绝均保留；该次科学流程停在来源重审覆盖声明不完整，尚无完整 Proposal。工程一致性和科学完成分别记录，不复扫旧 run 填补新证据。

## plan333 阶段 7：材料协议与诊断边界

`LiveRunConfig.material_protocol` 将初始材料（检索／用户提供）与是否允许补证分开，精确设置进入任务包、运行记录、外评投影和诊断。用户论文 manifest 是操作端文件授权，程序保存 run 隔离的原始字节和导入回执；它不能导入旧科学判断，不能伪装成远端检索返回。Docling、来源位置和实际读集沿用阶段 3，科研状态仍由统一提交接口维护。

多 PDF 导入在新 run 调用前固定每个来源身份、内容哈希和完整批次指纹；同一导入身份再次出现时复用原回执，字节或来源绑定变化则拒绝。原文件随后移动或删除不改变已保存输入。解析版本绑定原字节、Docling 配置与资源，原文和完整解析结果留在本 run；本地导入也计入共享 campaign 的不同完整 PDF 额度，不占远端检索次数或模型发送槽。目录、解析、实际回读、提取和独立审查分别记录。

`P333-X3-W1` 保留全数字页面及原数字表格的来源判断；混合页面上的文本仅在每条 provenance 的坐标、原顺序数字 cells 与完整文本覆盖均可证明，且没有相交 OCR／未知 cells 时精化为 digital。跨页各用本页高度，无法证明仍保留原 uncertain，不做模糊匹配或文字修正。`positions/v3` 的 parser identity 绑定 `docling_child.py` 实际字节哈希，父端和 child 核对同一 wrapper；新缓存键不能复用旧页级判断，原 run 与缓存不改写。这是来源元数据修复，不放宽科学 Gate，也不替代 Policy 对真实 OCR 证据不足的返工。

`P333-X7-W2` 允许原生工具响应批量执行任务已授权的本地 `read_span`、`read_artifact`、`catalog`、`artifacts`。整批参数、唯一调用 ID、实际消费者权限、未取消的任务、当前依赖及原剩余工具额度在同一事务核对，全部通过才登记工具授权；任一项不符则整批拒绝。登记行只计授权额度，实际读集仍来自原 ToolNode 执行和逐条回执。崩溃可保留已完成的部分读取，同一调用 ID 恢复不重复扣额度；原模型响应与费用保持。`locate` 可能调用 Jev，因此与 `rank_evidence`、检索、获取等均不进入批次；final draft 必须独占，单行动 JSON 协议不放宽。批次拒绝保留原错误及异常链，不转成格式修复资格错误。

`source_screening` 保存作者对每篇材料的相关／排除判断和依据；它不替代独立 Reviewer。候选检查中的 `material_coverage` 逐来源核对筛选，再检查机制、基线、条件、限制、反证与相关工作六项需要。相关来源要求实际片段；未取得全文的相关材料保留缺口，不能冒充已读证据。覆盖结论为 adequate、gap 或带完整验证义务的 deferred；未阅读的机制、基线和相关工作不能以“以后验证”替代。来源忠实性审查通过，也不直接证明设计依据充分。

第 12 次试跑后修正的新请求契约要求每条筛选显式提供 `basis` 与 `span_ids`：`read_spans` 必须给非空实际来源片段，`catalog` 必须给空数组；作者的目录筛选只能为 `excluded`。Reviewer 继续允许对全文不可得的相关材料申报 `relevant/catalog`，但须保留具体 `gap/needed_fact`，由原提交检查核对来源可得性与缺口。声明缺失或自相矛盾在默认值填入前返回 `invalid_source_screening`，不进入格式修复，不根据理由推断依据。历史 `SourceScreening` 解析默认与原科研提交检查保持原契约，修复只作用于新模型输出。

`P333-X7-W1` 仅处理独立来源 `review` 的 `uncertain_source` 提交拒绝。原失败、响应、费用和 blocked task 保留；新 `TaskPackage.submission_feedback` 绑定唯一原响应、原任务包、待审科学对象内容及不确定片段。Policy 观察能看到该反馈，并可在原停止门槛内选择一次新的独立 review 或 stop。后继 package 一经准入就消耗唯一机会，取消或重启不归还；其预算 scope 以原任务 scope 为父，金额与模型／工具剩余额度继续累计，原任务已用的格式修复机会也不刷新。只有精确绑定后继的完整 recorded 审查提交才解除原失败对目标的路由阻塞；失败记录本身不删除。真正的 insufficient／rejected 审查仍由 Reviewer 给出，并沿原 EvidenceGap 补证链处理。不会程序化修改 accepted、放宽来源 Gate 或泛化恢复其他失败。

综合只是已记录证据的版本，不关闭开放缺口，也不取消合法补证动作。补证授权携带原问题、原审查及受影响对象；新来源按候选绑定重新筛选，相关候选评估和依赖下游待重评，无关候选不因同题全局计数变化而失效。Reviewer 的实际任务上下文包含精确候选、有向组合清单、被影响方的原始条件，以及证据、验证义务和 Rubric 标识的区别。已有 PDF 可按具体缺口、正式 `read_span` 工具回执及实际读集派生重新提取义务；初始必读材料自动注入不创建这类义务。同一段落针对新缺口仍可回读，完成的同义务不会因恢复再次启动；读取、重复解析和新回执本身不算科研进展。

文档目录及获取回执只返回身份摘要和 `span_count`；完整位置通过 `locate` 显式分页，默认 16 条、最多 32 条，可指定授权 `document_id`，保留 `total`、`has_more` 和 `next_offset`。分页限制返回目录的大小，不删原文或解析位置；目录不计为正文阅读。原有 selector 对完整授权候选排序，再返回请求页。

`profiles/live.py` 输出技术预检、未核验的执行授权、角色能力与价格依据及预算硬上限。纯预览不授予付费权限。`evaluation/diagnostics.py` 在只读事务内汇总来源、审查、不可变 Proposal 版本、费用和六项外评，不调用模型，也不建立第二套科学 Gate。来源审查数量与独立来源／Reviewer 数量分别统计；外评只汇总有效数值和缺失原因，私有请求和原始推理不进入诊断。原 `evaluation/proposal.py` 的完整交付资格与六请求协议继续复用。

第 11 次试跑的 GLM 临时生成配置与独立 GLM Reviewer 通过不同任务、thread、上下文和调用身份隔离，但二者属于同一模型家族。后续新冻结尝试按已核实的服务状态恢复 DeepSeek 生成／摘要与 GLM 独立 Reviewer，精确模型、端点及价格由该次配置绑定。既定跨家族外评仍需合格的冻结 Proposal，不自动替换为六次同家族评价。

首次五 PDF 真实试跑暴露了动作形状摘要被接受和原工具字段错误被掩盖的问题。当前工程修复保留执行参数的原错误码、字段位置及异常链，不授予执行工具格式修复资格。摘要只接受严格的 `{"kind":"working_summary","notes":"..."}`；非法结构、空白笔记、原生工具调用和不完整返回在注入前拒绝，原响应及费用保留，无自动重试。历史封装为单条用户消息中的引用数据；实际工具回执由程序累计到 checkpoint 的 `summary_tool_results`，不从模型笔记或其生成的引用恢复。输出给原消费者的 `working_memory` 由程序组装，条件、反证、缺口和原审查意见仍从必需任务包注入。索引保留完整工具结果，超容量仍明确拒绝；结构检查不验证笔记的科学真实性。旧真实 run 及冻结环境不变；用户已授权新冻结真实尝试与工程开发并行，自动接续仍暂停。

## plan333 阶段 6：报告与真实接入

新 v6 契约将报告快照、逐主张绑定、独立文档审查、编译与交付分开；`reporting/` 只承担绑定检查和确定性导出，不另建科研路由。统一应用数据库新增真实调用原始响应、计量与格式修复事实，以及报告快照、读集和交付事实。图执行位置仍由原 checkpointer 管理。模块集成约定分别在 `reporting_ports.py` 和 `live_ports.py`，源码位于现有 framework 包。v1—v5 冻结数据不迁移；后文为各阶段历史验收边界。

| 模块 | 职责 |
| --- | --- |
| `domain/reporting.py`、`domain/live.py` | 报告快照、主张、数量、独立审查和交付契约；明确的真实模型、价格和请求契约 |
| `reporting/catalog.py`、`render.py`、`compiler.py`、`export.py` | 可回读目录、确定性 Markdown／LaTeX、离线 Tectonic、文件清单与原子发布 |
| `storage/report_*.py` | 逐目标依据快照、实际读集、审查消费、相关失效、冻结导出意图和幂等回执 |
| `runtime/reporting.py`、`context/` | 独立作者／Reviewer 图与必要材料注入，复用宿主、摘要和调用账本 |
| `providers/live.py`、`single_action.py`、`live_literature.py` | 真实模型／检索 transport、单行动表示与原始返回解析，不负责科研接受 |
| `evaluation/`、`storage/evaluation_repository.py`、`runtime/evaluation.py` | 当前合格 Proposal 的只读投影、私有独立评价任务、精确评分与费用记录 |

报告先按目标核对方案、承诺、结果、分析、独立核验与审查链，再冻结依赖。程序生成主张身份、引用键和数量值；作者不能新增统计计算或用计划代替结果。作者／Reviewer 的实际读取范围均落盘。交付在发布前保存精确字节和费用快照，之后其他 run 结算不改变原导出身份；编译成功不提升科学状态。四类冻结交付及实际覆盖见 [工程记录](../evaluation/manifests/p333-stage6-engineering-v1.json)。

真实模型通过 `providers/model_factory.py` 注入 Policy、worker 和摘要；`storage/live_calls.py` 使用同一共享资源账本，保存实际发送字节、原始返回和计量。价格和能力来源分别冻结；明确授权的原厂能力依据保留 `upstream_documented` 标签。格式修复依附原任务和原操作，不能形成额外科学修订。

`storage/fulltexts.py` 从已保存的来源绑定 PDF 响应生成不可变获取事实，按 campaign 汇总不同内容哈希与未决占位；共享计数不授予跨 run 材料权限。发送认领事务同时检查全文名额，校验字节和建立派生事实不持有长写事务。失败获取、完整文件、解析状态及科学接受各自保存。`literature/directory.py` 为目录采用封闭元数据字段，正文和表格单元格由 `read_span` 提供并记录实际依赖。

`storage/cooldowns.py` 从完整保存的文献 HTTP 429 返回派生共享账户的冷却截止。响应引用、发送槽释放和冷却事实同事务发布，后续准入遵守所有仍有效的冷却；重放不刷新时间，不形成自动重试队列。它与未知请求占槽是独立事实。Crossref 来源规范化保留记录类型，资助项目题名按原协议读取；错误字段路径经原始返回复核后提供给 worker。

`storage/public_get.py` 将免费公共 GET 的结果未知和本地连接关闭分开。明确启用的例外只释放已确认关闭的请求槽，保存原未知状态、收费事实及关闭证据。原请求身份索引在准备与实际认领时检查，防止换 run 或操作 ID 重发；源材料、关闭证据和回执仍绑定原 run。它不替代模型调用的未知费用规则，也不产生科学接受或新的科研调度过程。

`storage/evaluation_repository.py` 只保存一次外评的冻结投影、私有任务包和评分事实，`runtime/evaluation.py` 的独立 LangGraph thread 保存执行位置。外评不产生科研完成事件，生成观察排除外评任务。外评响应消费和评分写入在同一短事务中完成，费用仍由统一账本结算。

## plan333 阶段 5：执行、分析与结果回溯

阶段 5 的冻结格式为 `edara.framework-workspace/v5`，源码和实际检查范围见 [工程记录](../evaluation/manifests/p333-stage5-engineering-v1.json)。阶段 1—4 的冻结工作区与原源码保留；当时入口新建 v5 run，不迁移旧记录。

新实现继续集中在 `src/edara/framework/`，新增职责有独立目录，不扩大文献模块或另建执行队列：

| 模块 | 阶段 5 职责 |
| --- | --- |
| `domain/execution.py`、`domain/analysis.py`、`domain/study.py` | 资源、实现、执行承诺、分析定义、独立审查与 Study 交付契约 |
| `resources/` | 显式 Docker 环境准备，原始字节哈希、访问范围、JSON 结构与代码文件检查 |
| `experiments/docker_backend.py`、`experiments/runner.py` | 容器创建、启动、状态、取消与原始输出收集；容器内固定 runner 独立执行限时 |
| `experiments/study_service.py`、`experiments/subject_service.py` | 将真实副作用接入共享准入、调用记录、结算与科研提交接口 |
| `analysis/` | 数据有效性、主计算、独立参考计算、逐单元核对与冻结解释规则 |
| `runtime/study.py`、`runtime/task_graph.py` | 模型实施／分析／审查任务，以及不调用模型的实验提交、等待和收集节点 |
| `storage/study_*.py` | 目标与材料权限、实际上下文、承诺、实验事实、技术修复、结果知情分析及统一提交 |
| `providers/subject.py`、`providers/subject_fixture.py` | 精确本机端点的 Subject transport，以及独立进程的持久 HTTP 夹具 |
| `profiles/study.py`、`providers/study_fake.py` | 固定数据、可见研究要求与依据实际消息决策的科研 fake |

`study_ports.py` 固定模块间接口。`StudyRepository` 扩展既有 Proposal 仓库，复用不可变版本、读集、依赖和失效记录；`study_repository.py` 负责观察与准入，`study_context.py` 负责实际请求材料，`study_submission.py` 负责模型草稿和审查提交，`study_execution.py` 绑定资源、承诺、原始结果和确定性分析。共享金额与账户状态仍由 `storage/resources.py` 维护。

```text
workspace/
  workspace.json                 v5 格式与工作区身份
  application.sqlite             共享资源账本；按 run 隔离的科研、调用及 study 记录
  runs/<run_id>/
    checkpoints.sqlite           独立控制、任务与 worker 图
    blobs/                       原始输入、返回、制品和结果
  backends/
    fake-jobs.sqlite             阶段 2 行为回归
    docker/
      docker-jobs.sqlite         容器操作意图与后端事实
      jobs/<stable-name>/
        code/ input/ runner/     只读挂载文件
        output/                  独立实验输出
        collected.json           已可靠保存的原始收集回执
```

HTTP 夹具的接收数据库由显式参数指定，属于独立测试进程。它保存每次实际收到的字节及是否生成结果；不会用服务端去重掩盖重复发送。它不充当科研仓、共享账本或执行 checkpoint。

**执行前冻结。** `ResourceManifest` 固定数据和环境检查，`ImplementationArtifact` 固定代码、入口及 JSON 输入输出；`ExperimentSpec` 与 `AnalysisSpec` 固定比较组、独立单元、随机流、数据分配、指标、配对、缺失处理、区间和解释规则。独立实施审查接受后，Kernel 将精确方案、规格、代码、资源与审查绑定为 `ExperimentCommitment`。缺失定义形成问题，执行器不猜科学默认值。环境准备、冒烟、预实验和正式研究用途分别记录。

**图与副作用。** 任务按 `work_kind` 分流：实现、解释和 Reviewer 走统一模型边界；`execute_experiment` 的执行、查询和收集不调用模型。宿主仍只启动、等待和恢复图。checkpoint 保存执行位置，后端保存外部容器事实，统一调用账本保存预留与发送认领；这些不能合成一个 success。等待 job 不占 worker 或模型发送槽。

Docker 使用官方 Python SDK 的本机 transport，显式绑定 pipe／socket、冻结镜像及 runner，不读取默认 Docker 凭据、代理或配置。默认最多一个活跃 job、1 CPU、512 MiB、64 个进程和 120 秒；无实验网络、Docker socket、宿主任意 shell、自动重启或自动删除。创建和启动分别持久认领；恢复核对原容器名称、标签、镜像、参数、挂载和限制。创建回执丢失查回原实例；启动不能确认时保持 unknown；原实例丢失且原始结果未归档时记录 irrecoverable，不创建替代实例。可靠归档后才发布收集回执。收集字节上限不是硬磁盘配额。

**Subject 隔离。** 每个实际 HTTP 请求按承诺、条目、条件、重复、Subject 和轮次固定身份与实际字节，单独经过预算及账户准入。白名单只包含题目、获准上下文和允许的已存历史；任务包、评价真值、参考实现及其他条件的私有回答不进入请求。可能发送但没有响应时保持 outcome_unknown 和保守预留，不自动重发；只阻塞该请求及依赖轮次。批量实验不再重复记一份请求费用。

| 判断层 | 保存的状态 |
| --- | --- |
| 执行事实 | succeeded、failed、cancelled、unknown；原容器丢失另记 irrecoverable |
| 数据有效性 | valid、invalid、insufficient |
| 独立计算核验 | verified、mismatch、unsupported、incomplete |
| 科学观察 | positive、negative、inconclusive、not_assessable |

主计算与参考计算分别从原始观察选择、配对和聚合，参考不读取主计算中间结果。首批支持 MSE 与 Brier；其他必要核验未实现时明确 unsupported。核对纳入／排除单元、有效样本数、逐单元损失和最终统计量；恢复尝试、种子和 Subject 轮次不自动增加独立样本量。异常 JSON 仍保留原始字节及诊断，退出码 0 不消除数据问题。

**反馈与版本。** 同谱系技术修复最多两次，保留原代码、失败和费用；科学机制或 Method／Plan 变化仍消耗原目标的一次候选修订与一次联动返修，不能通过新实验或改名刷新。分析实现错误可在同一原始结果上复算；看过结果后改变指标、阈值、分析单元或排除规则，必须保存新分析版本、结果暴露记录和 result-informed 标记，原冻结分析保留，新的确认需要新数据与新承诺。实验反证经独立结果审查后参与相关依赖失效，不伪装成文献引文。历史 Proposal 的 not_run 不改写，当前状态由 StudyManifest 表达。

依赖检查、科研版本、响应消费、完成通知和相关失效继续由应用数据库短事务统一提交；外部原始结果先可靠归档。暂停阻止新的模型发送和实验创建／启动，允许保存响应、结算及观察既有 job；取消记录意图，取得实际终态后才释放对应资源。

## plan333 阶段 4：候选、方案与依赖回溯

本节记录阶段 4 冻结的 `edara.framework-workspace/v4` 格式及继续保留的 Proposal 职责；当前入口以阶段 5 为准。离线工程验收与实际范围见 [源码绑定记录](../evaluation/manifests/p333-stage4-engineering-v1.json)。沿用独立图、统一账本与短事务提交，`proposal_ports.py` 固定新增公共边界。

| 模块 | 新增职责 |
| --- | --- |
| `domain/proposal.py` | 稳定问题、证据视图、候选、采用方式、条件及组合评估、Method／Plan、审查和交付契约 |
| `design/` | 原始条件绑定、全部有向组合覆盖、阶段义务、冻结 Rubrics、版本及修订结构检查 |
| `runtime/` | 两个独立设计任务、候选检查、共同比较、方案展开及终审；继续由通用宿主推进 |
| `storage/proposal_*.py` | 候选作用域、不可变版本、真实制品读集、依赖和失效事实、修订额度及原子提交 |
| `context/` | 当前完整必要制品与原审查意见；历史对象保留来源，但不冒充当前有效依据 |
| `profiles/proposal.py` | 可见材料与设计切入点；fake 依据实际上下文作答 |

Proposal 存储按职责分文件：`proposal_repository.py` 负责观察、准入和查询，`proposal_context.py` 固定任务输入并核对实际请求正文，`proposal_facts.py` 保存版本、读集和失效边，`proposal_submission.py` 统一提交科学结果，`proposal_schema.py` 定义数据库边界。调用账本和图宿主继续复用既有实现。

`ProblemAnchor` 保存问题、范围、成功条件和非目标，`EvidenceView` 保存当前证据与反证。任务增加候选或制品 `subject_id`，同题两个候选拥有独立授权、消息、checkpoint 和读集。先完成者可先受检查；共同比较需要两个精确版本及其有效检查，并冻结共同证据输入。Reviewer 推荐，主 Policy 保存 `SelectionDecision`，Kernel 再核验选择；只有选中版本进入 Method／Plan。

`MaterialUse` 的原始条件和限制由程序绑定原子版本。条件的 supported、unknown、contradicted 与有向组合判断分开；n 个采用单元要求 n(n−1) 项组合检查，no_interaction 也需理由。关键未解冲突阻止选择；unknown 携带验证义务进入 Plan，计划完整不会将科学条件改为 supported。

候选作者、候选 Reviewer、共同比较者和终审 Reviewer 分属独立任务。作者处理所属阶段义务；终审逐项覆盖冻结十四项标准及适用性，不以总分接受。来源忠实性审查不能替代设计的科学审查。修订记录绑定原问题、字段位置、改动及解决依据；标签或无关文字变化不能消除原冲突，科学解决由独立 Reviewer 判断。

同一目标谱系最多一次候选修订和一次 Method／Plan 联动返修。额度在授权时原子预留，重启、换名、补证及下游任务不刷新。Method／Plan 若改变候选机制或主张，需回到候选层使用原额度。失效按实际制品依赖及相关证据投影传播：A 的相关更新影响 A、共同比较及其后继，B 和无关来源继续保留；Method 修改影响相关 Plan 和终审，Plan 修改不重写 Method。

实际送入请求的制品版本与来源片段共同构成读集。依赖检查、保存新版本、消费模型响应、写入失效和完成通知在同一应用事务中完成。过期在途结果保存为 stale，原草稿、审查及费用不改写。科学回溯创建新版本，不回滚 checkpoint 撤销已记录事实。

读集同时核验实际请求中的正文哈希、程序绑定条件、完整任务包和原文片段。历史审查和旧来源可供修订回读，只有当前依据进入新制品的有效性依赖。来源变更后，精确过期候选仍可使用原谱系的一次修订额度；Kernel 的失效事实不等于科学拒绝，独立 Reviewer 判断新版本是否解决问题。Policy 响应保存后若准入条件已变化，保存 `admission_status=stale` 的决定和消费绑定，再由下一轮图读取新事实。

比较或终审可以要求 `supplement`。该任务按明确查询范围取得新材料，`context_artifact_ids` 使原意见和受影响版本进入实际请求。新增相关反证按采用单元的来源与条件投影使旧评估及后继失效，另一候选的有效评估可以复用。补证不会自动关闭科学缺口；清单保留 `open_gap_ids`。任务取消后到达的结果保留响应与费用，提交回执为 `rejected`，不生成新的科研制品。

ProposalManifest 的 accepted 表示当前设计阶段审查完整、阻塞问题解决；open_issues 表示完整审查仍留下当前问题；review_incomplete 表示尚无有效完整结论。明确后续验证义务可保留，实验状态一律 not_run。没有合法候选时仅保存停止与现有审查。阶段 4 不启动阶段 2 fake job 或真实实验。


## plan333 阶段 3：来源、证据与上下文

本节描述阶段 3 冻结 v3 格式及保留的文献职责；当前入口以阶段 5 为准。旧工作区由各自冻结源码解释，不自动迁移。新模块职责如下：

| 模块 | 职责 |
| --- | --- |
| `domain/science.py` | 来源、完整文档、位置、原子、陈述、关系、审查与任务包契约 |
| `literature/` | 来源规范化、获取、完整 Docling 解析、定位和选段编排 |
| `context/` | 必需材料覆盖、实际容量、框架工作摘要、持久调用身份 |
| `runtime/science.py` | 独立文献、证据、Reviewer、综合和缺口处理任务 |
| `storage/science_sources.py` | 来源事实、原文及实际回读 |
| `storage/science_repository.py` | 问题观察、授权、材料组织视图和检查入口 |
| `storage/science_submission.py` | 依赖核验、逐项科研提交、响应消费与通知事务 |
| `providers/`、`profiles/` | 显式协议 adapter、可见消息驱动 fake 和离线夹具 |

所有新实现位于 `src/edara/framework/`；公共接口见 `science_ports.py`。作品身份与内容身份分开，标题相似不自动合并。同一来源可关联多个问题；所有对象、blob、实际读集仍绑定 run。原始 PDF、完整文本、结构、页/段/表位置分别保存，解析真值不按章节或字符数裁剪。run 内保存解析缓存，工作区 OS 槽限制一个真实解析子进程；解析环境与资源清单独立锁定，运行时禁止网络。

任务包固定问题及证据版本、义务、条件、反证、开放缺口、材料范围和预算。新增检索来源经统一接口登记授权。目录、排序和实际送入模型的正文是不同事实；`read_span` 记录返回正文和结构上下文，摘要不缩小读集。任务包按不可变片段身份去重正文，保留全部文本和上下文关系。未通过审查的对象与完整原意见在同一事务中绑定到明确缺口，后续补证能读取这些原对象和意见。focus 只组织材料，不另做缺口分析；anchor 保存可审查的证据综合，候选、Method/Plan 属于后续阶段。

作者提交待审对象；独立 Reviewer 使用不同任务与 checkpoint。`artifact_ids` 是获准参考材料，`review_artifact_ids` 是本次审查义务。每项审查保存实际回读、理由及 accepted/rejected/insufficient，未审对象保持 not_reviewed。接受反驳关系不代表支持研究主张；OCR 不确定性不能由字符串匹配消除。

综合依赖实际读集、问题证据版本和文档成员集合。相关变化使当前应用过期，历史审查不改写；无关目标更新不误拒。补证到达不关闭问题，解决判断仍需独立审查，Policy 的显式 `resolve_gap_ids` 决定才能关闭。两次没有目标相关进展后改变行动或停止，换查询、摘要和回执不能刷新进展。

`lexical` 或 `jev` 必须显式配置。Jev 使用 Decisions 专用协议，保存完整候选、分批结果和原始回答，分数只表示相关性；必需条件和反证不受 top-k 淘汰。模型、摘要、Decisions、检索与获取共用原始调用记录、预留、认领、结算和未知发送规则。

工作摘要复用 LangChain middleware 的消息分组，使用自定义异步 recorded summarizer，关闭默认裁剪和隐藏重试。checkpoint 保存调用序号、待调用身份和准备好的任务包，不再从压缩后的消息条数推算调用 ID。完整消息及工具 schema 通过显式 UTF-8 字节加 framing 上界检查；fixture 容量不是实际 provider 能力或 usage 声明。

## plan333 阶段 2：模块与状态边界

新系统集中在 `src/edara/framework/`。目录按职责分类，运行数据独立于源码：

```text
src/edara/framework/
  domain/           公共契约、目标作用域、Kernel 和工具授权
  runtime/          异步宿主、独立控制／任务图、worker、进程所有权锁
  storage/          工作区、按 run 隔离的科研仓、资源账本、模型调用记录
  providers/        可见消息驱动的 fake 与正式 BaseChatModel 记录适配
  experiments/      稳定 job 接口、预算化服务、独立持久 fake 后端
  profiles/         可见合成材料与初始化夹具
  workspace_ports.py  v2 模块间接口
  cli.py            工作区、campaign、运行、查看、暂停与恢复
  version.py        可移植的源码与框架依赖身份
tests/framework/    契约、并发、预算、恢复、实验与 CLI 验收

workspace/
  workspace.json
  application.sqlite
  runs/<run_id>/
    checkpoints.sqlite
    blobs/
  backends/
    fake-jobs.sqlite
```

`domain` 不依赖执行器或存储实现。runtime 通过仓库、调用和实验接口工作；CLI 组装实现。profiles 只建立可见初始材料，fake 模型只根据实际消息、观察和合法行动选择，不读取 profile 名称或预期路线。v2 主路径不调用阶段 1 图／仓库、旧 NativeLoop、旧恢复链、旧全局 pending 或旧配置；阶段 1 模块仅保留历史行为回归。

| 权威状态 | 保存内容及写入边界 |
| --- | --- |
| 框架执行 | 每个 run 的 checkpoint 保存控制图、任务图及 worker 消息与执行位置；使用 `AsyncSqliteSaver` 与同步持久化 |
| 科研事实 | 共享应用库中按 `run_id` 隔离的授权、来源、实际读集、决定、提交回执和问题；统一提交者写入 |
| 调用与副作用 | 完整请求、原始响应、发送认领、费用预留／结算及消费绑定；统一调用边界及实验服务写入 |

应用数据库的写入使用短 `BEGIN IMMEDIATE` 事务，数据库锁不跨模型调用或等待。响应及制品先以不可变 blob 可靠落盘，再写引用。预算预留与发送认领同事务，科研提交、响应消费与完成通知同事务；checkpoint 不承担跨库原子提交。

`Task` 固定 run／父任务／研究目标、角色、材料快照、能力、账户与 budget scope。一个 `Decision` 可批准最多两个独立任务，也可等待、取消或停止。模型不生成身份、哈希或存储绑定。相同角色的不同任务拥有独立上下文、工具计数和读集；一个目标的结果不会覆盖另一个目标的观察。

宿主只持有活跃 asyncio 句柄，默认每 run 最多两个 worker。Policy 按持久观察选择任务，任务图执行后统一提交并产生事件；控制图消费事件时，其他 worker 可以继续在途。已提交回执和通知可以重放，幂等消费不重复调用或科学提交。没有新事实时不反复询问 Policy。每 run 的进程所有权由操作系统文件锁保证，进程结束后自动释放；不同 run 可同时运行。没有新增持久 ready/running 队列或另一套科研路由。

所有工具先检查整批模型输出，阶段 2 每条响应只允许一个工具调用；分发时再次检查任务能力与材料授权。初始材料和工具回读均记录实际版本。依赖核验与提交写入同事务，相关变化保存为 `stale`，无关目标更新不误拒。任务完成、草案保存、独立审查和科学接受分开；补证不会自动关闭问题。

共享资源按 campaign、run、目标／任务祖先 scope 累计约束同一笔费用。账户模型发送默认最多两个，Policy 与 worker 都计入；不同 campaign 共用账户时仍受账户与显式 rate group 的请求／token 窗口限制。等待限流不占货币预留，不创建新操作身份。金额为整数微美元，计价和上界绑定实际请求。响应已保存可复用；未知发送保留费用预留及未知在途槽，不自动重发。计量不足不记为零，超预留费用如实保存并阻止后续发送。

实验使用 `ExperimentSpec` 和稳定提交键，`submit/status/collect/cancel` 的后端身份与输入绑定。fake 后端独立持久化，默认同时一个 job；同键同输入复用原 job，不同输入拒绝。等待中的实验通过图 interrupt 释放 worker 与模型槽，重复 collect 复用原结果。暂停阻止新发送和提交，仍可保存已到达响应、结算和查询已有 job；取消必须取得后端事实。模拟 job 完成仍不代表科学接受。

本节描述阶段 2 冻结实现的职责；当前工作区格式以阶段 4 为准。真实模型、真实实验与科学质量仍由后续阶段验收。

## 迁移基线：旧系统架构

以下条目按记录的旧源码与契约版本解释，不构成新框架能力证明。

## P222-X14：完整输入后的最大可用容量

显式 `model-output-capacity-profile/v3` 与 `proposal-response-delivery/v3` 仅用于比较（含 H1/H2/joint）、Method、研究 Plan 和 Reviewer。`model-request/v4` 保存同一次准备得到的 `capacity_decision`；request/v3 已属于 Decisions 协议，不能复用。旧请求、旧上下文和旧 profile 保持原版。

先构造完整科学输入并应用既有无损编码，按 `utf8-bytes-plus-framing/v1` 计数，再选择 `min(端点最大输出, 总上下文－实际输入－安全余量, 有效预算可承担的输出)`。没有固定 96K 输入帽子，也没有 32K 起点或 64K/128K 阶梯。捕获胶囊的上界为 `C－margin－1`，决议记录最终输入空间 `C－margin－O`；二者用途不同，Gate 同时核验。费用输入上界来自实际序列化 wire 字节加1024，不把整窗口或旧客户端初始值当成本次用量。容量决议的新请求在预览、回放与客户端发送时统一排序整个 JSON 对象的键，避免日志保存改变 wire 哈希；字符串和数组顺序保持不变，旧请求保持原编码行为。

决议绑定精确端点、模型、能力来源及日期、输入算法与消息/来源哈希、campaign 证据、祖先 scope 余额、实际参数、wire 哈希、费用预留及超时。TaskRoot 剩余货币额度也参与选择，最终费用 Gate 和未知费用计数均使用本次决议的输入上界；模型授权中的仍有效累计调用/token预算继续约束；新 profile 不扩展 Policy、Subject、Judge 或上下文助手。账本在发送前原子复核；历史重放从保存证据重算，不能读取活账本改写过去。

首次、结构修复和 `:output:` 再生共用决议。缺能力依据或剩余空间/预算为零则零发送；已到最大额度且没有有效变化，不再以扩容名义重试。H1/H2 的自然语言任务只核查各自候选，共同选择仍由 joint 完成；来源和科学 Gate 不变，不保证消除推理耗尽。

现有 `engineering-repair/v6` 沿用 checkpoint-continuation/v9，保存收到的失败和未发送 prepared 绑定，接管原响应窗口而不创建新窗口。旧请求保持不变并禁止后继发送；`resume-implementation/v4` 绑定容量 profile。费用与7/10次额外请求窗口继续累计。

接管归属从保存胶囊的无损查询中读取，兼容没有 `fragments` 的旧 capsule/v2；此处不为取得任务归属而重建未使用的来源片段。原始胶囊、来源绑定与累计上下文记录仍保留。

## P222-X13：四阶段响应契约与有界失败处理

`proposal_response_contract.py` 使用已有声明式检查器的同一方言，定义 comparison、Method、研究 Plan 和研究目标 Reviewer 的完整响应。首次提示只携带一份 `response_contract/v1`，`output_contract` 指向它；返回后诊断与原生请求 Gate 使用同一份规则。Method schema 在请求准备时确定。旧 prepared source 不含该协议时继续使用原格式，不以缺少字段猜测版本。

Method/Plan 的 `{payload, alignment}` 包括十四项 Rubrics、正文路径、来源和 claims；Reviewer 的 `{issues, coverage}` 包括全部 manifest ID。可独立检查的字段与来源问题汇总，前置错误阻止的完整 builder 标为 `not_checked`；最后仍执行原生 builder、绑定和科学 Gate。结构有效不等于科学正确。

冻结 `ee5ff229` 的真实H1暴露了未解决的提示一致性缺口：单候选response_task和单条assessment结构正确，但比较入口与Rubrics尾部仍要求比较双方、选择候选。原验收覆盖结构、绑定和依赖，没有验证最终自然语言职责一致。真实H1再次仅推理截断，不能把任务拆分的科学有效性写成已验证；该历史提示在 X14 的显式 v3 请求中已统一职责；旧请求不改写，真实质量仍待运行。

| 阶段 | 绑定输入 | 完整响应与实际消费 |
| --- | --- | --- |
| 比较 | 同一 anchor、EvidenceView、两个候选及修订轮次 | 两候选 assessments、条件 checks、选择或修订结果；冻结合法比较及选中候选，供 Method/Plan/Review 消费 |
| Method | 实际选中候选、EvidenceView、比较及发送前选定的 Method schema | `{payload, alignment}`；正文与条件进入 Plan，alignment 由同一 Rubrics Gate 核对 |
| 研究 Plan | 选中候选、Method、EvidenceView、比较 | `{payload, alignment}`，全部 `material_uses` 的 `condition_tests`；独立 Reviewer 读取方法、计划和未解决前提 |
| Reviewer | 同一方案及完整 coverage manifest | `{issues, coverage}`；未检查项不能伪装成科学未知，交付保留实际 `accepted/open_issues` 和 `not_run` |

`proposal_model_ports.prepare_call` 生成完整响应规则，`proposal_response_contract.diagnose_response` 汇总可检查问题，`validate_request_contract` 核对请求版本与原生来源。上述调用不替代受审来源约束，也不把材料目录中的所有 Evidence 都视为选中方案的支持。

响应处理顺序为：原始接收 → 白名单规范化 → 完整诊断 → 受约束补救 → 原生提交。`output_composition/v2` 只将比较中已有的 `supported.verification=null` 变为 `""`，保存请求、响应、状态、规则、原值与新值；缺字段、未知/冲突验证、ID 或结论不自动补齐。已有完整草稿的补救使用结构化 `output_correction`，`output_composition/v3` 记录逐路径差异并验证允许范围。根级错误不授权改写整份草稿，范围外变化只能作为失败留下。新交付 v2 在没有完整对象时显式使用 `regenerate_no_complete_object`，从原输入和契约重新生成；半截 JSON、文本或数组不冒充已接受草稿。旧响应修复语义不变。

`proposal_delivery_admission.py` 按原生任务和候选修订轮次绑定发送窗口。旧 `response-delivery/v1` 保留每阶段一次额外补救。显式 `resume-implementation/v3.proposal_response_delivery` 启用 `response-delivery/v2`：比较最多七次额外请求（一份完整补救，加 H1、H2、joint 各一次执行和一次定向修复），Method、Plan、Reviewer 各一次，全链最多十次。子任务不会产生新的免费正常调用；改名、重启或换版本不重置。一次候选科学修订及必要重新比较独立计数，但不恢复已用补救额度。所有历史失败、未知账单和祖先费用仍计入同一预算。

每个新补救绑定 `response_attempt`，指出实际容量增长、具体字段诊断或固定子任务。仅改写提示不能授权再次发送；同一子任务两次发送后停止该任务。未决发送阻止下一次发送，必须先核对原调用。容量检查针对每次实际完整请求，不另预留固定 16384 输入空间；上下文窗口、输出空间、安全余量和累计预算仍分别约束。首次准入不保证尚未产生的补救一定放得下。

`NativeResearchJSONModel.preview_call` 与 `call` 复用完整请求准备路径，包括角色指导、恢复草稿或最新纠错输出、诊断、来源上下文、编码和最终参数。预览不写调用日志、不预留费用、不推进调用序号；实际发送仍执行原生来源与费用 Gate。已保存请求保持原消息和参数，不用新渲染覆盖历史。输入容量通过、模型完成输出、科学结论成立是不同的验收层次。无损编码只证明程序可还原材料，不证明模型阅读质量。

截断再生成继续经 `output_context.context_for` 和既有 context manager。冻结 `017ac9f` 的旧 v3 分支未继承 structured 编码，外层 wrapper 又作为字符串传递；该历史事实保留。新交付使用显式请求表示版本，完整结构化任务只编码一次，首次、格式修复和截断再生共用实际消息；超限诊断保留实际尝试的消息和哈希，不通过扩大诊断容量重新渲染。旧计划、快照和已收到响应仍按原版本消费。

失败分类将正文截断、仅推理截断、无正文且推理用量未知、完整返回无最终答案、结构错误及发送不确定分别记录。内部推理不作为科学检查成果。不自动降低推理档。完整再生只有在端点能力、当前输入空间、授权与费用均支持时才扩容；否则比较进入固定的 H1/H2 核查与共同选择。各核查绑定共同问题、材料、候选和 Rubrics，保存经验证的完整中间制品；最终模型仍可读取原材料，并负责选择。替换已保存核查必须显式给出完整替换项和依据，最后执行原有完整比较 Gate。Method、Plan、Reviewer 不引入科学拆分。

固定职责通过 `proposal-response-task/v1` 绑定材料快照、候选 SHA、任务及尝试次数；H1/H2 使用原比较中的同一份 assessment 规则。`proposal-candidate-assessment/v1` 保存完整核查和稳定的 `call_id/request_ref/response_ref`，不把随消费阶段改变的日志对象哈希当作科学身份。joint 请求携带两份原始核查及其来源引用，同时保留原材料；`assessment_replacements` 必须显式存在，空数组表示不替换，否则逐项提供候选 ID、完整 assessment 和理由。最终消费者从真实响应重建比较，并重新运行原比较 Gate。

同一次执行中的合法核查可以引用尚待提交的规范化记录；提交验证按这些暂存引用重建来源，重新打开后则按已保存引用重建。固定比较无法完成且已有模型响应时，先提交失败、调用用量、规范化及已完成核查引用，再按 `model_output_invalid` 暂停；不为处理耗尽再次调用 Policy。零发送的容量拒绝保留原容量停止路径。

历史 delivery/v2 的输出扩容发送准入要求达到 `min(65536, 2 * previous_limit)` 且大于旧额度；上下文或费用只允许部分增长时不能据此重发。旧 input-capacity 停点可在显式新执行绑定下使用现有 `context-regeneration-encoding/v2` 转换，把已验证的外层 JSON 对象化一次；旧原文、请求、计划和失败仍保留，转换只解除表示问题，不产生科学核查结果。

已有工程续接扩展为 `checkpoint-continuation/v9`、`engineering-repair/v5` 和 `proposal-repair-seed/v6`。它保留当前完整前沿、未验收草稿、失败和费用，通过 campaign 转移唯一发送权；v8 检查点恢复的权属链和多级祖先费用继续继承。诊断问题只引用原允许输入，并标记为辅助开发反馈。当前案例的科学制品仍为条件检查 v1，不启用组合检查。

## P222-X12：已授权编码的机械完成

当新 resume 源绑定包含 `context_reencoding_action.py`，且唯一合法动作是已完整校验的 `context.reencode`，原生 Kernel 记录 `unique-context-reencode-action/v1` 自动决议。它只完成此前 Policy 已批准的输出再生所需无损编码，不再要求一次科学选路。未决 Policy 请求、未处理目录及安全阻碍仍禁止自动执行；旧源码视图保持原 Policy 行为。三次旧 Policy 失败不清除，科学比较、再生 operation 和额度不变。

## P222-X11：输出再生的无损编码衔接

已获 Policy 授权的紧凑再生可能因旧管理器未继承原编码而超过输入上限。新源码显式绑定后，既有管理器可提供一次 `context.reencode`：完整 query 字符串、来源和科学值不变，复用原来授权的 structured 编码。`context-management/v6` 绑定原截断响应、再生决议、依赖及解码内容哈希；旧计划和旧菜单不改写。

决议绑定其源状态下的模板哈希；实际请求仍按 journal 要求绑定发送准备状态。执行与保存重放共用重建函数，除状态引用及其派生哈希外保持完整胶囊一致。已有再生请求不能被替换，编码后仍超限就停止；零调用决议不重置原三次再生额度，不增加模型容量。

本文描述运行机制及已批准的契约；功能状态与验收绑定见 Feature Registry，研究顺序见 [长期计划](plan.md)，具体命令见 [操作说明](OPERATIONS.md)。P24-X18/P24-X19 已完成离线工程验收，证据见 [恢复验收](../evaluation/manifests/p24-x18-x19-recovery-acceptance-v1.json)。真实推进的阶段与预算见长期计划；离线验收不代表真实研究阶段完成。历史运行由其冻结源码和契约解释。

## P222-X10：已保存候选的确定性交付

`conditioned-id-delivery/v1` 是现有 `work_successor` 的一次性结构恢复策略，仅处理旧 config/v1 的初次双候选输出。它保留已耗尽的三次生成失败，用原请求、响应、收据、科学输入和递归依赖绑定新交付；普通候选、选择和科学审查契约不变。新源码必须通过显式 `resume_implementation` 绑定后才提供该策略；旧视图的菜单和失败投影保持原义。

允许的变换只有候选内用途编号唯一化，以及在全部受审 Evidence 唯一指向同一原子、完整来源条件逐字相等时移除精确的 `atom:` 前缀。顺序和科学字段保持不变；变换后仍须通过全部原验证器。Policy 选择即消耗同一科学工作的策略额度；换旧 feedback 不能再选，也不能退回第四次模型修复。交付与审计共用变换函数，原始响应和普通 `effective_payload` 保持原义。交付不产生新模型调用，之后的候选比较、方法、计划和 Review 仍按原流程执行并计费。

## P222-X9：组合前提与目标相关的补证

下表中的连接指实际消费，而非来源已证明新组合有效：

| 环节 | 代码入口与下游消费 |
|---|---|
| 搜索、解析、选段 | `research_evidence_skills` 与 `discovery_planning` 固定来源和片段；陈述保留全文哈希及字符位置，支持回读 |
| 原子与 focus | 受审原子保存机制、条件、效果和限制；focus 整理用途及证据需求，不另做问题综合 |
| 陈述、关系与 EvidenceView | `research_evidence_contracts` 保留支持、限制、反驳和扩展的限定；原生 EvidenceView 从实际受审依赖构造共同材料 |
| anchor 与双候选 | `proposal_condition_runtime` 在同一问题和证据版本下生成两个候选；`material_uses` 是实际采用用途，全部 evidence_ids 只是可用目录 |
| 独立比较与一次修订 | `proposal_conditions` 检查逐项条件及全部有向机制对；修订绑定真正触发它的旧比较，旧冲突不能只改标签消失 |
| Method、Plan、Review | `proposal_delivery_skills`、`proposal_rubrics_native` 和 `proposal_review_state` 消费胜出候选、比较及未知前提；未选候选不展开完整方法 |
| 交付与评价 | `proposal_delivery` 校验原生依赖后生成 reviewed Proposal；`evaluation/ai_idea_bench.py` 只导出真实制品，实验仍为 not_run |

显式 `condition_aware_proposal` v2 沿用同一原子、受审证据、问题与两个候选。candidate/set v3 的作者 `interactions` 描述已识别的机制影响；comparison v2 的独立 `interaction_checks` 必须逐一覆盖实际采用机制的全部有向对，包含作者遗漏的对。单机制候选没有机制对。目标条件必须等于目标用途的原始条件，来源保留两端证据；这是机制之间的前提影响，不是文献图的 supports 等证据关系。

逐项或组合的未处理冲突都禁止原样选中；未知可以保留并提出验证。`no_interaction` 要说明在声明的数据流和范围内为什么没有影响路径，不能以没查到论文替代判断。一次修订绑定原候选集合及真正触发修订的比较；已知冲突的处置必须落到实际改变的机制或范围，原有有效处置不用为了通过检查再次改写。程序检查来源、覆盖和字段变更，Reviewer 判断科学充分性。两两检查不代表高阶交互已被穷尽。

研究计划 v2 绑定实际 `comparison_sha256`，`interaction_tests` 覆盖胜出者独立检查中非 no_interaction 的机制对，包括作者未登记的前提。一个实验程序可以覆盖多个前提，分别说明支持、否证和不确定结果。交付 v2、Method 与 Review 保留选中结果和相同依赖。作者、比较和计划沿用既有调用，不添加独立组合 Agent；旧契约和请求继续按原版本解释。

前半段的新版进展按当前 atom 与 evidence need 计算：规范化原文哈希、位置、引文和受审关系形成事实身份；其他原子的关系、无关扩展、重复回执和改写陈述不重置无进展计数。有关反证或边界可以改变验证／迁移决策，但不自动关闭支持缺口。重复抽取仅在任务输入、具体需求及 Skill 契约相同、旧生产节点及依赖仍 verified、输出仍可读取时省略；重用已有制品及来源绑定，空但有效的抽取结果也可以复用。来源或问题变化需重新处理，片段重叠本身不是复用依据。

研究方案仍只使用已有独立 Review 后的补证检查点：当前 verified Review 必须有 open request_evidence issue，且没有未完成节点或未返回请求。新版在这个检查点复用有界 modern/v1 请求和真实 Review／ledger 绑定，目标字段只允许 issues；不启用实验流程的 developing/v2，也不开放其他时刻补证。`review_progress_schema=edara.review-evidence-progress/v1` 将从原生制品派生的目标原子和已有来源事实保存在请求中，Policy 不能自填。新目标来源、没有新来源和无法定位目标进展分别返回；未知进展不是科学否定。返回不会自动关闭 issue，材料变化继续走原依赖失效和独立审查。

## P222-X8：续接的预算归属

`checkpoint-preview/v4` 和 `checkpoint-continuation/v8` 将兼容的 `evidence_ready` 科学前缀与最新源尾部分开：前缀作为活跃材料，尾部事件、失败、原始响应和 pending 只作为不可变诊断来源。后继计数补回前缀之后的模型、控制与资源消耗；旧 pending 不在后继重发。恢复在源 writer 与 campaign 锁内重新计算预览，核对源码、Skill、检查点、预算和显式无损 wire encoding，再由已有 campaign 权属链分配唯一后继。旧 v1–v7 按原契约解释。

尾部保存完整原事件哈希链及计数／失败投影，投影真实性由锁内重新计算的预览和持久权属声明绑定；离线 Gate 校验链、来源与快照绑定，不宣称重新推导旧尾部全部业务计数。失败事实从引入原始反馈的历史状态保留，不能只读取最新投影：失败节点后来退休或进入修复，不会抹掉原失败。后继新的 anchor 最多一次结构修复；再次恢复不能刷新额度。历史失败仍可查，但不把完整失败输出无条件重复拼入后续科学请求。

`CampaignLedger.scope_budget_summary()` 从已有 campaign 权属及已验证的 execution ancestry 计算每个适用子额度。检查点之后的源尾部费用、失败、未知计费和未绑定预留仍计入原额度；后继 scope 不获得新额度。发送前再次核对 writer 权属，提前绑定的旧请求也不能绕过转移。`effective-budget-evidence/v2` 保存显式 `ancestor_scopes` 和 `ownership_claims`，与发送 Gate 共用纯额度计算函数。Policy 的有效余额取任务、campaign 及所有适用祖先额度的最小值；重放只读保存的账本快照，不读取实时账本。旧 v1 快照保持原解释。新的权属声明完整验证通过后才写入，不留下已经拒绝的记录。

## P222-X7：条件参与的文献到研究方案链

新任务显式启用 `condition_aware_proposal` v1，限定 `proposal-prefix` 与已冻结 Rubrics。检索、全文解析、选段、原子审查、陈述与关系审查沿用原生能力；`focus` 仍整理材料。`proposal.problem.anchor` 通过作者调用综合具体不足、证据、改进目标和未知边界，产生 problem-anchor/v2。`hypothesis.compose` 同一调用生成两个不同的 hypothesis-candidate/v2，绑定同一 anchor 和 Evidence 快照。

候选 `material_uses` 指明采用哪个 atom、哪些关系、原始适用条件、目标事实、转化理由和受影响主张。条件必须对应受审原子；全部 `evidence_ids` 只表示可用目录。独立 `hypothesis.select` 逐项复核 supported、unknown、contradicted，再按同一组阶段 Rubrics 返回 selected、revise 或 stop，没有额外加权创新分。未知必须有可区分验证；未处理的关键反证不能选中。冲突处置必须引用候选中已有的限定、修改或边界研究，不能用未来修订承诺通过。

hypothesis-comparison/v1 绑定实际候选内容、问题、Evidence 和 Rubrics 哈希。针对性修订最多一次，只改变指定候选，另一候选保留。允许选第二候选；错误 ID、过期版本及无可选结果不能默认接受第一项。只有胜出者展开 Method。Method、研究计划及整体 Reviewer 实际读取胜出者和独立比较；原响应、alignment 与意见分开保存，并核对实际消费记录。

作者 Skill `condition-aware-v2` 和计划 Skill `research-proposal-v2` 显式定义 payload 相对路径；双候选请求分别绑定各自 payload，不允许用容器前缀替代科学字段。提示升级与结构验证分开：旧请求仍按保存文本重建，新请求缺少版本对应的路径说明会被拒绝。该变化不启用原执行型 Method 的 typed 参数，也不放宽 claims 的 Rubrics 归属。

research-proposal-plan/v1 保存数据划分、基线、变量、消融、指标、步骤、资源估算、分析与结果解释，以及每个 adopted use 的 condition test。research-proposal-completion/v1 由活跃且来源一致的执行和独立 Review 推导，引用问题、两个候选、比较、胜出者、方法、计划、issue ledger 和 Evidence。`review_status` 为 accepted/open_issues，`experiment_status` 为 not_run。它不能完成 exploratory-experiment 目标，也不放宽执行卡。

补证仍只在既有 Policy 检查点发生；来源改变按真实依赖退休并重新审查下游。新交付边界不要求科学实验、资源准备或 Subject，旧任务按原契约读取。固定参考评测可附 `fixed_literature` v1：目录仅枚举允许论文，全文端口核对本地 PDF 大小与哈希，禁止外部回退；相关性和科学接受仍由原生选择及审查决定。

该 research_proposal profile 不启用实验设计的 developing/v2 补证入口：`experiment_commitment.enabled` 不接纳研究方案 Skill。独立 Review 留下 `required_action=request_evidence` 的 open issue 后，`ProposalDesignCoordinator.research_request_choices` 仍可提供旧式普通补证请求，不携带 v2 evidence-need schema；同时允许带 open issues 交付。因此不能将通用实验流程的动态补证入口描述为研究方案模式可以任意调用的能力。

## P222-X6：准备数据、概率聚合与首轮结果边界

新任务显式启用 `prepared_subject_data` v1，依赖 Rubrics、资源发现和多文件准备。Method 声明一个 `authors_only`、在 `experiment_design` 前完成的准备数据 JSON。`edara.prepared-subject-data/v1` 将可见 `materials/items` 与 `truths` 分开；每个标签绑定已获取输入的路径、字节哈希、行号、字段和显式映射。准备验收独立回读 CSV/TSV/JSON/JSONL 原始行，失效来源阻断消费。

实验分段生成前固定准备回执及输出哈希。Harness 直接复制可见条目和分析总体，作者只设计科学参数，不转抄样本。Subject 计划 v4 保存同一 data binding，整体 Review、发送预检及保存证据重放均核对。Subject 请求不包含 truths；可见文本是否泄露答案仍须独立科学审查，不能仅靠字段隔离证明。

`probability-item-paired-v2` 以明确的 condition、agent、round、replicate 成员集合定义各分析 arm。主实现使用索引聚合，独立参考使用嵌套选择及 Decimal 运算。`observed_binary_outcome` 只支持基于实际二元标签的分数和冻结阈值损失；概率误差要求 `known_generative_probability` 与来源中对应数值列。阈值推导的决定不代表模型实际报告的行动。旧 registry v1 和请求继续按原契约解释。 分析生成与格式修复绑定任务冻结的工作策略 v1 或 v2；启用 Rubrics 的 full-input 策略不会在分析入口被降级为 v1。

`research-cycle-config/v2` 的 `first_result_decision` 在首次 Subject 发送前保存唯一采集 card、计划及模型配置身份。原请求恢复复用响应；分析修订可复用兼容采集，换 card 不能重新采集。恢复检查点必须保留全部原 Subject 调用与响应。结果 Review 后，原 Policy 保存下一步目标、理由及完成条件，turn、research cycle、边界记录与暂停原子提交；普通 resume 不执行 M5。新配置的 Subject 与研究角色共用 campaign 账本，无需启用在线 Judge。

方向控制退休已验证节点时，同一批次须包含原 Evidence 验证器派生的失效版本，保留原关系、来源和触发计划。完成证据阶段后，新 Kernel 也检查原有 Proposal 准入，避免仅因 discovery、atomization 和 supplementation 均已完成而漏掉入口；历史源码身份仍重建原菜单，科学准入条件不变。探索终止仍不能当作 M4 实验完成。

prepared Subject 任务的资源作者使用 Skill v2 输入：冻结科研约束、Subject 规划目录和准备数据契约一起进入原作者请求，不包含凭据或账本路径。重规划／选择输入用哈希替代未检查搜索描述，已检查的文档、文件清单、许可条件和失败记录完整保留，原记录由 `source_records` 绑定。执行和审计均按保存的 Skill 版本生成请求；v1 请求字节保持原语义。

## P222-X5：自主资源发现与依赖固定

`resource_discovery` v1 默认关闭，冻结来源、用途、域名、网络额度及固定 CPU 镜像。`resource-preparation` 直接进入工程任务；普通科研任务显式启用后，在 Method 作者请求前完成同一义务。入口复用 `create_run`、Policy、Kernel、StateStore、模型和网络账本。原有配置与人工固定资源获取路径保持原义。

七个能力为 `resource.plan/search/inspect/select/resolve/acquire/prepare`。作者提出查询、比较检查过的候选并选择文件和包；工具保存原始搜索结果、说明、文件树、完整 commit/revision、依赖锁和获取回执。GitHub 使用仓库检索语义，HF 使用数据集名称片段；说明、数据卡和使用条件作为不可信材料读取。只获取独立文件，不执行仓库代码或数据集脚本。空结果、信息缺失和访问失败分别保留。

prepared Subject 的 `resource.inspect` v2 引入分批检查：`max_inspections` 限定每批数量，失败批次后继续同一冻结搜索中尚未检查的候选，全部检查完后才进入下一搜索轮或耗尽停止。成功检查和访问失败都计入该搜索的已尝试集合；新搜索重新建立集合。每批由原 Policy 选择，仍受累计网络、下载和费用限制；数据是否适合研究仍由作者与独立审查决定。v1 保存调用及其历史 Policy 菜单保持原来仅检查前缀的行为，重放按保存的 Skill 版本核验精确候选。

检查 v3 在上述分批规则上增加一次明确记录的瞬时连接重试，并在 Policy 选项中说明。只有零字节、无 HTTP 响应的连接或超时错误可从 attempt 0 进入 attempt 1；HTTP 拒绝、预算错误及部分正文保持停止。两次尝试分别保存网络记录，重放按实际 attempt 顺序再次核验重试资格；普通恢复复用已有响应，不重复发送。v1/v2 检查不获得该重试语义。

检查 v4 在 Policy 选项中列出同一保存搜索的剩余候选数量、完整身份和下一批身份，避免把不可见候选误判为已耗尽。选择作者 v3 同样看到未检查身份，并可显式返回 `inspect_more` 请求下一批；此决定必须无文件或包选择，且仍比较当前全部已检查候选。身份不是适用性或许可证据。`stop` 仍结束发现，原 v1/v2 作者请求及旧检查菜单按保存版本重建。

prepared Subject 的环境安装 Skill v3 将 pip 临时解包目录放在输出挂载内，避免 `--target` 从另一个挂载搬运时复制整套环境；仍使用固定离线 wheels、原镜像和原资源限制。安装程序身份参与新 operation 身份，旧 v1/v2 程序与操作重放不变。对已保存的 v2 安装超时且非 OOM，只提供一次经 Policy 选择的 v3 恢复，复用原采集输入；新版本失败不能靠节点改名再试，旧失败回执持续保留。

prepared Subject 的 Hypothesis v3 明确 Rubrics 响应只含 `payload`／`alignment`，路径以 payload 对象为根，例如 `/scope`。保存的 v2 `/payload/...` 绑定错误，只有对应 payload 内字段确实存在、当前已安装 v3、相同输入尚未尝试 v3 时，才可由 Policy 选择新输入契约恢复。新版本仍受原失败上限约束；路径无效仍拒绝，不自动改科学字段。请求重建按保存提示中的明确契约恢复旧／新文本，Rubrics 标准与验证规则不变。

Method v4 向 prepared Subject 作者明确提供既有 `max_bytes=1048576`、`max_items=256`。历史 Method v3 的完整提示仍按保存版本重建。只有旧 v3 因该字节上限失败，且 JSON／authors_only／experiment_design 条件均已满足时，才允许 Policy 选择一次 v4 契约恢复；相同输入已执行 v4 后不可刷新。该入口不修改方法正文、数据或验证器，也不授予科学通过。

网络每跳计量，HF 签名跳转仅允许冻结的官方域名。稳定身份为 revision、路径、实际 SHA-256 和大小；本地保存原始签名，公开记录移除签名参数并保留原文哈希。完整下载和响应保存为不可变制品；恢复复用完成记录，已知签名过期仅重新解析原固定地址，失败和重复流量保留。

`packaging==26.3` 与 `resolvelib==1.2.1` 解析 named PyPI requirements、版本约束、markers、extras 和传递依赖。固定容器探测 Python/ABI/platform tags 与 marker 环境，解析、wheel 选择和离线 pip 使用同一目标环境。没有独立 METADATA 时先核验 wheel，再读取元数据；回溯有界，不支持源码分发和直接依赖 URL。锁绑定完整 wheel 版本、大小、哈希及来源。

验证器依据已提交的真实 acquisition 回执和任务授权，在同批派生声明、grant、verification；不生成操作者收据，不覆盖撤权。`resource.prepare` 的作者回执与获取材料形成准备要求，再复用 acquire/environment/generate/review/run/verify。独立标准库观察核对输入哈希、行列数和字面空字段；固定执行探针记录实际导入版本及读取输入后的包调用，Reviewer 检查程序数据流。生成程序自报成功不能直接放行。

准备作者接收完整 inputs、environment、独立检查参考值、选择理由和选定来源说明；协议层的网络回执、重复候选及平台 tags 不重复加入该请求，而以 `source_records` 内容哈希绑定原始完整记录。字段类型明确列出，格式错误仍回接原作者修复，不由验证器代写要求。

只有读到文件、说明和使用条件的候选才能进入选择；仅成功读取仓库而没有合格候选时，检查结果交回规划作者。包调用探针分别按 Python 执行帧和 C 扩展 callable 的定义模块归属，避免把从生成程序调用的扩展函数漏记。准备输出修复达到原交付次数上限后，调度提前停止，不再安排会被发送门拒绝的新调用。

代码修订的格式修复可引用同一规格下、真实执行已完成但验收失败的前置记录；不能把失败状态改成成功，也不能转接其他失败或增加交付次数。新准备提示明确最外层 `files`，历史提示按保存请求选择两个确定性文本版本重建。显式启用发现的 v1 工程目标使用已冻结的响应模型别名核验，和 v2 一样检查角色、endpoint 与计价身份，不接受任意大小写替换。

方法作者实际请求包含 `resource-view/v3` 获取清单，要求引用实得文件及固定依赖；未解决的义务在调度和模型准入处阻塞方法生成。需要改变方法时由原作者修订。上下文挂起必须优先处理，不能另起 invocation 绕过容量限制。完成状态要求准备验收通过且资源绑定仍有效。

## P222-X3 / X4：对照实验与准备工作区 v2

上下文对照由 `evaluation/policy_context_comparison.py` 复用原 Policy 提示、capsule、阅读动作验证、合法决策验证及 `PilotCalls`。四组使用同一冻结案例、必读输入和科学材料，仅可选工具反馈的展示与回读不同。合成来源不是 StateStore 科研提交；Judge 的结果不改变在线 Policy 或正式义务状态。真实调用仍使用原 campaign 账本、请求绑定及响应复用。

新任务显式冻结 `preparation_workspace` v2 时，准备规格、程序和执行请求使用 v2，原六阶段准备链和 `prepare.py --input ... --output ...` 入口保持。程序以完整 UTF-8 文件映射交付；独立 Reviewer 读取全部文件，执行绑定准确快照。系统检查路径、冲突、文件数量及总容量，并在隔离 Python 启动时提供 `/code` 模块路径。旧任务沿用 v1 单文件契约。

v2 作者与 Reviewer 的 `execution_contract` 明确固定 argv、`/outputs` 工作目录、`/inputs/manifest.json` 的 `inputs`/`randomness` 元数据以及 `/inputs/data/<path>` 映射。manifest 不是数据正文；本地模块和配置位于 `/code`，输出须采用规格声明的路径。首批真实运行暴露了旧 v2 提示省略 manifest 语义的问题；修复前源码和响应保留，不能用补全后的提示重建旧请求。该修复不改变 v1 消息字节。

环境身份绑定固定镜像及完整 wheel lock。获取通过已有资源声明、grant 和获取器；安装在离线容器中完成。只有核验过的不可变文件制品可以复用，依赖变化形成新环境身份。执行日志原始字节进入制品存储，记录与容器 operation 的 stdout/stderr 哈希一致。

v2 准备失败沿原生选择器返回程序生成：修订输入包含原规格、旧程序、独立审查或执行失败及完整日志。首次生成后最多两次代码修订，另行记录格式修复和传输恢复；相同规格不能通过改节点名重置付费段。重复旧程序被拒绝。修订必须再次独立审查、执行和验收，不能改变科学规则、输入、环境或验收条件；需要这些改变时回到原作者流程。整段预算包括后续审查保护，不新增科研调度器。

## P222-X2：Policy 来源整理与准确回读 v1

新任务可在原 config capsule 冻结 `policy_source_context` v1；缺省不启用。原 Policy 系统提示、完整决策视图和 Rubrics full-input 契约保持。版本化附加阅读指令与策略一同冻结，不向历史请求注入新输入。

`policy_source_context` 是现有 Policy 输入管理协议的可选版本。它从原生上下文捕获构造 `edara.policy-source-catalogue/v1`，与完整 `policy_view` 在同一事务登记，保存来源 StateRef、逐页原始 capsule、来源描述和折叠映射。只折叠可选 `action_attempts` 中同 schema、同字段、逐字相同的文本；每次出现仍保留独立引用、位置和次数。相似反馈、科学材料及必读输入不合并。目录占用空间不足时只可减少可选工具反馈；科学材料或必读内容放不下时明确阻塞。

Policy 可返回 `{"context_action":"read_sources","fragment_ids":["f0"]}`，选择当前页面可见冻结目录中的一个或多个片段。回读按原 StateRef、ObjectRef、字段、字符位置、角色和内容哈希校验，实际正文进入后续请求的 `source_readback`。目录只覆盖本次候选片段，不是任意文件或全库访问接口。每个固定决策最多一次回读，跨目录页和截断再生成保持该额度；所有实际请求都经过原预算和容量预检。

请求和回读记录保存在现有 capsule/journal 中，`sources-v1` 调用身份绑定页面、是否已回读和截断轮次。发送前校验前驱实际响应，最终 turn 原子消费整条调用链；已收到的导航和最终响应在恢复时复用。回读不产生科研放行或修改问题、失败、费用状态。M2 的合成案例真实 Judge 对照已有 X3 记录；语义压缩与广泛真实任务质量仍未验证。

## P222-X1：Rubrics v1 与接入版本

用户于 2026-10-09 审核并冻结首版十四条标准及四类合成案例。规范数据为 `proposal_rubrics_data.py`，审核记录和材料在 `evaluation/manifests/p222-rubrics-calibration-draft-v1.json`。标准内容哈希采用科研制品的 canonical JSON bytes，而不是控制状态的序列化；两者不能混用。冻结规范 SHA-256 为 `8bafb39ebcdf0773b677d2e26a44797d9decbe2b8c66cdd1b79f32d5029f0254`。

下表是对现有消费者核对后的 M1 版本选择表。新任务配置、Evidence、作者、科学评审、讨论、分段修订及整体 Review 的新分派已接入；原生 fake 全链、响应复用和完整离线重放已通过，初次失败及补验见 P222 工程记录。真实模型烟测未运行。不得用新的全局 current 常量替换历史 round 的重建逻辑。

| 消费者 | 现有 full-input 路径 | 已接入的 Rubrics 路径 |
|---|---|---|
| 配置和规则 | 无 `proposal_rubrics`，保留原义 | config v1 保存完整规范 v1、批准来源及内容哈希 |
| Evidence 绑定与模型投影 | evidence-view v4 / model-input v1 | evidence-view v5 / model-input v2；补入原始 atom、statement、引用和限定语 |
| 原生 Evidence 绑定 Skill | v2 | v3，按创建时的冻结配置选择 v5；旧配置继续 v4 |
| 假设及竞争假设 Skill | v1 | v2；同次响应返回 payload 与 alignment |
| 方法 Skill | v2 | v3；保留 preparation requirements |
| 分段生成 implementation | proposal-parts/v10，part-contract v8 | proposal-parts/v11，part-contract v9 |
| 实验设计 / 关联修订 Skill | v16 / v12 | v17 / v13；局部覆盖映射到最终制品 |
| 组合制品 | proposal-composition v7 | v8，保留逐次实际回执及来源映射 |
| science.define/review Skill | v1 | v2；input/review v2，definition 正文继续 v1 |
| 科学讨论 Skill / input / record / context | v1 / v1 / v1 / v1 | 均新增 v2，保存 criterion_id、规则和材料绑定；保留原问题身份及讨论次数 |
| 问题账本 | 当前原生路径为 v1；v2 属于另一历史路径 | v3 扩展原生字段，新增 criterion_id、locations、required_change 和绑定评价；rule_id 原路由不变 |
| 整体 Review Skill / implementation | v5 / proposal-review/v14 | v6 / proposal-review/v15 |
| 整体 Review round / output / dossier | v5 / v3 / v12 | v6 / v4 / v13 |
| 恢复与预检 | 按冻结 Skill 和原始消息重建 | 与发送共用新版本选择及构造；旧任务不注入规则 |

新任务须在已有 `budget_and_progress_full_input` 路径冻结完整规范；恢复只读取该任务原始 config capsule。阶段视图按同一规范导出。作者覆盖只说明条款与正文、Evidence 和待解决事项的关系，不能评分批准。独立评审的七维等级也不能累计成放行分数。判断与关闭问题继续由现有评审和处置链完成。

原生作者提交独立核对实际 journal 响应、回执、规范及最终正文；Evidence v5 从原始 atom set、statement 和 relation 重新投影核验。分段生成使用 local-draft v8 保留同次响应的 payload/alignment，composition v8 保存局部路径到最终正文的映射；批次条目按 item_id/step_id 定位，不能借排序变化复用错误覆盖。下游读取来源引用及覆盖映射，完整记录仍在原制品内。

`science.define` 消费冻结规则和上游覆盖，定义正文继续使用 v1；不重复填覆盖表。review v2、讨论 reviewer record v2 和最终 ledger v3 的七维评价均来自同次实际响应，并绑定材料与覆盖。最终问题身份按原路由和排序后的正文位置确定，早期问题沿用 code/owner/source/path；改措辞或条款不能获得新讨论额度。已有 unresolved duties 连同责任阶段传给后续作者和 Reviewer，由现有问题链处理到期缺口。

## 控制、状态与权限

统一入口是原始 topic。Policy 在固定状态下选择科研动作、材料和目的；Kernel 校验权限、预算和前置契约，执行 Skill；Coordinator 绑定输入并根据结果形成后续候选。候选在一次选择周期内只生成一次，选择后才建立执行节点。

AgentStateStoreV2 是唯一权威：SQLite 追加事件、历史版本、当前引用与 CAS 保存状态及不可变内容。StateRef 固定每次读取与提交依据；文件已落盘不等于制品已提交。完整审计包含领域验证；快速 status 的 full_audit_not_run 不代表审计通过。检索索引、引用投影和数据库内部 checkpoint 可以重建。

完整重放为每个事件构造一个固定前态视图，按原顺序交给全部校验器。返回的 JSON 各自解码，preview 使用独立视图；共享视图不跳过对象、来源、科学或状态哈希校验。

研究角色为 policy、proposer、scientific_reviewer。Jev 是限权辅助判断服务；Subject 是被测端口。检索器、摘要和模型评分不能授予权限、改变费用、关闭 EvidenceGap 或认定科学有效性。任务请求、局部修订、结果后动作和暂停都经过现有 Policy/Kernel 与提交事务，不建立第二套调度器。

## 文献、段落与证据

Literature Broker 接入 arXiv、OpenAlex、Crossref、Semantic Scholar。发现、身份、引用、全文和证据能力分开记录；metadata 与 URL 只是线索。每个 provider 独立保存 provenance、限速、Retry-After、退避、缓存和失败。认证/权限故障使当前 route quarantine；429、5xx、timeout 进入有界 cooldown，全文故障不取消发现能力。过期缓存仅在 live 失败后以 cache_stale_fallback 明示。

同一查询连续三次等价的全 provider 不可用会停止该查询；换请求封装不重置。没有访问地址的 identity_unresolved 候选不重复提交相同全文任务；新地址或可恢复故障仍走既有重试。无效 PDF 地址被丢弃，候选元数据保留。PDF 解析记录原文、获取索引、配置、parser fingerprint 和来源状态；相同失败身份不无限重解析。

解析、选段、原子提取、独立原子评审、证据声明和关系评审是细粒度 Skill。P24-X16 的 evidence.statement.extract v3 显式绑定 parsed_index_sha256s：初始提取使用全部有效解析依赖，定向补读只使用选定依赖；后来新增或失效的来源不会隐式改变已准备请求。

### Jev 选段

P24-X13 使用 OpenRouter 原生 Decisions。decisions.py 定义 state/questions 契约，decision_transport.py 复用 journal、预算与网络 Gate，passage_decisions.py 冻结候选和归约结果。请求使用 edara.agent-model-request/v3，判断上下文使用 edara.decisions-context-capsule/v1。

Jev 仅增强未指定章节的自由选段。每篇不超过六段时全选，不调用模型；超过六段则评估所有合法段落，固定五级相关性兼顾直接证据、反证、条件和方法。代码按评分、原词项顺序、chunk ID 选择最多六段。完整章节请求保留全部章节；原文和未选段落始终保留。

发送前冻结完整候选、批次与费用上界，单段不拆分。缺批、非法答案或调用失败不能提交成功选择。edara.passage-decision/v1 绑定来源状态、问题、候选、评分版本、回执及原 PassageSelection；选择和调用消费原子提交。评分不代表科学接受。

### 关系、补证与有限评审

活动关系为 edara.evidence-relation/v2。每个 need 最多选三个候选声明，pair 身份为 atom、statement、requested_need；引用位置、命题、条件/机制和跨句跨段完整性四项全部通过才 accepted。insufficient 只影响当前 pair，coverage 按 (atom_id, requested_need) 计算。

P24-X20 的新提取与关系评审显式绑定 evidence_gap_sha256。非空缺口必须匹配完整 evidence plan 中的 atom 和 need，只把匹配需求交给本轮提取与候选配对；初始无缺口调用仍使用全计划。关系评审沿用其唯一已完成提取依赖的绑定，结果必须逐一覆盖完整确定候选，包括 insufficient，不能漏项或重复。历史已完成调用按保存的 Skill 版本及原路由审计，旧未完成调用不被新版本接管。范围外仍有效的 accepted 关系由原图合并机制保留，coverage 始终核对完整计划；旧 insufficient 判断保留在不可变历史中，不保证进入新图，也不算补证进展。同引文下不同 statement 或限定不能共享科学结论。

P24-X23 使用 edara.research-artifact-collection/v2，仅 evidence_statements 和 evidence_relations 可为空；v1 及其他集合仍要求非空。新 evidence.statement.extract v5 只在显式绑定且匹配完整计划的合法 open gap 下提交空集合，初始全计划提取仍拒绝空结果。evidence.relation.review v4 没有声明候选时不调用 Reviewer，提交空关系集合及 no_statement_candidates_to_review 的 inconclusive 观察。该观察仅记录本次没有新增证据，不证明文献不存在相关证据；既有有效 accepted 图继续合并，完整 coverage 与原 novelty 机制决定后续动作，缺口保持开放。

Supplement 可由设计、原子、关系或 coverage 的缺口触发。triage、identity、proxy 不能关闭科学缺口；evidence 必须经过全文、解析、原子及关系复核。缺口区分 provider 不可用、无种子、无相关候选、全文不全、计划错误和带缺口接受。查询、放宽、引用扩展及重试都有上限。

补证按历史累计 accepted (atom_id, relation) pair 的严格新增计算进展。连续两次无净新增后停止该补证路线，交由设计评审处理 open questions；重复解析、gap 顺序或 hash 变化不算进展。材料足够、继续搜索收益低和预算耗尽是不同状态。

Graph merge 只保留当前 query plan 仍包含的历史 accepted relation，不复活 invalidated Evidence。完整 accepted Gate 仍要求 active Evidence；缺失 active 关系有历史失效记录时只能进入 accepted_with_open_questions，并显式列出限制。完成检查必须绑定当前证据图，同图多次检查按 StateRef 提交序号选择最新记录。

假设、方法、设计和分析计划接受联合评审。每个争议最多三组 Reviewer→回应/修订，之后最多一次 proposal_adjudicate；真实 round 和预算绑定，不因改写文本、receipt 或产物 hash 重置。accept_limited 只开放带限制的探索设计，不生成 Evidence 或科学有效结论。

重开须有新 active 来源/关系事实，或晚于上次裁决且绑定受影响评审的显式人工修订请求。事实按原文 hash、位置和关系去重；第二、三轮沿用同一来源证明和连续 predecessor，移除旧事实不清空已用预算。权限、来源、预算和状态错误不能由裁决覆盖。

P24-X25 的实验设计 v7 与联动修订 v3 使用完整 JSON 分片。初始设计依次冻结共同骨架、分析与测量、Subject 协议和材料清单，再生成材料批次、执行清单和步骤批次。共享指标、重复次数、条件及稳定 ID 必须一致；程序按冻结清单检查完整覆盖、重复及依赖，确定性组装后执行原完整契约检查，不再调用模型重写整份对象。联动修订先声明变更字段，按假设、方法、实验依赖顺序处理，未涉及字段保留。片段结构通过不替代独立整体科学评审。

复合结果保存每次真实调用的回执、usage 和组装来源，不合成虚构模型回执。审计从原输入及保存的响应重新执行组装，再核对最终制品；截断只作为已计费的恢复尝试，不能作为合法 JSON 输入。旧实验 v6 和修订 v2 保持原单调用语义。

### 通用反馈契约（P24-X26/X27，实施中）

X27 的实验设计 v10、联动修订 v6 使用 proposal-parts/v4 与 proposal-part-contract/v2。版本化内部契约集中声明字段表示、归属和固定阶段依赖；实验片段、修订清单、假设及方法补丁均在首次校验时使用完整消费者规则。代码重建假设与方法的身份和引用，所有实验片段绑定同一份当前上游材料，即使骨架正文相同，上游变化也会使受影响部分失效。旧 v9/v5 保留 proposal-parts/v3：其局部契约只覆盖六类实验片段，联动补丁仍按原规则在最终消费者处检查，审计不会套用新语义。科学关联仍由完整消费者与独立 Reviewer 检查。

proposal-local-draft/v1 逐真实响应保存完整候选、结构状态、来源回执、依赖哈希和字段诊断。错误历史绑定原请求；已接受部分因依赖变化显式失效。整体实验或联动装配冲突能够定位时只重开负责部分，按诊断路径限制修改；无法定位或涉及科学修订时返回原修订流程。成功的二分批次复用，每片三次及组合十二次额外调用不会因重开、二分或重启清零。旧版本仍按原提示、原诊断和原调用顺序回放。

新 Policy 选择从显式已打开的 campaign writer 捕获不可变 effective-budget/v1：保留完整账本证据和授权来源，模型只读取预算摘要。有效额度取 task 与 campaign 真实余量共同允许的值，包含丢弃后缀、旁路、失败与未知费用。历史审计只读当时快照。承诺、补证和预检消费该依据；新版采集启动及恢复先检查完整剩余请求、费用估计、调用与 token 限额和分析审查预留，不足时在新增 Subject 前暂停，逐请求硬检查仍保留。

`policy_evidence_need` 由 Policy 决策派生研究请求，控制批次必须同时持久化请求、唯一节点绑定和计划；返回必须与终止执行成对派生。独立插入、改写预算/目标、替换绑定以及遗漏或提前返回均由状态审计拒绝。`result_action_intent` 将结果后的目的绑定到实际扩展或联动修订，最终整体 Reviewer 看到同一结果、目的和完成条件。语义预算沿用 `CampaignLedger`，不创建第二套账本或调度器。

历史实验设计 v8、联动修订 v4 和联合审查 v2 延续完整分片与逐回执审计。Subject 协议 v2 显式声明输出字段和每个条件使用的 agent 子集；条件标识在骨架阶段按最终消费者规则检查，冻结定义由代码装配。采集、覆盖检查与执行预检共享观察网格和首轮请求去重规则。

`experiment_commitment/v1` 绑定 Policy 的 StateRef、候选、方法与原决定：记录关键不确定性、探索或完整实验理由、采集调用与费用封顶、后续分析审查预留，以及继续、升级、修订和搁置条件。结构修复与重启沿用原承诺。原 campaign 对真实、失败、未知调用累计记账，新的科学范围需要新的 Policy 决定；模型不能扩大总授权。

`result-action-intent/v1` 保存结果后的具体目标、理由和完成条件；扩展实验消费原结果、原设计及新承诺。方向反馈引用独立结果 Review 与冻结实验条件，区分有边界的科学结果、证据不足、预计收益低及工程或预算停止。新版方向切换只退役当前计划投影，历史执行与原始材料保持可读。

纯计算预检报告观察数、唯一请求数、同卡保存响应数、新调用数、估算费用与分析能力缺口，并进入 Policy、联合 Reviewer、状态与导出。调用数量由冻结网格决定，未来对话 token 和费用仍是估算，实际账本预留是发送边界。能力缺口不得通过改变科学问题来隐藏。

P24-X28 的实验设计 v11、联动修订 v7 使用 proposal-parts/v5 与 proposal-part-contract/v3。共享科学定义只由负责片段生成：分析部分引用指标并生成输入、聚合及解释，分析单位与指标定义由骨架装配。首次检查、完整装配和回放使用同一规则。可解析的无效候选采用绑定基线、依赖与明确许可字段的替换；完整原候选、错误历史、真实响应和代码派生结果分别保存，审计重建派生候选。科学定义、范围及投入改变仍须原科学修订和 Policy 决策；无法解析的输出按完整所属片段恢复，不拼接截断 JSON。旧版本保持原请求和验证语义。
生成阶段的科学拒绝保存 proposal-scientific-escalation/v1：分别标明模型明确拒绝、片段诊断和整体装配诊断，绑定真实响应、完整未验证候选及装配来源。失败调用照常计费，不能伪造成功或合并回执。原科学修订消费者读取冻结的 proposal-scientific-source-view/v1；初始设计回到真实上游方法，联动修订回到当前独立 Review 验证的完整材料及其真实生产者，不能用生产者的旧输入替代当前科学对象。 扩展失败没有新的实验或争议账本时，先由 Policy 选择当前完整设计的独立复审；复审实际读取结果、扩展意图和失败候选。旧设计再次接受不代表扩展完成，也不签发新实验执行卡；拒绝时才消费这次真实 Review 的账本进行联动修订。当前实验由其独立 Review 或结果执行卡证明，方法来源可以来自已退休的联动生产节点，不能因此复活该节点或套用其更早实验。新消费者的策略身份贯穿 Policy 材料、参数化目录和实际节点绑定，旧无策略后缀的人类修订保持原语义。 新消费者补证的 revision_supplement_returns 记录真实执行来源、新增关系、仍缺项及结束原因；coverage 不直接关闭科学请求。补证后新完整设计实际通过或拒绝整体 Review，才记录 research-revision-outcome/v3 交接并走真实后续；无结果的有界结束返回原消费者，不刷新查询次数，也不解释为证据充分。 真实空结果与 provider 不可用按原始搜索回执分别判断；补证后的新设计 Review 保留原结果、分析、执行卡和原失败节点的投入意图。三轮全部真实空结果或同一查询各索引三次 provider 不可用可返回；候选产生后全部筛除等复杂组合仍可能有界暂停，不能推断为科学负结果。


工程修复续接使用 checkpoint_continuation/v4：独立后继复制完整历史，显式替代旧未完成操作并记录其科学选择来源。旧操作不冒称成功；新 invocation 继承原选择和投入承诺，通过正式来源绑定复用兼容草稿。未绑定开发策略的历史操作中，单片三次、复合额外十二次及已耗尽 helper 随稳定修复谱系累计；campaign 锁内的追加归属记录确保只有最新后继可以继续，目录、提示或版本变化不刷新额度。无法证明兼容时保留阻塞。P24-X33 增加 checkpoint-continuation/v6：显式开发策略下，已到 design_ready、没有 Subject 和未决操作、仍等待放行的运行可正式升级源码。必须声明并验证改动不使受审设计失效；保留完整历史、执行卡、审查及 campaign 归属，只更新来源与 Skill 清单，不创建替代科学调用，后继仍暂停。后续科学修订可以在未放行时经原修订路由执行，采集仍受当前执行卡的放行检查。 同一目录和串行后继都核验外部 campaign 中的完整归属记录；普通稳定阶段 restore 不能从已转移的旧头或修复谱系前缀另起分支刷新额度。

P24-X32 的显式 research-work-policy/v1（budget_and_progress）选择实验设计 v14、联动修订 v10、parts/v8 与整体 Review v4。新建运行在配置中选择，既有运行通过正式 repair preview/apply 保存 checkpoint-continuation/v5；不会更改旧请求或计数的含义。新 draft/v5、composition/v5、repair-seed/v3 与 review-dossier/v2 保存策略和实际工作进展。来源、原子步骤或核验义务决定工作身份，分包边界不决定身份。原材料、通过覆盖的来源、必要原文和具体跨来源核验是进展依据；措辞、hash 或问题数量变化不能单独解除同一失败义务。最终 Review 回执仍来自真实最终调用。上下文恢复使用 context-manager/v6 和 management/v5 记录同样的工作证据，保留原时间和资源授权。新 Review 的来源目录按完整字段或对象保存，避免将对象引用拆成大量独立元数据字段。实际阅读记录产生后，覆盖审查再次使用真实请求构造器分批；review-dossier/v2 保存独立 coverage_batches，并逐源核对阅读、覆盖和调用次序。已通过覆盖的声明包沿用原证明，其余未读来源可重新分包；不能用新批次夹带已失败且没有新修复依据的工作。完整状态导出显示 work_admission 中的模型、token、执行、网络和 helper 限额及历史占用；这些报告不扩大授权。依赖响应的已知 schema_version 标签可进行确定性格式转换；修复种子记录原始草稿、请求、响应、实际调用及转换结果。旧草稿继续保留原无效状态和计数，转换后的声明仍必须经过独立覆盖审查。未知字段、错误版本或引用不在转换范围内。此项仍在工程验收，真实 run18 完成情况单独记录。

P24-X29 的实验设计 v12、联动修订 v8 使用 proposal-parts/v6、proposal-part-contract/v4 和 proposal-composition/v3。完整权威材料、来源目录、经审查的步骤任务视图及发送编码分别绑定原输入和 hash。目标、假设、方法、投入承诺、全局科学约束和执行目录完整保留；其他材料按完整字段或稳定对象登记，不按题目、名称或长度推断删减。未知职责默认全局必需。Proposer 声明来源的适用步骤及显式依赖，独立 scientific_reviewer 对照同包原文审查覆盖；只有全部通过后，代码才能生成全局材料与依赖闭包构成的步骤输入。

未绑定开发策略的 parts/v6 依赖声明沿用 execution 的三次实际生成额度，每次声明和覆盖审查都消耗原复合操作的十二次额外调用额度；非法输出、截断和恢复不重置。角色、用途、计数 owner、原始请求、派生视图和真实回执写入 draft/v3 与 composition/v3，回放逐角色核验。容量探针与发送共用纯请求构造器；完整来源、单步或有界分包不能准入时保存阻塞。context-manager/v5 让容量预检、Policy 菜单和执行消费同一准入结果，已知不可行的摘要不进入菜单；没有可执行动作时不调用 Policy。历史 Skill、请求和 context-manager/v4 仍按原版本回放。

P24-X30 的 proposal.design.review v3 冻结完整设计、证据、反证、目标、研究反馈、历史异议和执行预检，建立字段／对象级来源目录。scientific_reviewer 分批读取完整原文，生成带来源的发现、限制、反证、未决问题及跨批核验要求；另一调用独立核对阅读记录的覆盖。阅读和覆盖记录不签发局部科学通过。显式引用、共享定义和 Reviewer 提出的关系形成跨批核验，需要时回读准确原文。最终同一角色根据完整阅读档案、全局科学定义、核验结果及必要原文进行一次真实整体裁决；此前每条发现必须保留为问题，或给出可追溯的处理理由。

未读材料、遗漏异议、未完成核验、未解决冲突和最终请求超限均不能 accepted。版本化 proposal-review-dossier/v1 保存多调用来源，最终 reviewer_receipt 仅指向实际最终调用；单请求 Review 旧版语义不变。每个稳定工作单元最多三次，整个审查最多初始一次加十二次额外调用；格式修复、截断、原文回读和重启均累计。首轮准入检查确定可知的全部读取、覆盖、关系核验及最终裁决下界，动态输出仍须再次检查。工程测试证明覆盖、追溯和拒绝边界，不能证明分批协议与单次全文科学审查等效。

P24-X31 的完整审计与可信本机前缀缓存共用逐事件验证内核。缓存只在成功审计后原子生成，并绑定最终运行目录、前缀 StateRef、实际源码、validator/codec 身份、审计算法、前缀状态和全部读取依赖。命中后仍核验前缀事件、历史对象、外置 blob、投影 sequence 及 checkpoint 的完整性，仅复用未变前缀的业务计算结论；尾部执行全部业务 validators，使用对应历史版本视图。缓存目录独立于 run，来源可信是显式本机前提，run 内通过报告不作为凭据。缺失、版本不符或未指定缓存时执行完整审计；已绑定历史损坏时报完整性错误。repair 在同进程复用已验证结果，发布最终目录后才写跨进程缓存。

## 检索与上下文

本地 SQLite 索引保存切块、FTS5、关系映射和向量缓存，按 changed_keys 增量更新。向量按编码器身份、维数和文本 hash 复用；相同 StateRef 不重复读取正文。历史检索使用临时索引，显式重建原子替换当前索引。完整审计及部分元数据扫描仍随历史增长。

研究聊天的 context capsule v4 固定实际 messages、角色、StateRef、ObjectRef、字段、片段位置与文本 hash，以及选中/省略内容；审计和响应复用不依赖检索索引。必需正文、限定和反证不能因预算不足被静默省略。

输入上界为 min(request_input_token_bound, model_context_window - output_reserve - safety_margin)，包含 system 和封装；目前采用保守 UTF-8 字节估计而非真实 tokenizer。context_batch_target 是可变列表目标，不是完整请求上限，且不超过输入预算的四分之一。

context-manager/v3 在原 context_plans/schema v3 内优先拆分支持的结构化列表，再续批或修正。批次绑定原目标、来源、父操作、实现和完整工作项；单项只超批次目标可执行，完整请求超硬上限则阻塞。原子、声明、原子评审和关系评审的全部成功批次由原 Skill 统一归约，并与科学提交一同消费；缺项、重复、错源和额度错误不能释放父任务。

P24-X38 的 context-manager/v7 沿用 v3 的分区、批次目标和输出容量规则。新 statement-extract v6、relation-review v5 的列表计划可选择此版本；原 v4–v6 输入摘要管理路径不变。v7 从父请求 snapshot 继承 wire_encoding，完整解码后科学字段相等。仅当合法动作唯一且为 context.split 或 context.continue_batch、没有待消费 Policy 请求/目录时，Kernel 记录 unique-context-list-action/v1 自动事务。异常和其他选择沿原 Policy 路径处理，每步仍经过控制、预算和来源检查；旧 Skill、计划、已准备请求与响应保持原版本。

完整状态报告的 _ReportBudget 只在一次计算内绑定同一个 view 对象，复用模型用量、Subject 用量、费用和总用量，供余额与准入报告消费。相同 StateRef 的预览对象也不能共享；返回值独立复制。未跨状态缓存，未省略底层校验或报告字段。

服务商明确截断后使用有界完整重生成，不拼接半截 JSON：单项原操作最多三次 context.output_compact，拆分子项使用 context.list_compact。原响应与费用保留，非法输出修正必须保留已接受条目和反馈；它们过大时明确阻塞。

摘要只作用于允许的长描述字段，保护字段保持原文。摘要按句/段边界切分，生成和独立覆盖检查同时受预算限制；连续三次拒绝可选择 retain_source 保留原文。跨操作复用要求来源 hash、位置、额度、实现和模型配置一致且原摘要已获独立通过。摘要检查不是任意语义完整性的证明；假设、方法和设计须整体综合、整体联合评审，跨批冲突不能靠局部通过消除。

Policy 只选择提示中所选 Skill 的 material_id。完整 fixed view 在 prepared 事务写入 policy_catalogues；模型仅见目录 ID 和必要说明，atom.focus 额外显示不可当作 ID 的 compatibility_group。超限目录分页，选择只核对当页，所有导航响应最终原子消费。非法 ID 不自动映射内部 gap/parsed 引用；相同计划、材料和合法动作下三次失败进入 policy_output_stagnation。

X28 新请求将权威材料、任务视图和发送表示分开：上下文 capsule/v5 在紧凑 UTF-8 与无损引用编码间选择字节较小的合法表示，容量、发送和审计读取同一冻结消息。存储 canonical_bytes 与历史对象 hash 不变。必需材料和反证不能为了容纳请求而删除。context-manager/v4 在付费摘要前检查父请求可行性，分别保存提取与覆盖审查子步；覆盖失败复用有效提取，语义遗漏才重做。覆盖审查用稳定句段身份，代码核对来源和位置，模型判断信息遗漏。请求总传输时限沿用冻结 transport 超时；helper 活动时限为原三轮可用调用时限之和，暂停等待不计入，未知耗时不能记成零。新版 provider delivery/v3 保存实际传输耗时用于恢复与审计。

## 设计、采集与分析

实验设计为 edara.experiment-plan/v1。Policy 显式选择 exploratory 或 complete，并绑定 scope_reason、scope_state_ref_sha256 和 Policy view hash。探索设计说明有限问题、成功标准和升级条件；完整设计覆盖变量、对照、重复/采样、分析、停止规则和执行前提。范围绑定贯穿执行卡、采集、评审与研究循环。

P24-X14 的分析计划 v2 由模型提出指标、分析单位、比较、缺失处理、结构化参数和验证输入。权威 expected 由 harness 固定参考实现生成，模型和代码 Reviewer 看不到它；known_cases 只作诊断。oracle 在 Subject 采集前核对完整定义，不能仅凭 mean 字段判断支持。目前固定 registry 为 mean-judgment-v1；未支持的科学计划保存为能力缺口，不能为了适配 oracle 改成均值演示。 显式开发策略另选择分析生成 Skill v3，保存按角色和工作职责生成的进展绑定。准入核对所有已实际发送的同类请求；重启、修订节点或格式包装不能刷新相同失败义务。验证输入、结构化统计参数、采集响应和独立重算反馈决定是否出现新工作，措辞及放宽容差不算进展。独立生成只在同一采集与分析计划下读取最近失败核验的反馈。v3 将格式修复绑定到实际诊断中的字段、空代码、语法等结构义务；解决不同义务可继续，同一来源上已经失败的相同修复则暂停。外层输出反馈不再对显式 v3 套用三次停止线；历史 v1、v2 请求及其计数保持原语义。

Subject 计划冻结题目、条件、重复、参与者、顺序和轮次。independent、synchronous、sequential 分别保持独立、固定上一轮和顺序更新语义；首轮共享须显式引用，相同输入不自动共享。采集保存正文、覆盖和状态，不代替正式统计分析。

主实现与独立实现分别通过代码检查、固定参考案例，再分析真实 collection。独立实现不读主代码、结果或权威答案，通用研究记忆也不能越过隔离。比较覆盖主要指标、比较量与不确定性，使用冻结容差；不一致需定位或修订，不能平均或择优，空值一致不算通过。

执行入口固定为 analyze.py --input manifest.json --output result.json。Docker 镜像按 digest 冻结，断网、只读输入、独立输出、有限 CPU/内存/PID/超时；不开放自由 shell 或运行时安装。操作身份、退出码、stdout/stderr 和结果留档。补充参考能力后，优先从兼容检查点继续，并重新通过受影响的设计和采集准入。

## 修订、结果与论文

research_request 通过原任务控制生成现有检索/Evidence Skill；子任务返回材料或失败状态，不自动关闭缺口或重跑父研究。research_impact 根据真实输入集合与计划依赖计算受影响后缀，不声称能自动证明任意科学关联。

仅分析计划变化且假设、方法和采集设计不变时，可复用原拒绝记录绑定的完整采集；分析、复算及结果评审重做，论文披露采集后的分析修订。其他实验变化按依赖重新采集，纯写作修改只重做写作后缀。

独立 Review 分开 scientifically_valid 和 positive/negative/inconclusive。有效结果由 Policy 选择补证、诊断实验、研究修订、论文、关闭/切换方向或结束报告；论文不是强制终点。research-cycle/v1 绑定父结果、目标和完成条件并与 turn 原子提交，不能重复消费同一结果。

prepare_paper 需通过 paper_ready：无未解决阻塞，结束条件明确，限制及所有科学材料可追溯。论文 claim 绑定段落、execution、quantity、unit 和值/范围，代码验证结构及引用，独立 Reviewer 检查自然语言结论。接受后由显式 Tectonic 编译，交付 tex、BibTeX、claim-evidence 和 PDF；编译成功不证明科学有效。propose_finish 与 finish_exploration 保持不同的科学/任务完成含义。

## 调用、费用与失败

调用沿 prepared→dispatched→原始响应保存→received→committed 记录。保存响应按请求和答案 hash 复用；dispatched 无完整响应仍为未知。P24-X18 对确认未发送的可恢复连接故障沿原请求、预留和持久窗口自动等待，窗口最多 600 秒；重启不重置窗口。完整 HTTP 状态不代表正文完整，错误字节和实际费用仍保存。

P24-X18 的恢复策略 v2 在明确授权内自动替代符合条件的未知研究调用：保持同一输入，最多两次，延迟 5、30 秒；v1 保留显式恢复语义。每次均核对有效授权、调用种类、原请求、替代链和剩余预算；拒绝不产生替代或新预留。替代调用沿原 journal 独立计费，保留旧不确定预留；Subject 未知调用不进入自动替代或重采样。科学拒绝、非法答案和确定性故障不能伪装成连接故障。原请求及 capsule 保留原 StateRef；仅对已核验授权、前驱和相同请求的替代，使用当前 StateRef 的临时投影校验当前分区、路由及材料约束，不修改保存的请求或跳过科学准入。

USD campaign v2 汇总研究、Jev、Reviewer 与 Subject，局部 scope 上限包含于总额。供应商价格/返回别名可显式追加并保留旧账本与变更 hash，不能改变旧费率、权限或总额。旧账本按原契约读取，恢复不重置费用。

未纳入显式开发策略的模型输出错误按操作、实现与规范化输入版本计数，连续三次后停止同一操作；服务商截断进入上下文管理，存储/程序错误不伪装成模型纠错。工程异常在可提交时保存 engineering_failure 与诊断；状态已不可写时不声称暂停成功。科学拒绝通过补证、研究或方法修订处理。

P24-X34 将容量能力与累计计费分开：`model_capacity` v2 绑定每个端点的上下文、输出、计量说明与能力依据；有效授权 v3 只前瞻性改变新调用准入。研究生成与独立 Reviewer 共用扩容规则，实际请求仍写入调用日志，工作进展中的扩容动作须绑定当前容量授权。`llm-budget-policy/v4` 保留全部 attempts 和金额预留，调用／token 上限为空值并继续统计；`effective-budget/v2` 将该含义传递给 Policy 与执行准入。旧 schema 保持原语义，科学接受仍来自原独立审查。

USD 策略变更使用绑定原 campaign、原回执 hash 的单向 `campaign-quota-amendment/v1`；价格、既有失败与金额不可重写。完整审计复用同一个验证内核。固定 StateReadView 的轻量 continuation 解析缓存仅减少重复查询，完整性扫描仍读取和核对历史对象与外置 blob。

## 稳定检查点与跨版本恢复

| 检查点 | 生产 Skill |
|---|---|
| parsed | literature.pdf.parse |
| atoms_reviewed | literature.atom.review |
| statements_extracted | evidence.statement.extract，完整提取 |
| relation_graph_built | evidence.graph.build，完整关系图 |
| evidence_ready | proposal.evidence.bind |
| design_ready | proposal.execution_card.compile |
| data_collected | experiment.subject_api.run，collection 完整 |

检查点绑定生产执行的准确提交，要求 completed 执行、verified 节点、无未完成决策或在途调用；完整的阴性原子评审允许保留 failed 节点和 revision_required，不改成接受。它不同于数据库内部加速 checkpoint，索引只是派生记录。

两个证据中间点使用 stage-checkpoint/v2，旧五阶段仍使用 v1，旧描述符和 checkpoint ID 不变。中间点的兼容影响仍按 evidence_ready 检查，包括前缀中的失败和较早循环；名称不代表证据足够，也不放行设计或采集。可从满足同样条件的旧提交只读推导，不能把任意 quiet 事件登记为检查点。

stage_checkpoints.py 的影响声明逐文件绑定前后 hash、最早失效阶段及理由。兼容性检查整个前缀的最远已执行阶段，包括较早研究循环；后续已作废成果不能复活。未知已发送 Subject 阻止续接，源写锁排除仍活动的进程。

恢复把准确事件前缀及可达 CAS 复制到独立目录，以当前 codecs 和所有领域 validators 完整重放、重建投影，再追加 checkpoint_continuations 与 paused 事务。run_id 和原 StateRef 保持不变，新 branch_id 区分执行与 campaign scope；历史视图读取当时源码，当前视图读取最近续接绑定。祖先回执不重复计费，后续请求单独预留。

P24-X22 的 checkpoint-preview/v3 冻结完整 new_skill_specs 并展示 skill_changes；checkpoint-continuation/v3 将 skill_specs 与同一记录中的源码、配置检查点和 branch_id 绑定。预览与运行共用 pack 装配，不初始化外部运行资源。resume 精确核对当前有效清单；新分支准备调用时也核对保存的规格。历史 v1/v2 及其旧调用仍按原规则回放，原 task root 不改写，历史审计不使用当前构造器重算旧规格。

恢复完成标记发布前禁止 resume，发布后仍需显式继续。配置、存储、对象和 Skill 契约须兼容；P24-X18 可在独立 continuation 追加恢复授权，绑定来源分支与状态，不改写祖先冻结 config。真实后继沿用共享 campaign，不支持独立 model-budget 账本续接或任意 Schema 迁移。持久 pause 请求按 ID 在现有发送/调度边界确认，当前响应先保存。

## 设计讨论边界（P24-X19）

稳定 design_ready 检查点记录已完成阶段；resume --until design_ready 另行持久记录调度边界。当前通过评审的执行卡就绪后，边界在 Subject 发送前阻止后续调度并暂停；已有设计卡时也不能先发采集请求再补暂停。状态展示执行卡、StateRef 与 oracle 能力诊断，能力缺口继续保留，不自动缩改研究设计。

stage release 必须绑定当前执行卡 hash 与提交授权时的准确 StateRef，并留下独立授权记录；该 StateRef 是当前 run 状态，不是执行卡生产时的 StateRef。卡或状态不匹配时拒绝；普通 resume 不解除边界，卡修订后旧 release 不生效。释放只允许进入原有采集准入检查，不绕过 oracle、预算或其他科学约束。

检查点续接保留设计停止条件。仅当源分支有当前有效 release，且保留的执行卡、生产执行、生产 StateRef 与依赖仍为同一有效设计，并通过当前 oracle 支持检查时，才继承该放行；否则清除旧放行，记录原因，等待当前设计重新放行。无论是否继承 release，子分支始终从 paused 开始，restore 不自动采集。

完整重放以保存的 oracle 支持报告及准确执行卡、生产 StateRef 验证已发生采集的历史授权；新提交、当前状态和新 Subject 发送仍重新检查当前 oracle 支持。当前不支持时，后继只继承停止条件并保留旧数据，不授予新采集权限。这是操作授权的历史验证，不改变科学 Review/Gate 历史，也不自动接受旧科学结论。

## 主线契约

| 制品 | 当前唯一主线格式 |
| --- | --- |
| Runtime 配置 | edara.api-research-config/v2；v1 按原冻结契约读取 |
| 被测端口目录 | edara.subject-api-catalog/v1，每个端口含 subject-api-runtime/v1 |
| Proposal Evidence | edara.proposal-evidence-view/v4 |
| 实验计划、执行卡 | `edara.experiment-plan/v1`、`edara.minimum-experiment-plan/v1` 和 `edara.minimum-experiment-plan/v2`（历史兼容）、`edara.diagnostic-execution-card/v2` |
| API 计划、请求、响应、集合 | edara.subject-api-experiment/v1、subject-request/v1、subject-response/v1、subject-collection/v1 |
| 分析计划 | edara.api-analysis-plan/v2；v1 按原冻结契约读取 |
| 分析执行链 | edara.api-analysis-{implementation,code-review,input,execution,result,verification,review}/v1 |
| 论文链 | edara.paper-{materials,manuscript,review,export}/v1 |
| 完整研究完成记录 | edara.api-research-completion/v1 |
| 导出 | edara.api-research-export/v1 |
| W06 Proposal 评审制品 | edara.proposal-issue-ledger/v2、edara.proposal-review-budget/v2、edara.proposal-adjudication/v2 |

Dependency recheck v1 keeps the whole original packet in the Reviewer input and binds the actual earlier coverage draft and declaration. Admission tracks changed semantic bindings and still-unresolved source duties; unchanged covered neighbors do not block a necessary recheck. Reordering lists is not progress, and an unrelated correction cannot hide an unchanged failed duty. The recheck must still inspect every source and return full coverage.

Probability shift concentration uses the finite JSON decimal values for inclusive band membership and signed cancellation. No empirical epsilon is inferred; exact zero denominators produce an explicit undefined value. The independent numeric reference uses separate expressions and does not call primary statistical helpers.

Explicit `utf8-structured/v1` preserves complete JSON through homogeneous row tables, exact repeated strings and exact phrase concatenation. Native capsules record the selected wire algorithm; decoding reconstructs the original JSON and validates canonical encoding. The smallest complete representation is selected, and source coverage, SHA bindings, roles, tokenizer and token authorization remain unchanged. Work identity and progress do not depend on wire encoding.

The explicit structured wire policy stops optional retrieval enrichment once the complete mandatory request reaches the optional target. It retains the full scientific query and all required source fragments, records omitted optional fragments, and leaves historical wire behavior unchanged.

显式 `utf8-readable-first/v1` 先核算完整普通 JSON；能够容纳时保存 `utf8-json/v1` 消息，否则使用原有 `utf8-structured/v1` 无损表示。实际消息、必需来源和容量核算保持一致，旧策略按其原语义回放。`context-readability-remedy/v1` 仅用于正式修复种子中已截断的结构化依赖审查，绑定原草稿、请求、上下文和真实调用。该动作必须发送完整直接 JSON，并逐项核对原科学输入和审查指令未变。工作身份及材料绑定不变；表示修复本身不算科学进展，同一动作再次无进展即暂停。


## 完整输入与持续科学修订（P24-X35）

显式 `research-work-policy/v2` 选择 `full_first`。步骤生成首先携带完整来源与全部科学材料，按四步、两步、一步检查容量；单步仍无法容纳时才使用已有的独立覆盖依赖投影。完整输入请求没有依赖声明或覆盖证明占位符，草稿绑定完整来源目录及选择原因。初次生成和关联修订使用同一装配入口，正式 repair 保留已成功的片段、原失败和真实回执。

整体 Review 先核算完整原文请求；可容纳时直接由独立 Reviewer 返回 `issues`、覆盖记录及历史异议处置。超限时使用已有分批整体审查。审查档案记录实际路径，直接审查没有中间阅读记录。历史依赖异议带原回执、原来源、旧绑定、已审绑定及其差异进入最终判断；工程代码不消除科学意见。最终回执始终指向真实最终调用。

新策略的科学轮次持续计数，不使用三轮停止或第三轮有限通过。相同科学材料和义务上的重复动作从菜单移除，执行前再检查；被跳过的动作保存来源和未执行记录，并回到 Policy。其他方法、实验和同课题假设修订沿用现有消费者。无可执行动作时直接暂停。容量、格式、来源和程序故障仍走工程恢复；累计费用、网络及未知请求保护保持原约束。旧策略、请求、草稿与审查按各自契约重放。

Engineering repair 的 model recovery grant v2 以版本化 handoff 引用已保留的原授权；验证器从提交前视图核对有效作用域、原策略和 ObjectRef，原 blob 仍纳入完整性检查。旧 grant 与 inline snapshot 保持原回放语义；新记录不递归复制既有授权正文。

审计的字节缓存和依赖清单分开控制：大对象可不驻留内存，但其 ObjectRef 不从证明中删除。前缀副本仅接收同一进程对精确 StateRef 完成的业务证明；读取端继续检查全部内容、事件、terminal 与 StateRef，尾部执行全部验证器，重建投影后再核验。最终目录发布后保留源目录可信缓存，同时发布目标目录缓存。


## P24-X36: joint review consumption

A versioned consumer binding is selected at the consumption snapshot, independently of the frozen Reviewer request. Joint findings retain their original ledger and evidence identities; new consumers route explicit evidence needs rather than guessing a single atom or relation. Evidence requests carry their original materials through query, reading and independent review. Development requests use the shared monetary budget and source-bound progress. Probability analysis and explicit collection schedules remain scientific-plan bindings; historical mean and collection contracts retain their replay semantics.

`proposal-evidence-routing/v2` 在消费事件的固定状态视图生效；`engineering-repair/v4` 保留待消费 Review 的原 invocation、Skill、调用和容量引用。它不生成设计 seed，也不允许在消费前准备新调用。旧 Reviewer 请求不注入新增能力；之后的设计修订通过 `design-authoring-capabilities/v1` 得到明确能力说明。

`policy-evidence-need/v2` 将完整意见账本、关注意见、引用来源和设计材料绑定在请求中。查询、阅读与关系审查共用这一原文上下文，执行审计重新核对实际消息。返回保留未通过候选、限定和反证；补证返回不关闭意见。进展比较使用来源身份、原文位置和关系判断，不使用调用回执、查询措辞或对象 hash 的变化。共享 campaign 预留继续限制累计金额，开发请求不再叠加三次查询或单请求费用上限。

下游通过所选节点的依赖链读取同一请求，不能仅检查查询入口的直接 hash。Jev payload 同样绑定完整原文上下文并按实际 payload 核算容量；原文上下文连同单段无法容纳时，记录 `complete_source` 路径、原因及来源，保留全部原文供后续阅读，不发送超限选段请求。旧选段协议的请求字节与审计语义保持不变。Proposer 和 Reviewer 明确区分待实验检验的假设与实验实施所缺的必要前提。

`probability-item-paired-v1` 只解释明确登记的概率运算，不解释任意公式。计划逐项冻结总体标签、条件内聚合、损失参数、配对、缺失规则、区间重采样及敏感性分析。原始字段为 `model_content.probability`；独立 Decimal 参考生成验证用例，未知或未定义的量不能假造为零。原 mean 注册表保持原语义。

`subject-api-experiment/v3` 为各条件列出重复次数和顺序 turn。每个 turn 绑定角色、实际指令、可见响应、依赖调用记录、请求参数、逐重复采样 seed 及显式共享关系。预检和采集共用请求枚举，审计重建消息与参数；共享请求必须具有相同实际输入和参数。题目生成随机数与供应商采样 seed 分开。科学参数和采集规模由 Proposer 提出并由 Reviewer 审查。

## 原目录恢复与消费来源（P24-X37）

恢复读取当前 SQLite 投影及所需内容，不重放全部历史。源代码与 Skill 变动追加紧凑的实现来源记录，固定视图中的来源和新工作契约据此解析；保存的 prepared invocation、请求与原始响应保持不变。消费者修复可继续原任务，提交仍校验保存的输入、权限和科学制品。模型响应的保存与费用结算是两个断点，恢复必须先核对原 reservation 并幂等结算，再提交消费；未知发送不得当作未发送重试。

显式历史审计仍验证完整事件链。显式 checkpoint/repair 交接以对象引用传递授权，截断前缀外的必要对象单独保留，不把历史正文再次嵌套进新授权。普通恢复不产生这类复制。

原目录恢复将已安装 Skill 与任务授权分开：registry 只暴露原能力及权限上限内的实现。Review 的 review_input_snapshots 在第一次发送前持久化完整科学输入，绑定 prepared invocation 和输入根；普通恢复不重算旧预检。保存请求确定已经发送的批次和调用顺序，剩余部分才做新的容量准入。旧无快照记录按保存的原来源重建并匹配原根，无法还原时停止该消费，不能生成替代科学材料。

证据配对评分采用独立版本 evidence.pair.rank，完整陈述池与每项需求先冻结，再由代码按评分、原词面顺序和陈述哈希选前三。专用暂停评估授权绑定原来源、完整请求和费用预检，结果进入 pair_evaluation_results，不进入正式关系或 Gate。评估沿用同一 ModelCallJournal、传输和账本，且暂停仅对已绑定评估调用开放；普通科研调度仍被禁止。显式额度修订追加于原 run 与 campaign，保留原配置和总预算。评分不替代独立 Reviewer；生产选证须通过冻结的质量及单位有效覆盖效率对照后另行启用。


### Prospective closure and continuation records

`pair_evaluation_closures` is an append-only, source-state-bound termination record. It references the failed full-context ranking evidence and exact unsent calls; it changes the live scientific-work projection without mutating journal phases or costs. Dispatch validators enforce termination even when research later resumes. `work_continuations` and `recovery_extensions` bind concrete next work or a single unresolved predecessor to captured campaign monetary evidence. Existing control/recovery consumers read these prospective extensions; historical views without them retain their original behavior. The native loop and scientific reviewers remain the only research execution and acceptance path.

证据提取沿用 P24-X35 的未执行记录：当前实现和 full_first 策略下，同一来源池、原子集、证据计划及实际缺口需求已有 completed 提取时，补证菜单与输出修复菜单不再提供相同任务，执行入口再次核对并记录来源。仅 gap_id、graph_sha256 或查询耗尽记录变化不产生新任务；来源、计划、原子或实际需求改变仍可进入原流程。历史源码绑定保留原菜单，已保存响应、失败和费用不改写。

P24-X41 extends the existing per-request recovery authorization with `edara.recovery-extension/v2`. Its validator derives the replacement v1 request from the immutable predecessor by changing only `request_options.stream` to true, for a diagnosed exhausted header-timeout chain. The normal replacement journal, retry index, transport, ledger and scientific consumers remain authoritative. Latest-call resolution follows explicit predecessor links so replay through the original operation reaches the new request without re-sending any ancestor. This is an explicit delivery change, not scientific revision, automatic fallback or acceptance.


P24-X41 deadline recovery: `research work-continuation recover --double-response-timeout` appends a v3 authorization for the exact paused, exhausted, latest streaming call. A captured HTTP 200 body TimeoutError with positive bytes and elapsed time at its total deadline (at most 1800 seconds) is required. The next separately identified replacement alone receives twice that deadline, at most 3600 seconds. The grant binds predecessor, interruption, request hash, next retry index and campaign evidence; validators recompute the duration. Request input/output limits, provider options and role defaults stay fixed, and the transport restores its client timeout on success or failure. Partial responses and uncertain charges remain historical evidence, never a successful Review.

### P24-X42: readable whole Review

A `review_handoffs` authorization versions one existing whole Review as
`proposal-review/v6`, without changing the original Skill, independent Reviewer,
scientific inputs or research experiment. The complete pre-send input snapshot is
sent as literal UTF-8 JSON. The generated per-fragment hash catalog remains in a
separate delivery audit; unknown fields and scientific identities are retained.
JSON pointers and short historical-finding aliases map to the exact originals.
This first version deliberately retains original metadata when classification is
uncertain. It removes the redundant generated catalog, not scientific source text.

The Reviewer returns mandatory question assessments, existing-rule issues and
source-grounded historical dispositions. Original goal text obligations are bound
separately. Delivery is not review: no legacy `checked_ids` are synthesized. Missing
assessments, declared unread material, unresolved blocking assessments without
issues, or missing historical dispositions cannot produce acceptance. Validators
check structural completeness and source bindings; they cannot prove semantic
understanding or the truth of a model's assessment.

The original failed calls, raw responses, reservations and charges remain in their
collections. An append-only exact-state grant closes only the named original
Review attempts for prospective scheduling, after saved-response validation or
eligible ended-transfer diagnosis. Historical state projections retain the old
validators and original calls. New scientific consumption independently rebuilds
the dossier from the original saved response and frozen materials.


### P24-X43: provider delivery diagnostics

`evaluation.acceptance_probe.diagnostic_probe` writes the prospective capability
probe v4. It freezes the exact messages, parameters, JSON mode, timeout, input
bound and validator identity, and uses the original campaign ledger with one
actual send. Full and interrupted transport bytes remain auditable. The report
separates HTTP completion, SSE termination, generation finish reason, final
content, usage accounting and task validation. A `[DONE]` marker is not a valid
answer; internal reasoning is never promoted to the task artifact. Only response
model aliases explicitly authorized by the ledger are accepted. Frozen v3 probes
and production response codecs retain their original replay semantics.

A small successful request demonstrates that request's delivery capability only.
A single-obligation diagnostic using complete scientific materials is still not
an independent whole Review. Missing final content, missing generation terminal,
truncation, invalid formal output and scientific rejection remain distinct.

### P24-X44: strict scientific obligations and executable readiness

The opt-in `proposal-review/v7` / dossier v5 entry points in
`proposal_review_readable` require actual assessments for every mandatory core,
goal and evidence question. A mandatory domain cannot be waived as not applicable.
References must resolve to concrete original fields, and cross-material judgments
must cite at least two material roots. Those are necessary structural checks,
not proof that a model has understood the materials. The v6/v4 trial and its
consumed single-send authorization remain unchanged; the strict entry points do
not silently upgrade an old grant or dispatch a new request.

The live `design_ready` boundary additionally requires the exact reviewed card's
recursive dependencies, revision state, oracle and execution preflight. New
boundary v2 records bind a deterministic readiness report and captured original
campaign budget. Validation and replay read the saved budget authority, not the
live ledger. A design or collection blocker yields `design_blocked`, not
`awaiting_release`. A historical technical checkpoint named `design_ready` alone
is not scientific readiness evidence. Historical v1 boundary verification and
already-bound release records retain their original semantics. Live admission
for new Subject requests still blocks pending scientific revisions and new
design/collection defects. Only explicitly identified budget refresh, existing
in-flight deliveries and spent allocation changes can retain an earlier bound
release; the original collection and budget checks still apply.


### P24-X45: close an answerless trial into bounded scientific revision

`review_trial_closure` accepts only a paused, received one-shot Review with a
nonempty reasoning field and missing final content. Its immutable closure binds
the exact prepared invocation, frozen inputs, consumed grant, pending turn,
request, response and a unique active experiment producer. It creates neither a
scientific Review nor a failed execution. The original call remains received;
all bytes, charges and earlier failures remain available. The delivery's embedded
budget attempt is a send-time snapshot, not the current settled campaign charge.

Only the exact closed invocation, turn and call cease blocking pending-work
checks. Permanent validators prohibit executing the closed Review or sending
its request again. The closure requires a matching explicit research revision
through the existing Policy/Proposer priority path; target, producer and revision
instructions cannot be substituted. Previously saved matching planning or safe
pause turns remain consumable by the original loop after an interruption.

This continuation explicitly binds `resume_until=revision_complete`. Once the
matching original revision has produced its outcome and invalidated the stale
Review node, the existing loop pauses before another Policy/whole-Review call.
A fresh whole Review needs a prospective validated handoff contract; the closure
is not authority to reuse the consumed trial or to run an untested replacement.
No new scheduler, research decision, budget increase or Subject authorization is
introduced.
### P24-X46: prospective serial review cycles

`review_cycle_authorization/v1` is separate from the consumed one-shot grant and
its immutable closure. It binds the original campaign, independent Reviewer,
explicit scientific revision, streaming/output/deadline settings and bounded
recovery policy. Without this new authority the X45 handoff still stops. The
original native loop and scientific revision mechanism remain the only scheduler.

Before any paid phase, a versioned `review_cycle_round` freezes the prepared invocation,
full input snapshot, required questions, dependencies, per-phase input envelopes
and the complete price upper bound for two response strategies, each permitting
one eligible transport replacement. Unit defaults are 16,384 output tokens and
900 seconds; independent synthesis uses 32,768 and 1,800 seconds. Every request
is streamed. Exact serialized payload bytes plus framing bound input billing;
no request may exceed its frozen envelope. The synthesis reserves the original
Reviewer input ceiling because its formal predecessor outputs do not yet exist.
These are conservative reservations, not actual settled charges.

`proposal-review/v8` and dossier v6 preserve all original scientific fields and
unknown extensions. Each serial phase answers exactly one mandatory question.
Saved valid phases are read from the original request/response journal on resume.
Only formal assessments, issues, dispositions and citations enter synthesis;
private reasoning remains in the raw diagnostic record. The unique independent
synthesis separately evaluates every question and must retain or explicitly
resolve every stage blocker and historical objection. Local passes never imply
an overall pass. Missing coverage, missing sources or an unresolved blocker
cannot yield acceptance. Exact request reconstruction and receipt replay bind
the final verdict to the actual independent provider output.

A completed reasoning-only response is `final_missing`: one new `low` request
is allowed. Truncation or an invalid formal response instead permits one targeted
correction with the original output limit. Neither path doubles capacity or
loops indefinitely. Empty, unknown/in-flight and scientific rejection remain
distinct. Repeated failure retains the exact stop and all fees; it cannot be
converted to scientific rejection or success. Old requests and dossier versions
continue through their original validators. Cycle authority never permits
Subject collection or release and does not weaken current-card readiness.


### Pending experiment revision escalation (P24-X47)

Revision request/v3 binds one actual failed experiment revision to its unresolved explicit parent. The append-only child targets the active upstream method producer and carries the original obligations plus authenticated scientific failure. Pending parents remain visible to completion gates; only the child is offered to Policy while it is unresolved. After a changed method completes, its downstream experiment inherits the unresolved parent. A method outcome never completes the experiment request. Saved source responses, failures and charges remain unchanged; duplicate escalation and unrelated concurrent requests are rejected. Historical v1/v2 requests retain their original replay. Output-format repair choices retain the same exact parent binding, including feedback owned by the active method child. Downstream ownership follows the repair feedback to its original invocation, so replacement nodes cannot lose the unresolved parent obligation. The existing MethodDesign field limits are supplied to its correction prompt without changing validation or rewriting saved responses.

### Lossless Method document recovery (P24-X48)

`edara.method-design/v1` retains its original 4,096-character mechanism, intervention and baseline fields. `v2` treats these as bounded documents (65,536 characters each); list constraints, evidence bindings and content identities remain unchanged. The default Method Skill stays v2 with the old artifact contract. Only an explicit source-bound recovery selects the document artifact contract for a pending native format-repair invocation. Rebuilt linked methods preserve the original artifact version.

`method_document_recoveries` binds the paused StateRef, Policy-selected invocation, original failed feedback, complete committed final, model identity, original receipt, unchanged scientific prompt/system, and exactly one prepared replacement with no connection attempts. It derives all seven scientific fields from the saved final, never operator text. A new `model-output-reuse/v2` receipt proves zero new calls and the exact resulting Method hash. The unused request stays prepared in history but is permanently excluded from dispatch and pending-science checks; all paid/uncertain charges remain. The grant appends alone, cannot repeat, and replays using its frozen campaign evidence. Structural admission does not discharge experiment revisions or constitute an independent Review.


### P24-X49: lossless UTF-8 wire for new Review rounds

New `review-cycle-round/v2` records bind `request_wire_encoding=utf8-json/v1`. HTTP serialization, phase price envelopes and saved-reservation checks share one encoder. JSON values, full scientific materials, question coverage, model settings and recovery limits are unchanged; only Unicode escape representation differs. Synthesis keeps its original full input ceiling. Version 1 rounds retain ASCII JSON serialization and their original bounds. No old request, receipt, round or scientific judgment is rewritten. The encoding is transport metadata and is never added to the provider JSON body.


### P24-X50: exact cited-answer recovery

A `review-citation-recovery/v1` record can authorize one `cited_low` request only after a complete question answer fails the concrete-field citation check and its original repair is truncated. It binds the unchanged round, prepared invocation, dependencies, both original responses, original formal payload and deterministic valid field paths. Full scientific materials remain in the prompt; only the original formal answer and citation paths are added as recovery feedback, never private reasoning. The same independent Reviewer supplies the new complete answer under the original strict validator. A paused exact-state preview/apply checks the full remaining round plus one new request against all campaign charges. It permits no transport replacement, repeated grant or higher output ceiling. Dossier v7 retains all three actual attempts, both failures, paid receipts and its recovery reference; historical v6 and old request reconstruction remain unchanged. This is delivery repair, not a scientific judgment.

### P24-X51 reasoning-only truncation recovery

A prospective `review_reasoning_recovery/v1` policy binds a paused exact frozen review round, two complete source-phase deliveries with `finish_reason=length`, nonempty reasoning and empty final text, and an earlier valid low-effort delivery by the same Reviewer. Source/dependency hashes, all failed response references and full remaining-round funding are verified before append-only admission. The source phase preserves its old default and repair attempts, then permits one new `reasoning_low` request. In later phases of that same round, the identical diagnosed symptom routes directly from default to `reasoning_low`, instead of an unchanged format repair. Partial final text, ordinary malformed answers and transport failures do not qualify.

This distinct identity keeps the frozen streaming/output/timeout settings and uses low effort with zero transport replacements. A failed low strategy ends that phase chain. Earlier valid stages and original failures remain in dossier v8 alongside any v7 citation grant; audit rebuilds the complete actual attempt sequence and unique independent synthesis from original receipts. Neither the policy nor absence of a final answer supplies a scientific conclusion. Old v6/v7 contracts remain unchanged. Future rounds require their own exact policy; this is not a global provider default.

### P24-X52 formal delivery correction

A prospective `review_formal_recovery/v1` policy admits only a durable, complete JSON answer from the existing same-round `reasoning_low` strategy that fails strict scientific output validation. The correction receives the original formal answer, an explicit JSON Schema, and mechanical field/status diagnostics alongside all frozen scientific materials. It does not normalize references, change scientific status, delete findings, or transfer internal reasoning. The original Reviewer must produce the corrected formal product; all original scientific validators remain authoritative.

Each eligible remaining phase has at most one `formal_repair` request, low effort with the original streamed output/timeout bounds and no transport replacement. Its input envelope adds 65,536 units of explicit feedback capacity capped by the original authorized Reviewer input capacity; actual encoded input is checked without truncation. Full remaining funding includes three original request envelopes and one correction envelope per future phase. Dossier/v9 preserves v6/v7/v8 history, both prior truncations where present, the failed low answer, every receipt and the exact new policy reference. No correction failure can re-enter this policy.

### P24-X53 incomplete staged Review to native revision

`review_round_closure/v1` records an exhausted complete-delivery chain without inventing an execution or whole scientific verdict. Admission requires the original paused round, unchanged recursive dependencies/materials, exact pending turn, every current round call accounted and received, no unrelated unresolved request, zero Subject, and at least one earlier strictly valid independent blocking assessment. A valid whole Review must be reused and cannot be closed.

The closure retains every call/response/usage reference and the validated partial products. Its deterministic instructions copy those products and source bindings into the existing experiment revision request; invalid partial answers remain diagnostic evidence only. Original trial-closure pending-turn exclusion and matching-revision guards are shared. Old calls and Review execution are permanently blocked; after actual revision impact invalidates the old node, the existing cycle authority permits a fresh independently reviewed round. No partial evaluation becomes overall acceptance or rejection, and no old scientific artifact or fee is rewritten.


### P24-X54: empty final answer after staged repair

`research work-continuation review-missing-preview` takes `invocation_id` and `phase`; `review-missing-apply` consumes its exact paused preview. The native reasoning-recovery/v2 policy admits only a durable truncated or format-invalid default followed by a complete `final_missing` repair. Both responses, frozen materials, recursive dependencies, original Reviewer, zero Subject and the entire remaining review cost are bound. It permits one `reasoning_low` send in that source phase, with original stream/output/deadline and zero transport replacements. Existing low or extra source-phase attempts, overlapping calls, stale inputs and reused grants are rejected. Failure ends that strategy; it is not scientific rejection. Dossier/v10 retains both failures and the v2 policy; old policies and dossier/v6-v9 retain their original meanings. This does not resolve scientific preflight blockers or authorize collection.


### P24-X55: prospective explicit Review output contract

Newly frozen `review-cycle-round/v3` binds `edara.staged-review-output/v1`: a literal output JSON schema, exact required-source field paths and explicit status/issue coupling. Paths aid navigation and never replace scientific originals or select relevant evidence. All materials, unknown fields, counterevidence and historical objections remain intact. `required_source` remains input metadata; output references contain bare original JSON pointers. The existing scientific validators remain authoritative; schemas do not establish review coverage or a verdict.

The native request dispatcher, source audit and full input funding use the frozen round version. Old round/v1-v2 keeps its exact original messages; changing code cannot reinterpret its failures or authorize another send. The current exhausted chain remains paused until a separately justified native continuation is available. Output correctness, valid scientific Review and reviewed design_ready remain distinct.


### P24-X56: exhausted Review with deterministic blockers

`review-preflight-close-preview/apply` appends closure/v2 only after a terminal low delivery with no valid unit. It binds every durable accounted attempt, current recursive dependencies, exact frozen preflight recomputation, and a full campaign receipt. No scientific verdict is manufactured. The original experiment producer receives only deterministic blockers through an exact matching native revision. Closed identities cannot send again; unchanged experiments cannot freeze another Review round. Closure/v1 retains its valid independent partial-blocker requirement, and historical replay uses saved budget evidence. A new revised experiment still needs the original independent whole Review and all existing scientific gates.


P24-X57: Development Proposer paid delivery is fenced before request preparation and again before transport. Each unchanged atomic work/material binding permits one generation and one targeted repair, including at most one output expansion. A third request is blocked even after node/batch renaming; transport replacement identities share their original operation. Already received/committed responses remain available for free replay through unchanged validators and historical request reconstruction. This prospective admission fence does not alter old request bytes, model parameters, receipts, scientific definitions or Reviewer verdicts. Exhaustion requires a real material or delivery-strategy change before further paid work.


### P24-X58：按失败来源继续工作

原生 Policy v5 的 failed_work_view 从指定 StateRef 派生失败、已保存交付、草稿和已登记策略的排除原因。诊断不构成 Evidence。work_successor_selections 单独记录 Policy 来源，并在原 plan delta 与 outcome 事务内冻结父义务、失败执行、实际输入、依赖、目标产物与交付策略；执行器和审计读取同一记录。重启、重命名或重新排序不产生新策略额度。

proposal-parts/v10 使用完整可读原材料和登记的参数结构契约；字段错误与原数值、跨字段及科学验证共同生效。相同工作绑定的一次生成、一次针对性修复仍受原模型容量、权限和费用限制。旧失败与调用计数保留，兼容的已验证片段须离线重验才能复用。未支持的分析不会改用相近能力。

continuation_candidates 汇集现有修订、材料获取和登记交付策略。已失败的选择不再整体遮蔽未尝试的原生路径；仍在执行的选择保留任务所有权。父任务只由匹配输入、来源和所需产物的已验证结果完成，补充材料及同名 capability 的无关输出不会完成父任务。

proposal_delivery_budgets 在一个原子交付工作段首次实际发送前冻结原授权输入上界、模型与参数，以及两次正式交付和一次共享传输替代的完整费用。该记录绑定实际 work_bindings，不能通过节点改名或重新分批重置。后续工作段重新核算；评审按完整轮次冻结费用。保存的预算证据用于离线审计，原始账本继续保留全部预留、未知和已结算费用。

review-cycle-round/v4 冻结输出契约、参数、超时、恢复类别、次数、费用倍数、分类与 dossier/audit 版本。旧轮次保留原解释；新 dossier v11 对每条分项局限和意见给出稳定来源标识，由唯一整体 Reviewer 逐项处置。局限可以有依据地保留，意见必须解决或升级为阻断项。原 blocker 仍必须按原规则明确处置。分项不能因为最终整体审查尚未发生而循环拒绝完成自身问题。默认生成与字段修复共享一次传输替代；GLM low 仍仅适用于已有明确授权的 final_missing 条件。

resume-implementation/v2 的实现绑定在 initialize_task 之后单独提交，恢复时使用同一幂等入口；同时核对契约、源码和授权规格，保留 checkpoint 优先级。已有 prepared invocation 使用它自己的版本与权限，不能被当前默认投影替换。

### P24-X59：资源约束下的准备链（实施中）

新增 resources、resource_grants、resource_verifications 和 resource_requests 分离用户声明、实际核验与许可。外部聊天/CLI 仅投递不可变命令；运行的原生单写者在安全点消费，并以同一事务保存操作收据与资源效果。准备需求来自新方法契约 edara.method-design/v3 和实验契约 edara.experiment-plan/v2、minimum 实验契约 edara.minimum-experiment-plan/v3 的显式 preparation_requirements，不能从旧方法文字猜测科学定义。

PreparationSpec 冻结科学规则、来源、输入、资源引用、环境、输出与独立验收条件。Policy 通过原生 plan delta 选择 preparation.acquire/environment/generate/review/run/verify，选择、规格和计划原子提交；安装但未启用的能力仍不合法。程序与独立审查保持正式模型来源。执行使用 purpose=preparation 的容器协议 v2，旧分析容器 v1 不变；准备执行不伪造 execution card 或 collection。

验收使用冻结参考值与性质检查，直接重算实际输出字节，不能执行生成程序来为它自己提供参考答案。准备收据、输入来源与资源版本必须匹配，代码生成、下载成功或 exit 0 都不能替代验证。准备完成不替代独立整体科学 Review、oracle、执行预检或 Subject release。策略身份摘要与制品 CAS 内容哈希分别使用各自的标准编码，不能互换。


P24-X59 的准备依赖在候选、invocation、实际模型发送与 readiness 四处读取同一来源。原生联合修订即使退休了生成节点，其当前材料仍由既有 review continuation 的 ActionAttempt 证明读取，不能因旧节点失效而漏掉前置需求。准备契约缺失、正式准备评审/验收失败或实际资源缺口形成来源绑定的作者请求；资源缺口并不自动成为科学拒绝。作者接收完整当前目标和正式诊断，后续科学 Review 继续独立生成。

资源与准备阶段的产物按冻结来源和 grant 版本复用。输出超过声明的总字节上限时，保存执行元数据和确定性失败，不把超限 payload 写成已接纳制品。常规验证按实际字节检查格式、覆盖、参考值、范围和标识；Replay 不重新执行生成程序。准备生成与评审在第一笔发送前冻结原模型参数、一次生成/一次定向修复/一次 eligible 传输替代的整段上界，并保护现有声明的后续评审预留；改名和重新启动不刷新额度。

minimum 实验作者仍使用既有完整实验字段；只有带显式 preparation_requirements 的新输出采用 v3，旧 v1/v2 按原契约重放。新版本缺少该字段会被拒绝，不能借旧输出格式丢失准备依赖。

P24-X60：显式准备诊断使用 research-revision-request/v5，绑定唯一未完成 v1 父修订、当前作者材料及真实已完成 preparation.review execution。它保留批准或拒绝的原 Review，仅把另行发现的诊断交回原作者；不伪造准备失败。提交必须处于无 pending turn 的稳定暂停，所有未提交模型工作须为既有 held invocation，dispatched 一律阻止。请求只追加，不关闭父义务或改研究材料；同一目标不能因改诊断文字重复创建。被诊断旧目标永久阻断准备和下游验收，真实作者替换后仍须新的来源匹配、有限恢复和独立验收。

P24-X61：新建 run 默认注册 science.define / science.review；已有 run 仅在稳定暂停时追加 scientific-feasibility-authorization/v1，不追溯改写旧类型。原生 Policy 先冻结 scientific-feasibility-input/v1 的目标、假设、方法、证据与 experiment_commitment；作者生成 scientific-definition/v1，确定性校验通过后，独立 Reviewer 生成 scientific-feasibility-review/v1。前置通过只开放当前来源的准备和实验设计，不能替代准备程序 Review、独立验收或最终整体科学 Review。

作者显式声明比较方向、阈值、单位、分析规模、可见信息与真值关系、重复参数的 JSON 字段绑定和独立验收依据。Harness 不从自然语言提取或代填科学值。普通 mean/median 仅在相同观测与缺失规则、相同有效数量上界不超过二时报告等价；不对 log-odds 应用该结论，不设置样本量硬下限。实验字段可以声明为延后的绑定义务；完整实验出现后先执行既有 execution_preflight，再开放付费整体 Review。物理请求仍由既有 schedule 计算。

缺失、拒绝或来源过期的前置评审，在候选、invocation 与真实模型发送处阻断准备。科学诊断通过 research-revision-request/v6 交回原作者，选中假设追溯到其模型生成者；未完成父修订保留。作者可在原目标内提出不同假设或方法，缺证据可选择既有补证据流程；能力与预算问题形成明确停点，改变原目标不由工程决定。每次材料变化按既有影响图失效下游定义与评审，已有有效同源结果可以复用。结构修复、重传、科学拒绝仍各用原恢复链，不能改名刷新额度。

执行预检产生的作者字段诊断可用原生 v6 修订承接：读取原实验作为只读基础，只让原实验作者重新生成受影响的 analysis 或 subject_api 分项，其余科学字段确定性复用；生成配方及诊断来源随实际请求保存并参与重放。预算分配不足不伪装成字段错误，明确的验证能力缺口不要求作者编造工具。最终整体 Review 仍在修订后独立运行。

P24-X62：campaign-usd-funding-amendment/v1 复用美元账本的追加授权链，仅增加 max_cost_microusd。链验证同时核对原账本快照、完整旧 attempts 前缀、价格与配额、历史计价 epochs；scope 授权保持原值。研究 Agent 不自行发起资金追加。

P24-X63：同一来源的预算诊断与假设、方法、分析或证据诊断并存时，原生 research-revision-request/v7 可先交回责任作者修订科学问题，全部原诊断作为约束保留。该请求不调整 funding、局部分配或任何付费 Gate；修订后必须重新核算 schedule、完整段预算并通过独立可行性评审。只有预算问题、或存在明确 engineering 缺口时仍暂停并保存具体诊断。v6 保持原验证语义，父义务、旧材料、评审和费用不改写。


### P24-X64—X66：反馈、有限科学讨论与双 topic

修复请求保存版本化的 output correction context。JSON 坐标来自解析器实际处理的文档（包括去围栏、空白或转义处理后的文本），诊断附该文档 SHA256 和局部片段；原响应保持不变。旧版本的公共提示重建不使用新版本内容。科学修订 v8 固定请求的 source StateRef，递归呈现来源目标、假设、方法、科学定义、相关证据、预算约束和正式讨论记录，不从自然语言替作者生成科学参数。

科学讨论由原生 `science.respond`、`science.clarify`、`science.adjudicate` 能力执行。每条输入固定初评、定义、来源引用、完整历史和轮次，执行结果必须对应实际模型回执与消费的正式答案。作者回复区分澄清、异议、修订和资源缺口；Reviewer 必须逐项给位置、理由及可接受的解决证据。缺证据沿既有 evidence need/return 机制处理，缺能力保留工程义务。讨论记录不能直接修改作者制品。

同一稳定争议保留最多三轮有效科学往返。格式和传输失败走既有有限恢复，不增加科学轮次；没有新增内容可以提前终局。终局调用用当前 Reviewer 的新上下文，读取原始材料、正式论据、处置和确定性诊断，不投票、不读取私有推理。拒绝阻止相同科学方案继续；重开须记录实际新事实或方法变化及旧裁决来源。准备准入仍要求独立真值验收方案，确定性字段、来源、预算和执行矛盾不可裁决豁免。

最终讨论由 `proposal_final_adjudication`、Review cycle v2/round v5/dossier v12 联接现有整体 Review。新授权无需借用旧试验失败来开始分项审查；旧授权 v1 和旧轮次按原协议重放。独立终局使用唯一 final 调用（32768/1800 秒、stream=true），前置裁决不算最终覆盖。新增非阻断局限必须关联来源、意见和允许结论；缩小主张先交作者修改正式材料。源码或格式包装变化不清除旧异议和裁决。

`batch` 仅管理最多两个原生 research 进程，不参与科研动作选择。冻结清单绑定源码字节、topic/config、独立 campaign 和目录；工作仍由每个 run 的 Policy、StateStore、恢复链和 stage boundary 处理。`account_queue` 使用跨进程持久队列和可核验进程占位：共享根全局模型请求最多二、每 run 一，账户可进一步收紧，重型准备一。等待在 reservation/发送尝试前发生，真正发送再次核账；进程占位释放不修改未知费用。共享资源只读，各 run 的状态、控制、日志和可写缓存隔离。

### 来源缺口的读取、采用和处置边界

来源任务的完整读取依据与采用证据分开记录：综合和缺口评估的 `span_ids` 来自所选合格科学对象的引用闭包，`dependencies` 仍保留完整实际读集。Reviewer 可以回读旧 uncertain 异议而不把它冒充新的支持证据。来源门槛、原负评、对象版本及实际送达检查保持独立。

缺口评估不依赖先生成 anchor。Policy 在当前独立解决审查通过后，可通过 `close_gaps` 消费具体解决记录并继续原 LangGraph；该动作不生成科学判断，也不停止运行。应用层验证原观察与当前解决版本，框架仍负责控制事件、执行和恢复。源侧内容级进展、逐问题异议裁决及在线 Rubrics 演化仍是后续工作，不由新制品数量或本次单例工程检查代替。
