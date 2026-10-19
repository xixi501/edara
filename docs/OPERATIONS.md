# 配置、运行、恢复与审计

## P333-X42：截断、模块反馈与容量维护

先核对保存的原响应、计费和实际发送状态。HTTP 成功且全部输出耗在推理不等于科学负评，也不等于 unknown；没有正式稿时不能借格式修复拼成判断。已结算截断可由原独立评审纠正入口处理，保留原 raw、费用和机会身份，新任务必须真实回读材料。后继再次发生同缺陷时不刷新 grant，不靠换 run 或提高格式修复次数绕过。

容量维护只外置可回读工作历史和共享重复完整列表。摘要本身继续使用所属任务累计预算和记录操作，恢复复用已保存响应；必需材料本身无法容纳时明确报错，不静默裁剪。模块对象与声明模块没有共同引用时应修正声明；真正未读来源仍须通过原读取义务完成，不能把跨论文错映射解释成需要反复阅读。

第59次暴露的首次投递缺口已进入本轮维护：压力只由实际context_capacity触发，合法动态输出不触发摘要。常规及压力摘要都只外置已在同任务真实worker wire中投递的完整AI/tool批次，首次原文、制品、历史回读和错误反馈整体保留。Science提交、Proposal提交和纠错诊断共享只读投递校验：来源读集与精确正文哈希、制品内容/条件/版本、冻结包及逻辑messages→wire必须一致；summary、格式修复引文、Policy、私有外评、未发送和unknown不作科研阅读证明。可累计此前真实投递，pending请求始终复用原输入。原201项证据继续绑定原源码，不冒充本次验收。

## 完全独立科研运行（X43独立模式）

用户另行授权新科研与预算时，建立新空workspace和campaign，配置`scientific_validation.mode=independent_research`及新的稳定validation_scope，不设置origin_run_id或predecessor；不能在非空工作区使用此入口。当前授权为生成$30、外评$0、总额$30。旧账本和unknown留在旧工作区；新运行不继承旧candidate subject，不用旧请求的新ID重发，而从新检索、阅读和证据重新设计两个候选。

复用`framework_live_attempt.py prepare`，省略`--predecessor-run-id`、handoff与continuation参数，可用`--run-dir`指定独立命名的冻结目录。PDF清单只含用户原文；parser-cache路径必须新且为空。准备阶段重新解析五篇，并通过独立零发送control预览真实初始Policy消息。随后原start/resume/observe入口及LangGraph、AsyncCalls、科学Gate照常运行。只有本次准备生成的解析缓存可供启动复用，旧解析缓存不参与；不将预览中的影子run/读集/记忆导入实际工作区。

外评额度0不会导致生成配置not_ready：相关角色标disabled，技术能力校验与真实0额度禁发分别处理。模型/价格/容量沿用户授权的冻结配置，不因独立新建而忽略实际准入。运行开始前仍核对新workspace账本零费用、零预留、零旧运行。

独立运行的远程批次错误可在新源码中沿原ToolNode反馈纠正，整批零执行且不获得新scope。已冻结包不能热改。confirmed_unsent_recovery/v1 的初次发送加3次连接恢复耗尽后，普通resume不会刷新次数；无凭据根路径连通性检查只证明当时DNS/TLS可达，不证明模型端点恢复，也不是额外发送授权。

X40维护`edara.execution-maintenance/v1`补充显式同run恢复：先在独立目录冻结已验证的新包，通过`maintenance-preview --workspace ... --run-id ... --input specification.json`生成零发送预览，再将原预览传给`maintenance-apply`。两入口都持有原owner锁，检查paused/nonterminal、无活跃发送或未结算响应。specification列出原source、完整原文件inventory、Python/依赖版本、每个执行文件差异的兼容依据、诊断和修复证据、精确unsent_operations与remote_batch_tasks。仅已审计执行文件可变化；科学schema、parser或依赖变化继续走完整X40适配。

应用在同一事务内保存不可变维护回执并切换`runs.source_version`这一活动执行绑定，原值、原冻结包及全部过渡保留；旧包的原有source guard拒绝resume。原run/task/operation、请求、checkpoint、费用、unknown、科学成果和纠错scope不复制、不重建。对已证明HTTP前失败且无raw/计量/hold的耗尽操作，只授予一次额外发送，send_count继续累加；同预览重复应用幂等，同修复证据不能再次续额。默认自动策略仍是原3次，不因restart或兄弟任务结束续额。原批次错误仅在新handler验证整批授权后解除当前阻断，重放已有已结算响应；原failure不删除，恢复后新失败另行追加并重新阻断。应用前后数据库/checkpoint变化会拒绝过期预览，不能用此入口重发unknown或通过科学Gate。

原操作因`read_working_history`批次被旧单调用校验拒绝时，使用同一维护specification的`readonly_batch_tasks`，绑定最近已结算原响应并以只读方式验证整批授权、引用及配额。已有其他维护回执不禁止修复后续不同操作，但不能再次恢复同一个失败操作；每一轮后续失败绑定其维护回执保存。不要删除`failed-again`旧记录或将回读当成新科学读集。

提取unknown之后发现旧菜单派发重叠任务时，先协作pause保全；`extraction_scope_guards`可将该未提交任务及精确unknown范围绑定到同run维护预览，仅部署准入约束，不授予发送重试、不改旧package。恢复后重叠任务由发送前检查拒绝，原Policy仍可派发不重叠新文献的提取。原全局来源缺口继续阻断后续完成资格；未知结果没有因独立工作继续而被解决。owner已退出且无真实请求进程时，仅可通过原account-limits释放本地泄漏slot，费用hold和unknown不变。不能将ReadError按HTTP前not_sent处理。

2026-10-19 provider核查：独立run的extract decision4/worker49使用DeepSeek `/chat/completions`、`stream=false`，本地仅有请求和一次发送记录，raw/计量为0、没有服务端request ID。当前`send_raw`只在完整body返回后保存headers和body，ReadError前可能收到的部分记录未持久化，不能据此断言未推理或未收费。已实际调用官方`GET /user/balance`，HTTP200但只返回账户余额，无单请求用量；控制台停在登录页，未取得单笔对账证据。公开Chat API文档未发现取回结果接口或幂等保证；Responses文档明确stateless且不支持store/previous_response_id，不能靠换端点找回旧Chat响应。官方10分钟未开始推理即断开规则不能证明本次ReadError未计费。原540803微美元预留未改。

后续恢复应复用原operation/attempts，不能把范围保护当永久科研封锁：优先接回与原请求有可核验绑定的完整响应或provider单笔对账证明；只有账单而无正文时不得伪造RawModelResponse或科学结果。若原结果无法取回，设计有界、显式的同operation传输恢复：原attempt继续unknown并保留原费用预留，新attempt单独占用预算、次数累加，仍使用原请求、任务和checkpoint，不获得新科学纠错机会。provider未提供幂等保证时必须承认可能重复计费；资金准入同时覆盖原未知预留及新尝试上界。审计时冻结账本按operation维护hold/cost、结算会清hold，不能直接启用该路径；本次开发适配已补逐attempt未知凭证和聚合hold，核心测试验证新结算保留旧预留，尚未部署。未来请求应在headers到达和连接结束时保存分阶段传输证据；部分正文不能冒充完整结果。原provider核查没有重发unknown或联系provider；后续适配进度见下文，真实unknown仍未重发。

核查依据：[Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)、[余额接口](https://api-docs.deepseek.com/api/get-user-balance/)、[Responses兼容边界](https://api-docs.deepseek.com/guides/responses_api/)、[连接保活规则](https://api-docs.deepseek.com/quick_start/rate_limit/)。

更正与复用基线：旧`edara.agent`的P24-X18已经实现断网恢复，并已由native_loop调用。`connection_recovery.py`保留未发送连接的持久等待窗口；`model_recovery.py`提供显式recover_unknown_dispatch及有效v2下的有界自动替代，保留原request_ref/逻辑operation、previous_ref链与累计次数；`llm/budget.py`按reservation/attempt保留billing_uncertain，并单独结算新尝试。2026-10-19定向重跑5项测试通过，覆盖同输入独立计费、旧未知预留、恢复耗尽及重启幂等。审计时的冻结framework尚未接入这些旧机制，不能把此集成缺口表述成全项目没有断网恢复。本次开发适配已复用旧规则，接入当前SQLite操作账本与LangGraph checkpoint，尚待最终相邻回归和部署；不能直接对framework工作区运行旧AgentStateStoreV2命令，也不另建第三套恢复流程。旧传输replacement有新call_id，但仍绑定原operation/request_ref、旧调用、次数及预算，不是换科研任务绕过unknown。

收尾状态（2026-10-19）：用户要求先结束当前工程工作并讨论计划。真实run与自动监测均已暂停；适配仅在开发仓库，最终源码15项核心fake测试通过。另83项为执行期间源码变化的中间回归、71项为此前修订，不能合并称最终全量验收。尚未冻结、应用或恢复原unknown。已成功替代后的旧attempt仅账单对账尚无接入；缺少传输证据的整次取消不自动获得恢复资格。证据见X43验收的`maintenance.p24_x18_framework_adapter`。

当前适配入口复用`maintenance-preview/apply`：specification的`unknown_operations`列出精确未完成研究模型/摘要操作，`enable_model_recovery=true`明确启用同run后续P24-X18恢复。只允许暂停、owner退出、无在途/未结算原响应的状态应用；已有unknown本地slot须先经原接口核验释放，绝不释放其资金hold。预览核对原task、request_ref、attempt、诊断、完整原请求与旧费用，再检查原预留加全部新请求上界是否同时满足原campaign/task/scope预算。旧无部分捕获证据的ReadError/RemoteProtocolError须显式诊断；以后自动恢复必须有绑定该次dispatch的实际传输证据。原恢复链不能重复授权，工作完成/取消、已收到响应或明确provider拒绝均不能重采样。

恢复继续原run/task/operation与checkpoint，send_count和attempts只追加。旧未知预留逐尝试保存为billing_uncertain并继续汇总到operation.hold；新结算不能抹掉它。unknown操作当前phase在新发送/结果到达后可改变，但原attempt及不可变未知凭证不改，`uncertain_model_attempts`单列尚未对账金额。普通观测不得仅按operation.phase推断未知费用已消失。相同请求恢复可能再次计费，资金准入按两者同时发生处理；两次替代耗尽后保全，不无限自动续额。未来断流headers与部分正文存入绑定原请求的blob，可辅助provider查询，但不是完整科学结果或计费凭证。

## P333-X43：仅原材料科研验证的准备与启动边界

使用原`prepare --continue-compatible-predecessor`、配置模板和逐文件兼容声明，不新增运行入口。模板显式启用`scientific_validation={mode,origin_run_id,validation_scope}`及X41；scope根据精确起点/原问题/初始材料计算。prepare、release和installed-preview报告封存scope及激活/历史数量；实际创建在原事务重核。没有sealed plan或前驱不能直接创建这种run。前驱已有scope时也不能通过同时省略该字段与plan退出验证；底层Proposal创建在同一事务提交前核验实际激活，失败回滚交接。后续工程接续使用同scope、兼容全部新正式成果，不能重复材料模式。

第59次之后本次准备将Reviewer `max_output_tokens`从32768恢复到131072；其余模型、价格、thinking、low reasoning、任务并行和parser保持。依据[上游128K规格](https://docs.z.ai/guides/vlm/glm-5.3-flash)及原授权，AutoDL端点仍未经本轮实测；不能将上游声明写成端点实证。`max_available/v1`按完整wire、预算和timeout实际分配，检查发送的`max_tokens`，合法缩小输出不触发摘要。提高上限不恢复旧已用纠错grant。

本次仅做离线验收和零发送准备：第59次和监测保持暂停，真实启动等待后续明确指令，不外评、不加预算。旧unknown总预留1889751微美元保留；准备前重新核账。材料投影只保留原文、来源身份和精确解析，旧科学及草稿完整留在原run；新run需要重新阅读、提取、构链、综合及独立审查。没有实际搜索或重要文献/贡献缺口时不能选择和完成；预算不足或B未知阻断时如实保留未完成Proposal。

## P333-X41：科研覆盖的启用、诊断和边界

仅在新冻结配置显式设置 `scientific_coverage_contract="edara.scientific-coverage/v1"` 时启用。预览及任务包保留该值；缺省按原版本解释，不能热改第56次。提取 schema 要求模块回执，候选 schema 要求覆盖、逐字段主张、最近邻贡献及 rubric 判断；实际 validator 同步检查，不以提示词代替准入。

检查时分别报告四层：来源忠实性、相关模块提取范围、证据适用性、候选科学评估。沿原 `acquire → search/fetch → extract → source review` 补充资料；已有来源的遗漏使用原缺口和增量提取，不为补目录重造原子。继承来源和 read 目录不等于新任务已经读过，来源及独立 Reviewer 的实际读集仍须完整。历史搜索引用须保留原请求、响应、消费、时间与候选适用性；不重复收费，不用 `method_fulfilled` 的“尝试过”含义充当充分探索。

必须有至少一次可核验完成查询才能宣称探索 adequate，但这只是零探索底线；不设置论文数、原子数、关系数或跨论文比例通过线。Reviewer 的具体差异、最近邻、条件、实验及反证检查不可由计数替代。核心文献缺失不能延期到未来实验；可延期的新假设必须绑定现有义务和 ValidationPlan。非相关模块可有理由排除，资料限定不能在失败后临时换标签获得完整成功。

历史查询预检比较原task JSON、原HTTP、原归一化快照及消费。新增默认值不能被误认成旧权限变化；实际权限、scope、身份或科学字段不同仍拒绝。旧`record_type`缺省只允许由原HTTP产生单列元数据，原列表和scope不改，失败记录不升级。兼容计划保存`exploration_preflight`，故障应在零发送准备阶段报告，不能跳过核验直接启动。

模型字段、引用或版本抄录错误使用原有可纠正错误身份；真正过期输入或不可变原包损坏保持其完整性错误，不能让格式模型修输入。当前候选重要gap须实际关闭后选择，不能只看adequate标签。重要 gap、阻断 finding、解析/权限/预算不足时保留不完整结果，不降低标准。恢复仍用原 checkpoint、operation、预算和兼容成果接续；已收到响应只复用，unknown 不盲重发，不刷新纠错机会。X41仅由新冻结配置启用；运行授权及当前状态见计划和pilot记录，不授予自动外评权限。

## P333-X40：工程修复后的成果兼容接续

同一冻结源码且运行仍可恢复时，优先按原checkpoint恢复。必须换源码时，先盘点精确前驱正式成果与未提交稿，核对完整源码差异、运行依赖、配置、来源、解析器及科学验证器；只重做受影响依赖。旧run、原响应、失败、费用、unknown预留及补证/纠正记录保持。

真实准备工具的 `--continue-compatible-predecessor` 配合 `--predecessor-run-dir` 和 `--continuation-changes` 封存逐项兼容证明；前驱已有正式科学成果而未提供接续计划时，在构建前明确拒绝。准备阶段零发送，实际创建在现有事务内再次核对。原始顺序也被封存，不能用哈希排序改变最后审查结论。创建中断通过既有launch intent识别原分支，核对计划和不可变投影行，不重复创建、发送或计费。

若工程前驱在首次发送前退出，没有本地请求可做容量预演，只能使用已封存兼容计划中的祖先operation证明，核对其原CAS请求及campaign；外评请求排除。预演结果注明原请求owner，执行前驱不变，不能借预演恢复祖先或创建新operation。固定容量与最大容量沿各自策略报价，余额不足明确拒绝。

显式PDF交付和累计全文配额检查通过后，继承材料才标记ready；只解析pending部分。原科学内容、原作者/Reviewer及其读集以精确provenance保留，本地actor不可执行。新Reviewer的读集必须来自本任务。失效的旧审查仅作历史判决/异议，不能成为新环境的接受资格；兼容的accepted来源审查也不自动使其依赖完整、可科学采用。

第55次保持原stopped状态；其5份解析、24项提取及10份正式来源审查已在56复用。后段适配继续保留56的anchor、已审gap_resolution和候选版本；源文件、解析器及原科学含义未变时不重新提取。逐文件资格变化与事实变化分别声明，真正受影响依赖失效；新X41评估不能借用旧source accepted作为贡献通过。

准备前核对原owner锁及实际Python进程。封存原unknown的operation、subject、send_count和hold，后继菜单及实际准入共同禁止替代发送。未提交Reviewer反馈从原run回读，继承原纠正机会和剩余budget scope，不给fresh check入口刷新机会；新任务仍实际读取所需来源。调用参数缺失只允许授权本地读工具的整批零执行反馈，不能把越权、配额或身份冲突变为普通纠错。再次接续仍回溯原owner，不复制原operation和checkpoint。

## 活跃工作区的只读采集

实时监测工具固定使用普通 `mode=ro`、`query_only=ON` 和读事务，不再根据 WAL 瞬时为零启用 `immutable=1`。第55次曾出现只读采集的假 `DatabaseError`；正常只读事务的 `quick_check` 为 `ok`，实际审查持续提交，重采恢复验证。修复不改变冻结包、模型请求或科研 Gate，collector 哈希单独记录。

采集器仍检查 `data_version` 与文件状态；并发变化返回 `snapshot_changed` 后重新只读核对。SQLite 自行管理读锁协调文件；准备备份不请求源库 checkpoint，原非空 WAL 的准备拒绝边界保持。当前源码的基础 `Workspace(readonly=True)` 同样移除瞬时 immutable 推断；第55次冻结包未热改，读取旧运行时工具现有只读子类提供覆盖。隔离解释器通过相邻文件加载collector，不改变冻结包的导入路径。

## P333-X39：历史来源审查失败的边界

新对象仍须独立读取并提交正式审查。历史失败包只有未确认发送或活动请求时继续限制其来源范围；已确认响应、明确未发送或从未发送的未提交失败保留审计，但不永久禁止当前首次审查。当前run的失败继续由原反馈机会和后继状态控制。正式科学结论和来源不可靠不能通过这一变化改成accepted。

第55次已自然停止，无在途操作。10项正式来源审查accepted、9个未审当前对象被历史工程失败锁住，不能据native分类的`scientific_no_action`断言科研耗尽；独立诊断应同时保存实际包、来源绑定及菜单证据。保留stopped状态和旧冻结环境，离线验证后使用现有交接创建工程后继。旧SourceWork搜索任务已经发生的付费操作和预留不得重置或盲重发。

## 第54次保全与修复后接续

用户最新授权允许常规工程定位、通用修复、离线验证后自主继续，无须逐次询问。第54次已由冻结解释器协作暂停，owner 已释放、在途操作0，26个操作均已结算，总费用159190微美元、hold=0。旧未知预留1245945微美元保留。启动55前的生成余额15503042微美元，实际发送仍以实时账本为准。

三项已定位缺口由 X36—X38 修复。摘要仅在严格内容契约拒绝后纠正；调用、响应或传输完整性问题不伪装成笔记错误，unknown 不重发。Policy 合法读取批次不需要模型付费拆分，参数按原 JSON 类型严格校验，每个回执绑定原 ID。来源补读必须真实调用并收到对应原文，目录、notes 或历史接受不算本任务已读。无新增读取时停止补读，重启不刷新读集基线。

新源码不能热换进54冻结环境。134项最终验证通过后已使用现有显式暂停分支交接冻结并启动55；沿用54配置（memory v1、格式纠正5、连接恢复3次及5/10/20秒退避、并行4、单对象审查、原模型/材料/parser），不改变课题或累计50/6/56美元额度。第51—54次保持暂停；不自动外评，不改写旧响应、费用或预留。

第55次的两条旧GLM未知请求仍占本地并发槽，实际原运行已stopped、owner释放、无对应活跃Python发送进程。现有 `account-limits --release-leaked` 逐条释放并写入不可变回执；仅slot_active改变，原outcome_unknown、send_count=1和56925/90952微美元预留不变。未杀进程、未重发旧请求、未释放金额。随后在同一55中执行冻结 `resume.py 1`，复用24项正式提取制品和所有已收响应。已有generation-result.json是初次资源等待的快照；持续监测应核对实际owner/进程、最新resume结果和账本，不以旧结果文件判定当前已结束。

## P333-X35：新 run 与已确认连接故障自动恢复

用户现已授权常规工程问题自主修复、测试和继续。第54次使用新冻结版本及显式连接恢复策略；第51—53次保留暂停，未确认费用预留不动。工程修复不得改写旧冻结文件或保存请求，需要新源码时使用现有显式暂停交接。外评仍不自动启动。

新冻结配置显式设置 `confirmed_unsent_recovery={"policy":"edara.confirmed-unsent-recovery/v1","max_additional_retries":3,"base_delay_seconds":5}`，默认不启用且不序列化该字段。每个原 operation 最多增加3次连接尝试，按5、10、20秒退避；这是传输恢复限制，不是整个研究任务的调用次数上限。失败时保存实际下一次可发时间，重启不能重新计时或刷新次数。

只有原账本证明请求未到 HTTP、没有原响应、费用、hold 或活动 slot 的连接故障可在同一 operation 内重试。缺凭据等其他 `not_sent` 仍需定位；`outcome_unknown` 不能换 ID 重发，`received_unsettled` 只能处理已有响应和结算。自动连接重试耗尽后检查真实原因，不能用新 task/run 刷新计数。

整次provider截止超时同样保留unknown及预留；任务内受控异常不能把它改成not_sent。存在局部unknown不等于禁止整个run恢复：先核实原冻结guard在发送前拒绝该操作，独立任务仍有授权、并发槽和累计预算，再用原冻结resume入口继续安全工作。若独立工作也无法推进，则保全并暂停；不得为未知候选另建替代请求。56的resume1实际证明：已收到响应不重发，确认未发送的候选原操作从send1到2即received，另一未知操作仍send1、raw0和原hold。

冻结CLI使用 `-X utf8`。pause可能已经提交后才在快照打印时遇GBK编码错误；退出码1不能证明暂停失败，先只读核对paused、owner及在途操作，不重复操作或发送。开发分支的deadline异常边界修复只供后续冻结源码；56恢复继续使用原包及checkpoint。

## P333-X34：当时修复后单轮继续（历史）

已收到“修复，然后继续run”的明确指令。第52次保存的400请求及未确认费用不能换 tools 后重发；当前协议也不允许同 run 更换冻结源码。修复后仅通过既有X33交接创建一个新冻结后继53，沿用52的配置、同一campaign和累计预算，第51/52次继续暂停。不新增版本绑定或恢复系统，不启用连续新轮。

新 native 工具定义的参数根类型错误会在新请求发布、费用预留和网络前返回 `invalid_model_tool`。已接收错误响应仍只读返回原错误，unknown预留不会因此清零。保存请求的容量预览保留原 tools，它不表示旧坏请求已能发送；修后实际 Policy 构造和原生预检另做零发送验证。

单次后继53已验证首Policy HTTP200并进入extract，现因工作摘要连接失败而暂停。该操作是明确 `not_sent`：无raw响应、hold=0，不能与51/52已保存400但费用未知的 `received_unsettled` 混同。按原协议需新的显式host调用恢复同一未发送操作，已有响应不得重发；当时尚未授权新后继；现由上方X35与用户新授权接续。冻结CLI使用 `-X utf8` 避免仅在打印中文快照时发生GBK错误。当前未恢复，监测53保持暂停。

## P333-X33：第52次准备与交接

只有显式 `--handoff-paused-predecessor` 才启用新增暂停分支资格；原停止/已结算前驱规则保持默认。准备必须在构建冻结环境前检查完整研究绑定，发布前再次核验。冻结脚本保留该模式和证明哈希，实际创建时在原事务及所有权保护下重新检查；与封存证明不同则在移交写入前拒绝。不要改旧 run 状态、换旧前驱或释放预留来通过检查。

第52次沿用同一 campaign 和累计生成/外评/总额 $50/$6/$56。新配置显式启用 `edara.research-memory/v1`、格式修复5次，保留单对象审查、任务并行4、原账户限制、模型容量和五篇必读材料。补证仍由 Policy 自主选择；自动记忆目录不算主动检索，未触发的摘要或缓存不能声称已验证。

准备证据分别显示 campaign 总余额与 generation scope 可用余额；生成请求的 wire preview 只使用后者。即使外评仍有余额，生成额度耗尽也不能标为 ready。所有原未知费用和预留继续扣除。

第51次保持暂停。准备就绪不创建新的研究 run，也不授权发送；52已在后续明确启动指令下创建。单轮沿既有合法菜单推进到完整受审 Proposal 或实际阻点，不人为停在候选，不自动外评、恢复或启动53。实验及论文入口另按本题资源与正式产物接入。

第52次启动前准备：冻结提交 `067ddd7`，运行指纹 `4c07cfa3…`，全部准备检查通过，15份保存请求的容量预览发送数为0。保全比对确认51原记录未变，当时生成侧可用 $16.329558。启动仍核对冻结配置、证明和最新账本，变化不能静默刷新。

当前52因首Policy工具schema被HTTP400拒绝而暂停，无合法运行中的纠正后继；原响应及新增hold481350微美元保留。函数参数顶层缺少object声明，与模型提交稿的结构错误不同，不能靠重复请求绕过。冻结pause已写入数据库；该次CLI随后打印完整快照时发生GBK编码错误，退出码1不代表暂停未提交，已只读确认paused=1、owner释放且进程数0。不得因此重发或恢复。

## P333-X32：记忆与上下文运行边界

新配置通过显式 `memory_contract` 开启原生 Store 及任务记忆工具。不要给旧 run 补字段或修改其冻结源码；已有第51次继续暂停。记忆索引只在启用环境首次检索时创建为 workspace 下 `memory.sqlite`，原始资料、响应、审查、费用和 task grants 仍在原存储中。索引丢失可从原记录和已保存摘要绑定重建，不重新调用模型。

区分检索目录、授权回读和科学采用：跨课题结果及旧 accepted 仅是带适用范围的线索。采用材料仍须当前 task 的精确原文读取与独立审查。不要把 memory ID 当作当前 artifact/span ID；不要把过去的失败、已处理的纠正或可回读原文混称当前工程阻断。

摘要显示 ready、stale、invalid 或 pending 等状态；只有 ready 才是有效的派生摘要，且仍非科学证据。固定额度模式先检查输入容量，输出受 task 和冻结 summary profile 共同约束；最大容量模式沿用发送边界对完整请求、冻结模型容量及预算的规划，不静默裁剪材料。费用属于原摘要 operation/task，跨任务缓存不转移费用；unknown 保留原预留，not_sent 仍经原所有者的显式恢复，不能用另一任务重发。

Policy 工具参数错误会记录未执行的错误反馈；身份、权限和传输失败不会被该机制吞掉。并发任务使旧观察失效时，控制图消费原响应并记录 stale，再从新观察继续；不得重复发送旧轮来刷新机会。

离线计量使用 `tools/framework_context_audit.py --workspace <workspace> --run-id <id> --output <report>`，仅读取保存请求，输出字节/重复量/hash，不输出正文或凭据。它不会调用会写入读集的 ContextBuilder。部件字节有嵌套重叠，不可简单相加，也不能当作 tokenizer 数量；纯 Policy 投影测量不等于包含新工具和检索内容的最终 wire 大小。

## P333-X31：有界 format repair 配置

冻结配置 `max_format_repairs_per_task`（1–8，默认 5）决定每次失败最多几个 correction operation；每次新 operation 保留旧失败。accepted 前必须同时通过内容保持和任务实际输出契约；只有格式、schema 都正确才能记为 accepted。恢复必须复用该 attempt 保存的 request messages，并让后续 operation 回溯原任务/原请求；不能重建后重发已收到响应，也不刷新跨任务额度。

检查恢复位置时，区分格式 attempt、Policy 反馈绑定和最终 decision。持久化的 `illegal_action` 交接应复用原 operation；已保存的反馈响应只结算、重放和提交，不重新发送。`not_sent` 需要显式恢复，`outcome_unknown` 保留原预留，不盲重发。原稿完整而后续纠正返回非 JSON 时，该坏响应和费用保留为失败 attempt，继续使用原冻结上限；原稿本身不完整仍不获得格式修复资格。

## P333-X30：裸 candidate assessment 包装

candidate check 返回完整裸 assessment 时，validator 只补 ProposalDraft 外壳；缺失 candidate_id/conditions/interactions/reason 仍拒绝，科学字段不变。不要用它填充缺失内容。

## 契约演进边界

旧操作说明中的“一次修复”“失败后不再派发”“固定上限”等属于历史设计，不是永久禁令；按 `AGENTS.md` 的契约演进原则，可依当前运行证据更新，但必须保留旧失败/响应/费用/审计链，并同步更新文档、Feature Registry 和失效测试。科学 Gate、`unknown`/`not_sent`、预算与用户文件仍是硬边界。

## P333-X29：候选检查 feedback 投影（已撤回）

X29 已 retired；candidate check 必须保留 `review_submission_feedback`，它是候选 Reviewer 自身的纠正反馈/原稿绑定，不是无关来源材料。不要用它所谓的字节下降证明投影正确；review-loop 候选纠正测试是撤回依据。

## P333-X28：source review 上下文投影

review 与 candidate check 的模型 package 不再包含 acquisition_outcomes；来源材料、required spans、source_author_reports、review checklist、反馈和 rubrics 不变。`source_author_reports` 从存储原包派生，投影不能让它不可达。第 45 次 review12 的 748k 上下文离线降到 481k；不要手工删除来源或 author reports。

## P333-X27：summary 工作历史边界

summary 调用最多引用 700k bytes 的最新完整工作历史；旧消息以 omitted 元数据表示，tool receipts 仍完整保存在 state。不要手工裁剪科学上下文或 receipts；该修复不改变候选/来源 Gate。第 44 次 acquire summary 已证明 1.38MB 会超限。

## P333-X26：候选检查上下文投影

candidate check 的模型可见 package 不再包含 acquisition_outcomes 作者工作记录；仅此字段被投影掉，存储和所有科学内容不变。第 42 次两个 check 上下文由 611k/724k 降到 376k/489k（离线重建）。不要手工删除 acquisition 记录或把它当作候选证据；新 attempt 仍需要新的预算授权。

## P333-X25：候选修订范围与科学分类

候选修订只能指向唯一授权原候选；首次错指会收到精确允许 ID 的反馈，第二次才 `revision_scope`。这不解决候选的三项科学 finding，也不放宽审查。attempt 分类在失败全部为 `unbound_source`/`revision_scope` 等科学提交码且存在 scientific blockers 时归为 `scientific_rejection`，不再误报 indeterminate。第 39 次保留科学阻断；新 attempt 需新冻结。

## P333-X24：未读来源反馈

acquire/extract worker 若引用未读 screening span、未授权 source 或遗漏 required span，会收到一次精确 ID 反馈，要求先 read_span 再重交；第二次仍缺才失败。不要手工接受未读 citation、删除 screening 或放宽 `record_screenings`。第 38 次因此类循环暂停；新 attempt 才是验证，不恢复旧 run。

## P333-X23：review 批次容量

`review_batch_objects` 默认 4，控制单个 review task 的独立对象数。review package 只取 current、not_reviewed、按 artifact_id 排序的前 N 个；其余对象保持 pending，之后仍可由 Policy 派 review。不要为了塞进上下文而裁剪 required spans/counterevidence，也不要把一个批次当作全部对象的通过。第 37 次是完整输入无正输出额度的 capacity 停点；新 attempt 验证批次是否足够，若仍不足只调整该配置并重新冻结，不恢复旧 run。

## P333-X22：完整 review 重提的格式纠正

`review_shape` 的完整 review 重提（`correction_of=null`）拥有自己的一个格式纠正；原任务已用的格式纠正仍保持 consumed，`correction_of` 和中间 ancestor 已用纠正仍阻断。内容保持校验不变，不能借格式纠正补写 verdict 或改变科学内容。第 36 次任务 6 的 `format_repair_exhausted` 已通过只读 guard 复算确认可评估；是否内容保持需新 attempt。不能把该规则用于恢复旧 run；新 attempt 仍需新冻结环境。

## P333-X21：settled 工程暂停前驱

第 35 次这类 paused 工程失败现在可由新的冻结 attempt 显式交接，但仍不能恢复原 run。`research_progress.settled_engineering_predecessor()` 只读核验 root Policy 工程失败、paused 非 stopped、无 pending task/hold/slot/unknown、operation/attempt 已结算、job 终态、无未处理 child failure；`prepare` 与 `bind` 使用同一证明。截断仍必须走原强证明；科学拒绝、no-action、indeterminate 和 active owner 不获得交接。成功交接只在新 run 事务中把旧 run 标 historical、新 run 标 current，并写 `settled-control-predecessor:<new_run>`；旧 run 仍保持 paused，原响应/费用/审查/制品不变，也不把旧科学制品当作新 run 的 current 证据。

只读核对某 paused 工程暂停是否可作为前驱时，先看 `research_run_bindings`、`failures` 和 `operations`；不要手工把 paused 改成 stopped，不要删除 failure 或重建 owner lock。第 35 次已通过该项只读资格检查；第 36 次仍必须走完整 `prepare` 零发送检查和新的冻结环境。

## P333-X20：Policy 结构错误的反馈重提

新 live Proposal 运行在 `review_loop_contract` 开启时，Policy 返回完整 JSON 但动作结构不合法（`invalid_model_output`）会进入一次同范围反馈重提，而不是先做内容保持格式修复。`illegal_action`、解析失败、截断、工具调用、非对象、实际输入完整性、权限和传输错误仍走原路径；进入 B 后 malformed 纠正不会回退到格式修复。完整合法的新稿仍按原 `PolicyOutputContract` 和 `decide` 的观察/菜单绑定准入。

B 历史在 `metadata` 的 `policy-shape-history:<run_id>:<observation-digest>` 下，schema 为 `edara.policy-shape-history/v1`；每项含输入 `operation_id`、响应内容指纹和结构签名。`policy-correction-operation:<identity>` 绑定纠正前后操作。不要手工改这些行来“修复”或刷新机会。只读检查可用：

```sql
SELECT key, length(value) FROM metadata WHERE key LIKE 'policy-shape-history:%';
SELECT operation_id, phase, cost, hold FROM operations WHERE run_id = :run_id ORDER BY rowid;
```

结构签名只比较同一 action 内的严格缩小；action 缺失/未知可补为合法 action，已有合法 action 改成另一个不算进展。未知字段改名、`reason`/`expected_change` 措辞和诊断顺序不刷新机会。新尝试沿实际绑定链（含中间 `illegal_action`/格式修复）查找最近 B 基线，不因中间车道重置；断链、循环和同 operation 不同内容/签名为 `identity_conflict`。没有新增调用次数上限；`not_sent` 纠正只能经新的显式宿主调用重发该未发送操作，原已收到响应重放不重发；unknown 禁止盲重发，金额预算与预留规则不变。

检查失败时先看 `failures`、`operations` 的 `phase`、`policy-selection-feedback` 和 `policy-shape-history` 是否一致；不要重发 unknown、不要在没有预算时绕过 `AdmissionWait`、不要把 B 用作恢复第 35 次或启动新 attempt 的入口。真实运行仍需独立冻结和启动授权。

## 第 35 次暂停与当前执行边界

第 35 次已于 2026-10-18 从冻结提交 `f725d23` 启动，run `775fdaef53a648b38e0cea70d3a96361`。本轮在 Policy 格式修复处发生工程阻断后原生进程返回；已用冻结入口协作暂停，`paused=true`、`stopped=false`，没有在途请求。监测 `35` 已暂停，旧 `6-proposal` 仍暂停；不自动修复或恢复第 35 次。P333-X21 已提供显式工程暂停前驱交接，第 36 次必须重新 prepare、冻结并以零发送检查通过后启动，不能复用第 35 次的冻结环境。

原稿重复给出与 targets 相同的 target_ids；纠正稿仅删除该额外字段，仍触发 scientific_change_in_format_repair。原始响应、失败、费用和校验标准保持，定向诊断见 [真实运行记录](../evaluation/manifests/p333-stage6-live-pilot-v1.json)。本轮费用 $0.427117，生成侧可用 $10.871250，历史预留 $0.055155、外评 $6 均保留。只做本轮定向检查，没有重复全历史审计或旧 run 重放。

新 live 任务以 `max_model_calls=null`、`max_tool_calls=null` 表示不设固定次数上限；不要再把计数余额作为可运行资格或把上限改成很大的数字。新建 live run 专属 scope 的 `call_limit=0` 表示不设计数上限；既有共享行不做迁移。容量预算快照中的 `task_calls_remaining=null` 具有相同含义。金额、来源权限、用户显式授权的检索／全文额度、速率和 unknown 发送保护照常生效。

一次结构输出不合格、且有合法反馈重提机会时，让原 Reviewer 在原预算和原任务对象内继续。只有反馈机制不可用、同缺陷无实质进展、没有合法动作，或实际资源／传输阻断时才停下来定位；不能仅因出现一条可纠正的 schema 失败就暂停。 检查冻结快照中的 `review_submission_codes` 与 `review_input_integrity_codes`：后者是程序输入完整性阻断，不授予重提。不要通过重新提交绕过缺失的实际正文、包或制品交付。

## P333-X17：单轮状态分类与当时执行边界（历史）

本轮只修候选评审输入／诊断和单轮分类，离线验证后交付。第 33 次保留原冻结环境与等待点，不执行 resume/start，不调用付费模型或外评。2026-10-17 核对时：run `2cfe009857204e3ba221cbf745da26f2` 的 `paused=false`、`stopped=false`，一个 `not_sent` 操作要求显式恢复，hold/slot 均为零；准确状态是等待恢复，不能当作终态。

`tools/framework_live_attempt.py observe --run-dir <attempt-dir>` 只读账本并用该目录的冻结解释器执行固定 `framework_live_snapshot.py`。返回的 `control` 包含验证结果、历史／当前失败、纠错后继、当前等待与完整 Proposal 资格。原 generation/resume 返回文件保留作历史证据，不再据其旧失败或等待驱动当前分类。缺少解释器、源码身份不符、读取期间变化返回 `indeterminate`，不回退到当前开发环境解释旧运行。

`classify --run-dir <attempt-dir> --output <journal-path>` 会写分类日志；工程等待／未解失败仍使用原工程类别。`proposal_complete` 要求终态、无待办与当前阻断、当前完整 accepted Proposal 通过既有资格校验；未结束返回 `in_progress`，证据不足返回 `indeterminate`。历史来源拒绝不单独代表本轮科学拒绝，停止理由不单独证明菜单塌缩。既有 loop 遇到三种新增状态立即返回，不自动开始下一轮。

连续运行的前驱更新、成功接续策略、无进展比较和额外启动预算门槛本轮不扩展。后续仍逐次管理 attempt。第 33 次即使恢复，也只验证旧冻结版本；新修复的真实效果须另用新冻结环境验证。

## P333-X13：原审查缺结构时的完整重提

来源 Reviewer 仅返回文字或缺少结构字段时，Policy 看到 review_shape 反馈及缺失路径，经原 review 入口派发完整重提。查看 `submission_feedback` 的原 operation／response、原包哈希、对象绑定和剩余额度；`original_source_review_submission` 实际包含原回复、失败格式稿、原回读和正确输出契约。它们都标为未提交数据，不是科学证据或 verdict。

完整重提可以补齐和修正自己的未提交判断；纯格式修复仍不能新增科学字段。原任务的模型、摘要、格式调用及工具消耗从子任务额度扣除，父级资金作用域继续约束。重复相同缺陷不继续付费；合法的科学负评转原补证／修订路径。旧第29次不重开、不重新审核其终态。定向通过后按用户新授权启动新冻结真实 run，原五篇、最大容量和24／6／30 USD累计预算不变，不启自动接续。

第30次结构完整但误审一个可读关系端点，冻结版本按 review_scope 整批拒绝，0正式结论。针对该直接停点的后续诊断将可读未分配项标为 not_assigned，Reviewer须在原范围完整重提，不能把额外对象改为assigned或自动删原稿。旧第30次不重开，原scope、费用和一次终态重放保留。新冻结尝试只复用兼容解析缓存与历史工作记录，不复用旧失败稿为正式意见。

第31次首次来源审查因5项必要 uncertain 引用违规而未提交；Policy 已选同范围完整重提，但重提首请求在发送前发生 context_capacity，不能称 Reviewer 已收到或已复审。98条原回读及相邻正文发生重复；后续源码将原回读改用唯一正文、完整 ref、邻接 ID 与原读取顺序索引，保留全部29条只在邻居中的正文。用保存输入做零发送容量投影，不执行旧任务或重发旧请求。用户最新要求修复、定向验证和交接后停止，不启动新 run；此前启动授权不再生效。第31次唯一终态一致性与零新增调用重放已经完成，不重复审计。

## P333-X12：补证派工、回报与新解析

新 live run 使用 `edara.evidence-work/v1`。从当前 acquire 菜单的 `acquisition_scope` 选择方式及具体 gap IDs，提交 `acquisition` 中的 `gap_ids`、`method`、`target_ids` 和 `expected_change`。外搜可以取得同一论文的可靠版本或相关新论文；已有全文不代表缺口充分。执行者应完整报告实际做了什么、未落实什么，不能把回读称为 OCR 修复。任务包和恢复后的实际请求保留 Policy 说明、原审查及工作历史。

reread／reliable_view 的实际任务不授予 search／acquire 工具，不能静默转换为网络补证。完整历史报告按 campaign 和目标保存；已消费来源的字符、位置和质量指纹不因换 run 或 ID 重计。已成功后继正式提交的旧失败解除对应提交锁，未提交的旧范围仍受同谱系约束。

查看 `acquisition_outcomes` 的实际 searches/operations/explicit reads、`method_fulfilled`、逐缺口 `eligible_extract_span_ids` 和完整 report。这些不关闭缺口；换用新可靠引用后仍需作者形成新对象并由 Reviewer 独立判断。旧不可靠引用若仍是必要依据，新增一条可靠引用也不能通过来源 Gate。

集中准备新冻结版本后，对原五篇 PDF 各执行一次新版解析；旧第27次不重开，原全文、失败稿、审查和费用不改。原生解析缓存必须匹配新 wrapper 身份。先完成零发送预览及定向检查，再核对服务、凭据存在性、价格、累计预算及未知预留，并保存一次一致性 SQLite backup。七角色最大容量及 24／6／30 USD 原约束不变，不启用自动接续。新终态的一致性检查与零调用重放合并一次；不重复旧第27次完整核验。

第28次已停止并保留原响应和费用。数字视图曾进入作者必要引用，第三批8项来源审核全部 accepted，但尚未形成可用关系或 Proposal。最后补证的 context_capacity 是下一请求发送前的保守 UTF-8 字节上界超限，不能当作供应商实际 token 已满；两次已发送请求仍使用最大可用输出。直接修复限于无损共享重复读集、以及新可靠映射被旧引用子集误锁；不提高端点上限、不删必要依据、不重开旧 run。新源码验证后集中安装一次，wrapper 未变可复用第28次哈希一致的解析缓存。

第29次已停止并完成一次零新增调用终态重放。新视图、新来源范围准入和 v2 完整上下文还原进入真实请求，无 context_capacity；来源审查原回复仅 text、缺 kind/reviews，失败格式稿的新增科学判定未入库。当时停在第30次之前；用户新授权由本页 P333-X13 取代。不能重发原响应或直接采用失败纠正稿。本轮29没有 acquire，停止解释中的检索经历来自28历史。

## P333-X11：提交纠正和科学返工的处置

新 live run 开启 `edara.proposal-review-loop/v1`。无效审查保存为提交失败，Policy 可选择菜单中的 `correction_of` 任务，Reviewer 收到完整原稿、失败格式稿、精确诊断和原材料后重提。原失败、原费用和未知预留不得删除；有效后继只解除其对应阻塞。合法的 rejected／insufficient 或正式 finding 走原科学补证、修订及独立复审，不作为提交错误重抽。

合法菜单说明新待审处置的实际对象；有可准入工作时普通 stop 不可用。Policy 越界选择获得绑定原响应的反馈，所有重选仍计入原模型调用和资金额度。重复无进展选择不产生无限付费重试。临时资源等待继续由现有 host 处理，不另启自动接续。

真实验证前集中核对最终源码、完整请求最大容量、配置、服务与累计账本，创建新冻结 run。第 26 次保持原终态及已完成的终态核验，不重新打开。交付分别说明纠正循环、科学修订衔接和真实 Proposal 过审程度；带当前阻断项的 `open_issues` 不能记作本轮完整过审成功。

## P333-X7-W3：本地段落 ID 错误回执

第25次提取请求了授权LERF文档中不存在的段落ID；该ID此前未送达，权限拒绝正确。新版本仅对已授权文档内不存在的 `read_span` key 返回结构化工具错误，由模型在原任务调用预算内重新locate并复制准确ID。纯read_span批次中有此错误时整批零执行，每个原tool_call_id都收到error回执，不产生成功工具或原文读集记录。程序不猜测、替换ID，不改变科学输出或原响应。

整批仍先检查权限、参数、身份、依赖、取消和剩余工具额度；外部文档、混合网络/写工具、资源耗尽等不获得该反馈资格。错误回执保留在原checkpoint和后续实际上下文中，不能作为来源正文；每次模型纠正都由原账本累计调用与费用。第25次原停止不重新打开；修复只进入后续冻结尝试。

## P333-X10：完整请求后的统一最大容量

新配置的所有模型角色统一设置 `capacity_policy: "max_available/v1"`，删除 `parameters.max_tokens`；不能将部分角色留在小额度固定模式。Policy、提取、综合、候选、比较、Method／Plan、Reviewer／挑战、摘要和两家族外评均使用同一发送入口。任务包旧 `output_token_limit` 和摘要工作模型的限额不再给该模式追加小上限；单任务调用、工具权限及资金约束继续有效。旧冻结配置不添加新字段，保留原请求语义。

端点档案必须提供有日期的能力依据、上下文／最大输出、安全余量、推理计费约定，以及已核实的美元计价。`capability_basis=upstream_documented` 不能冒充代理端点已核实的能力。2026-10-16 用户明确授权：AutoDL 查不到完整规格时采用 GLM 官网。相应新配置使用 `upstream_documented_authorized`，并写入非空 `capability_authorization`；该授权连同官网来源进入请求指纹和容量决议。预览可为 ready，但 `endpoint_capabilities_verified` 仍为 false。旧未授权配置继续拒绝，旧请求不改写。

AutoDL GLM-5.3-flash 页面列 `1000K` 上下文，未列最大输出和分档推理额度。按 [GLM 官方模型页](https://docs.z.ai/guides/vlm/glm-5.3-flash) 的 1M／128K 及 [Chat Completion 参数](https://docs.z.ai/api-reference/llm/chat-completion)，本次配置采用上下文 1000000、最大输出 131072，保留4096余量；不把迁移前档案的1048576当作当前API的额外授权。GLM-5.3-Flash 必须 `thinking.type=enabled`，允许 `reasoning_effort=low/high/max`，官网默认/推荐max；本次保留原low，核对容量不改变科研推理强度。官网未给出每档固定token数或独立 `budget_tokens` 参数，因此不编造独立推理配额；延续推理与正文共用输出预算的记账约定，正文没有单独保证的预留。[保留思维规则](https://docs.z.ai/guides/capabilities/thinking-mode)要求 `clear_thinking=false` 时完整按原顺序回传历史reasoning_content，当前配置及发送实现保留此行为。

完整消息、工具 schema、历史推理及协议封装形成后，计算 `min(端点最大输出, 上下文减输入及余量, 实际剩余资金可承担的输出)`。输入使用最终 canonical wire 的 UTF-8 字节数加 1024 的保守上界，**不是实际 tokenizer 或账单 token 数**；输出候选本身的序列化长度也参与计算。没有起步档、翻倍阶梯或最低输出地板。不能容纳完整输入和至少一个输出 token 时，零发送并保留诊断，不裁剪必需材料。

新请求在同一 SQLite 写事务中读取 campaign、生成／外评分账、任务及祖先额度，计算最大额度并预留；等待不会留下待发送操作或请求 blob。另一在途请求暂时占款时沿现有资源等待处理；结果未知及计量未知的旧预留不假定会释放。容量决议记录预算快照、完整 wire 哈希、价格、限制因素、费用上界和超时。HTTP 与外层调用共同采用 `900 × ceil(output_limit / 65536)` 秒，例如 393216 输出对应 5400 秒；这延续旧最大容量策略，不受旧固定档案的 900 秒限制。原有独立 16 MiB 响应捕获上限仍保留在决议中，超限保存失败、不静默截取或重发。

收到响应后按真实 usage 结算，不按最大分配额收费。保存请求重放只核对其原预算快照、参数和哈希；不会以今天的余额重算历史请求。明确未发送的原请求仍须通过原恢复协议和当时累计余额检查；结果未知、收到的截断响应均不重发。格式纠正保持原语义边界，新纠正的完整输入单独计算容量，费用和机会累计。

配置预览沿用 `live-preview`。下面的可选参数读取指定旧请求的完整输入并在拟用配置下做零发送计算，不改变旧任务、run、预算或请求，也不赋予重发资格：

```powershell
edara-framework live-preview --config PROPOSED_CONFIG --parser-config PARSER_CONFIG --papers-manifest PAPERS_MANIFEST --workspace WORKSPACE --run-id SAVED_RUN_ID --capacity-operation-id SAVED_OPERATION_ID
```

`--capacity-operation-id` 可重复。输出区分占位配置预览和 `saved_request_capacity`，后者含实际参数、费用预留上界、超时和完整容量决议，但不打印来源正文。私有外评输入不能通过此公共入口查看；外评发送仍经原资格和隔离入口。没有完整 Proposal 时不能将占位成本当成六请求或全流程费用预测。

P333-X10 容量验收当时停在下一次 run 之前；后续启动授权以当前 P333-X11 操作边界为准。第 24 次保持工程暂停、原响应和费用不变；仅 Policy 4096→16384 的旧启动方案已废弃。容量安装、预览与测试证据见 [最大容量工程记录](../evaluation/manifests/p333-maximum-capacity-engineering-v1.json)。

## P333-X9：提交诊断与原环境边界

新版本中的 `review_source_declaration` 表示原文已在真实读集但模型没有完整声明，诊断列出对象、路径、必需/声明/送达集合及差集。真实模式还核对最终保存请求及 provider-facing 消息中的原文和哈希。`unread_source` 保留给未交付或不可得的来源；不得将其当成可由程序补填的声明遗漏。有效科学负评照常形成 EvidenceGap。

Policy 按绑定反馈选择纠正；P333-X11 新 run 有可准入工作时不提供普通停止，旧协议的停止资格按其原绑定保留。不同缺陷的后继共享原模型、工具和费用剩余，祖先已用的格式修复资格不刷新。完全相同的失败不开放新调用；严格减少缺失项可继续使用剩余额度。成功后所有祖先失败仍保留，后续普通补证审核不继承过期纠正包。旧 stopped run 不使用新源码重新打开。

新建同一 campaign 的后继 Proposal 时，`live-run --predecessor-run-id PREDECESSOR_RUN_ID` 显式绑定已停止的前驱。也支持严格核实的暂停 Policy 截断前驱：原 owner 已退出，唯一未处理失败为 root Policy 的已收到且已结算截断，子任务均已提交或有正式处理记录，无未决调用或运行实验。该检查只读，不重发截断请求、不把暂停改成科学停止。首次安装科研进展附加结构前使用 SQLite backup API 保存一致性快照；`status`、`diagnose` 不安装或升级结构。兼容旧运行只作为历史工作导入，新代码拒绝对其重新派发、解暂停或发送；旧冻结环境仍可查看原 run。

科研修订按原材料、问题、动作和实际证据的稳定指纹准入，不再把 `candidate_revision_used`／`proposal_revision_used` 当作新协议的一次总额度。它们仅是历史事实；模型、工具、调用及共享资金额度仍在发送前检查。P333-X11 同时替换 Proposal 闭环中 acquire／resolve_gap 的固定无进展门槛；其他历史或实验流程的门槛不在本次范围。

候选、共同比较和联合 Method／Plan 终审的拟通过结果需要绑定同版本的独立挑战。挑战不读取初审结论，保留原材料和历史问题；有效负评进入科研修订。只有两份审核均无有效阻断项才能形成通过资格；偏好分歧不自动否决。初审与挑战的问题和义务按来源投影给作者，不能丢失同名问题。

来源综合和缺口处置的新任务包显式冻结 `eligible_evidence_ids`；`artifact_ids` 仍是完整可阅读集合，可能含原负评对象。输出采纳的 `ScienceDraft.artifact_ids` 必须属于合格集合；新 run 冻结 `edara.eligible-evidence/v1`，不能用缺字段回退到旧契约。旧包只读兼容。

对 `synthesize` 的 `unreviewed_evidence`，Policy 可以选择绑定原响应的作者纠正或停止。原稿、原审查意见、精确不可用对象、合格集合和材料状态进入新包；作者重写科学内容，程序不删引用、不改结论。这不是格式修复。纠正继承祖先剩余调用、工具、资金及已使用的格式修复机会；新证据/来源变化使旧纠正失效，同一稳定实质缺陷的准入保存在 campaign 附加表，不能换 run 重抽。合法新 anchor 提交后只解除旧提交失败的阻断，原失败、独立负评及来源 gap 均保留。暂不开放失败综合任务与补证任务并存的通用流程。

新包将两类作者纠正统一放在 `author_feedback`；旧 `synthesis_feedback` 只读转换。除了综合证据误用，还允许严格的提取额外字段情形：唯一完整原稿仅有顶层非空额外字段，原一次格式纠正只删除这些字段并已被内容保护拒绝，其余原稿和来源绑定有效。新作者由 Policy 派发，必须重新接收父任务实际读集的完整正文并建立自己的读集；原稿和失败纠正保持不变，已用格式机会仍消耗。同一原授权文档内容和输出契约上的同类缺陷，不能靠改字段名、措辞、局部回读、run 或源码标签刷新。

实际请求源文校验认识现有 working_memory 摘要封装，只核对成功 `read_span` 结构化回执及上下文原文哈希，跳过模型 notes。live 缺完整 provider-facing messages 时拒绝，不用声明或摘要文字替代真实交付。

## plan333 阶段 8：独立环境交接

真实 run 始终使用创建它的冻结安装环境，后续开发提交不替换旧环境。先以 `--help` 核对该环境入口，再按下列命令查询和控制；占位参数来自该次启动记录，不从当前开发目录猜测。

```powershell
edara-framework --help
edara-framework status --workspace WORKSPACE --run-id RUN_ID
edara-framework diagnose --workspace WORKSPACE --run-id RUN_ID
edara-framework inspect --workspace WORKSPACE --run-id RUN_ID --kind proposal
edara-framework pause --workspace WORKSPACE --run-id RUN_ID
edara-framework resume --workspace WORKSPACE --run-id RUN_ID --provider live
```

`status`、`diagnose` 和 `inspect` 只读；`pause` 阻止新发送，允许在途响应保存与结算；`resume --provider live` 是付费执行入口，只用于已授权、源码匹配且可恢复的原 run。工程失败需要新源码时，新建独立冻结尝试并沿用原 campaign，保留失败、未知预留和修订计数，不能用新 run 刷新预算。明确未发送的调用依原协议接续，结果未知的请求不重发。

已有报告的交付使用 `export --output OUTPUT --compiler-environment COMPILER_JSON`，随后 `verify-delivery --directory DELIVERY_DIRECTORY`；需要同时给 `--workspace` 和 `--run-id`。它要求已有受审报告快照，不能把只有 Proposal 的真实 run 转成受审报告。Proposal 通过 `inspect --kind proposal` 查看；外评投影由 `evaluate` 从当前合格版本构造。Study／报告演示的固定 profiles、真实模型实验未开放、报告模型为 fake 的限制见 [架构边界](ARCHITECTURE.md#plan333-阶段-8工程职责与当前能力边界)。

离线验收使用仓库 test runner，测试选择与证据分别见阶段 [7](../evaluation/manifests/p333-stage7-engineering-v1.json)、[8](../evaluation/manifests/p333-stage8-engineering-v1.json) 记录。新终态的一致性与零新增发送恢复合并核验一次，绑定该次冻结源码，不将旧终态回归当作新终态证据。

本轮阶段 8 已完成：第 16 次原环境完成 status/diagnose/inspect 和一次原终态控制重放，新增发送、费用及预留变化为零；独立 simulation 环境验证 pause/resume/status。第 16 次保留 `stopped`：来源绑定重审漏声明两项已完整交付的原引用，未通过提交；9 次原生本地回读及真实工具回执已保存。完整 Proposal 和外评均未完成，不再次 start 或重开该 run。后续已获准按 P333-X9 契约建立独立新尝试，不能补填旧引用或刷新已用机会。

## plan333 阶段 7：用户论文、运行预览与只读诊断

真实配置的 `material_protocol` 明确初始材料与后续补证：`initial_materials=user_provided` 使用操作者提供的 PDF，`supplemental_search=true` 仍允许任务授权范围内检索。`required_reference_ids` 记录本次必须说明处理情况的来源。它不修改公开案例的原协议，也不把已提供或已解析写成已读、已审查。固定材料配置须显式提供初始 PDF 并将补证开关设为 false；不支持关闭全部检索却又要求系统自行获取初始论文。

```powershell
edara-framework live-preview --config live-config.json --parser-config parser.json --papers-manifest papers.json
edara-framework live-run --workspace workspace-v6-live --campaign proposal-development --config live-config.json --parser-config parser.json --papers-manifest papers.json
edara-framework diagnose --workspace workspace-v6-live --run-id RUN_ID
```

`papers.json` 使用 `edara.user-papers/v1`：`documents` 中逐项提供 `reference_id`、`title`、`path`，以及可选的 `authors`、`doi`、`arxiv_id`、`version`、`expected_sha256`。路径只供操作端读取，模型收到来源目录和可回读位置；输入不能包含旧原子、审查或方案。启动前复制并解析原始材料，准备未完成时返回原 run 身份，不开始模型工作。导入和解析恢复沿用原回执，不通过再次检索制造来源事实。

导入后原始字节由本 run 保存，恢复使用原导入意图和回执，不依赖原文件仍在。重复提交同一批内容返回已有结果；同身份替换字节、来源或文献版本会被拒绝，不用新 run 隐藏旧失败或重置费用。导入的不同完整 PDF 与网络获取共享 campaign 全文额度，相同内容不重复计数；导入不增加远端检索次数。新建运行、准备未完成、恢复成功和科学接受分别查看。

材料任务先保存逐来源相关／排除判断与依据，再由独立 Reviewer 核对来源覆盖以及机制、基线、条件、限制、反证、相关工作六项需要。相关材料需实际回读；无法取得或依据不足时保留缺口。综合形成后仍可围绕开放缺口补证；新材料必须进入受影响候选的当前审查，不能靠旧结论绕过。已有 PDF 针对具体缺口的主动回读可重新进入提取，必须同时有正式工具回执和实际交付的片段；初始必读材料不自动派生新提取。恢复不会重复完成的同义务，读取或解析本身不算补证完成。

新请求中 `invalid_source_screening` 表示模型没有显式给出筛选依据，或依据与声明片段矛盾；原响应与费用继续保存，不调用格式修复替模型补选依据。它与原提交检查的 `unread_source` 分开：后者核对实际读集和精确来源。旧失败 run 不用新契约重开；后续尝试使用新冻结源码。阶段 7 的 `9d07fa4` 验收仍只覆盖该冻结版本，不将后续定向修复写成新全阶段验收。

新源码的来源审查若因 `uncertain_source` 被拒，Policy 可见 `source_review_feedback` 的原失败绑定与 `available/used/handled/unavailable` 状态。只有菜单提供的 review dispatch 才能启动一次独立返工；无需操作者更改失败或选材料。`used` 包括后继已准入、取消或再次失败，不能再派另一个 task 刷新机会；`handled` 必须有真实 recorded 后继审查。普通工程失败继续阻塞，原已 stopped run 不因此开放恢复。返工的源质量判断、后续补证或停止均仍由既有科研 Agent／Policy 决定。

来源返工菜单和准入现在使用同一科学失败范围；独立候选分支的失败仍阻塞该分支，不能让已选择的来源返工变成没有原反馈和继承额度的普通审查。候选／修订候选的材料输出契约也按实际消费者绑定类型 ID：`atom_id` 只选择当前授权、可用的技术原子，`evidence_ids` 只选择对应的 statement／relation。schema 与本地验证使用同一集合，错误 ID 不由格式修复自动替换，来源 Gate 保持原要求。

`catalog` 和 `acquire` 提供文档身份摘要及位置数量，使用 `locate(query, document_id, offset, limit)` 取位置页；默认 16 条、最多 32 条。需要继续查看时沿 `next_offset` 翻页，`total` 保留完整候选数量。目录不含正文，不增加实际阅读；正文仍通过 `read_span` 进入任务读集。

预览核对文件与 hash、本地解析环境和明确的模型配置，不转换 PDF、不联网、不读凭据、不创建 run。`technical_status=ready` 仅表示预检通过；`launch_status=awaiting_live_authorization` 表示预览没有检查或授予付费授权。默认预算不是授权；已获批准的 campaign 可使用显式执行命令，普通接续不要求重复批准。预算字段是硬上限，模型 quote 只对应预览占位消息，完整运行费用估计为空。

`diagnose` 只读保存事实，分别列出来源数、全文版本、实际回读、来源审查条目与独立 Reviewer 任务数、候选／比较／Method／Plan 精确版本、原审查问题、修订绑定、失败及费用。它不读取原始模型正文、推理文本或私有评价请求，不改变科学状态。六项外评分别保留有效数值、缺失原因和两家模型分歧，未完成不填零。诊断 hash 绑定本次可见事实；不同源码、材料协议或配置的开发尝试不能混作同条件重复实验。

阶段 7 的工程验收与真实 Proposal、外评完成分别记录。第 11 次试跑临时使用 GLM 生成及独立 GLM Reviewer，内部角色独立但模型家族相同，原 run 保持失败停点。用户已授权新冻结尝试恢复 DeepSeek 生成／摘要与 GLM Reviewer；以实际冻结配置为准，不修改旧 run 的模型。跨家族外评仍需合格 Proposal，不以同家族评分替代。自动接续继续 `PAUSED`；每次新尝试使用新启动目录，旧 release-ready 已被使用，不能据此再次 start。

## plan333 阶段 6：真实 Proposal 准备与隔离运行（实施中）

v6 新建工作区明确区分 `simulation` 和 `live`，不转换旧工作区。真实开发试跑使用独立冻结安装环境、D 盘缓存和产物目录；开发源码后续修改不能影响其恢复。以下路径参数均由操作者显式给出，不提交机器配置或凭据。

```powershell
edara-framework live-preview --config live-config.json --parser-config parser.json
edara-framework live-run --workspace workspace-v6-live --campaign proposal-development --config live-config.json --parser-config parser.json
edara-framework status --workspace workspace-v6-live --run-id RUN_ID
edara-framework pause --workspace workspace-v6-live --run-id RUN_ID
edara-framework resume --workspace workspace-v6-live --run-id RUN_ID --provider live
edara-framework evaluate --workspace workspace-v6-live --run-id RUN_ID --manifest-id MANIFEST_ID --private-reference answer.json --provider live
```

`live-preview` 核对明确配置、价格、容量及本地 Docling 资源，不发送模型请求。只有 `live-run` 或显式 live 恢复可以发送。角色模型由冻结配置统一注入，凭据仅引用指定环境变量；SDK、框架及 transport 不自动重试。完整 HTTP 返回先保存，再结算和解析。未知发送保留金额和必要的账户槽；完整格式失败最多一次显式修复，修复不能改变原上下文、工具、参数和科学内容。

在每次新建、无代理／重定向／连接重试的固定 HTTP transport 中，明确的 `ConnectError`／`ConnectTimeout` 发生于模型 HTTP 请求发送前，按 `edara.connect-before-http/v1` 记录连接阶段和异常类，进入原 `not_sent` 事务释放预留及发送槽；该分类不触发自动重试。写入、读取、协议异常和缺少阶段信息的整体超时仍为 `outcome_unknown`。旧版本已保存的未知记录不按诊断字符串追溯解冻。

宿主将 `not_sent` 保留在原任务及 checkpoint 停点，返回 `resource_waits` 中的 `resume_required=true`，不写成科研失败。当前宿主调用中，即使其他任务完成也不会重发；已在途任务仍可提交。确认连接恢复后，用原冻结环境显式 `resume`，沿用原操作身份和完整请求；Policy 的旧观察若已过期，交原准入检查记录 stale 后再观察。旧的已停止 run 不通过此修复重新打开，未知调用仍不能重发。

用户批准的免费文献 GET 例外由新冻结配置 `retrieval.release_closed_public_get_slots=true` 显式启用。仅在 HTTP 客户端上下文已正常完成关闭、请求属于无认证的公共文献 GET 且预留为零时，原事务保留 `outcome_unknown`、原失败、调用身份、费用和 rate event，同时追加关闭证据及释放回执，只将账户槽置为释放。关闭失败、进程直接退出或缺少证据时保持占槽；模型、摘要、Jev、Subject 和实验不能使用此例外。未知 PDF 的潜在全文名额也继续保留。

原请求仍禁止重发；准备和发送准入均检查共享的请求身份索引，改操作 ID、run、campaign、查询大小写／空白或来源短 ID 不能绕过。结果未知和原未知请求被拦截分别作为明确的工具结果返回，不伪装成空检索或来源证据；worker 可以选择其他独立查询。历史停点只能在独占 run 锁下，凭用户授权和经核对的本地关闭证据调用 `public_get.reconcile_stopped`，追加资源回执而不重开旧 run。禁止仅按异常文字或经过的时间释放槽位。

用户允许 AutoDL 未公布的能力参数采用 GLM 原厂官方说明，配置须标记 `capability_basis=upstream_documented`。这不代表 AutoDL 转接端点已经实测支持。价格仍采用 AutoDL 标准公开价格；人民币价格保存汇率日期、来源和换算方法，以整数微美元核算，结算估计与账户实际账单分开。实际端点拒绝保留原返回，不换模型或重发。

新 campaign 的生成／内部审查额度 24 USD、外评额度 6 USD、总额度 30 USD 同时生效，跨 run 共用同一组分项约束。每个任务的格式修复、摘要和未知预留都计入。外评仅接受生成已结束、版本当前且终审完整的 Proposal；六个独立请求使用冻结投影，私有参考仅进入其对应外评任务，不回流 Policy。重复评价入口继续原任务，不创建第二轮评分。

Policy 的实际请求携带从当前合法行动生成的 `oneOf` 契约；客户端使用同一契约核验后，Kernel 再检查当前状态。工作角色可明确配置 `tool_protocol=single_action_json/v1`：HTTP 使用 JSON 输出，不发送原生 tools；一个 `{tool, arguments}` 对象经确定性解码后交原 `create_agent` 的 typed tools 执行。原始响应和费用先记录，批次、未知工具与越权参数均在副作用前拒绝。执行工具参数错误保留原错误码、字段位置和异常链，不进入格式修复，也不自动将 `span_id` 改为 `document_id`。该协议不代表服务端支持 strict JSON Schema，模型输出仍可能被拒绝。

若文本动作后附带模型自写的工具结果，完整响应必须拒绝；不能截取首个 JSON 或把 `RESULT` 文字记成工具回执。已有 `tool_protocol=native` 使用原生 `tools/tool_calls` 和真实 tool-role 回执，保留参数、读集、预算和科学提交检查。GLM 的框架绑定将 `any/required` 选择转换为 `auto` 并移除未声明的 parallel 控制；供应商能力依据和转接端实测状态分开记录。协议调整进入新的冻结配置和独立尝试，原响应、失败及费用不变，不在旧 run 内自动回退。

经明确授权，新的科学／Proposal worker 可批量调用当前任务实际提供的本地 `read_span`、`read_artifact`、`catalog`、`artifacts`，以及明确使用本地 lexical selector 的 `locate`。同一事务先核对任务未取消、原依赖有效、全部参数与实际读取权限、唯一调用 ID、历史同 ID 参数及剩余工具额度；任一项不符，整批不准入。全部通过才登记工具授权，再由原 `create_agent` ToolNode 执行并产生真实回执；授权行不能冒充实际读集。同 ID 恢复不重复扣工具额度。`locate` 同时预检文档作用域、分页和冻结/实际 selector，仅 lexical 可批量；Jev 定位和 `rank_evidence/search/acquire`、科学 final 仍不能混入批次。定位返回元数据，不产生原文阅读回执；单行动 JSON 仍只允许一个动作。原生批次跨工作摘要的回执、原条件和审查约束另有定向验证，摘要文字不产生阅读或科学批准事实。

摘要请求仅有摘要指令和 `quoted_working_history` 数据消息，历史角色不会成为活动对话。模型只能返回 `working_summary` 与非空 `notes`，不能返回动作或工具回执字段。程序从真实工具结果及 checkpoint 索引维护回执；模型笔记不提供可信文档或片段引用。非法摘要先保存原响应和费用，再拒绝注入，不触发隐藏重试；恢复复用原操作及已保存响应。必需条件、反证、开放缺口和原审查意见继续独立注入。此修复不用于改写或重开旧冻结 run；本轮只授权工程修复及离线测试，真实 run、模型调用和自动接续保持暂停。

科学 worker 的 final schema 同时绑定已授权 `work_kind`：`acquire` 仅报告材料取得和读取情况；原子、陈述、关系由独立 `extract` 任务产生，审查结论由 `review` 任务产生。越权内容完整保留为失败，不删除字段冒充合法草稿，也不消耗仅用于格式错误的修复额度。格式错误返回具体字段路径，最终仍通过原 `ScienceDraft` 和统一提交接口检查。

Reviewer 的待审对象视图给出程序派生的 `required_source_span_ids`；关系的要求是其原子和陈述两端引用的并集。每项 `ReviewItem.span_ids` 须完整申报该范围，且只能引用实际送入任务的正文；顶层草稿引用和作者的执行依赖不能替代逐项申报。该规则同样适用于拒绝与依据不足。视图不写入科学制品，也不生成读取或审查事实；漏报仍由原提交检查拒绝，不自动补成通过。

Proposal 的 final schema 同样按任务类型要求精确对象：作者返回候选／Method／Plan，Reviewer 只返回对应 assessment／comparison／review；其他对象字段必须省略或为 null。`MaterialUse.atom_id` 指受审原子，`evidence_ids` 只指受审 statement／relation 制品，不能填原文 SpanRef、来源 ID 或原子自身。判断值使用契约中的原词，例如 `no_interaction`，理由写在独立字段。错误引用和失败审查不会自动映射或补成通过，旧停止记录继续保留。

默认 `status` 不输出真实请求、原始响应或思考内容，避免私有评价输入和未过滤检索内容进入生成侧。原账本保留完整记录。报告工程已通过独立验收，真实 Proposal 仍以实际产物和外评记录判断，不能用预检或工程测试代替。

工程故障后的独立诊断 run 必须继续使用原 campaign 和账户，保留旧 run 的失败、费用、未知预留及在途槽，启动前确认旧 run 已暂停或终止。用户已将本次开发试跑的检索／全文额度扩大为 200 次逻辑检索、100 个不同完整 PDF；24/6/30 USD 上限不变。额度在 campaign 首次配置后固定，所有新 run 使用同一总限额，账本汇总历史用量，不给每个新 run 重置额度。原运行恢复使用其原冻结环境；开发修复不覆盖旧安装。

全文按已保存响应中通过文件类型、完整性、大小和哈希检查的 PDF 内容去重；失败下载和相同 PDF 的重复获取分别保留记录，不增加不同全文数。解析成功、实际回读和科学接受另行判断。发送中、未知和已收响应但尚未分类的获取保守占用一个全文名额，准备中或确认未发送不占用；容量检查与发送认领在同一短事务内完成。首次启用此计数时，只从旧原始响应建立派生事实索引，不改写旧科研记录、调用、费用和未知预留。`status` 的 campaign `retrieval` 分别显示逻辑检索数、不同完整 PDF 数及待定数量。

`acquire/catalog/locate` 只返回来源和位置元数据；表格单元格和正文通过 `read_span` 进入实际读集。目录中见到一个位置不代表已经回读它，旧缺读草稿不会由目录修复自动升级为有效结果。

真实文献 HTTP 429 的原返回与共享账户冷却事实在同一次 capture 事务中保存，避免释放发送槽后才登记冷却的竞争窗口。有效 `Retry-After` 按秒数或 HTTP 日期解释；缺失或非法时采用冻结的 `retrieval.rate_limit_fallback_seconds`（默认 300 秒，这是本地策略，不是服务商承诺）。未来独立请求等待时不占费用预留、不增加发送次数；重复消费原响应不刷新截止时间，也不重发原请求。`status` 的 `provider_cooldowns` 显示当前相关账户截止点。该机制不会回填旧 429 或释放任何未知请求的在途槽。

Crossref 返回可以包含资助记录。来源目录保留其原始 `record_type`；合法的 grant 记录没有文章 `title` 时，按其唯一项目题名生成显示题名，不补作者、期刊或 PDF，也不将其标成论文。无法唯一解释的结构保留明确字段路径诊断，原始 HTTP 返回不改写。结构依据见 [Crossref grant 文档](https://www.crossref.org/documentation/schema-library/markup-guide-record-types/grants/)。

### 账户限额、并行上限与泄漏槽位

`LiveRunConfig.account_limits` 显式给出每个账户（模型账户以及 `literature:<provider>`，含 `pdf`）的并发与速率限额。键为 account_id，值沿用 `AccountLimits`：`concurrent`、`requests_per_second`、`requests_per_minute`、`tokens_per_minute`、`minimum_interval_seconds`、`cooldown_seconds`，数值边界由 pydantic 校验。留空（旧冻结配置缺少该键）等价于原固定常量：模型账户 `concurrent=2, requests_per_second=2, requests_per_minute=60, tokens_per_minute=4194304`，文献账户维持原值。配置非空时必须覆盖全部模型账户和由 `retrieval.providers` 加 `pdf` 派生的文献账户，否则 `live-preview`／`live-run` 返回 `not_ready` 并列出缺失键。`max_parallel_tasks`（默认 2，范围 1–8）是该 run 冻结配置给出的宿主 task graph 并行上限；没有冻结 live 配置的 run 继续使用原固定上限 2。

本地冷却策略不写入 accounts 行：账号行只保存窗口限额，配置里的 `cooldown_seconds` 只影响准入。模型账户的冷却复用文献 429 的同一张 `service_cooldowns` 事实表与同一读取入口；仅当已保存的原始 HTTP 返回为 429 或 503 时，为该账户登记一个 `cooldown_seconds`（默认 60 秒）的截止点，使下一次 claim 等待到该时刻。这不产生自动重发：`not_sent`／`unknown` 语义、原响应和 `send_count>=3` 上限都不变。`status` 的 `provider_cooldowns` 同时显示模型与文献账户仍有效的截止点。

```powershell
edara-framework account-limits --workspace workspace-v6-live
edara-framework account-limits --workspace workspace-v6-live --release-leaked --account model-account --operation-id OP_ID --reason "confirmed provider-side completion"
```

`account-limits` 默认只读（等价 `--show`）：打印 accounts 表每行的 account_id、rate_group 和限额数值，列出所有 `slot_active=1` 操作的 operation_id、run_id、phase、diagnostic，并把每个冻结配置 `account_limits` 与库内 `*` 行的差异列在 `configured_differences`。该命令不改写 accounts 表：差异只报告，不静默对齐，也不批量修改。`--release-leaked` 必须同时给出 `--account`、`--operation-id` 和 `--reason`，并且仅当该操作属于该账户、`phase='outcome_unknown'` 且 `slot_active=1` 时才把槽位置 0；其它情况一律报错拒绝，不能批量或静默释放。每次释放把操作身份、释放前后的 phase 与槽位、金额预留、send_count、时间及理由写入 `account_slot_releases` 不可变记录，每个 operation_id 至多一条。释放只归还账户槽位：金额预留、原响应、`outcome_unknown` 状态和不得重发的规则保持不变。

### 报告与交付入口

`report_proposal`、`report_stopped`、`report_negative`、`report_exploratory` 使用 fake 科研模型；后两项需要已准备的真实 Docker 环境。报告按精确快照读取来源和数值；目录可以显示分析及单元身份，只有工具回读才进入实际读集。汇总报告可以选择聚合值，逐单元结果仍保留并可回读。

```powershell
edara-framework compiler-check --environment compiler-environment.json
edara-framework export --workspace workspace-v6 --run-id RUN_ID --output deliveries --compiler-environment compiler-environment.json
edara-framework verify-delivery --directory deliveries/DELIVERY_ID
edara-framework inspect --workspace workspace-v6 --run-id RUN_ID --kind report_snapshot
```

编译只使用显式准备的 Tectonic、离线 bundle 和字体。Windows 深目录使用资源根下按原编译身份绑定的短临时路径，结果归档回原运行；临时位置不改变资源环境身份。发布前保存精确文件及费用快照，其他 run 后续结算不改变原发布请求；`inspect --kind export_operation` 可查看未完成的发布，`delivery` 只返回已发布回执。相同导出请求返回原回执。编译失败保留原稿和原失败包，修复资源后可显式指定 `--compile-attempt 1` 产生新的编译回执，最多三次；重复同一编号继续原身份，不触发科研或模型重跑。

阅读版显示依据截止点，不保证快照之后仍有效。当前导出检查相关依赖，`--historical` 允许明确标记的历史快照。交付包包含主张／数值映射、精确科学版本、必要来源、实现代码及运行和编译环境清单。评价专用资源只列身份和哈希，缺少这些受限资源时不能声称可仅凭交付包独立复算所有结果。

## plan333 阶段 5：实验资源、运行与恢复

本节对应已完成阶段 5 工程验收的 v5 入口。使用新工作区和新 run，旧 v1—v4 格式用对应冻结源码查看，不自动迁移或跨版本恢复。模型仅允许 fake；Docker 执行是真实本地计算，Subject 仅允许显式本机 HTTP 夹具。最终安装包的全部 8 个 profiles、预算场景及零新增调用恢复已验证，批次与源码见 [工程记录](../evaluation/manifests/p333-stage5-engineering-v1.json)。

### 安装与明确准备环境

核心环境使用 Python 3.12。已有核心环境添加实验锁即可；新的环境依次安装两份精确哈希锁，再安装项目：

```powershell
python -m pip install --require-hashes -r requirements/framework-stage0.lock
python -m pip install --require-hashes -r requirements/framework-experiments.lock
python -m pip install --no-deps --no-build-isolation -e .
edara-framework workspace-init --workspace ../framework-data/workspace-v5 --campaign study --limit-microusd 100000
```

`experiments` 可选依赖提供固定的 Docker SDK，Windows 另含固定 pywin32；核心依赖不随此安装升级。实验文件、回执、测试根及工作区均放在源码仓库外。核心包安装和镜像准备是两项检查，安装包成功不代表 Docker 已可执行。

Docker 端点必须显式给出。下例为 Windows Docker Desktop Linux Engine 的本机 pipe；其他环境使用其明确的本机 Unix socket，不使用环境默认端点。仅 `resource-prepare --pull` 可以在准备步骤拉取公开镜像：

```powershell
edara-framework resource-prepare --workspace ../framework-data/workspace-v5 --endpoint npipe:////./pipe/dockerDesktopLinuxEngine --image python:3.12-slim-bookworm --environment ../framework-data/resources/cpu-environment.json --pull
edara-framework resource-check --workspace ../framework-data/workspace-v5 --environment ../framework-data/resources/cpu-environment.json
```

已有本地镜像时省略 `--pull`。准备回执保存镜像不可变身份、平台、SDK、runner 哈希、依赖范围及 `purpose=environment_preparation`。`resource-check` 核对回执、当前 runner 和本地镜像，再将它绑定到工作区；不能静默替换已有环境。同一回执路径不能覆盖成其他环境。实验期间缺镜像、runner 变化或资源不完整会明确失败，不自动下载、安装或更新。当前 CPU 入口只支持预备镜像内的 Python 标准库。

### 新运行与查询

```powershell
edara-framework demo --workspace ../framework-data/workspace-v5 --campaign study --profile study_supported
edara-framework status --workspace ../framework-data/workspace-v5 --run-id <run-id>
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind commitment
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind study_job
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind result
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind analysis
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind verification
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind study
```

`demo --environment <receipt.json>` 可在建立 study run 前检查并绑定已有环境。查询还支持 `resource`、`spec`、`analysis_spec`、`implementation`、`repair`、`result_review`，以及阶段 3／4 的原查询；`--id` 指定精确对象。`status/inspect` 读取已存记录，不新发模型或 Subject 请求。

| profile | 已验收的固定输入和检验目的 |
| --- | --- |
| study_supported | 本地 CPU 收缩均值的配对误差计算和独立核验 |
| study_shift | 偏移数据产生有效负结果，使用继承科学额度修订，并在新数据上再验证 |
| study_boundary | 实际意义阈值附近的不确定判断 |
| study_corrupt | 重复独立单元等数据损坏，不冒充科学反证 |
| study_implementation_error | 实现缺陷、具体意见及技术修复 |
| study_two_repairs | 累计两次技术修复后仍有问题则停止 |
| study_exploratory | 看过结果后的新分析版本及暴露记录，保留原冻结分析 |
| study_api | 本机 HTTP 概率判断、Brier 分析及逐请求记录 |

### 本机 HTTP 夹具

在独立终端显式启动服务，保存其首行返回的完整 endpoint；保持该终端与 stdin 打开：

```powershell
python -m edara.framework.providers.subject_fixture --database ../framework-data/http-fixture/receptions.sqlite --mode normal
```

然后在运行终端使用刚返回的精确地址，不能换成任意本机端口或外部服务：

```powershell
edara-framework demo --workspace ../framework-data/workspace-v5 --campaign study --profile study_api --subject-endpoint http://127.0.0.1:<returned-port>/subject
```

服务控制输入 `{"action":"stop"}` 结束进程；故障验收另有 disconnect、barrier、exit、malformed、redirect 模式。barrier 使用显式 release 指令建立顺序，不靠长时间 sleep。接收库分别保存 reception 和 response_created；逐次接收数与结果数都要核对，不能仅看模型账本或去重后数量。

Subject 只收到白名单题目、获准上下文和显式允许的历史；真实请求字节进入账本，评价真值与参考实现不发送。transport 不读取环境代理或真实凭据，不跟随重定向。`study_api` 不需要 Docker 镜像；它仍共用 campaign、祖先额度及账户限流，每个请求只结算一次。

### 暂停、恢复与结果判断

```powershell
edara-framework pause --workspace ../framework-data/workspace-v5 --run-id <run-id>
edara-framework resume --workspace ../framework-data/workspace-v5 --run-id <run-id>
```

暂停阻止新的发送、创建及启动，已有容器可以继续运行；保存结果和结算不因暂停丢失。暂停不等于取消。取消由合法任务动作进入后端，先保留意图，再按实际终态记录；当前 CLI 没有单独的 `cancel` 命令。

恢复核对原源码和依赖。Docker 查找原名称／ID并核对完整绑定；启动结果未知时不补发，原容器消失且没有已归档输出时记录不可恢复。不要删除未收集容器后用同名新容器替代。HTTP 已保存响应复用；可能已发送却没有响应则保留 outcome_unknown、费用与必要在途槽，不因超时、重启或新批次释放。独立请求仍需通过剩余共享资源准入。

分别查看执行事实、数据有效性、复算状态与科学观察。异常 JSON 会保留原始字节和诊断；执行成功不表示数据有效，负面科学观察不表示执行失败。Proposal 的历史 not_run 不更新为 executed；当前实验和结果由 study 查询表达。

技术修复按原谱系最多两次；候选与 Method／Plan 科学变化继续使用原目标的一次候选修订和一次联动返修额度。仅修复分析代码可以复算同一原始数据；改指标、阈值、分析单位或排除规则必须生成明确的结果知情分析，新的确认性判断需要新数据。查看修复时同时检查原问题、精确版本、独立复审和未解事项。

### 本机数据目录与开发入口

机器路径配置留在仓库外，不提交绝对路径。当前部署通过持久用户环境、PowerShell 项目入口和明确登记的虚拟环境启动文件，把 uv／pip 缓存、新 Python 安装、下载、构建、输出、测试、临时文件和字节码统一放到数据盘；已指定的数据盘子目录继续保留。父子进程使用相同路径，写权限不足明确失败，不能悄悄回退系统盘。

本机 `edara-dev test -- ...` 调用仓库 `tools/test_runner.py`；`edara-dev build` 将 metadata、build、bdist 和临时文件放在独立构建目录，wheel 放在独立输出目录；`download` 使用独立下载目录。`framework` 和 `python` 面向当前项目，显式 `--repository` 可选择项目。新建虚拟环境需要登记到本机路径配置，并验证实际临时写入位置。冻结历史 run 必须使用其原安装环境，不能通过当前源码入口跨版本恢复。

Docker Desktop 虚拟磁盘使用官方磁盘位置设置迁移。迁移前停止新发送和新实验，保存可恢复停点、原始记录与费用；确认无运行容器后移动。迁移后核对镜像／容器／卷身份和可读性，再用原环境检查原运行及账本；确认副本完整后才清理原物理缓存。旧 Python 解释器若仍被冻结环境引用，应继续保留；无法核验的历史临时目录也不删除。

## plan333 阶段 4：方案运行与检查

本节是阶段 4 冻结源码和 v4 格式的操作记录；其入口当时已完成离线工程验收。以下 v4 命令应使用对应冻结安装，不用于当前 v5 CLI。阶段 1—4 记录均不自动迁移；Proposal 行为可在新 v5 工作区中新建 run 回归。

```powershell
edara-framework workspace-init --workspace ../framework-data/workspace-v4 --campaign proposal --limit-microusd 10000
edara-framework demo --workspace ../framework-data/workspace-v4 --campaign proposal --profile proposal_second_candidate
edara-framework inspect --workspace ../framework-data/workspace-v4 --run-id <run-id> --kind candidate
edara-framework inspect --workspace ../framework-data/workspace-v4 --run-id <run-id> --kind comparison
edara-framework inspect --workspace ../framework-data/workspace-v4 --run-id <run-id> --kind selection
edara-framework inspect --workspace ../framework-data/workspace-v4 --run-id <run-id> --kind proposal
edara-framework resume --workspace ../framework-data/workspace-v4 --run-id <run-id>
```

| profile | 合成输入与验收目的 |
| --- | --- |
| proposal_supported | 两个独立候选、比较、选中版本展开和终审 |
| proposal_second_candidate | 可见条件使第二候选更合适 |
| proposal_unknown | 科学 unknown 保留并转为具体验证义务 |
| proposal_composition_conflict | 单项有依据但有向组合破坏条件 |
| proposal_candidate_revision | 同一目标仅一次候选修订，另一候选原样保留 |
| proposal_linked_repair | Method 的信息边界问题联动修订 Plan 并重新审查 |
| proposal_backtracking | 终审要求独立复核，正式补证与来源审查后改变选择；另一候选及其评估保留 |
| proposal_insufficient | 依据不足和未完成审查分别记录 |
| proposal_budget | 默认 run 子额度 850 微美元；累计合成预算不足时停止新发送，可显式 --scope-limit 覆盖 |
| proposal_no_progress | 连续无科学进展后保存停止原因 |

inspect 增加 proposal、candidate、comparison、selection、revision、dependency、invalidation；可用 --id 读取指定版本。status 和 inspect 不调用模型，保留完整历史及 current 状态。快照同时提供 proposals、dependencies、invalidations，当前清单在 observation.research[].proposal.manifest。调用、停止原因、审查状态和实验 not_run 分开检查，不能仅凭进程退出码判断方案已接受。

pause 阻止新发送；resume 核验相同源码和依赖后按原身份继续。候选修订和方案返修额度继承目标谱系，恢复或新任务不刷新。科学修订通过新版本及失效记录表达；不通过回滚 checkpoint 撤销已记录事实。已保存的比较、选择和修订在 checkpoint 落后时复用；未知发送维持原预留和账户槽，不自动重发。

`decisions[].admission_status=stale` 表示保存的选择尚未获得执行准入；其后会形成新的观察与决定。`stale_execution` 回执保留下一次发送前发现输入过期的局部结果。取消后的提交显示 `rejected`，已发生费用仍保留。查看返修时同时检查原意见、`revision`、独立复审和当前 `manifest`，不要将作者的预期解决说明当成审查结论。

干净 wheel 的合并验收入口为 `tools/framework_proposal_verify.py`：使用新安装环境的 Python，显式提供 `--repo`、全新的 `--workspace`、`--output` 与 `--expected-source` 指纹。它禁止网络，执行全部 Proposal profiles，并在同一遍检查中核对不可变记录、数据库完整性与零新增调用恢复。输出和工作区保存在源码仓库外。

下文阶段 1—3 命令与格式是冻结历史说明；文献功能仍可在新 v5 工作区新建 run 验证。旧运行只能使用对应冻结源码。


## plan333 阶段 3：文献运行与检查

使用仓库外的新 v3 工作区，沿用 workspace-init/demo/status/pause/resume。文献 profile 为 `literature_supported`、`literature_contradicted`、`literature_empty`、`literature_fetch_failure`、`literature_insufficient`、`literature_jev`、`literature_summary`；远端服务和模型均为离线夹具，费用为合成值，实际付费为零。

```powershell
edara-framework workspace-init --workspace ../framework-data/workspace-v3 --campaign literature --limit-microusd 10000
edara-framework demo --workspace ../framework-data/workspace-v3 --campaign literature --profile literature_supported
edara-framework inspect --workspace ../framework-data/workspace-v3 --run-id <run-id> --kind source
edara-framework inspect --workspace ../framework-data/workspace-v3 --run-id <run-id> --kind review
edara-framework inspect --workspace ../framework-data/workspace-v3 --run-id <run-id> --kind span --id <span-id>
```

inspect 还支持 document、artifact、context、gap、search、focus；省略 ID 返回目录，span 必须提供精确 ID。status/inspect 不调用模型、获取或解析。源码变化后只能检查，不能用当前代码恢复旧 run；旧格式使用对应冻结版本。

真实 PDF 解析使用独立 Python 3.12 环境，按 `requirements/framework-parser.lock.txt` 安装精确版本，不安装到核心环境。资源准备显式执行 `tools/framework_parser_prepare.py --resources <new-resource-root> --download`，保存返回的 manifest SHA256。准备可下载公开模型，运行时只使用指定资源并禁网，清单同时绑定包版本和模型文件哈希。当前 OCR 资源配置为英文；其他扫描语言需单独准备和验收。

本地导入使用 `demo --profile literature_local --local-pdf <file.pdf> --parser-config <config.json>`，同时指定 workspace/campaign，可加 title/question。配置必须提供绝对 `python`、`resources` 和 `resources_sha256`，可选 `timeout` 秒数。原始字节在执行前保存到 run；恢复读取已保存字节与配置，不重读用户路径。worker 没有任意路径工具。该入口的科研模型仍为 fake，真实解析通过不代表文献判断正确。

原文和解析缓存完整保存。OCR 不确定、部分转换、缺资源和获取失败分别记录，不以摘要替代全文。解析超时/父进程退出结束子进程并释放 OS 槽；模型或 Jev 未知发送保留预留与账户槽，不自动重发。暂停阻止新发送，已保存响应可继续结算。

## plan333 阶段 2：共享工作区与恢复

入口为 `edara-framework` 或 `python -m edara.framework`，只接受 `--provider fake`。工作区必须显式指定并位于源码仓库外；不读取 `.env`、环境凭据、旧模型配置或旧运行记录。

```powershell
edara-framework workspace-init --workspace ../framework-data/workspace-v2 --campaign demo --limit-microusd 10000
edara-framework campaign-add --workspace ../framework-data/workspace-v2 --campaign second --limit-microusd 5000
edara-framework demo --workspace ../framework-data/workspace-v2 --campaign demo --profile concurrent_evidence
edara-framework status --workspace ../framework-data/workspace-v2 --run-id <run-id>
edara-framework pause --workspace ../framework-data/workspace-v2 --run-id <run-id>
edara-framework resume --workspace ../framework-data/workspace-v2 --run-id <run-id>
```

`workspace-init` 创建新目录、campaign 和默认 fake 账户，默认合成额度为 10000 微美元，账户名可用 `--account` 指定。`campaign-add` 要求明确额度，已有 campaign 不可借同名创建重置。`demo` 每次新建 run，必须绑定已有 campaign 与已配置账户；可设置 `--scope-limit`、`--account`、`--rate-group`，默认后两项为 fake/default。共享 campaign 的多个 run 累计使用同一额度；账户和 rate group 的程序化配置见 `Workspace.configure_account`。

| profile | 可见材料和行为 |
| --- | --- |
| `supplement_supported` | 条件未知，补证支持后形成待审查设计 |
| `supported` | 条件已满足，直接形成设计 |
| `contradicted` | 条件被反驳，保存理由后停止 |
| `supplement_contradicted` | 补证发现反证，再决策停止 |
| `no_progress` | 两次补证无目标相关进展，停止重复 |
| `concurrent_evidence` | 两个独立目标同时补证，先完成的结果先处理 |
| `concurrent_contradiction` | 两个目标分别得到支持与反证，各自记录结果 |
| `long_job` | 形成设计后提交持久 fake 实验；默认运行 60 秒，恢复时查询并收集 |

`status` 只读科研与调用快照，不打开执行图或实验后端；因此展示的是已保存 job 状态，不主动刷新远端事实。`pause` 阻止新的模型发送和实验提交，不自动取消已运行 job。`resume` 先验证源码，再明确解除暂停，按原身份继续；新建后即暂停、尚无 checkpoint 的 run 也可恢复。实验等待时 CLI 返回，稍后执行 resume 查询并接续，不用后台长 sleep 伪装持久运行。

stdout 输出 JSON，含 `run_id`、观察、决定、回执、事件、调用和共享资源快照；实际运行额外提供原生 checkpoint 的 `execution` 位置与 `resource_waits`。等待资源、暂停和未知结果分别保留事实，不等同于科研完成。草案为 `not_reviewed`，`scientific_acceptance=false`。合成模型调用通常计 20 微美元、发送前预留 60；这是非零模拟账本，`actual_paid_cost_microusd=0`，真实实验数为 0。

参数错误退出码为 2，入口或执行异常为 1；stderr JSON 含 `error.code` 和可用快照。任务自身被预算阻塞或发生未知发送时，宿主保留其状态并允许其他合法任务推进；检查 `observation.blocked_task_ids`、`calls`、`resource_waits`，不能仅凭 CLI 返回码判断全部任务完成。

恢复复用已保存响应和幂等提交回执。可能已发送但没有响应的操作不自动重发，也不会按超时释放费用预留或未知账户槽。费用计量不足继续保守预留；请求格式错误仍计费，没有自动修复调用。fake 实验后端明确支持幂等提交，因此提交回执丢失可用原提交键取回 job；这不构成模型未知发送重发许可。

源码身份绑定框架源码字节、复用基础模块、Python 及有效框架依赖版本。`resume` 拒绝不同源码身份；`status` 仍可查看已保存 v2 记录。阶段 1 的 `--run-dir` 格式不再由此 CLI 启动或续接，旧运行及冻结源码保留。

环境使用 Python 3.12 和 `requirements/framework-stage0.lock`。激活新环境后安装项目；测试先将 `EDARA_TEST_ROOT` 设为仓库外独立测试根，再运行 `python tools/test_runner.py run -- tests/framework -q`。不复制旧环境、不指向旧仓库。新增 CLI／打包变更需做 wheel 干净安装检查。本机位置与阶段 0 历史准备记录由被 Git 排除的交接文档保存。

## 迁移基线：旧系统操作

以下启动、恢复及付费配置仅用于各自历史版本，不构成本分支的新运行入口或付费授权。

## P222-X14：新版容量入口与零发送边界

四阶段新请求通过 `runtime_config.maximum_capacity_template(profile, billing_policy, campaign, config=...)` 或已核对的现有续接入口显式绑定 profile/v3。程序读取并校验能力；维护者依据实际端点资料登记，不运行自动搜文档 Agent，也不发送付费探测。合成示例见 `configs/model-capacity-v3.synthetic.example.json`：`.invalid` 端点和 pending 状态不能用于真实发送。

profile 只维护端点总上下文、最大输出及来源，不设置 `initial_max_tokens`。角色原字段仍服务于范围外阶段及历史重放，不能将它们误当四阶段新版请求的实际参数。完整输入后由共同 planner 计算额度、真实 wire 计费上界及按实际输出分档的超时。预览读取同一决议；仍需在真实发送前按最新账本原子准入。余额不足时不保留默认输出地板。

比较七次、其余三阶段各一次、全链十次额外请求上限不变，已用部分继续累计。截断后的额度必须确实增加，才可以 `expand_output` 发送；不要求翻倍。没有增益则走已授权固定子任务或保存停止。结构错误仍汇总诊断并有限修复，科学拒绝不靠容量状态修改。

当前 #2235 的 H1 已 received，H2 已 prepared/未 dispatched。不能直接改配置重启或修改 H2 参数。现有 `engineering_repair.preview(..., capacity_profile=...)` 生成版本化接管预览；`apply` 继承 campaign、原 window、祖先 scope、失败和未知费用，旧 writer 失去发送权，之后 `ensure_implementation_binding` 显式绑定 resume/v4。重复 apply 定位同一后继。本轮只在合成状态/隔离副本验证，真实 run 不执行接管。

原本地 driver、冻结源码、旧预览和账本保留；未来入口使用 `NativeResearchJSONModel.preview_call` 的 `capacity_decision`，不得复制旧 driver 的96000/131072断言。当前 AutoDL 能力未核实则预览报告 `not_ready`，不能把原厂规格、旧配置或一次成功请求当作端点上限。M4、JEV、Subject、真实案例和所有付费评价在本轮均停止；24/6/30 USD保持。

旧限制的消费者与归属见 `evaluation/manifests/p222-response-contract-engineering-v1.json` 中 `capacity_unification.legacy_limit_inventory`。网络 `read1(65536)`、科学字段长度、旧parts/staged Review及范围外角色不是本轮输出上限。

## P222-X13：历史 delivery/v1/v2 续接操作边界

只读诊断使用 `tools/ai_idea_bench.py response-diagnose --source-run ... --call-id ... --questions ... --output ...`；输出必须位于原 run 外，命令不读取隐藏答案、不发送模型请求，也不把通过诊断的草稿视为已接受选择。

续接使用现有 `engineering_repair.preview(..., response_recovery={source_call_id, diagnostic_questions})` 和 `apply`。先核对源 HEAD、完整响应、未完成 prepared request、来源兼容性、冻结代码和原 campaign 账本；每个问题必须绑定原输入 ObjectRef。只允许一次显式响应恢复窗口，重复请求定位既有后继；旧 writer 失去发送权。原响应、pending、失败和账单保持原样。

v9 只复制当前完整 head，保留经过一致性检查的投影，并对新转移做原生校验；中间恢复不再次重放整个历史。此检查明确标为 `checkpoint_integrity_and_new_transition`，不冒充最终完整审计。后继 writer 退出后，在同一冻结源码终态执行一次完整审计与保存响应重放。

完整审计用于核对工程一致性，不评价科研质量。普通失败或容量暂停默认只核对本次状态转移、来源、执行权和费用；尤其零发送且未产生新科学交付的停点，不因保存了停止记录就自动触发全历史重放。完整重放留到正式交付、发布或来源/历史一致性异常边界；若某轮另有明确的跨版本最终审计约定，只执行一次，并说明其耗时与用途。

恢复预览中的 `capacity_reauthorization_required` 不是容量通过结论。启动前应通过 `NativeResearchJSONModel.preview_call` 渲染当前任务的完整请求，记录来源、实际消息与参数哈希、输入计数、输出和安全余量；发送使用同一准备路径并重新核对。该旧版取消固定16384输入补救预留，仍沿用原输入上限（新版X14不适用）；每次实际补救再次检查完整容量，放不下则零发送停止。预览不预留费用，也不保证尚未产生的补救响应一定能容纳。

从 #2191 零发送停点续接时使用已有 `runtime.resume_run` 原地续接，继承同一 run、执行 scope、祖先费用、prepared 工作和响应窗口；新冻结目录仅隔离执行源码与输出，不建立新的 campaign、恢复模块或补救额度。启动前验证已保存终态审计的身份及当前状态、执行权与账本，不重复审计同一历史终态。新科学交付完成后才在新的冻结终态合并一次完整审计和保存证据重放。

历史冻结017ac9f停在#2218/context_management_blocked：首发已通过且真实发送，模型输出耗尽后，旧v3再生成的输入表示超限而零发送停止。不得重新运行已留launch/result的本地driver或增加新窗口。诊断快照使用的宽松上限可能使其计数不同于96k下最后尝试的表示；报告必须区分快照、实际构造和离线what-if，不能把只读重编码成功写成补救已执行。普通失败终态只核对新事件/对象、原生绑定和费用。

旧 `response-delivery/v1` 仍为四阶段各一次额外补救。历史显式 v2 使用比较七次、Method/Plan/Reviewer 各一次、全链十次的额外请求上限；一次候选科学修订不刷新这些额度。比较没有合法扩容时跳过完整重试，改为固定 H1/H2/joint 子任务，每项最多一次定向修复；成功核查保留，失败核查单独修复。每次发送必须绑定具体变化，不能因额度尚余而重复相同失败。不启动付费上下文助手，不提高 96000 输入上限，不自动换模型、推理档或温度。

扩容预览的候选上限是 65536；同一转接端点的能力、授权和当前完整消息空间必须同时支持。原厂规格不直接证明转接端点能力，不发送付费能力探测。无法确认扩容时应预览固定子任务；其请求也须单独经过完整容量和费用准入。收到但无最终正文的响应不当作未发送，更不能把其推理内容当作合格核查。

完整目标放不下时，不能把部分输出增长当作扩容成功。跳过完整补救后，H1/H2/joint 最多各两次；未用的完整补救不能转给子任务。一次发送前容量拒绝不消耗调用额度，也不构成原样再检查一次的理由。成功核查从原调用复用；单个核查用完定向修复后仍失败，可以保存另一个独立核查，但不能伪造共同选择。当前案例的32768授权仍不支持完整65536目标；获准发送的H1再次截断，不能原样重发。

固定比较已收到响应但不能完成时，核对失败反馈中的已完成核查引用、原请求/响应和规范化记录；它们应在暂停前保存。此出口不再追加 Policy 调用或刷新子任务额度。没有完整 JSON 对象的补救与已有完整草稿的局部修复分开：前者从固定原输入重生成，后者只修改诊断允许的字段。

有限补救后仍不能交付时保存原始失败和准确的未完成状态。允许有明确未知的方案，最终 Reviewer 的 `open_issues` 可如实交付，不为获得 accepted 自动循环。无可选候选、容量不足、费用不足或权属/来源不明时停止，不能自动再开恢复窗口。

当前 AI Idea Bench 案例沿用累计30 USD：生成及内部审查24 USD、外评预留6 USD。用户批准的ee5ff229续接已在#2235/user_paused停止：H1仅推理截断，复核发现单候选任务仍包含全比较提示，故通过既有cooperative_pause停止；H2仅prepared且未dispatch。其发送前预留在暂停后保守记为billing_uncertain，记录中必须区分调用日志与费用状态，不擅自退账或把账本attempt数当作发送数。尚无合格方案，外评只保存not_sent。M4、JEV、Subject和新增付费诊断保持停止。当前执行状态以 `plan222.md` 顶部为准，以下各X10–X12记录属于原版本历史。

## P222-X12：从 Policy 停滞续接机械编码

若唯一已验证动作是已授权再生的无损编码，可冻结含新机械规则的源码后原地 resume。保留 Policy 停滞、全部响应和累计费用；新原生自动 turn 不发送第四次 Policy 请求，不刷新科学额度。当前案例仍保持 config/v1 和累计 24/6/30 USD，生成退出后验证交付，再评分，最后冻结账本审计。

## P222-X11：保留输入编码后续接比较

若原生输出截断已经获准 `output_compact`，而完整再生输入因旧编码超过上限，可在新冻结源码的显式 resume 绑定后由 Policy 选择 `context.reencode`。该动作只重编码完整保存输入，零模型调用；随后仍执行原 operation、原模型、原预算和有限再生。不能从截断推理文本补写比较结论，不能覆盖旧响应或新建预算。生成 writer 退出后再导出和评分；最终审计在生成及外评账本均固定后合并一次。

## P222-X9：离线组合机制版本

新任务使用显式 `edara.condition-aware-proposal-config/v2`；对应作者 `condition-aware-v3`、计划 `research-proposal-v3` 和 Review `research-proposal-review-v2`。只在新任务或正式兼容恢复中启用，不能改写活跃任务的配置或旧制品版本。本轮当前开发案例保持原冻结源码和配置；组合检查、目标相关进展及诊断工具在隔离工作区实施，收益需后续付费评测另行验证。

组合检查复用既有 compose/select 请求，没有增加候选数量、独立模型调用或候选修订次数；实际补证仍会消耗原有检索、阅读和审查预算。三臂六输入诊断只准备离线流程、固定公开输入、隔离参考判断及费用上界；不得据此自动启动 18 个付费 episode。原生成 24 USD、外评 6 USD 的额度不供新增诊断使用。

Review 补证仅在当前 verified 审查存在 open request_evidence issue 时提供，复用有界 modern/v1 的请求／返回流程，目标字段固定 issues。未返回请求、未完成节点、同语义次数、无进展及硬费用额度仍阻止继续；不能通过改写 question、切换 ledger 字段或使用 developing/v2 刷新额度。目标无法由已有出处定位时返回材料及 unknown，后续独立审查判断是否影响方案；不自动关闭 issue 或判定方向失败。

## P222-X7：研究方案开发案例

使用 `template('proposal-prefix', proposal_rubrics=True, policy_source_context=True)`，另设 `condition_aware_proposal={schema_version:'edara.condition-aware-proposal-config/v1', delivery:'research_proposal', requirements:[...]}`。`requirements` 写任务的方案交付要求。固定参考实验再设置经校验的 `fixed_literature` 配置，绑定允许论文元数据、本地 PDF 哈希、文件大小与获取失败。不要把目标答案目录交给生成端；不配置 Subject、准备环境或实际实验任务。

新作者使用 `condition-aware-v2`（问题、双候选、方法）及 `research-proposal-v2`（计划），显式说明 Rubrics 的路径相对于各自 payload；比较和 Review 保持原版本。旧请求依保存提示精确重建，不自动套用新说明。更换代码不能解除已冻结的上下文阻塞，也不能直接更换其编码：编码必须在原调用历史中有授权，或经相应正式恢复契约绑定。首例 #1940 的只读无损尺寸检查不构成恢复授权或完成证明；不得修改旧请求、重置次数或重建 campaign 来越过停点。

固定目录的论文身份采用与原生搜索、合并相同的规范化规则（例如 DOI 大小写）；获取仍要求全部稳定标识和版本路由匹配，且校验原 PDF 的路径、大小和 SHA256。新的条件感知 Proposal 配置只接纳其冻结角色、端点和定价表中明确登记的响应模型别名。工程恢复保留原请求、已收响应和费用，另建冻结源码目录，经原生 resume 绑定新实现；不得覆盖运行中的源码或借恢复重新计费已收响应。

首例生成与审查共用独立美元 campaign，预先确定 run ID 并将其 scope 固定为最多 24,000,000 microusd；`ai-idea-bench-evaluation` scope 最多 6,000,000，总上限 30,000,000。主 policy 与 hard budget 采用同一总上限，各阶段实际发送仍受 scope 约束。冻结显式模型标识、单价来源日期、请求参数与调用上限，不能静默替换模型。生成 writer 关闭后才能开启评价 writer；旧 M4/JEV 不恢复，费用独立。

P222-X8 的 continuation 继承原生成子额度；查看 `scope_budget_summary()` 的全部 `allocations`，不能只用当前 scope 的费用推算余额。新预算快照使用 `effective-budget-evidence/v2` 保存祖先归属，Policy 和发送均受累计余额约束。费用读取不得把未结算的 `reserved` 自动转成失败；需保留原状态或明确报告未评估的部分。

`evidence_ready` 续接使用显式 wire encoding 的 checkpoint preview v4，再按该预览恢复至新的绝对目录。源 latest head 的失败、消耗及原始 pending 随 v8 作为诊断保存，科学输入来自兼容前缀。先核对无活动 writer、原账本无未结算预留、冻结源码和逐文件失效声明；预览变化必须重新核对，不接受旧预览。恢复默认保持暂停，唯一后继经原生 resume 执行；同一恢复请求复用已经完成的后继，不创建第二个 writer。新 anchor 首次输出后至多一次结构修复，同类失败耗尽即停止。

已审计的旧终态不例行重扫；恢复保留目标前缀打开时必要的 Gate 校验。新冻结源码的最终 `store.verify()` 与保存证据重放合并一次。旧 source 的审计与后继审计分别绑定各自源码和 head，不能相互代替。

已经建立 v8 后继、且问题综合已完成的候选输出故障，优先从准确停点原生 resume，不再次回退 Evidence 检查点刷新额度。将修复源码和执行记录冻结在新的独立目录，原 run 通过 `resume_implementation` 绑定源码并追加事件；保留原配置、执行 scope、祖先、已收响应和旧失败。生成 Rubrics envelope 的结构错误可归入既有有界输出修复，但存储错误和来源错误不能一并吞掉。新的 frozen 目录不代表新的 run 或 campaign，评价命令的 `--source-run` 必须指向实际继续追加的原生 run。

三次候选结构修复耗尽后，普通 resume 不再发送 compose。P222-X10 登记的 `conditioned-id-delivery/v1` 只允许对最新已提交失败响应进行限定标识变换：先验证完整来源和科学内容不变，再由原生 Policy 选择一次工作后继。新选择使用 `work-successor-selection/v2`、复用记录使用 `model-output-reuse/v3`，分别绑定原失败、映射和新执行；其他版本仍按原契约读取。转换失败即停止，没有新的修复额度。保留原成本与失败次数，确定性交付零费用，Policy 和后续科学步骤照常受累计预算限制。

新版恢复为 staging 创建运行目录外的新空临时审计缓存：投影重建先完整执行 Gate 并校验字节，紧接着的 opening audit 复用本次领域校验，只重复完整性检查。缓存绑定源码、validator、运行路径和 head；不导入旧审计 JSON，child 关闭后清理缓存。这不会改变已经冻结并启动的旧恢复过程。

先通过定向测试，再冻结 package 源码、评测脚本、topic、config、材料清单与实际运行标识。Windows 原生解析使用仓库外 ASCII 路径；Campaign 测试需设置 `EDARA_TEST_ROOT` 为仓库外 D 盘路径，并经 `python tools/test_runner.py run -- ...` 执行。保留首次失败及修复后的补验，不能把补验写成一次全绿。

评测入口 `python tools/ai_idea_bench.py` 提供 `prepare`、`bind-fulltexts`、`export`、`preview`、`evaluate`，参数见 `--help`。`export/preview/evaluate` 从 `--source-run` 的实际 native 交付重新推导，不能导入任意成品 JSON 冒充完成。评价配置添加两个 `benchmark_judges`（judge_id、model_family、role），对应完整显式 role 配置；生成端配置不得包含隐藏答案。`preview` 不调用模型；`evaluate --replay-only` 只消费保存响应，缺失或未知发送不重发。外部评委只接收方案和公开来源，不接收内部 Reviewer 及比较评级。

研究方案 reviewed 可以有 open_issues，实验状态始终 not_run。无有效方案则保留 incomplete 案例与未评分项；预算不足保存现场，不换案例、不增加预算。终态只对同一冻结源码执行一次完整 `store.verify()`，同时确认 ledger、run 制品和 head 未改变，以此合并最终审计和零网络保存证据重放。

本文件说明操作方式；研究顺序及授权预算见 [长期计划](plan.md)，领域规则见 [架构](ARCHITECTURE.md)。原始 run、来源、响应和费用放在仓库外。P24-X18/P24-X19 已完成离线工程验收，结果见 [恢复验收](../evaluation/manifests/p24-x18-x19-recovery-acceptance-v1.json)。此前至设计复核的真实续接授权属于历史阶段；原 JEV run、原账本和自动跟进继续停止。P222-X6 的新 topic 任务具有独立的首轮实验授权和新 campaign。

## P222-X6：从 topic 执行一次实验

调用 `runtime_config.template('exploratory-experiment', proposal_rubrics=True, policy_source_context=True, preparation_workspace=True, resource_discovery=True, prepared_subject_data=True)`，填写重新核实的模型身份、价格、解析资源和固定 CPU 镜像。三个研究角色及所有 Subject 使用同一个新 campaign；Subject 配置中的 ledger 路径及 billing policy 必须一致。默认不启用在线 Judge。原 JEV 的停止约束不因新任务授权改变。

工程 runner `evaluation/p222_m4_pilot.py` 提供 `prepare`、`probe`、`freeze`、`run`、`replay`。真实运行先完成联合 fake 验收，再冻结全部包源码；从仓库外 topic 新建任务，不导入旧 Proposal 或批准。所有失败与探针费用计入同一预算。`replay` 必须使用该 run 的冻结源码，只读执行完整 `store.verify()`，不装配 live ports。

首轮边界建立后，修改数据、提示、模型或日程不能开启第二次采集。相同请求可按原日志恢复，兼容的分析修复可复用采集；丢失已有响应的早期检查点不能作为续接起点。`first_result_decision_saved` 表示已保存下一步决定并暂停，普通 resume 会拒绝越界。科学拒绝、预算或能力停点均应保留，不能报告 M4 流程完成。

`direction_control_finish_exploration` 的 `completed` 只表示探索任务已结束。历史 M4 尝试在 Proposal 前以此终止，没有结果 Review 或首轮实验决定。入口修复保留历史菜单；恢复前仍须运行检查点兼容预览。若后续方向切换已退休原证据，不能回滚复活该检查点；零 Subject 时可在同一授权 campaign 下从 topic 新开尝试，绑定旧终态、失败、费用和累计下载，不导入旧批准。

输入超出保守配置、而同一模型已有更大公开容量时，可在兼容检查点的暂停续接分支使用现有 `model-capacity` v2 预览与授权。精确身份、来源日期、输入容量与输出限制单独保存；原配置、请求和费用不改写。授予容量本身不发送请求，也不解除首轮边界。资源检查 v2 按保存搜索分批前进，每批最多 `max_inspections` 个，历史失败保留；不修改旧搜索轮数或旧检查结果。

资源检查 v3 可对尚未收到正文的瞬时连接失败重试一次，每次都占用原网络额度并保存回执。恢复时通过正式实现绑定采用新 Skill 版本，旧暂停和原失败不改写；不能把已保存的 HTTP 拒绝或科学拒绝换成连接错误。实际重试和复用必须能在完整 `store.verify()` 中由保存响应重建。

检查 v4 的 Policy 菜单显示保存搜索中剩余候选及下一批；选择作者 v3 可返回 `inspect_more`，继续同一轮的有界检查。先前明确 `stop` 不会因此变成继续。因材料视图缺失而恢复时，保留原菜单、暂停和费用，并用新冻结源码在原生实现绑定后继续；不人工选择数据或代写适用性结论。

prepared Subject 任务可在原生实现绑定后采用环境安装 v3：对旧 v2 非 OOM 的安装超时，Policy 可选择一次同挂载暂存恢复，保留原 wheel、镜像、CPU／内存／超时及失败操作。Hypothesis v3 的明确路径根契约也仅为已证明的 v2 `/payload/...` 错误提供一次新策略入口；相同输入已执行 v3 后不能再次以旧失败刷新额度。原模型内容与科学验证器保持权威，不能把格式恢复记成科学通过。

Method v4 将既有准备数据上限 1 MiB／256 项明确交给作者。旧 v3 若只因超过字节上限失败，其余 JSON、仅作者可见和实验设计前完成条件正确，可由 Policy 选择一次新契约恢复；不得改写失败输出或直接代填科学方法。连接等待的计时修复沿用原截止时间；只有原生发送门证明未发送的请求，才可按现有恢复协议复用原请求与预留。

prepared Subject 的新 Method v5 提示作者在现有准备验收 `json_equals.expected` 中保存自己确定的参数及其 JSON 类型，供科学定义绑定准确的标量路径；不能将数值绑定到整段文字，也不能将预算绑定到 ExperimentPlan 中不存在的字段。science v3 使用当前 input 的 Hypothesis、Method 和 commitment；祖先作者修订材料不再重复注入 system，直接科学修订仍保留原问题、引用和义务。科学验证器不变。旧 Method v3/v4 与 science v1/v2 请求按保存版本重建，升级不会刷新原来的一次恢复额度。

science v4 明确前置阶段仅评估已声明的设计、准备规则及独立验收计划；未来准备产物、实际可用数量和完整 ExperimentPlan 尚未生成，本身不构成工程缺口。`independent_samples` 是来源作者明确声明的计划独立单位数，不能从范围、上限或重复数推算；来源缺少该定义仍回交作者。完整计划出现后核对显式 experiment 参数绑定，当前未实现顶层计划样本数与实际数量的专用自动比较。真实来源冲突仍阻断，旧诊断不删除，science v1–v3 请求保持原样。

前置 engineering stop 不能遮蔽修复其当前 Method 的显式原生请求。新源码仅将准确匹配该 Method 的唯一 operator v1 请求及其自有格式修复交给现有 Policy 菜单；自动动作核对请求归属，菜单只保留该请求的 Method 材料和暂停。无关 continuation、下游动作和 budget stop 不获得入口；准备、科学 Review 和发送 Gate 不变。历史菜单按 source manifest 保持原停止语义，恢复不创建重复修订请求。Policy 已选中的 ready 格式修复同样按准确请求归属和原 node blockers 执行，不能只接通菜单而漏掉执行；v18/v19 旧源码语义继续保留。

`preparation_budget_insufficient` 可能发生在 science.define 的发送前：完整段计算还包括作者、可行性 Review、准备、采集和历史最高分析预留，不能仅用 campaign 尚有余额判断可以续跑。保留已冻结 Policy 分配、prepared 请求及账本保守占用；现有通用研究修订要求空闲模型边界，普通 resume 不会重新分配资金。用户明确追加总预算时，可通过 `amend_usd_campaign_funding` 绑定原账本哈希追加额度；原 manifest、价格、失败和原费用快照保留。完整段重新满足预算门后，才恢复原未发送请求。追加总额本身不改 task 的原硬上限、科学分配或首轮停止边界；不能编辑旧请求或清除费用来通过发送门。

非终态工程恢复使用独立冻结源码目录和 `evaluation/p222_m4_pilot.py resume --output <recovery-evidence> --run-dir <existing-run>`，账本与配置沿用原任务；对应 `replay` 使用相同参数和冻结源码。终态不通过普通 resume 重开。已发出的调用先落盘或保留未知费用，再恢复或新开；不要并行启动同一 campaign 的 writer。资源作者 v2 由 prepared Subject 配置启用，旧 prepared invocation 继续按保存的 v1 重建，不能用新输入替换历史响应。

追加预算后的原生未发送请求仍使用原 reservation。只有准确匹配保存的 prepared 请求、发送状态和账本所有权，才允许追加恢复授权及结算 witness；历史已完成项不能变化。旧费用快照和未知上界记录保留，实际结算通过 witness 接入完整审计和离线 captured policy_files，不创建重复费用。

普通工程恢复使用 `--defer-intermediate-audit`：中间暂停只保存 `run-pause.json`，其中标记审计尚未完成。完整审计只在最终交付或证据一致性异常时执行，不在每次修复后重复。新版 runner 在首轮结果决定或 completed 后先关闭 live runtime，再一次执行冻结源码的只读 `store.verify()`，同时保存 `replay-result.json` 和引用它的 `run-result.json`；交付直接使用这份回执，不再对同一终态重复重放。旧冻结入口保留原行为，中间暂停回执不能冒充最终验收。

## P222-X5：自主资源发现

使用 `runtime_config.template('resource-preparation')` 生成新配置，再填写 Policy、作者、独立 Reviewer、已核实价格、campaign 和已有 CPU 镜像 digest。该目标启用发现与准备工作区；普通 `exploratory-experiment` 使用 `template(..., resource_discovery=True, preparation_workspace=True)` 显式开启。创建走原 `research run` 入口；不要修改历史 config capsule 来升级。工程目标不需要 Subject 或 PDF 解析资源。

HF `search` 是数据集名称片段匹配，不是多关键词全文检索。作者仍须比较候选并说明选择依据；使用条件不足、无合适文件、缺 wheel 或冲突时保存诊断，调整需求或停止。源码构建、任意 Dockerfile、GPU 和容器模型 API 尚不支持。

默认每任务下载上限 1 GiB、单文件 256 MiB，搜索、说明、metadata、wheel、重定向、失败和重复传输均计入。X5 两条真实任务另建共享 20 USD campaign，合计最多 2 GiB，包含失败、修复、补跑和未知费用；不继承下文 X3/X4 历史余额。补验须从原任务额度扣除已用及未知网络开销，费用继续记入同一账本。

原生 runner 为 `evaluation/resource_discovery_pilot.py`：`prepare` 冻结配置、topic、源码和新 campaign；`run --source github` 或 `huggingface` 执行；`replay` 只读完整审计，不构造 live ports，不发送模型、不下载、不创建或启动容器。输出位于仓库外。源码或提示改变后保留旧快照与旧运行，历史审计使用原冻结源码，不能用新提示解释旧请求。未知结果使用原恢复协议，不能默默重发。

共享 campaign 的两条任务顺序执行，排他锁会拒绝并发写账本。GitHub 搜索与核心 API 的匿名额度分开计算；检查本地原始响应中的 `X-RateLimit-Remaining`、`X-RateLimit-Reset` 和 `Retry-After`，不要把搜索成功理解为文件检查额度仍可用。获取失败记录保留本地异常栈的位置，区分 HTTP 状态与本地错误；已保存的失败不会静默重发。

验收 runner 的新配置为作者及 Reviewer 预留 32768 输出、96000 输入上界，保持固定角色身份和价格；旧配置及交付次数不原地放宽。达到输出上限、安装超时或来源不合格时保留原证据。新的资源版本可以引用原 Agent 的选择及真实失败反馈；仍须通过原生查询、身份核验、独立审查和准备验收，并扣除此前全部用量。

验收 v14 在新任务冻结作者 `request_options.reasoning_effort=low`，沿用 DeepSeek 作者、GLM Reviewer 与原价格；此前默认 high 的调用、输出截断和格式失败保留。该参数来自提供商的官方接口，不改写旧配置。准备提示版本兼容只重建已保存的两种文本，不重发模型或修改原始响应。

原 JEV 与自动跟进保持停止。实际结果、失败和补验见评价记录；未提交工作树不提供假的实现或回退 commit。

## P222-X3 / X4：独立对照与准备工作区（历史轮次）

新任务可通过 `template(..., preparation_workspace=True)` 冻结多文件准备 v2；原配置不能通过修改历史 capsule 升级。容器仍使用已登记 digest 镜像、明确资源 grant 和完整 wheel lock。Docker 不可用时保留阻塞，不能改用宿主执行。源文件、环境文件、日志和结果均应按保存身份核验后重用。

离线上下文对照入口为 `tools/compare_policy_context.py`：依次 `freeze-suite --protocol equal-capacity-v3`、`preview`、`run --split development`、检查开发结果后 `freeze-development`，最后 `run --split check`。传入独立配置、suite 和仓库外 root；配置使用已有 campaign，scope 为 `p222-m2-context`。相同目录恢复复用保存响应，未知发送不自动重发。修改策略须新版本并保留旧失败；参考答案不得进入模型输入。历史 v1/v2 只用于省略压力开发检查，不能用其不等的可选容量推导公平对照结论。

真实准备组件验收入口为 `tools/run_preparation_workspace_pilot.py`，参数为 `--config`、`--output`、`--numpy-resource`、`--docker`、`--context` 和 `--image`。`--prepare-only` 冻结工程输入；`--environment-only` 通过明确 grant 获取固定 wheel 并在容器离线安装，不调用模型。随后去掉该选项执行两个模型编程任务及独立故障夹具。输出目录须在仓库外；`reports/` 保留不可变报告，`report.json` 仅指向最新报告。该入口生成组件证据，未替代原生科研调度。

组件 runner 的容器时限通过 `--timeout-seconds` 冻结，范围 1–600 秒；已有规格不能原地换时限。完整角色输入默认上界 120000，显式配置可提高到 512000，须先核对真实端点容量，不能省略环境文件清单来适配。保存的响应明确因输出长度截断时，可用重复的 `--completion-limit NAME=TOKENS` 定点扩大到不超过 32768；保留原响应、费用和原 manifest，并追加绑定旧响应及新 runner 源码的 continuation。相同输入的其余响应直接复用，未知发送不允许换额度重发。扩大作者上限仍需预留完整后续审查费用，不能刷新代码修订次数。

如果已保存的生成响应是完整文件映射、仅缺少 `files` 外层，可显式使用 `--wrap-files-call NAME`。该操作只增加 JSON 包装，不改任何代码字节或原响应，保存单独格式修复制品及哈希，费用为 0、代码修订次数不变；随后仍须独立审查和实际执行。没有该选项时，原字段错误继续明确拒绝；不适用于缺文件、路径非法或需要修改代码的响应。

2026-10-09 的真实 NumPy 运行暴露了文件清单排序差异：文件及哈希相同，但 `Path` 与完整字符串顺序不同。`--binding-order-fix` 仅允许已登记的单一验证器源码哈希转换，其余源码、规格和输入必须一致；原 operation 与 binding 哈希保留，恢复只读复用已完成结果。这不是通用源码迁移开关。未知请求的补发则必须有单独的明确用户授权、准确原请求及账本绑定；每次授权最多一次，原未知费用不得释放。

2026-10-09 扩展任务另行授权独立 campaign 上限 20 USD，M2 为 8 USD、M3 为 12 USD，互不自动挪用，包含失败、补跑和未知费用。价格按已核对端点冻结，预检保留完整输入及后续审查费用。运行结果与工程记录分别说明 fake 原生提交和真实模型／Docker 组件执行，不能互相替代为真实科研闭环证明。

## P222-X2：显式启用 Policy 原文回读

仅为新任务生成配置：`template('proposal-prefix', proposal_rubrics=True, policy_source_context=True)`。其他合法 target 也可使用该选项；省略它保持旧行为。模板仍需按原流程配置合法身份、资源、价格及 campaign，生成模板本身不授权调用。X2 首段只做离线/fake 验证，真实费用为 0；后续独立对照按 X3 授权执行。原 JEV 及自动跟进继续停止。

`policy_source_context` 保存完整 v1 策略和阅读指令；不手工修改已有 run 的配置。模型只能请求当前 `available_sources` 中的片段 ID。一次回读可选择多个片段；后续完整输入超限则保留原响应并按既有 `context_management_blocked` 暂停，不截断原文或追加第二次回读。模型仍可按原协议翻材料目录页，已回读内容和额度随同一个决策保留。

恢复继续使用原 `policy_source_catalogues` 和调用 journal：已收到的导航响应及最终响应直接复用；只在内存装配、尚未发送的后续请求会重新装配并首次发送，已保存请求仍走既有 journal 恢复规则。目录为空表示当前有界候选目录没有可列出的回读片段，不代表不存在其他材料。目录、回读正文和额外 Policy 调用都有开销；本功能是显式选择的能力，不是默认省费承诺。

## P222-X1 当前启用边界

Rubrics v1 已经用户集中审核并冻结。配置和新消费者已接入，原生 fake 全链及离线重放验收通过；逐次检查及失败记录见 evaluation 中 P222-X1 工程记录。当前是未提交工作树实现，真实模型烟测未运行。旧任务仍使用原冻结配置，不能通过修改现有 run 的配置给历史调用补注规则。

创建新任务配置时使用 `edara.agent.runtime_config.template('proposal-prefix', proposal_rubrics=True)`；实验目标可改为 `exploratory-experiment`。此入口同时选择 full-input work policy、joint Proposal consumer，并复制完整 v1 规范到 `proposal_rubrics`。默认 `template(...)` 不增加该字段；启用规则但缺少相应 work policy、consumer 或目标时校验拒绝。

将生成的配置保存到独立文件，按既有流程填写实际角色身份、endpoint、已核对的价格、campaign 和资源。该模板自身不授权真实调用。已有 `edara-agent research run --config ...` 创建任务时冻结完整配置；预检、发送和恢复使用同一契约选择。恢复只读取原 config capsule，不能用工作树的新规则替换它。要生成配置而不执行任务，可在已安装环境运行：

```python
import json
from edara.agent.runtime_config import template
config = template('proposal-prefix', proposal_rubrics=True)
with open('proposal-rubrics-v1.json', 'x', encoding='utf-8') as handle:
    json.dump(config, handle, ensure_ascii=False, indent=2)
```

本轮原 JEV、原 campaign 和自动跟进保持停止。独立真实烟测上限为 10 USD（包括失败与未知费用）；不得用 fake 回执冒充真实来源。当前生产创建入口从 topic 开始，没有导入合成 W11 前置材料并保留独立来源身份的入口；若烟测需要新增此类基础设施，本轮不扩建，单独记录为未运行。

本轮烟测结果为未运行：没有创建真实 campaign，没有读取调用凭据，实际和未知费用均为 0。作者及 Reviewer 的真实身份、endpoint、响应身份和价格尚未为本轮冻结，不能从下文历史端口说明直接继承。后续若另行讨论真实任务，可从合法 topic 入口开始；这不属于本轮有限接口烟测的已完成证据。

## 冻结配置

研究端口为 policy、proposer、scientific_reviewer，被测端口放在 subject_api.ports。每个端口显式声明模型、HTTPS 地址、环境变量名、请求参数与调用/token 上限。新 Jev 运行使用配置 v2；模板不含可直接运行的本机资源、费率或计费授权。

当前装配使用 DeepSeek 主模型与 Subject、AutoDL Reviewer，以及 OpenRouter Jev。Reviewer 请求名为 GLM-5.3-flash，返回名 glm-5.3-flash 需明确列入允许列表；变量为 AUTODL_API_KEY。Jev 请求模型为 typesafe/jev-1.13，变量为 JEV，非流式端点为 https://openrouter.ai/api/alpha/decisions。运行时校验冻结身份和 usage，不自动转换模型大小写或切换服务商。

Windows 用户变量由实际登录用户显式注入启动进程。例如：

~~~powershell
$env:JEV = [Environment]::GetEnvironmentVariable('JEV', 'User')
$env:AUTODL_API_KEY = [Environment]::GetEnvironmentVariable('AUTODL_API_KEY', 'User')
$env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY', 'User')
~~~

配置只存变量名，不打印或保存密钥。隔离账户的 User 环境不是桌面用户环境。文献来源使用 OPENALEX_API_KEY、OPENALEX_MAILTO、CROSSREF_MAILTO 和可选 SEMANTIC_SCHOLAR_API_KEY。

| 配置项 | 操作要求 |
|---|---|
| campaign / hard_budget / control.limits | 共享 campaign 汇总研究、辅助判断和 Subject；同时核对 run 的调用、token、费用、执行及网络限制 |
| model limits | 输入预算取配置上界和窗口扣除输出/余量后的较小值；保守估计包含消息封装，不当作实际 tokenizer |
| memory / parser | 显式选择 hybrid 资源或 lexical_baseline，固定资源路径、清单 hash 和 parser 身份 |
| analysis.container | 固定 Docker executable/context、image digest、CPU、内存、PID 与超时；镜像预装依赖，执行断网 |
| paper | 需要 PDF 时显式配置 Tectonic，缺少编译器不能以草稿冒充 PDF |
| model_call_recovery | P24-X18 恢复策略 v2 自动处理符合条件的研究调用，最多两次同输入替代，延迟 [5, 30]；v1 仍须显式恢复。preflight 展示实际有效授权；历史缺项不回填旧 config |

USD campaign v2 中 Subject 的 billing_policy/ledger_path 指向同一研究账本。局部比较额度包含于总额，旧独立账本按其原契约读取；跨版本付费续接要求共享 campaign。发送前预留，响应后结算，未知调用保留预留，重启不清零。

已授权的供应商价格或返回别名变更通过 campaign_pricing 的 amend_usd_campaign_pricing / amend_usd_response_alias 保存旧账本及绑定 hash，只追加记录，不改旧费率、总额或旧 run 权限。模型/配置变化需要新冻结配置；检查点机制不做通用配置迁移。P24-X18 的恢复授权单独追加在独立 continuation 中，旧冻结 config 保持原样。

## 通用容量与共享金额预算（P24-X34）

开发运行可在配置中指定 `model_capacity`，格式为 `edara.model-output-capacity-profile/v2`，并绑定 `work_policy: budget_and_progress` 与原 campaign。`quota_policy` 为 `shared_cost_only/v1`。`roles` 必须覆盖所有研究角色；每项包含冻结的 `identity`、`base_url`，以及 `initial_max_tokens`、`max_output_tokens`、`model_context_window`、`safety_margin`、`reasoning_in_output`、`source_url`、`source_checked_on`、`verification`。角色身份与端点必须匹配配置；研究流程不判断模型名称。`verification` 区分 `endpoint_verified` 和 `documented_pending_endpoint`，原厂文档不能证明转接端点能力。

旧运行先从最新合法暂停头正式 repair，再用 `research model-capacity preview/apply` 绑定该 profile。随后执行 `research budget-policy --run-dir ... --expected-state-ref ... --expected-receipt-sha256 ... --reason ...`，将原 USD campaign 前瞻性转换到 `edara.llm-budget-policy/v4`；修改前的回执另存并绑定 hash，历史 attempts、价格和金额不变。命令不发送请求。若中断发生在归档之后、当前账本发布之前，重试只能复用相同归档。运行时必须同时具有容量授权和账本策略，不能只放开一侧。

该策略下累计调用数、输入／输出 token 继续统计，剩余配额显示为 `null`（仅跟踪），不能解释为零余额。 TaskRoot 调用准入使用同一有效策略，不再叠加旧次数拦截；未绑定该策略的历史运行仍执行原次数限制，冻结 TaskRoot 和历史计数不改写。金额仍逐次预留；实际失败、未知请求、跨 repair 和重启的费用持续继承。实验承诺、样本规模、执行与网络资源、超时、幂等及科学 Gate 保留。未绑定的新旧运行继续执行各自原策略。

初始输出量只是起点。确认截断后，各角色共用按前次实际额度翻倍、受端点上限和共享上下文约束的规则，再按账本余额约束请求。空正文且推理耗尽与已有正文的截断均保留真实回执；本版不拼接不完整 JSON，也不添加前缀续写协议。达到容量且无新材料或修复动作时保存无进展诊断。端点明确拒绝由现有 `model_provider_rejected` 路径暂停并保存原错误，不按原参数自动替换；应依据错误重新核定能力后正式授权。

准入报告区分发送前保守计量与供应商实际 usage。当前请求构造器的 `utf8-bytes-plus-framing/v1` 是上界估计，不是实际 tokenizer 计数；不通过历史请求的比例估算别的请求。输入保留完整必要材料，输入、输出预留及安全边际之和不得超过上下文容量。

当前规则、源码与执行范围查询先选择所需 continuation，再读取相应记录；同一固定快照共享轻量解析结果，不保留巨大 repair seed 的解析副本。完整 blob 读取、历史扫描、checkpoint 和投影校验独立执行，不由该缓存代替。性能报告必须分别记录查询与完整准备时间，不能将局部查询倍数当作端到端提速。

## 启动

~~~powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run> --until design_ready
edara-agent research status --run-dir <run>
~~~

`research run --until design_ready` 在首次调度前登记与 resume 相同的持久停止条件；到达受审设计后暂停，必须另行放行才可采集 Subject。不传此参数保持原启动行为。

新配置显式设置 `proposal_consumer: proposal-evidence-routing/v2` 才向新设计提供概率分析和 Subject v3 能力；安装新源码不自动改变旧配置。分析输入、输出指标及每组重复和回合必须采用实际提供的契约，文字描述不能替代执行配置。

run-dir 必须为空，Windows 使用 D 盘仓库外的 ASCII 路径，避免隔离 PDF parser 的路径限制。topic 原文和 reference URL 保存为未核验线索；preflight 通过不代表网络可达、Reviewer 接受或科学有效。

evidence-prefix 和 proposal-prefix 不要求分析镜像或论文编译器；实验目标须核对冻结 Docker 环境及其断网、只读输入、身份和资源限制。Docker 不可用时保留暂停诊断，不在宿主机执行替代分析。具体实验范围由 Policy 提出并经审查，不能由配置模板预定科学结论。

## 暂停与恢复

### 原目录继续（P24-X37）

~~~powershell
edara-agent research pause --run-dir <run> --reason <reason>
edara-agent research resume --run-dir <run>
edara-agent research audit --run-dir <run>
~~~

pause 向运行中的新 runtime 提交持久请求；当前响应保存后，在下一发送或调度边界停止。请求/确认按 ID 区分，不吞掉后来的请求。旧进程不能热补此能力。首次 Ctrl+C 同样请求协作暂停，再次中断强制退出后仍按 journal 判断请求状态。

普通 `research resume` 在原目录、原 run 和原 campaign 中继续，默认不做全历史审计，也不复制历史或建立后继目录。启动检查当前头与投影，实际读取的对象仍校验内容和契约；新提交仍持有写锁并经过业务验证、原子提交。`research audit` 是独立的完整历史检查。

完成核验要求当前活动证据图及其覆盖材料齐备；剩余节点均为 verified 本身不代表材料齐备。旧实现已保存的提前完成决策若缺少这些材料，恢复时追加 `completion_materials_unavailable` 暂停结果并消费该决策，不生成科学完成记录、不重发原模型请求；原决策、失败与费用保留。

方向重审后，已退役的 Evidence / Proposal 节点不阻挡当前已核验清单进入全文获取；仍活动的后续阶段节点继续阻止重复启动。阶段判断按固定来源重放旧菜单，既有来源、审查、失败和费用保留。

源码或 Skill 变化记录为追加的 `resume_implementation` 来源记录，后续消费者按事件固定视图读取它；原请求、旧事件及原生产来源不改写。已准备工作使用保存的输入、Skill 契约和权限；当前实现不得借恢复扩大权限。旧契约不能被当前消费者解释时保留具体错误。已知错误结果须明确修订或重算受影响部分，源码 hash 变化本身不宣布科学结果失效。

未发送工作仍核对原预算与能力后发送；已发送但结果未知不重发。收到响应后按原操作、请求、响应及 reservation 复用，不因提示词模板改动重发。响应落盘而费用未结算时，在原账本锁内幂等补记；已结算只核对，账本缺失或绑定不符停止消费，不新增预留。PDF、搜索和 embedding 资源在对应工作需要时才加载。

显式 checkpoint restore 和 repair 仍可用于确实需要独立历史分支或工作策略变更的操作，普通消费者修复无需经过它们。新的恢复交接记录引用原授权对象；checkpoint 截断后所需授权原文单独复制一次，不在新记录中递归嵌套旧预览。

### 修复后从稳定阶段继续

~~~powershell
edara-agent research checkpoint list --run-dir <source-run>
edara-agent research checkpoint changes --run-dir <source-run> --output <changes.json>
edara-agent research checkpoint preview --run-dir <source-run> --changes <changes.json> --output <preview.json>
edara-agent research checkpoint restore --run-dir <source-run> --preview <preview.json> --output <new-branch-directory>
~~~

1. list 从已提交历史识别解析、原子评审、陈述提取完成、关系图构建完成、证据就绪、设计就绪和完整采集点，旧运行也可只读识别。两个证据中间点只保留处理成果，不表示科学准入通过。
2. 编辑 changes，为每个源码差异填写 invalidates_from 和具体理由；可用值为五个阶段、后续 analysis 或 none。它记录开发者的影响判断，不能让模型自行认定科研兼容。
3. preview 检查全部前缀、后续失效、未完成调用和实际重做范围，推荐最近兼容点；可用 --checkpoint 指定兼容点。v3 还冻结完整 new_skill_specs，并在 skill_changes 列出变化前后规格。源码、源状态、声明或清单变化后重新预览；旧版本 preview 不能直接用于新恢复。
4. restore 持有源写锁，重新计算并核对预览，再复制前缀与可达材料，以当前验证器完整重放后追加冻结新 Skill 清单的执行分支；新目录保持 paused。检查后再显式 resume，不自动发请求。

原 run_id/StateRef 表示继承历史，execution_branch_id 区分新执行和计费 scope。原目录保留稳定点之后的失败；祖先回执不重复计费，新调用仍计入同一 campaign。兼容性考虑较早研究轮次已经执行的最远阶段，不能只看检查点名称。

statements_extracted 和 relation_graph_built 使用 v2 检查点描述符，影响声明仍归入 evidence_ready 阶段。新增 Skill 版本只处理后继新操作；已完成前缀必须按其原版本完整审计，旧 prepared invocation 的消费仍使用其保存的契约与权限。

preview 的 inherited_controls 显示设计边界的继承结果。源分支已有当前有效放行、选定检查点保留同一有效执行卡及生产执行/StateRef、依赖仍有效且当前 oracle 支持时，restore 继承该放行；其他情况保留停止条件并清除旧放行，记录原因。子分支无论是否继承放行都保持 paused，须显式 resume。

以下情况须先处理：不兼容的配置/存储/Skill 契约、损坏材料、后续已作废成果、未知已发送 Subject，以及仍活动的源写入者。恢复中断留下 checkpoint-building.json 时禁止 resume，不手动删标记冒充成功。没有兼容点时再从原 topic 新建 run；当前机制不做任意 Schema 迁移。

### 正式工程修复续接（P24-X28）

`research repair preview --run-dir <source> --changes <declaration.json> --reason <reason> --output <preview.json>` 读取暂停的结构或容量工程阻塞；显式开发策略还支持没有 Subject 和未决操作、仍等待放行的 design_ready 停点。后者只接受不使受审设计失效的源码变更，保留受审设计，后继仍暂停。预览冻结源 StateRef、完整源码差异、契约、草稿、响应、费用和恢复次数。完整保存的 received 响应可复用；活动或未知已发送请求、科学拒绝及资源耗尽不能借此重置。预览列出保留、派生、失效和待生成材料，无模型调用。

`research repair apply --run-dir <source> --preview <preview.json> --expected-state-ref <StateRef JSON> --output <child>` 在源写锁与现有 campaign 锁内复制完整历史，追加工程替代关系和唯一后继归属，执行自身要求的完整审计。旧 run 保持不变，旧未完成操作不伪造成功；原 Policy 选择和承诺是新操作的科学依据。相同申请幂等，换目录或预览包装不能产生另一份剩余额度；再次修复仅可从当前后继的最新暂停状态串行进行。

若 repair 已追加唯一后继事件，却在最终审计或目录发布前中断，可在独立进程使用 `python tools/finish_interrupted_repair.py --source-dir <source> --staging-dir <child.repair-building-N> --expected-source '<source StateRef JSON>' --expected-head '<committed StateRef JSON>' --expected-preview-sha256 <preview digest> --audit-cache-dir <cache>` 完成原申请。工具不加载完整 preview，与原申请保持同一源码、claim、目标目录和事件；核对源头、未开始的暂停头、完整科学及完整性审计后才原子发布，并再次发布本机可信缓存。源码或 claim 不符、不是唯一追加的修复事件、已有研究调用、审计失败均拒绝。它不创建新 claim、不重新生成材料，不解除容量重绑或设计暂停要求；已发布且尚未开始的同一目标可幂等核验。此路径避免让大型 preview 与完整审计副本同时驻留，不能用于跳过失败验证器。

后继保持 paused；跨目录容量不隐式继承。按 model-capacity preview/apply 显式重绑，核对 campaign、累计恢复次数和 design_ready 停止条件，再纯计算验证下一请求。兼容性或容量无法证明时停止；不得自动退到更早点重新生成以刷新次数。普通 resume 按上文的原目录恢复规则处理源码变化。原稳定阶段 checkpoint restore 保持其原适用语义。 已转移的源和修复谱系前缀不能再 restore 成另一可继续分支。当前 repair 要求每份来源调用都能证明完整接收及累计生成次数；含无法证明未发送的 transport replacement 源仍拒绝续接，不能通过筛选活动调用隐藏未知尝试。

### 自动有界恢复（P24-X18）

确认未发送的可恢复连接故障自动等待，沿原请求和预留累计最多 600 秒；等待窗口持久化，重启不清零。符合条件的未知研究调用可在有效恢复策略 v2 下自动建立最多两次同输入替代，分别等待 5、30 秒。旧策略 v1 仍走显式恢复；重启后的普通 resume 遇到未确认的已发送请求保持暂停，不自动进入替代发送。Subject 未知调用不自动重采样。预算或次数耗尽、非适用故障时保留暂停和诊断。600 秒只约束未发送的连接等待；已发送后的响应读取超时由冻结模型容量对应的 transport 配置决定，另行记录。分批或摘要恢复保持原请求及已成功结果，仍检查当前工作是否允许继续。

旧运行可在 paused 状态通过 `research recovery enable` 追加明确恢复授权；该入口不改祖先 config，不扩大原总预算，也不解除设计讨论边界或自动 resume。每次自动替代记录原因、原请求和替代链；保留未知调用的原预留，新请求独立计费。

~~~powershell
$recoveryStatus = edara-agent research status --run-dir <continuation> | ConvertFrom-Json
$recoveryStateRef = $recoveryStatus.state_ref | ConvertTo-Json -Compress
edara-agent research recovery enable --run-dir <continuation> --expected-state-ref $recoveryStateRef --reason 'Enable the approved bounded recovery policy on this continuation.'
~~~

--expected-state-ref 必须传入完整 JSON，包含 schema_version、run_id、sequence、sha256；此处使用 status 顶层的当前 state_ref，不能只传 hash。状态变化后重新检查并获取 StateRef。

### 调用状态与恢复

状态中的 `model_delivery` 分开报告累计连接尝试、已准备请求、记录的发送、替代请求/发送、已保存回答及待消费回答。`committed_output_reuses` 只统计已提交的输出复用记录；同一次调用的回答重复读取没有独立持久计数，`same_call_response_replays` 保持 `unknown`，不得拿已保存回答数代替复用次数。

| 状态 | 处理 |
|---|---|
| 确认未发送 | 可恢复连接故障自动等待，沿持久窗口与原预留，最多 600 秒 |
| prepared | 依 journal 继续合法发送 |
| dispatched 且无完整响应 | 保留未知状态与预留；研究调用按有效 v2 授权有界替代，v1 显式恢复；Subject 不自动重采样 |
| captured / received | 复用已保存原字节或规范响应，继续校验、结算和归约 |
| committed | 复用已提交消费结果，不重复消费 |

recover-unknown-model-call 保留显式研究调用恢复入口，要求原状态 hash、call ID、理由和有效恢复授权。先检查调用种类、替代链及预算；拒绝不写替代或新预留。已有替代幂等复用，不解除其他暂停。该入口不授权重采样未知 Subject。

HTTP 200 不保证正文完整。错误字节、空正文、非法 JSON 和实际费用保留；只有服务商明确截断才进入有界完整重生成，不能拼接半截 JSON。Docker 恢复核对既有操作与容器身份，不因暂时查不到状态就另建容器。

### 停在设计讨论点（P24-X19）

~~~powershell
edara-agent research resume --run-dir <continuation> --until design_ready
~~~

该边界持久化；当前受审执行卡就绪后暂停并报告 oracle 支持情况，不发 Subject 请求。重启或普通 resume 不解除它。设计讨论并确认放行后，使用当前状态和执行卡提交授权：

~~~powershell
$releaseStatus = edara-agent research status --run-dir <continuation> | ConvertFrom-Json
$releaseStateRef = $releaseStatus.state_ref | ConvertTo-Json -Compress
$executionCardSha256 = $releaseStatus.stage_boundary.design.execution_card_sha256
edara-agent research stage release --run-dir <continuation> --execution-card-sha256 $executionCardSha256 --expected-state-ref $releaseStateRef --reason 'Release the reviewed current design after discussion.'
edara-agent research resume --run-dir <continuation>
~~~

--expected-state-ref 使用 status 顶层完整 StateRef JSON，不使用 stage_boundary.design.state_ref 中的生产状态。release 自身保持 paused；随后 resume 才继续原有采集准入。提交 release 时卡或当前 StateRef 已变化则拒绝，卡修订后旧 release 不放行新卡。检查点继承规则见上文；释放边界不覆盖预算、oracle 能力缺口或科学拒绝。

真实续接核对当前 run、恢复授权及 design_ready 停止条件，沿用原 20 USD campaign，局部验证 1 USD 包含于总额，不能重建账本清零。设计就绪前不放行采集；工程故障时保存实际停点和费用。修复日志、路由或消费者后，默认在原目录 resume，保留失败与尚未提交的响应。源码变化本身不要求复制运行；需要显式更换工作策略、配置授权或回退重算范围时，才使用相应 repair、容量或检查点入口。

## 材料与上下文排障

Jev 只增强自由选段；完整章节请求保持全文。每篇最多六段，六段以内不调用模型。发送前冻结全部合法候选、批次和费用；每批最多十六题，完整段落不拆分，输入预留 24k、输出核算 4k、余量 4k。超限、缺批、非法答案或预算不足明确暂停，不缩小候选或降级。

已观察到的 score/概率分别保留两位小数，验证按每项 ±0.005 的舍入区间检查可行分布与均值；排序保留原 score。局部评价可在新目录按原请求/响应 hash 只读 replay；截断调用的显式容量补做保留旧失败及全部费用，完整成功或未知调用不能借此重发。

证据提取输入的 parsed_index_sha256s 决定完整来源范围：初始提取绑定所有有效解析集合，定向补读仅绑定选定集合。诊断漏读时检查依赖和这份清单，不能只看最近的解析结果。

单缺口补证还须核对新提取与关系评审中的 evidence_gap_sha256，以及它在原计划中匹配的 atom 和 need。新调用只评审该范围，旧版调用仍可能评审全计划；范围外仍有效的 accepted 关系继续用于 coverage，旧 insufficient 判断保留在历史中。新结果必须覆盖绑定候选全集，不能省略不足的配对。不能把候选池缩小误报为完整计划已满足，也不能按原文相同继承不同陈述的 Reviewer 结论。

显式缺口提取返回空 statements 时，先核对 prepared 中的 gap、atom、need、parsed_index_sha256s、实际批次及已保存响应。合法空结果与来源绑定错误、非法响应、截断或 provider 故障分别诊断。P24-X23 的新提取 v5 可将合法 open gap 的空结果保存为集合 v2；关系评审 v4 以 no_statement_candidates_to_review/inconclusive 返回，不发送 Reviewer 请求。既有有效图参与完整 coverage，连续两次无新增仍按原机制停止该补证路线，缺口不关闭。旧版提取可复用 received 响应，但仍须满足保存的契约；不能把空内容伪装成科学通过。消费者修复可原目录恢复，旧失败、响应与费用保留。新增 codec 和 validator 不阻塞恢复，旧数据仍须有可用解释器，必要业务验证不得省略。

方案准入不要求先耗尽补证次数：当前图及其最新覆盖已完成，覆盖仅因开放缺口失效，且图、焦点、证据计划和当前补证分支一致时，独立证据判定 accepted_with_open_questions 可提供进入 Proposal 的选项。人工补证仍须消费新材料；准入不等于方案审查通过，也不放行 Subject。历史菜单按冻结源码重放，旧缺口不会因本次修复自动恢复有效。

provider 认证失败 quarantine，限流与暂时故障有界等待；发现和全文能力分开。补证区分 provider 不可用、无种子、无相关候选和全文不全。连续两次无新增 accepted pair 后停止该路线，带开放问题进入设计评审；材料充分、收益低和预算耗尽不能混成一个成功状态。

context-manager/v3 保持 schema v3，优先对支持的列表拆分/续批。history 的 work_coverage 显示工作项、来源与成功/剩余批次；received 批次等待父 Skill 提交，不代表应重发。完整请求仍需满足硬上限，成功批次不能丢失，全部覆盖后才提交父结果。

摘要和独立覆盖响应从 StateStore 复用；跨操作复用还须匹配来源 hash、位置、额度、实现与模型配置。单项不可分割内容过大时可能 context_management_blocked，保留原目标和材料；实现修复后从兼容检查点继续，不能改旧配置或删必需材料绕过。

Policy 选择只能使用所选 Skill 的目录 material_id；compatibility_group 不是 ID。失败反馈应核对 frozen fixed view，不把内部 gap/parsed 引用自动改成目录 ID。相同计划、材料和动作下三次输出错误进入 policy_output_stagnation。

Proposal 实验的结构输出 repair 保持原先冻结的 experiment_scope、scope_reason 及来源绑定，菜单仅提供对应原范围。改变 scope 应通过新的设计决策，不在格式修复中改写。

X27 新决策保存完整 campaign 账本和授权证据，Policy 使用 task 与真实 campaign 的共同余量。状态中的历史 task 余额与捕获时 effective_budget 分别展示，后者标注 as_of_state_ref，不能当作此刻供应商账单。新实验在采集启动和恢复时重新保存 collection-budget-admission，预算不足保留原承诺、已有响应及诊断，新增 Subject 为 0；改额度须重新经过 Policy 决策。未收到且可能已发送的请求保持未知费用，不自动重发。

P24-X26 新版实验在设计前要求 Policy 提交实验承诺。完整 `research export` 的 `execution_preflight` 汇总当前有效设计的规模、同卡响应复用、费用估算与能力缺口；快速 `research status` 不生成该预检，未指定历史 StateRef 时附带当前 campaign 账本；原实验和修订的科学内容不由预检改写。采集达到承诺上限会保留已有响应并暂停，普通恢复或结构修复不能提高额度。新版本路径仍须经过联合科学审查与原 `design_ready` 放行边界。

新版主动补证把具体问题、用途、目标字段、完成条件和返回节点写入原子 research request；模型响应、返回和预算身份都保留在原账本和状态历史。同方向、同制品类型和字段共享语义额度，改名或换哈希不重新分配费用。普通 chat 与 Jev 检索调用都绑定该额度；实际查询尝试还计入 campaign，因此从较早检查点恢复不能增加三次查询额度。已收到响应按原请求复用；未知调用保留费用，不能作为零成本重试。查询额度归属从 prepared_state_ref 的历史状态读取，原始请求则按调用日志的精确引用读取；请求在该状态之后创建，不能在之前的固定视图中读取它。

真实零结果、来源不可用和覆盖仍有缺口分别返回；返回包含材料引用与原完成条件，不能自动关闭科学缺口。未发送请求撞到金额或跨恢复次数上限时保留明确暂停，不伪造执行或模型回执。扩展实验生成新的承诺和设计；修订与最终联合审查都接收绑定结果及 Policy 目的。先补证再修订可以来自同一结果，各消费者绑定其决策时的意图。 无新增材料的返回沿不可变 Policy turn 绑定原结果动作；请求创建于选择提交之后，不能要求这两个 StateRef 相等。后续修订或扩展仍须产生新的 Policy 决策。以上路径已完成 P24-X26 本轮定点检查；真实设计和反馈闭环单独报告，Feature Registry 在真实交付完成前保留实施中状态。

P24-X25 的新版 Proposal 先生成完整分片，材料和步骤批次截断时优先二分；不可再分的片段才在授权内提高请求额度。每个叶片最多三次实际生成，同一复合操作最多十二次额外恢复调用。新版骨架反馈列出缺少、多余字段及执行目标的错误值；片段仅在自身契约要求的位置携带 schema_version，不自动移除模型多写的字段。反馈版本持久化在原始请求中，审计按保存版本重建；无标记的旧分片仍使用原提示和错误文本。叶片格式修复留在同一组合操作内，保留成功前缀；同一 invocation 重启从原日志复用响应，计数不清零、不重新付费。旧分片版本的整体契约失败仍按原规则标记耗尽。X27 的 parts/v4（设计 v10、修订 v6）按字段责任重开实验与联动修订的局部草稿：完整未验证候选及来源进入反馈，已接受内容只能修改诊断涉及的字段；不可定位的错误不能猜测修复。成功二分决策、叶片计数和额外恢复计数均保留；跨 repair invocation 不另起整轮刷新额度。新版联动修订将完整有效的假设、方法绑定到每个实验片段；假设变化由代码重绑方法引用，受影响片段失效并保留累计调用。旧 parts/v3 的请求、局部诊断和最终失败顺序保持原样。科学材料或修订输入改变后才能开启新组合。每次请求仍经过原日志、费用预留和响应保存；达到次数或额度上限时保留阻塞，不能重复相同请求期待通过。

容量变化使用 `research model-capacity preview --run-dir <paused-successor> --profile <profile.json> --output <preview.json>`，再用 `research model-capacity apply --run-dir <paused-successor> --preview <preview.json> --expected-state-ref '<StateRef JSON>' --reason '<reason>'`。preview 不调用模型；apply 追加独立分支的不可变容量授权，不改冻结配置，也不自动启动。只允许暂停且无活动请求的新后继，绑定原配置、预算、模型身份、状态和能力来源。当前 profile 保留 Proposer 初始 32768，授权上限 131072，窗口 1048576、输出预留 131072、余量 512；输入上限、模型、推理参数、其他角色、Subject 及累计预算不变。

授权、上下文、请求验证、预留、客户端超时和状态使用同一个有效额度入口。实际请求还受剩余上下文、role/任务 token 与 campaign 余额限制。历史状态按当时授权审计；同目录重启保留分支授权，跨目录 restore 后必须重新 preview/apply，不能隐式继承。状态 `model_output_capacity` 显示当前授权引用与有效 Proposer 额度。


PDF parser 使用同一固定 bootstrap 做预检和 -I -B 隔离运行，不依赖 PYTHONPATH。重试身份绑定 PDF、获取索引、配置、parser fingerprint 与来源状态；相同失败不反复建立新解析节点。部分成功只消费成功子集，失败继续作为缺口。

## 科学修订、分析与结果

分析计划 v2 不接收模型提供的权威 expected。采集前 oracle 检查结构化定义；当前参考 registry 为 mean-judgment-v1，支持范围以 oracle_capability 为准。缺口保存为 analysis_capability_unavailable，补足最小参考实现后冻结源码，从兼容点重新通过受影响准入；不能把原课题改成均值示例来绕过缺口。 开发策略选择分析生成 v3。格式恢复按已保存响应的实际结构错误区分工作；不同错误可继续修复，不受外层三次限制。遇到相同义务、相同修复动作且无新输入时，也保存 development_no_progress；普通 resume 不重新付费。设计仍在等待放行时，可以提交正式科学修订并执行重审；这不放行 Subject。新执行卡再次到 design_ready 后仍持久暂停。修订分析计划可以复用仍有效的采集响应，采集条件改变则必须重新核对请求身份和采集。

主分析和独立实现隔离，权威 expected 对实现及代码 Reviewer 隐藏；固定案例应检出共同错误。结果科学拒绝经 Policy 选择补证或研究修订。仅分析计划改变且采集设计不变时，可复用原拒绝绑定的完整采集并披露事后分析；其他设计变化按依赖重采集。

Proposal 评审最多三组回应与评审，之后最多一次裁决；重开必须绑定新事实或受影响的显式修订。文字、receipt 或恢复旧来源不能重置预算。accepted_with_open_questions/accept_limited 保留限制，不授予完整科学接受。

正面、阴性和不确定的有效结果均可继续、关闭方向或形成结束报告。继续动作必须实际执行并绑定目标和完成条件，论文需另过 paper_ready。纯写作修订只重做写作，编译失败保留已接受稿件，不重跑实验。

## 历史、修订、导出与索引

~~~powershell
edara-agent research history --run-dir <run> --state-ref '<StateRef JSON>' --format text
edara-agent research diff --run-dir <run> --from-ref '<StateRef JSON>' --format text
edara-agent research explain --run-dir <run> --artifact <sha256> --format text
edara-agent research revision preview --run-dir <run> --artifact <sha256> --instructions '<request>' --format text
edara-agent research revision apply --run-dir <run> --artifact <sha256> --instructions '<request>' --expected-state-ref '<preview StateRef JSON>'
edara-agent research export --run-dir <run> --output <export.json>
edara-agent research export --run-dir <run> --output <export.json> --paper-output <paper-dir>
edara-agent rebuild-index --run-dir <run>
~~~

revision preview 不调用模型、不提交事件；apply 在稳定暂停/完成且无未处理调用时追加修订请求，状态变化后重新预览。当前支持模型 Skill 的主产物，多生产执行时用 --execution 指定 invocation_id。同产物的新执行可复用仍有效后缀，旧完成记录不改写。

稳定暂停提交的显式人工修订，若全部待办都是其影响范围内尚未执行的后裔，可先进入原 Policy 修订菜单；不抢占已有请求，也不在提交时改写旧制品。修订失败只提供同请求修复或暂停，不回落到旧待办。成功提交沿原依赖规则失效旧节点，即使内容不变也不重绑旧待办；仍有效的已完成后缀可保留。历史菜单按冻结消费实现重放。


status/audit/export 支持固定 --state-ref；历史查询不混入当前费用。普通运行读取要求源码匹配，跨版本检查点入口提供显式历史检查，不给旧事件补造新契约。rebuild-index 从权威材料重建；指定历史 StateRef 时只建临时索引，删除派生索引不删除请求与事实。

完整导出包含科学材料、调用审计引用和历史费用快照；当前 campaign 总额通过无历史 StateRef 的 status 或共享账本报告读取。交付需要独立重建新版字段修复时，应一并保存公开读取接口取得的局部草稿、科学升级记录、预算依据和对应原始请求/响应。design_ready 的正常暂停不代表整项研究完成：用当前卡、独立整体 Review、预检及 awaiting_release 判定设计交付，不能以导出顶层 completeness 代替。论文交付包括英文 LaTeX、BibTeX、claim 追踪及 PDF；未完成状态照实导出，不标成科学完成。

## 显式本机审计缓存

开发运行可在配置中显式设置 `work_policy` 为 `{"schema_version":"edara.research-work-policy/v1","mode":"budget_and_progress","identity_rule":"scientific-lineage-and-atomic-duty/v1","progress_rule":"source-bound-obligations-and-actions/v1"}`。已有运行使用 `research repair preview --work-policy budget_and_progress`，再以该预览执行正式 apply；普通 resume 不切换策略。绑定后，设计生成及整体 Review 不再按三次／十二次停止，历史费用、失败、成功材料和调用身份继续保存。`development_no_progress` 表示相同来源义务上的同一修复动作已失败，应由开发代理复现并修复，普通 resume 不能重复付费碰运气。 若依赖响应仅多出准确匹配的 schema_version 标签，正式 repair 可绑定已有原始响应的确定性转换，避免重新生成；转换不改变失败记录和费用，也不免除独立覆盖审查。科学拒绝仍进入科学修订和重审。未绑定策略的历史调用保持下文所述原有次数规则。 完整状态导出的 `work_admission` 显示各角色及全局调用、token、执行、网络和 helper 限额；共享 campaign 仍在每次发送前检查，不能将旧分支或旧快照余额当成可新增授权。

`research repair apply`、`research model-capacity apply` 可添加 `--audit-cache-dir <absolute-external-cache-dir>`。目录必须在 run 之外，使用本机可信目录；缓存和新增测试、运行证据可放在空间充足的磁盘。未指定时仍完整审计，独立 `research audit` 始终完整审计。上述显式审计路径在源码变化后完整重放；普通 `resume --audit-cache-dir` 兼容接收参数并报告未使用缓存，不因此启用历史审计。

命中仍扫描全部已绑定前缀的事件、对象、外置 blob、投影和 checkpoint；只有未变前缀的业务验证计算可复用，新增尾部执行全部验证。函数身份采用规范化的可执行代码与独立源码 hash，避免导入路径写法和 Python 进程 hash seed 造成误失效。缓存缺失或源码、算法、validator/codec 身份不符会报告原因并回到完整审计；绑定历史发生变化则报完整性错误，不通过删除缓存自动掩盖损坏。运行输出记录阶段耗时、事件进度、模式、命中原因及扫描／重放数量；提速只按实测报告。repair staging 的已验证证据在最终目录发布后重新绑定，不把 staging 路径缓存当作最终目录凭据。若后继运行尚未准备新调用便发现工程问题，可从该暂停头再次正式 repair；此时原样转移种子、策略和目标 Skill，不新增工作身份、不清空历史。

未绑定开发策略的 X29 依赖声明与覆盖审查继承原复合操作的累计额度；已成功片段复用，声明使用 execution owner，不建立新 owner 获得次数。X30 的阅读记录、覆盖审查和跨批核验属于一个有界整体 Review，只有真实最终调用能给出整体结论。不能把局部空问题列表、覆盖 ID 齐全或缓存命中解释为科学接受。未绑定 P24-X34 的历史路径继续使用原冻结模型、推理、输入和输出授权；旧 Reviewer 不继承旧 Proposer 的输出扩容。

普通消费者修复验证后使用原目录 resume，已收到的响应直接按保存输入消费。若明确需要创建 repair 后继，则从最新合法暂停头生成 preview，核对来源、成功片段、失败和费用，再 apply；后继按实际暂停原因重绑容量。无进展或未知请求等阻塞不能靠重复 resume 消除。

## 诊断与验证

先看 status 的 reason_code、未完成调用和预算，再定位制品/请求。engineering_failure 保留异常类型和消息；原生 HTTP 错误在 control/provider_errors 中保存请求引用、账本 ID、错误样本与 hash，旧缺失正文记 unknown，不以再次请求补造。

~~~powershell
python tools/test_runner.py run -- <affected-tests> -q
~~~

默认使用 fake provider 和固定 fixture，临时目录在仓库外。先定点验证，公共契约收敛后按影响范围回归；只有安装、依赖或打包变化时增加安装检查。全量、补跑、Docker 隔离、真实付费研究和论文 PDF 分别记录，具体证据见 [评价与验收](../evaluation/README.md)。

X28 新版分片使用代码装配共享定义；可解析结构错误只允许基线绑定的字段替换。状态展示须区分旧操作被工程替代、兼容草稿复用和当前待生成内容。context-manager/v4 在摘要前检查父请求可行性，成功提取独立保存，覆盖失败不重复提取；封顶且没有改变策略时停止。单请求总传输时限取现有冻结 timeout，helper 累计活动上限取原三轮提取与覆盖调用时限之和。新 delivery/v3 的耗时保存在原响应包，未知耗时保持未知；辅助调用不能依靠重启刷新活动预算。 新版 helper 仍受三轮限制，活动上限冻结为三倍提取与覆盖审查 timeout 之和；本配置为 8100 秒，不使用 Proposal 的十二次额外恢复额度。总传输时限同时覆盖连接、重试、TLS、发送、响应头和响应体；同步系统 DNS 的耗时计入同一时限，超时返回后不再发请求。

A pause after a corrected dependency declaration can be repaired without generating it again. The successor retains the old independent findings and the newer declaration, then requests its missing source-bound recheck. Historical requests without dependency recheck v1 retain their original admission and replay behavior.

Development configurations can select `context_wire_encoding: "utf8-structured/v1"`. Existing runs bind it with `research repair preview --context-wire-encoding utf8-structured/v1` and formal apply; preview v4 and continuation v7 retain the unchanged scientific repair seed and original campaign. Omission inherits a prior explicit selection; historical views without it retain the old algorithm. Every actual request still passes the frozen byte-plus-framing bound. Completed dependency coverage is included in necessary lower-bound checks before further paid dependency work.

当完整直接 JSON 已能容纳，而已记录的结构化依赖审查持续截断时，可通过正式 `research repair preview --context-wire-encoding utf8-readable-first/v1` 和 apply 绑定直接表示优先策略。恢复请求必须携带准确的截断来源，并在原输入授权内真正采用直接 JSON；超限时不能把同一结构化请求换名发送。其余普通请求在直接 JSON 超限时仍可使用无损结构编码。两者均继承历史费用、失败和工作身份，模型、推理和输出授权不变。不能因改变编码就宣称科学审查通过。


## 完整输入优先的开发运行（P24-X35）

已有运行使用 `research repair preview --work-policy budget_and_progress_full_input`，核对并正式 apply；普通 resume 不切换工作策略。新建运行可显式配置 `work_policy` 为 `{"schema_version":"edara.research-work-policy/v2","mode":"budget_and_progress","identity_rule":"scientific-lineage-and-atomic-duty/v1","progress_rule":"source-bound-actions-and-policy-alternatives/v2","input_strategy":"full_first"}`。容量仍通过现有配置与正式授权绑定，不根据模型名称猜测端点能力。输出起点取冻结容量配置；后续扩容继续由现有通用规则和预算预留决定。

复核完整来源请求、成功片段继承、真实最终审查回执及旧意见处置，再检查执行卡与 `design_ready` 持久暂停。结构化档案中的完整或分批模式只是实际输入路径，不代表科学通过。记录本地估算与供应商实际 token 的区别，以及各阶段调用数、耗时与累计 campaign 费用。实验 release、Subject 采集和 push 均需要各自已有授权；设计链测试不授予这些权限。

恢复记录较大时，状态 digest 逐段处理相同的 canonical JSON，字节编码和历史 hash 不变。若已提交的恢复停在审计阶段，发布工具可通过显式 `--audit-changes` 声明使用不使 `design_ready` 失效的审计源码修复；完整验证后只发布原暂停记录。该声明只用于完成原发布；发布完成后，普通 resume 会记录当前消费实现。需要改变原策略或权限时另走对应的显式授权入口。

新建 engineering repair 使用 recovery handoff v2，只记录当前恢复授权的 ObjectRef、作用域和原策略；原授权必须存在于完整保留的前缀并通过字节校验。它不再次嵌入原 JSON/base64，不重置调用、费用或未知请求。旧 handoff 及 checkpoint 恢复继续按原格式验证。

审计内存只缓存最多 32 MiB 的原始字节；未缓存内容仍逐次读取并验证，全部依赖仍进入可信缓存证明。repair 先完成或命中源目录完整审计，再把同进程已验证的前缀结论用于副本；副本仍扫描全部历史对象、事件链和依赖，并重建、检查投影。新源码无有效缓存时仍完整执行业务验证。若已有唯一 repair claim 在提交前因审计工程错误中断，可显式提交不使 design_ready 失效的 audit_changes，完成原 claim 并保持原执行源码绑定、暂停状态及原费用。完成发布后可用普通 resume 记录当前消费实现；若尚有未完成发布或原 campaign 所有权冲突，先处理该具体状态，不通过重复发送绕过。


## P24-X36: received Review recovery

The explicit repair path (not the default for consumer-only fixes) may retain a pending Review invocation and its saved responses when only the consumer needs repair. This continuation preserves call identities, requests, original usage and the original capacity reference; it permits no new requests before consumption completes. The native loop then pauses with `capacity_reauthorization_required`, including after a restart between commit and pause. Use the existing capacity preview/apply before normal continuation. Zero additional spending is measured from journal and campaign differences, not by erasing execution usage. This explicit path still audits and copies prefixes; ordinary in-place resume does neither and reuses the saved response under its original authorization.

显式 repair 预览逐次核对保存的请求、响应与调用身份；普通恢复不以重新生成的提示词作为响应复用条件。只有已明确收到响应且没有未知请求时，`research repair preview/apply` 才选择保留待消费 Review 的修复类型。核对 preview 的原 turn、容量引用、工作策略和 campaign lineage；apply 后先让 native 消费者提交原意见，再按暂停原因通过原容量接口绑定后续输出起点。接收意见成功仍然表示未决科学意见，不能当作审查通过。

新建开发配置可显式设置 `proposal_consumer: proposal-evidence-routing/v2`。已有运行的普通 resume 可追加当前消费实现来源，使用 proposal-evidence-routing/v2 处理合法多对象意见；原响应、Skill 契约和权限保留。改变科学输入或工作策略仍须使用对应的修订/显式绑定入口。补证请求继续使用现有 `research_request/evidence_need`，Policy 提供本次关注意见，原账本及全部引用仍进入模型输入。没有新来源或新处置的重复动作被排除；其他科学修订选项继续开放。

概率分析计划选择 `probability-item-paired-v1`，按提供的结构化能力说明填写参数，不依靠代码推断阈值、成本或统计界限。采集计划 v3 明确填写每个 turn 的全部字段，`seeds` 中的 null 表示未指定供应商采样 seed。预检报告给出实际唯一请求数和按请求分别舍入的费用估计；文字描述不能覆盖该枚举。设计阶段验收不执行真实 Subject，也不等同于 Docker 结果闭环验收。

恢复时只把原任务授权范围内的已安装 Skill 提供给调度器；增加无关 Skill 不阻塞旧待办，也不扩大旧权限。新完整及分批 Review 在首次模型调用前保存一次绑定 invocation 的完整输入快照。恢复优先读此快照和已发送批次，已收到的调用不重新进行容量准入或发送；未发送部分仍检查当前有效授权。没有快照的历史记录可由保存请求重建完整来源；若原来源不足且当前重建内容无法匹配原根 hash，明确暂停，保留旧响应，不猜测或自动重发。

已退役检索节点的供应商故障保留在历史记录中，不再阻止当前方向制定新查询；当前有效节点的故障重试规则不变。


四项提速的原目录恢复须先取得匹配的协作暂停确认、持久 paused 状态及原进程退出证据。状态报告对照使用同一固定 view，前后各一次预热及三次无 profiler 热测量，比较完整报告字节和中位数；预览与新状态单独统计。新列表管理通过新 Skill 版本进入，旧已准备调用仍复用原请求和预留，不为提速重做已完成批次。

P24-X39 提供 `research pair-evaluation prepare|authorize-limits|execute|replay`。prepare 固定完整陈述池、评分准则、旧词面 top3、已知判断和未选候选抽样顺序，并预检全部 Jev 请求及盲审上界。execute 仅允许持久 paused run 中追加授权绑定的请求，沿用原 journal、传输、网络和 campaign 账本；结果写入专用评估集合，不进入关系图或 Gate。replay 仅读取保存结果，不开启账本或模型客户端。评估命令采用现有原目录 resume 的当前投影与实际读取对象校验，每次新写入经过全部原验证器；完整历史重放通过显式 research audit 执行。

只有明确授权后，authorize-limits 才追加网络总限额和 local-comparison 子额度修订；原配置、campaign manifest、费用和总预算不改写。实际报告显示有效子额度。完整计划超额时不发送部分评估。Jev 全部评分完成后若漏掉任一已知 accepted，停止盲审及上线；其余情况执行候选并集盲审，共有候选复用同一判断，Reviewer 不接触分数和选择方法。未知发送保留原调用和预留，恢复不自动重发；已收到响应复用原调用。正式选证尚未启用，只有质量和含 Jev 开销的效率验收均通过后才能追加上线绑定。原目录恢复还须核对当前待办、已完成审查不重做、零 Subject 和 design_ready 边界。


### Failed comparison closure and autonomous continuation

`research pair-evaluation close --run-dir ... --protocol ... --expected-state-ref ... --reason ... --output ...` appends a closure for a frozen comparison with a complete-context known accepted loss. The run must be paused. All comparison calls must be committed or proven unsent (zero connection attempts, no response or network operation); current transport evidence is checked before closing. The exact grant, results, call references and reservations remain intact. Closed comparisons permit replay but no new prepare, network, dispatch or result consumption. Only their explicitly bound unsent calls leave the active scientific-call and connection projections; charges and executor usage remain counted.

`research work-continuation preview --run-dir ... --input task.json --output preview.json` previews the next work segment. The input contains `description`, original-run `source_refs`, `required` (`steps`, `executor_calls`, `network_requests`, `download_bytes`) and `cost_upper_microusd`. These bounds must describe the complete intended next segment, not a renamed duplicate scientific attempt. `research work-continuation apply --run-dir ... --input preview.json --reason ... --output receipt.json` requires the exact paused StateRef and unchanged monetary preflight, and increases only missing ceilings to current usage plus the requested segment. The frozen control configuration and historical usage are retained. Each actual send still runs the existing monetary, identity, per-request capacity and permission checks.

`research work-continuation recover --run-dir ... --call-id ... --expected-state-ref ... --reason ... --output receipt.json` extends one exhausted eligible dispatched request chain by one replacement with a 30-second durable backoff. First verify the originating process has exited. It preserves the original request, prior retry index, failed/unknown charges and all diagnostics. Provider rejection, complete transfer without a saved response, ambiguous transfer boundaries and ineligible evidence must be diagnosed through their own paths; they cannot be relabeled as unknown. The new grant is specific to the exact unresolved predecessor and does not authorize a fourth or later replacement by itself.

Both extensions capture the original campaign receipt and money ceiling for replay; neither increases monetary permission. An operator may authorize an automation to apply these commands after diagnosis and complete next-work preflight. Runtime pause is then a durable repair checkpoint, not a request for repeated human confirmation. Scientific refusal still requires different materials or a reviewed revision through the existing Policy/Reviewer path. Do not reset query counts, manufacture input changes or loosen scientific gates. A failed comparison remains closed; native research may continue under its original selector when separately authorized. The design boundary still prevents Subject collection.

### Exact-call streaming recovery (P24-X41)

`research work-continuation recover --stream` adds one explicit streaming replacement allowance only for an exact paused, exhausted v1 research request with a captured eligible interruption before response headers and zero response bytes. It preserves every original message, model, output limit and non-stream parameter. The v2 grant binds both request hashes, the preceding call and interruption, the increasing retry index, and unchanged campaign money evidence. It is not an endpoint capability assertion.

After granting, prepare the replacement with `recover-unknown-model-call` for that exact predecessor, then resume the original run. A grant alone does not prepare a replacement or resume research. Streaming is scoped to this replacement chain; role/client defaults stay unchanged. Complete SSE bytes and normalized response, final usage and failures use the existing capture/settlement path. A missing final response remains an error. Do not combine responses from separate calls or discard earlier unknown charges.


P24-X41 deadline recovery: `research work-continuation recover --double-response-timeout` appends a v3 authorization for the exact paused, exhausted, latest streaming call. A captured HTTP 200 body TimeoutError with positive bytes and elapsed time at its total deadline (at most 1800 seconds) is required. The next separately identified replacement alone receives twice that deadline, at most 3600 seconds. The grant binds predecessor, interruption, request hash, next retry index and campaign evidence; validators recompute the duration. Request input/output limits, provider options and role defaults stay fixed, and the transport restores its client timeout on success or failure. Partial responses and uncertain charges remain historical evidence, never a successful Review.

### One readable whole-Review recovery (P24-X42)

Use the existing `research pause` handshake first. Wait for the current response
or diagnosed transfer failure, matching pause acknowledgement and process exit.
Do not force-kill or start a second runner. A valid saved whole Review must be
consumed before authorizing a new paid request.

`research work-continuation review-preview --run-dir RUN --input TASK --output PREVIEW`
uses a JSON task containing the exact `invocation_id`. `review-apply` accepts that
PREVIEW as `--input`, with `--reason` and `--output`. Apply rechecks the complete
StateRef, frozen snapshot, original prepared invocation, named calls and campaign
receipt. It does not start a model call or expand work/money authorization. Resume
uses the original run directory and existing implementation provenance binding.

The grant admits exactly one new whole-Review request with the original model,
reasoning settings and scientific materials, `stream=true`, `max_tokens=131072`
and total response timeout 3600 seconds. No response replacement or automatic
output doubling is authorized. Failures retain the actual raw delivery and costs.
A complete reasoning-only response is diagnosed as `final_missing`, separately
from truncation, wholly empty content, invalid formal output or transport failure.
A valid scientific rejection is a delivered Review, not successful design approval.
After the trial the runner stops; scientific revision and final `design_ready`
acceptance must be assessed separately. No Subject collection or release follows
from this trial. A grant cannot be reused to send another request.


### Provider diagnosis before another whole Review (P24-X43/P24-X44)

For a received response with reasoning but no final content, first examine the
same call's raw transport, finish reason, usage and settled ledger record. Do not
infer generation completion from HTTP 200 or `[DONE]`, classify a missing terminal
reason as confirmed output truncation, or put reasoning into a Review result.

The explicit Python diagnostic entry point is
`evaluation.acceptance_probe.diagnostic_probe`. Supply the exact original
campaign binding, approved endpoint/model, credential environment variable,
request parameters, timeout and input bound. Custom tasks also require a stable
validator identity. Keep a phase cost cap inside the original campaign ceiling;
send each frozen variant at most once and reuse saved bytes after local parsing
or validation errors. New probes retain partial transport and monetary failures.
Do not infer that a provider honored an undocumented parameter merely because it
accepted the request.

Use small controlled comparisons before large requests. Successful subquestions
are diagnostic evidence only and must not enter the scientific Review ledger.
If changing the diagnostic validator is necessary, preserve the first result and
record a separate offline revalidation against the same raw response. Do not
repeat a paid request to fix a local validator.

New live readiness checks do not authorize collection. Before a new boundary
reached/release record, the existing original campaign writer captures current
budget authority; missing or stale authority and design/collection preflight
blockers prevent the boundary. The execution card must match the exact experiment
used for preflight. Preserve old boundary records and the latest reviewed card.
Do not turn an oracle definition failure into support by filling scientific
placeholders, choosing an aggregation rule, or changing statistical units. Such
ambiguities require explicit research revision and independent re-review.

The one-shot readable Review trial still stops after its authorized send. A new
strict Review contract or later staged review needs an explicit prospective
binding through the existing continuation path. Neither these diagnostics nor
the v7 helper functions clear a consumed grant, retire its failure, or silently
resume the research run.


### Closing the consumed answerless Review (P24-X45)

`research work-continuation trial-close-preview` takes a JSON input containing
`invocation_id`, the exact experiment artifact SHA as `target`, and concrete
`instructions`; optional `execution_id` disambiguates its existing producer.
`--run-dir`, `--input` and `--output` are required for this operation. The preview
opens the original run read-only and binds its exact StateRef. It validates the
failed one-shot delivery and the original revision-priority route. A valid
saved answer, in-flight/unknown delivery, another pending operation, or another
experiment target must not be closed with this interface.

`trial-close-apply` takes that exact preview and `--reason`. Apply only when
execution is authorized and the preview remains current. It appends one closure
record without starting the run. Next, re-preview and submit the **matching**
revision using the existing `research revision` interface at the new StateRef;
the earlier preview's StateRef is no longer current. Closure without a matching
revision cannot resume. Current campaign settlement must be inspected separately
from `delivery_budget_attempt`, which records only the delivery's send-time
reservation. Do not reset or refund a recorded failure.

The continuation stops again at `revision_complete`, before a new whole Review.
`closed_review_revision_complete_review_handoff_required` is an engineering
handoff boundary, not `design_ready` or a scientific verdict. Define and verify
the next review contract against the revised materials before crossing it; do
not clear the closure or silently re-enable the old large request. A user request
to prepare but not resume permits previews, source changes and fake verification,
not closure apply, revision apply, model calls or automatic wake-up reactivation.
### Continuing scientific revision into staged Review (P24-X46)

After explicit user authorization, use `research work-continuation
review-cycle-preview --run-dir RUN --output PREVIEW`, then `review-cycle-apply
--run-dir RUN --input PREVIEW --reason REASON --output RECEIPT` at the same paused
StateRef. Rebuild the preview if state or campaign accounting changed. This
append-only authority permits the existing loop to cross the completed revision
handoff; it does not revive the consumed trial, send a request or promise a
scientific result. Resume the original directory with `--until design_ready`.

Each new whole-review invocation automatically freezes its complete funded
round before dispatching serial question reviews and independent synthesis.
No new round can replace existing unclosed attempts. Complete saved responses
are reused. Streaming, output limits, deadlines and conditional `low` or format
correction remain explicit through transport replacement. An exhausted default
plus conditional strategy pauses this chain; inspect the retained evidence and
continue independent engineering work rather than repeatedly resending.

On scientific rejection use the original issue-ledger/Policy revision route.
On an unsupported analysis definition, retain the gap until scientific semantics
are precise, implement the required capability and verify fixed reference cases.
Do not fill truth values, convert unsupported semantics, clear historical
objections or treat successful delivery as `design_ready`. Final handoff still
requires the exact current independently reviewed card, valid dependencies,
supported oracle, blocker-free preflight, zero Subject and no release.


### Scientific failure during an explicit experiment revision

A committed `proposal_scientific_revision_required` can append a request/v3 method revision bound to the existing experiment request. No manual status edit or second human revision submission is needed. The native loop repairs an interruption between failure recording and handoff without another model send. The original experiment request remains unresolved through upstream repair and is fulfilled only by its actual successful downstream experiment execution. A method with no material change does not authorize another identical paid experiment attempt; remaining diagnostics and budget checks still apply.


For a complete Method final rejected only by v1 short-document lengths, cooperatively pause and verify response durability and process exit first. Use `research work-continuation method-document-preview --run-dir RUN --input INPUT --output PREVIEW` with the exact pending `invocation_id`, then `method-document-apply --input PREVIEW --reason REASON --output RECEIPT` at the unchanged paused StateRef. This P24-X48 recovery is available only for a native selected Method format repair, unchanged scientific inputs and one never-dispatched request (an initial waiting record with zero attempts is permitted). The original final must pass the complete v2 document validator unchanged. It grants no paid request and no scientific approval. Resume the original run normally after related verification; native execution reuses the saved final and receipt, and downstream independent review remains mandatory. Preserve all original failures, reservations and unknown charges. No grant is available for truncation, missing final, invalid lists, changed sources or possible send.


New staged Review rounds use the P24-X49 UTF-8 wire contract (round v2). When diagnosing a full-round monetary stop, recompute all question envelopes with the actual versioned sender encoder, preserving final synthesis capacity and every authorized recovery. Resume only if the complete bound fits campaign accounting including unknown charges. Existing rounds retain their frozen encoding and cannot be rewritten to obtain a smaller bound. This lossless serialization change does not repair scientific definitions or relax review acceptance.


For the exact citation-invalid answer followed by truncated repair, first verify both responses and natural process exit. `research work-continuation review-citation-preview --run-dir RUN --input INPUT --output PREVIEW` accepts `{invocation_id, phase}` and computes complete remaining funding. Apply the unchanged preview with `review-citation-apply --input PREVIEW --reason REASON --output RECEIPT`, then resume the original run. A new `cited_low` identity receives the original formal answer, precise original paths and full materials; it may send once. Saved response reuse is allowed; another provider send or generic recovery extension is not. A failure remains a delivery failure and requires new independent diagnosis; an actual valid scientific rejection returns to original revision. Never edit old source references or the Reviewer conclusion to pass validation.

### Review reasoning-only truncation recovery (P24-X51)

After natural/cooperative pause and exact process exit, use `research work-continuation review-reasoning-preview --run-dir RUN --input TASK_JSON --output PREVIEW`, where TASK_JSON contains `invocation_id`, `phase` and `proof_call_id` for an earlier valid low-effort phase in the same round. Apply with `review-reasoning-apply --run-dir RUN --input PREVIEW --reason REASON --output RECEIPT`. The exact-state preview checks both durable reasoning-only truncations, all preceding phase results, unchanged full materials/dependencies, no unresolved in-flight request, zero Subject, and the cost of one additional source recovery plus the entire remaining round including allowed recoveries.

Apply once per frozen round; resume the original run with fresh logs. Source failures and charges stay retained. Future identical symptoms in this round use one distinct low strategy, with no transport replacement or output-limit escalation. A new complete response must pass the same unit or sole whole-review validator; otherwise save the stop and diagnose offline. Do not reuse the old generic recovery interface to bypass this limit.

### Review formal output correction (P24-X52)

After pause and exact process exit, `research work-continuation review-formal-preview --run-dir RUN --input TASK_JSON --output PREVIEW` accepts `invocation_id` and `phase`. It verifies the existing reasoning policy, complete invalid low answer, all preceding results, exact frozen sources/dependencies, zero Subject, absence of unresolved requests, and complete remaining-round funds. Apply with `review-formal-apply --run-dir RUN --input PREVIEW --reason REASON --output RECEIPT`. Changed state or budget evidence invalidates the preview.

The new request keeps the original Reviewer and full materials, supplies the saved formal answer plus exact output schema and neutral validation diagnostics, and uses low/stream with 16,384 tokens/900 seconds per question or 32,768/1,800 for synthesis. One actual correction send per eligible phase is allowed, no replacement or renewed grant for the same round. An invalid correction remains a delivery failure, never a scientific rejection or approval. A valid rejection enters the original scientific revision process. Historical requests and their validators, failures, uncertain charges and consumed grants remain intact.

### Exhausted staged Review closure (P24-X53)

With the original process naturally/cooperatively exited, use `research work-continuation review-round-close-preview --run-dir RUN --input TASK_JSON --output PREVIEW` with `invocation_id`. Preview derives the exact original experiment target and source-bound revision instructions; it does not request a model or apply a scientific judgment. `review-round-close-apply --run-dir RUN --input PREVIEW --reason REASON --output RECEIPT` appends the closure once. A separate existing `research revision` submission must exactly match the preview target, producer and instructions at its new paused StateRef. Until that request exists, resume is blocked.

After matching revision, resume the original run with the existing `--until design_ready` boundary. Policy/Proposer chooses the scientific revision or new evidence; whole Review remains required. Failed attempts, partial blockers, usage and all unknown charges stay immutable. This interface cannot close in-flight/unknown delivery, omit a call, substitute a valid whole answer, revive the old Review, or fund more attempts in the exhausted chain.


### P24-X54: empty final answer after staged repair

`research work-continuation review-missing-preview` takes `invocation_id` and `phase`; `review-missing-apply` consumes its exact paused preview. The native reasoning-recovery/v2 policy admits only a durable truncated or format-invalid default followed by a complete `final_missing` repair. Both responses, frozen materials, recursive dependencies, original Reviewer, zero Subject and the entire remaining review cost are bound. It permits one `reasoning_low` send in that source phase, with original stream/output/deadline and zero transport replacements. Existing low or extra source-phase attempts, overlapping calls, stale inputs and reused grants are rejected. Failure ends that strategy; it is not scientific rejection. Dossier/v10 retains both failures and the v2 policy; old policies and dossier/v6-v9 retain their original meanings. This does not resolve scientific preflight blockers or authorize collection.


### P24-X55: prospective explicit Review output contract

Newly frozen `review-cycle-round/v3` binds `edara.staged-review-output/v1`: a literal output JSON schema, exact required-source field paths and explicit status/issue coupling. Paths aid navigation and never replace scientific originals or select relevant evidence. All materials, unknown fields, counterevidence and historical objections remain intact. `required_source` remains input metadata; output references contain bare original JSON pointers. The existing scientific validators remain authoritative; schemas do not establish review coverage or a verdict.

The native request dispatcher, source audit and full input funding use the frozen round version. Old round/v1-v2 keeps its exact original messages; changing code cannot reinterpret its failures or authorize another send. The current exhausted chain remains paused until a separately justified native continuation is available. Output correctness, valid scientific Review and reviewed design_ready remain distinct.


### P24-X56: exhausted Review with deterministic blockers

`review-preflight-close-preview/apply` appends closure/v2 only after a terminal low delivery with no valid unit. It binds every durable accounted attempt, current recursive dependencies, exact frozen preflight recomputation, and a full campaign receipt. No scientific verdict is manufactured. The original experiment producer receives only deterministic blockers through an exact matching native revision. Closed identities cannot send again; unchanged experiments cannot freeze another Review round. Closure/v1 retains its valid independent partial-blocker requirement, and historical replay uses saved budget evidence. A new revised experiment still needs the original independent whole Review and all existing scientific gates.


P24-X57: Development Proposer paid delivery is fenced before request preparation and again before transport. Each unchanged atomic work/material binding permits one generation and one targeted repair, including at most one output expansion. A third request is blocked even after node/batch renaming; transport replacement identities share their original operation. Already received/committed responses remain available for free replay through unchanged validators and historical request reconstruction. This prospective admission fence does not alter old request bytes, model parameters, receipts, scientific definitions or Reviewer verdicts. Exhaustion requires a real material or delivery-strategy change before further paid work.


### P24-X58 部署核验

恢复前先核对准确进程、StateRef、在途调用、全部预留与结算。新后继必须能从失败执行重建输入和父任务义务，并通过 native Policy、请求来源、执行提交和审计。不得因为出现新菜单或单元测试通过就启动真实付费段。交付耗尽保留响应与费用，新增材料或经验证的登记策略才可能形成合法候选。

完整输入配置的新消费者使用 proposal-parts/v10，历史 prepared invocation 保持原版本。部署证据须包含固定失败复现、原生后继执行与审计、历史评审恢复、新契约评审、预算拒绝及重复恢复的验证结果，并绑定实际源码。登记策略是固定白名单，不接受 Policy 自拟策略名或提示哈希作为新的尝试额度。

每个新的 Proposal 原子交付段在发送前用当前 campaign 证据核算完整生成、修复与传输替代上界；不会把整份未知后续科研工作的费用记为零。整段资金不足时保留明确拒绝原因并停止付费。非金钱额度按下一合法段的实际缺额走现有 work-continuation preview/apply；不可通过改限额文件或旧恢复接口补次数。

新一轮 Review 只在尚未开始时冻结新语义。每个问题都发送全部可读科学原材料；分项 16384/900 秒、整体 32768/1800 秒，stream=true。新轮次不能借用旧特殊恢复 grant；只有原授权 GLM 的 final_missing 条件允许 low。未知传输和未确定结算必须先处理，不按科学拒绝计。

验收分别报告系统修复、有效评审交付和受审 design_ready。局限仍须在最终设计中保留；无独立整体评审、未处置异议、能力缺口、oracle 或执行预检阻断时不得完成。Subject 与 release 不在继续授权之内。

### P24-X59：资源与实验准备（实施中）

资源声明、验证结果和使用授权分别存储。research resources show/import/export/discover/probe/grant/revoke 使用版本化声明与持久操作 inbox；research requests list/show/respond 管理来源绑定的资源缺口。用户答复冻结请求和实际提供资源的版本，重复命令返回原收据，同 ID 不同内容拒绝。无关账本推进不会使答复过期，资源版本变化会要求重新核验。费用未确定显示 null，不解释为免费。

资源导入文件使用 edara.resource-profile/v1，只导入声明，不隐式授权。敏感凭据不写入声明或模型材料。探测需要显式授权；本地数据核对实际字节，环境探测只检查原配置中批准的固定 Docker 镜像，不自动拉取镜像或安装宿主依赖。资源拒绝和主动暂停保持有效。

新能力的安装不等于 run 授权。research preparation enable-preview --run-dir <run> --reason <scope> --output <preview.json> 仅预览；enable-apply --input <preview.json> --expected-state-ref <exact-json> 在准确暂停状态下原子追加能力授权和实现绑定，不能扩大原权限上限。启用前须验证原生调度、历史重放、完整付费段和实际 CLI 入口；原 run 首次准备及下游交接应单独保存运行证据，不能由离线测试代替。

资源与答复的最小操作顺序如下，所有文件引用由运行目录对应的本机 CLI 读取：

1. `research resources discover --run-dir <run> --output <profile.json>` 只列出配置中明确的资源声明；检查后用 `resources import --input <profile.json>` 提交。
2. `resources show --run-dir <run>` 返回声明及版本。grant 文件必须绑定该声明的 SHA256，明确 actions、stages、max_bytes、max_cost_microusd 和 allowed_hosts；`resources grant --input <grant.json>` 不产生平台能力。再用 `resources probe --resource-id <id>` 保存实际验证。
3. `research requests list/show --run-dir <run>` 查阅缺口；show 另需 `--request-id <id>`。答复 JSON 包含 action（provide/partial/decline/defer/withdraw）、message 和 resource_ids。`requests respond --request-id <id> --expected-request-sha256 <hash> --input <reply.json> --command-id <stable-id>` 冻结请求及资源版本并返回持久命令收据。
4. 启用预览的 `--auto-resume-resources` 只授权资源等待状态在实际验收通过后进入原生恢复。用户主动暂停和 release 边界不会被覆盖；没有该选项时，资源就绪只更新条件。
5. 声明 JSON 不能包含凭据。探测、下载、向作者展示资源位置分别需要对应 grant；未知费用不能填写为已确认零费用。提供资源、给予权限、验证资源、验证准备产物是不同记录。

准备契约修复会在新请求中逐项检查保存候选的验收规则，并说明 JSON 路径只接受字面字段名和整数下标。运行收据自动记录产物摘要；该记录不能替代独立验收参考。补充诊断不改写历史反馈、请求或科学定义，也不刷新原生恢复次数。方法作者与准备程序交付分别遵守各自实际绑定的准入规则。

固定 wheel 集合必须包括传递依赖，每个条目冻结名称、版本、wheel 文件名、SHA256、大小和资源 ID。系统在已授权镜像内离线解析并安装该集合，缺包、源码包或不兼容平台会失败并请求资源/修订；不会自动访问未授权的软件源。原 run 必须先完成准备能力启用和旧 prepared 请求的依赖核验，再恢复调度。

research status --run-dir <run> --watch 默认每 5 秒检查状态和账本版本，变化时输出摘要；--format json 保留机器可读输出。显示准备节点、待答请求、已结算/未知/预留/剩余费用，以及独立进程观测时间。终端退出不暂停研究，也不放行 Subject；持久状态为 running 不等于进程仍存在。本轮不提供独立 Web 工作台。

准备 Review 后发现独立诊断且原显式修订仍未完成时，research revision preview/apply 可附 --preparation-review <实际 Review invocation_id>，生成来源绑定的 v5 子请求。先原生暂停并确认匹配 ack、模型结算及研究进程退出；使用最新完整 --expected-state-ref 提交。该入口只追加诊断并保持暂停，由原生 resume/Policy 交原作者处理；不覆盖原 Review，不释放 Subject，不扩大恢复次数。普通 revision 的稳定空闲要求不变；无关请求、在途调用、已诊断目标或无关 Review 均拒绝。

P24-X61：接入前置科学可行性时，先协作暂停并等待在途结果结算、匹配 ack 与准确进程退出，再使用 scientific_authority.activate 的准确 expected StateRef 追加授权，并由原生 implementation binding 记录当前源码和 Skill。授权不扩大 permission_ceiling、不重启原 run、不关闭已有准备修订。恢复仍通过原生 research resume；无第二套科研调度器。

science.define 使用当前 Proposer；science.review 使用独立 Reviewer、16384 输出上限、900 秒和 stream=true。原生实际调用保留请求、响应、费用及有限恢复记录。发送前预算包括科学定义/前置评审、准备、拟议采集分配及后续分析评审保护；未知费用继续计入，实时余额重新准入。前置拒绝不是完成：科学问题进入来源绑定的作者修订，缺证据允许原生补证据，缺能力或预算停在对应责任阶段。不得将少量样本加上“探索性”字样视为评审通过，也不得以自报成功或产物哈希代替独立科学验收。

前置通过仍需准备独立验收、执行预检与唯一独立整体科学评审。只有全部既有 design_ready 条件满足，才在 stage_boundary_reached / awaiting_release 暂停；fake 测试、准备通过、前置通过都不是科研完成。

P24-X62：用户明确允许追加美元预算时，使用 campaign_pricing.amend_usd_campaign_funding，提供正整数 additional_microusd、准确的 expected_receipt_sha256 和授权原因。原 manifest 不变，旧 receipt 按哈希归档，追加 funding amendment 后再核算完整阶段。不得自动充值、清零未知费用或扩大独立 scope 上限。


### 科学澄清与终局

新 run 的科学讨论能力随原生能力清单启用；旧 run 必须在已结算的协作暂停处，通过 `scientific_dialogue.activate` 绑定准确 `expected` StateRef、授权原因和时间，再由原生 implementation binding 追加实现。先确认匹配 pause ack 和准确进程退出，不手写状态或关闭原修订。继续使用原 `research resume --run-dir <run> --until design_ready`。

语法反馈中的 line/column/character 和片段只针对附哈希的解析文档，不可拿坐标直接修改另一份原始响应。剩余格式修复仍由原责任作者处理；补充已绑定上下文不重置计数。科学争议可定位追问、举证反驳、回上游修订或请求证据/能力；三轮有效往返或无进展后独立裁决。裁决拒绝、缺关键资源和预算不足都是准确停点，不是 `design_ready`。

发送讨论段前保护剩余正式往返、独立终局、准备、采集承诺及后续分析评审；格式修复、输出截断与传输替代按实际合法组合计入。分项 Reviewer 固定 16384/900 秒，final 固定 32768/1800 秒，均 stream=true。不能用当前余额或短 prompt 推断整个目标付得起，也不能删除未知费用或提高模型恢复上限。

### 双 topic 批量运行

使用版本化 JSON 清单，顶层为 `schema_version: edara.research-batch/v1`，并包含：

| 字段 | 内容 |
|---|---|
| `batch_id` | 稳定批次 ID |
| `source_root`、`python` | 已固定源码目录、Python 可执行文件 |
| `batch_dir`、`shared_root` | 批次日志/绑定目录、共享队列目录 |
| `accounts` | `base_url`、`api_key_env`、显式 `account_id`，可选 `max_requests: 1` 或 `2` |
| `entries` | 一至两个条目，每项 `id`、`topic`、`config`、`run_dir`、`campaign_dir`、`budget_microusd` |

先用原生 campaign 流程分别创建 campaign，并让每份 config 冻结对应 receipt 与总额度；清单不创建或转移旧费用。模型和 Decision 服务使用的账户都须明确映射，凭据只用环境变量名。run、campaign、缓存、批次日志和共享队列目录不能重叠，源码、资源和固定 Docker 镜像可只读共享。

```powershell
edara-agent research batch start --manifest <batch.json>
edara-agent research batch status --manifest <batch.json>
edara-agent research batch pause --manifest <batch.json> --reason <reason>
edara-agent research batch resume --manifest <batch.json>
```

`start` 不替换已有 run；`resume` 核对原绑定的源码、topic/config 和目录，已达阶段边界的条目不再启动。Windows 子进程以 Hidden 启动，每次独立 stdout/stderr/result 文件。单个 run 使用原生 `research pause --run-dir <run>`，不会暂停另一条目；批量 pause 向清单各 run 分别提交原生暂停请求。

状态分别显示每个 topic 的真实阶段、进程、等待原因、结算、未知和预留。请求等待共享账户配额或 Retry-After 冷却时，不消耗恢复次数、不新建发送尝试；进程异常只释放本地占位，未知调用保留原账本处理。默认最多两个模型请求、每 run 一个，重型本地任务串行。两个真实进程的 fake provider 测试只能证明隔离和流程契约；新付费 topic 的研究内容和额度必须另由清单明确。

### 固定上下文中的共享来源依赖

`ContextBuilder` 对 `artifacts`／`related_artifacts` 中字节完全相同的 `dependencies` 列表，以 `dependency_sets` 保存一次，各制品的 `dependencies_ref` 指向该完整列表的 canonical SHA-256。展开后必须与原列表逐项一致，包含原 run、task、document、span 和文本哈希；不同任务的依赖不合并。只改变准备输入的表示，存储制品和读取工具仍返回原表示。完整科学字段、规则、任务包、原文和原审查意见不裁剪，实际请求容量检查继续执行。

第 21 次停止说明中的“修正后审查被阻塞”是 Policy 叙述错误；应以记录的失败、处理状态和实际菜单为准。原 review 错误已由新 Reviewer 提交处理，后续停止来自补证提取容量错误。

### 无效枚举的作者纠正

`invalid_choice` 复用现有 `author_feedback` 和原任务剩余资源：唯一完整提取稿只含非空字符串的枚举校验错误，已失败的格式修复只改变这些精确字段且通过完整输出校验，才可提供作者纠正动作。严格 canonical JSON 对比拒绝其他字段或类型变化。反馈包含原稿、失败修复、`field_errors`、原来源和独立意见；同稿中未定义的关系端点同时列明及提供已声明键集合，不由程序选取端点。跨 run、改拼写或下标不刷新该类别的缺陷身份。作者必须新提交，旧失败保持未消费，后续科学来源审查仍独立执行。外部来源、制品越权或原文未送达不走此路径。

### 来源缺口评估与继续运行

当前 Policy 可在已有合格关系证据、没有待审或待提取材料时选择 `resolve_gap`，不必先生成 synthesis。旧 gap 仍开放不等于必须继续 acquire；应按具体缺失事实选择补证、综合或缺口评估。旧来源 `no_progress` 计数不再全局阻止已授权的审查纠正及新缺口评估，检索自身的旧无进展边界仍保留；这不宣称源侧已经完成全部内容级进展机制。

新 `anchor`／`gap_resolution.span_ids` 保存所选合格 `evidence_artifact_ids` 的实际引用闭包，完整回读仍保存在 `dependencies`。原负评和 uncertain 原文继续实际送达，但不因回应旧意见就自动成为采用证据；真实采用 uncertain 证据仍拒绝。

`close_gaps` 是现有 Policy 决策的一种动作，接受当前已独立审查通过的解决记录所覆盖的 open gap 非空子集。事务同时验证原观察的授权集合、当前有效性及同一解决记录身份；变化时拒绝或记为 stale，不能改用 Policy 未见的解决版本。关闭后发出原控制图事件，继续同一 run；原 `stop` 附带关闭的历史契约仍支持。旧 gap 的已通过解决记录不会挡住后来新增且尚未评估的 gap。Study／报告既有消费者保留这一科学动作；不开放真实实验或报告模型。

Reviewer 重复提交已指派对象时返回 `review_coverage`：`duplicate_indices` 给出重复位置，漏项单独列明；原响应不去重，不选择其中一份判断，仍需 Reviewer 在原余量内完整重交。任何未指派对象仍是 `review_scope`，不因此获得纠正权限。
