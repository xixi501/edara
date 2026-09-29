# 配置、运行、恢复与审计

原生证据提取 v3 的 `parsed_index_sha256s` 是完整且固定的来源范围。初始提取列出全部有效解析集合；定向补读仅列出已选择的集合。诊断漏读时同时检查计划依赖和这份列表，不以“最后一次解析结果”代替全部来源。已有运行继续使用原冻结源码；本次契约变更必须新建 run。

## Jev 新运行

启用 Jev 使用 `edara.api-research-config/v2`，在 `decision_services.jev_passage_selector` 显式冻结 `typesafe/jev-1.13`、端点 `https://openrouter.ai/api`、协议 `openrouter_decisions`、变量名 `JEV`、返回身份允许列表及批次预算。调用为非流式 `POST /alpha/decisions`，请求不使用 chat messages、temperature 或 max_tokens。32k 窗口分配为输入 24k、输出核算 4k、安全余量 4k，每批最多十六个评分问题。[官方接口](https://openrouter.ai/docs/api/api-reference/alphadecisions/submit-a-decisions-request)

Windows 用户级变量由实际登录用户显式注入启动进程，例如 `$env:JEV = [Environment]::GetEnvironmentVariable('JEV', 'User')`。隔离账户的 User 环境不是桌面用户环境。配置只保存变量名，启动脚本不得输出值或写入配置。Jev 使用原有网络策略和调用日志，失败不切换提供方或排序方法。

创建新 USD campaign v2，冻结总额与 `local-comparison` scope 上限。新配置下 Subject 的 billing_policy 和 ledger_path 必须指向同一个 campaign 研究账本，不能另建不累计的余额。首次发送前检查完整选段计划上界；失败和不确定调用保留预留费用。保存响应复用，未知发送沿用显式恢复流程，不自动重发。

`decision_service_failed` 是判断失败；`analysis_capability_unavailable` 是采集前发现参考能力缺口，均不表示科学接受或研究完成。保留计划、来源、诊断及费用；需要改实现时冻结新源码、建立新 run，旧 run 保持原样。原聊天协议和 v1 配置不自动升级。

2026-09-29 的真实接口响应显示 score 与各概率分别保留两位小数。验证器按每项 ±0.005 的舍入区间检查是否存在归一化分布及对应均值，不要求舍入后的字段精确复算相等；排序保留原始 score，不重写概率。局部评价的代码修订使用新评价目录，可通过 `evaluation.passage_pilot --replay-from` 绑定旧请求与响应哈希只读复算；原失败目录不修改，也不重发已收到的请求。科研 run 仍禁止跨源码续跑。

局部评价可显式冻结 `--completion-limit CALL=32768`。此前已有请求时，只有完整保留、身份与 usage 有效且 `finish_reason=length` 的响应允许建立关联的新调用；完整成功和结果未知的请求均禁止这样重发。新请求只增加输出上界，保留原材料、规则、旧失败及累计费用。未发送的指定调用可预先冻结更大输出额度。多次评价目录之间沿带哈希的复用记录读取原始响应，不重复计费。

评价的 transfer 记录分别保存建连及响应总耗时、请求写入到收完响应的耗时，以及持久化耗时；响应复用保留原测量并标记复用。早期评价缺失的聊天网络测量保持 unknown，不以重放或控制台总时长填补。provider 缓存只取原始 usage 中明确报告的命中 token，未报告为 unknown。

P24-X9 新运行使用 edara.api-research-config/v1。配置模板为 configs/evidence-prefix.json、configs/proposal-prefix.json 和 configs/exploratory-experiment.json，分别声明证据、设计和实验能力。`exploratory-experiment` 只表示允许真实实验执行，不固定实验范围；每次设计由 Policy 通过 `proposal.experiment.design` 选择 `exploratory` 或 `complete`，并保存范围理由、`scope_state_ref_sha256`、Policy view hash 和 StateRef 绑定。模板不包含凭据、已核实价格或本机资源，填写后才能进行真实运行。

## 配置

研究端口固定为 policy、proposer、scientific_reviewer。每个端口显式声明模型身份、HTTPS 地址、凭据环境变量名、请求参数及调用和 token 上限。凭据不写入配置、请求上下文或 Git。独立 Reviewer 的身份不能与提出者混同。

P24-X11 的角色 limits 增加 model_context_window、output_reserve、safety_margin 和 context_batch_target。模板默认分别为 131072、32768、2048 和 6000；结合 request_input_token_bound=120000，单次完整 messages 的保守输入上界为 96256。这些是冻结配置值，不是服务商窗口探测结果；实际运行前须核对对应模型。批次还受有效输入预算四分之一约束，管理调用使用同一角色和原授权余额，不增加预算。

公共模板显式配置 `model_call_recovery`，schema 为 `edara.agent-model-recovery-policy/v1`，`retry_delays_seconds` 为 `[5, 30]`。`preflight` 的同名报告显示 `status=enabled|disabled`、冻结延迟列表及 `automatic_retry=false`；它说明恢复授权，不代表未知已发送请求可自动重发，也不改变确定未发送请求的连接重连。历史配置缺少该字段时仍为 disabled，不能用新模板默认值回填。替代调用计入原角色、run 和 campaign 预算，旧不确定预留不释放，预算不足直接拒绝。

被测端口统一配置为 subject_api 下的 edara.subject-api-catalog/v1；ports 以明确名称映射到每个模型的身份、地址、凭据环境变量、请求参数、token 上限、billing_policy 和独立 ledger_path。实验计划按名称选择端口。单模型也使用该目录，不再接受另一套顶层单端口格式。

hard_budget 限制整个 run 的模型调用、输入输出 token、费用、节点与计划变更；control.limits 限制决策步数、执行和网络消耗。研究模型使用冻结 campaign，Subject 使用各自账本，二者都计入 run 总预算。发送前预留，响应后记录实际费用；未知调用保留预留。不得通过重启、修改旧配置或重建账本清零额度。

memory 声明 hybrid 本地资源或明确的 lexical_baseline。parser 声明固定版本、资源路径与清单 hash。Windows 的运行、缓存、模型与解析资源位于 D 盘仓库外。

P24-X12 的 `literature_sources` 可以使用 `arxiv`、`openalex`、`crossref` 和
`semantic_scholar` 的任意非空子集。provider 凭据只通过环境变量注入：
`OPENALEX_API_KEY`、`OPENALEX_MAILTO`、`CROSSREF_MAILTO` 和可选的
`SEMANTIC_SCHOLAR_API_KEY`，不得写入 config、run 或 Git。每个来源独立记录速率、
Retry-After、cooldown、失败类别和缓存命中。跨进程 journal 属于新 run 的运行证据，旧
run 不读取新 provider 状态。

发现阶段在统一适配器边界记录 provider 能力。401/403 会在当前 run 内标记为
`quarantined`，后续 query plan 自动过滤该来源且不重复发送；429、5xx 和 timeout
只进入有界 cooldown。已生成的 query plan 不改写，执行时写入
`provider_quarantined` 的 synthetic unavailable attempt。检索与全文 route 的能力状态
分开维护，全文访问失败不移除发现来源。

全部来源因认证或权限故障不可用时，搜索 receipt 的状态为
`inconclusive_provider`，保留 provider snapshot 和原始 attempts；这不是
`no_seed_found`，也不是科学拒绝。设计阶段可以带着明确的 open questions 继续，不能把
缺失来源写成支持性证据。

补充检索失败时按以下顺序处理：继续健康来源；完成有界的查询改写和一次引用扩展；
最终写入 `inconclusive_provider`、`no_seed_found`、`no_relevant_candidate` 或
`partial_fulltext_unavailable`。补充查询达到确定性上限仍未闭合时，保留 `accepted_with_open_questions` 和完整缺口记录，允许 Proposal/设计继续，但缺口只能作为限制或未决问题，不能写成支持性证据；后续检索入口仍保留。只有证据级补充完成全文、原子和关系复核后才能关闭
缺口。停滞检测使用完整 coverage 语义状态；gap hash 或排列变化、重复解析同一来源都不
算新增证据进展。运行时以历史最佳 accepted `(atom_id, relation)` pair 集合比较 coverage：
只有严格新增 pair 才把无进展计数重置为零，相同、回退或仅 gap 顺序/hash 变化各计一次；连续两次
无净新增即停止补证候选并进入 open-question Proposal 路径。Graph merge 只保留当前 query
plan 仍包含的 `(atom_id, requested_need)` 历史 accepted relation；invalidated Evidence 不
会因此重新变 active，完整 accepted Gate 仍要求 active Evidence。coverage 完整但所缺 active
关系均有 invalidated Evidence 记录时，Proposal 仍按 open questions 接收，并显式记录失活关系
和限制；缺少历史记录不能借此通过。工程进展、科学评审和真实费用分开
报告；preflight 或 fake provider 通过不等于真实论文检索成功。

analysis.container 明确 Docker executable、context、image digest、cpus、memory_bytes、pids_limit，analysis.timeout_seconds 声明超时。镜像预先具备 Python、numpy 和 scipy。执行时断网，不安装依赖。paper 使用英文，tectonic_executable 明确指定编译器。

## 启动

```powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run>
edara-agent research status --run-dir <run>
```

run-dir 必须为空目录。Windows 下完整运行路径还必须只含 ASCII 字符：隔离 Docling 进程在 run 下建立临时目录，原生 PDF 解析不支持中文路径；创建 run 时在建库和模型调用前检查此项。topic 原文字节保存到运行输入；topic 中的 URL 或重复提供的 --reference URL 是未核验线索。preflight 检查资源和冻结分析镜像；预检通过不证明 API 可达、Reviewer 接受或科学有效。最终 PDF 编译器缺失会报告，不能以草稿代替 PDF。

指定 evidence-prefix 或 proposal-prefix 配置时，预检不要求 Docker 分析镜像或 PDF 编译器；实验目标仍检查冻结镜像。研究端模型凭据、解析器资源、价格和 campaign 剩余预算须在启动前核对。模板研究目标与所选终点一致。

W09–W11 收口后，首个真实闭环只允许使用新的 ASCII-only 空 run 目录和现有 API topic，第一轮预算上限为 12 USD，并按当前 provider pricing 同时限制输入和输出 token。启动前逐项核对模型身份、provider endpoint、解析器资源、凭据环境、strict network、campaign 和预算；这些核对必须留在新 run 的 preflight 记录中。运行从 Evidence/Proposal 进入 `exploratory-experiment`，但具体范围由 Policy 在每次设计时选择；scope、理由、输入 hash、Proposal 版本和 StateRef 必须贯穿计划、执行、评审和后续 cycle。真实实验进入前另行通过冻结 Docker digest、断网、资源限制、身份和结果审计探针；Docker 不可用时暂停，不提供宿主机 fallback。该 run 的完成标准是至少一次实验执行、独立结果评审和一个合法的后续 Policy 动作，不宣称科学结论成立。

真实运行期间未知发送、权限、状态完整性、预算和工程错误立即暂停；provider 暂时不可用沿用 `inconclusive_provider` 和既有有界恢复。首个 run 结束时必须保留 StateRef、调用和费用、来源、失败及限制，或者保留明确暂停诊断。

进入 `exploratory-experiment` 前必须另行通过 Docker daemon、冻结 image digest、UID、只读源码、断网、资源限制、退出状态、stdout/stderr 和结果文件探针，并将 `analysis.container` 从 `null` 改为冻结镜像配置。Docker 不可用只能暂停并记录诊断，禁止宿主机 fallback。

新运行捕获完整源码清单、配置、模型及 Skill 契约。普通 resume 只接受原冻结源码；修改源码后可以显式使用 P24-X17 阶段检查点创建独立执行分支，或从头新建 run。历史运行目录不被迁移或改写。

## 恢复

P24-X17 的 `research checkpoint list --run-dir <run>` 从已提交历史识别五种稳定点，也可识别未曾生成检查点索引的旧运行。索引是派生文件；权威依据仍为完整 StateRef、事件和 CAS。`research checkpoint changes --run-dir <run> --output <changes.json>` 生成源码差异清单。为每项填写 `invalidates_from`（检查点阶段名、后续 `analysis` 或 `none`）及具体理由；未填写的声明不能通过。兼容性按整个保留前缀已执行的最远阶段判断，包含较早研究轮次；后续修订已作废的节点或 Evidence 不能复活。

用 `research checkpoint preview --run-dir <run> --changes <changes.json> --output <preview.json>` 查看候选、失效原因、推荐点、检查点之后的执行和未完成请求；可加 `--checkpoint <id>` 指定兼容点。预览不发模型请求。未知已发送 Subject 调用阻止跨检查点继续，不能借此自动重做采集。`research checkpoint restore --run-dir <run> --preview <preview.json> --output <empty-directory>` 复制稳定前缀，在当前验证器下完整重放后追加唯一执行分支，并保持 paused；只有随后显式 `research resume` 才继续运行。预览后源码、源状态或声明变化时必须重新预览。

原 `run_id` 表示继承的研究历史；`execution_branch_id` 区分后继执行。源目录保留检查点之后的全部失败。新增调用使用分支 campaign scope，祖先收据不重复计费；campaign 不重置。恢复不会修改冻结配置、增加权限或把未知请求变成未发送。恢复中断留下 `checkpoint-building.json` 时，该目录禁止 resume；不得手动删除标记冒充恢复完成。

恢复期间持有源运行写锁以排除仍活跃的进程；崩溃后未记录 paused 不妨碍取得该锁。第一版要求存储、对象与 Skill 契约兼容，真实后继执行必须沿用原共享 campaign；不支持仅有独立 `model-budget.json` 的运行跨版本付费继续。更改配置、权限或契约需要另行实现显式迁移。

`research pause --run-dir <run> --reason <reason>` 向后台进程提交持久暂停请求。当前外部响应照常保存，下一次发送或调度边界停止。请求和确认按 ID 区分，新请求不会被旧确认吞掉。该入口适用于已包含此机制的 runtime；不会给正在运行的旧进程热补代码。

```powershell
edara-agent research resume --run-dir <run>
edara-agent research audit --run-dir <run>
```

普通 resume 只接受该执行分支已冻结的源码和配置，恢复默认完整重放审计并执行领域验证。已完成模型调用和已保存响应复用原记录，不重复付费。Subject journal 中 prepared 表示尚未发送；dispatched 无完整响应表示结果不明，不能自动重发；captured 已保存服务商字节，可继续完成提取与结算；received 可复用规范响应。

研究模型的已发送未知调用同样不盲重试。现有 recover-unknown-model-call 只处理其明确的研究模型调用，要求原状态 hash、调用 ID、理由及冻结恢复授权；它不授权重发未知 Subject 调用。操作前查看实际诊断，不通过改写 journal 解除状态。服务商确认截断后才允许创建新的容量请求；该请求保留原逻辑调用关联，并在 v2 model request 中记录旧参数、新参数、授权上限、上下文窗口和调整原因，旧请求不可改写。

该恢复命令先只读检查冻结授权、原调用与角色、替代链及剩余预算。缺授权、次数耗尽、StateStore 冻结预算不足或身份不符的拒绝不写入 interruption、替代调用、预算预留或运行状态，也不发请求。共享 campaign 余额仍在实际发送前校验和预留；只读预检不锁定其他 run 的余额。已有替代记录按原结果返回，不解除其他暂停。通过预检后才提交既有恢复记录；恢复是显式操作，不是把未知调用改标为未发送或删除旧费用。

上下文管理的原请求、原始研究目标、来源快照、批次、摘要及管理结果存于权威 StateStore。已保存的摘要及独立覆盖检查响应按调用日志复用；最终释放原执行和最后一次管理结果原子提交。检索索引不是恢复前提。history/explain 可查看管理过程，固定历史状态不会混入后来完成的摘要。已注册的结构化列表能力支持按冻结工作项拆分和续批，history 的 work_coverage 显示已完成和剩余项、来源状态与实际调用。成功批次不重发，最终科学提交只发生一次；未知发送不自动重发。context_management_blocked 表示没有满足契约的管理路线。不能通过扩大旧 run 配置、忽略必需材料、缩减研究目标或修改冻结 runtime 解除。

摘要批次上限同时考虑生成模型和独立检查模型。跨操作复用仅适用于来源全文 hash、片段范围、摘要额度、实现和冻结模型配置一致的已审摘要；history 中的 source_summary_ref 指向原审查记录，当前复用没有新调用及费用。不同的来源或配置必须重新处理。

列表批次的非法输出反馈只属于该分区；修正时保留已接受条目，不能把其他批次的回答当作修正依据。同一来源此前已提取的原子身份随请求冻结，重复原子在输出适配层处理。查看成功批次时，received 表示响应已经保存且等待父 Skill 的最终科学提交，并不表示请求需要重发。

上下文计划的 schema 保持 `edara.agent-context-plan/v3`；新计划使用 `implementation=context-manager/v3`，保留 `implementation=context-manager/v2` 的历史读取与验证。支持的列表进入容量管理后优先按工作项拆分或续批；批次目标只计可变列表的规范序列化大小，固定提示、共享条件和契约仍完整保留，并计入实际请求的输入硬上限。单项仅超过批次目标时可继续，完整请求超过硬上限则暂停 `context_management_blocked`。原调用只有一项且截断时保留有界 `context.output_compact`；已有列表的子单项采用 `context.list_compact`。非法输出修正所需的已接受条目和反馈若超过硬上限，同样明确阻塞，不通过拆分丢失约束。成功批次继续复用，只有覆盖原清单全部工作后才提交父 Skill 结果。

连接恢复仅用于能够确认未发送的请求，沿用持久化等待窗口和原预留。HTTP 200 不证明正文完整；不完整字节保留为诊断，不进入科学材料。已收到的空正文或非法 JSON 保留实际费用，并向对应操作提供输出修订反馈。科研模型的服务商确认截断进入 output_management_required，由 Policy 授权紧凑完整重生成；新调用仍受原角色与 campaign 预算约束。截断调用在上下文管理记录中消费，完整调用在科研执行中消费，两者均保留费用，不重复计费。Policy 自身的输出截断也使用有界重生成链，完整目录超限可分页；已保存的导航和决策响应复用，发送未知仍禁止自动重发。

Policy 材料选择只接受提示中所选 Skill 的目录 `material_id`。模型看到目录 ID、Skill 和说明；
说明保留候选题名、查询、阅读问题、选中章节和评审语义。`literature.atom.focus` 还展示
`compatibility_group`，只用于判断哪些材料共享同一评审集合，不能作为材料 ID 输出。
Kernel 的内部来源引用与依赖仍保存在完整 fixed view 中，不作为可选 ID。材料选择失败时，
反馈记录所选 Skill、错误 ID 及该 Skill 当前合法目录 ID；核对原始输出和绑定的 fixed view，
不能把内部 `gap:`、`parsed:` 等引用自动改成目录 ID，也不能改写失败响应。相同计划、材料和
合法动作下三次输出失败后，运行暂停为 `policy_output_stagnation`；不会自动发起第四次调用。
普通请求的完整 fixed view 与原请求在 `model_call_prepared` 同一事务提交到 `policy_catalogues`，
并由原始 `context_ref` 校验绑定；分页先冻结目录，页面请求复用已有目录。两类请求均使用
`policy_view_ref` 在固定读取范围内读取完整绑定；分页恢复仍限制于原请求展示的目录页，
不重新发送已保存响应，也不从模型展示内容反推内部依赖。

Docker 恢复核对既有容器身份、输入和操作记录；不能因为暂时查不到状态而建立替代容器。编译失败保留已接受稿件，修复编译环境后恢复，不重跑实验。

科学拒绝后的局部修订由 Policy 选择，再经联合设计评审。只修改分析计划时可复用该拒绝记录绑定的原采集；修改假设、方法或其他实验字段则重新采集。分析与论文均核对原采集卡，避免把不同题目、条件或重复的数据混用。事后分析修订必须在论文中披露。

Proposal-prefix 的评审使用固定的 W06 回合预算：最多三组 Reviewer→回应/修订，每次实际回应和对应 Reviewer 结果提交为独立 round，之后由现有 Policy 最多执行一次 `proposal_adjudicate`。裁决制品与真实 round 预算、当前 turn、`run_control` 和下一设计节点在同一 CommitBatch 提交；中断恢复继续原回合，不重复消费 Reviewer 或回应预算。有依据且绑定 Evidence 的 rebuttal 不强制生成方再次修改。`accept_limited` 只开放探索实验设计并保留不可省略的 limitations，不能直接进入 Evidence 或宣称科学有效；`resource_pending`、`hard_block`、权限、来源、预算和状态完整性错误进入暂停。没有新证据、真实错误、来源更正或用户目标变化时不得递归重开完整评审链；新的 reopen fact 必须来自可核验的新事实。

W06 重开只接受新提交、当前仍 active 且来源/关系身份未被历史裁决链消费的 Evidence，或现有显式人工修订请求与本次评审执行的受影响绑定。仅修改候选文字、视图 hash、receipt 或恢复旧来源不增加回合。重开链固定沿用起点证明，允许按同一非零 fact 连续提交第 1、2、3 轮；期间材料缩减、恢复或增加都不重置已用预算。历史记录、失活 Evidence 和此前裁决保留原样。

主动信息需求使用统一 `research_request` 动作。Proposal、实验分析和论文阶段通过现有 Policy/Kernel 菜单发起请求；请求与其 query-plan 节点原子提交，后续检索与证据处理复用现有 Skill 链。父任务返回只提供新的决策机会，不自动关闭 EvidenceGap、重跑原研究或把 metadata 当作 Evidence。

有效结果提交后，Policy 会在当前任务菜单中看到补证、诊断实验、研究修订、显式论文准备、方向关闭/切换和任务级结束候选。结果 `outcome` 固定为 `positive`、`negative` 或 `inconclusive`，与 `scientifically_valid` 分离；三种有效结果都可继续研究或关闭方向，`prepare_paper` 必须先通过 `paper_ready`，不能按结果值自动写论文。选择继续研究时，`research_cycle` 记录与 turn 在同一 CommitBatch 绑定具体目标、理由、来源结果、保留前缀、受影响后缀和完成条件；同一父结果已有 cycle 记录时不得重复提供。有效阴性结果可使用 `finish_exploration` 正常结束并写入 summary、limitations 和 preserved refs，不建立科学 completion，也不要求论文。新实验设计产生新版本，恢复和 history 继续按 StateRef 读取旧结果、旧分析与旧执行卡。

Evidence relation 新运行使用 v2。关系审查先为每个 need 独立选择最多三个候选，再执行带
`requested_need` 的独立 Reviewer pair；同一 statement 被多个 need 采用时分别计入 pair 和调用上界。
accepted 需要四项关系检查全部通过，insufficient 不得影响同一 atom 的其他 need。coverage 按
`(atom_id, requested_need)` 保留缺口，不能因另一个 need 已接受而关闭当前 gap。源码或 relation
契约变化后必须创建新 run；历史 v1 run 不迁移、不改写，使用原冻结 runtime 审计和恢复。

## 导出与索引

历史查看与人工修订使用同一 StateStore：

```powershell
edara-agent research history --run-dir <run> --state-ref '<StateRef JSON>' --format text
edara-agent research diff --run-dir <run> --from-ref '<StateRef JSON>' --format text
edara-agent research explain --run-dir <run> --artifact <sha256> --format text
edara-agent research revision preview --run-dir <run> --artifact <sha256> --instructions '<revision request>' --format text
edara-agent research revision apply --run-dir <run> --artifact <sha256> --instructions '<revision request>' --expected-state-ref '<preview StateRef JSON>'
```

preview 不调用模型、不提交事件，报告记录依赖上的确定影响与仍需科学判断的部分。apply 只在持久暂停或完成且没有未处理调用时追加请求；StateRef 变化后必须重新预览。当前支持模型 Skill 的主产物，存在多个有效生产执行时使用 --execution 指定 invocation_id；原始来源和确定性输出通过修订其上游处理。resume 使用原配置及剩余预算，由 Policy 选择后执行。产物实际变化后重新计算影响并重做受影响评审；返回相同产物时保留新执行记录并复用仍有效的下游。完成记录始终绑定其原状态，修订不会改写旧结论。

首次 Ctrl+C 请求协作暂停：当前请求返回并持久保存后停止后续调度。再次中断强制退出后，恢复仍按逐调用日志处理，不能将已发送但结果未知的请求当成未发送。

```powershell
edara-agent research export --run-dir <run> --output <export.json>
edara-agent research export --run-dir <run> --output <export.json> --paper-output <paper-dir>
edara-agent rebuild-index --run-dir <run>
edara-agent rebuild-index --run-dir <run> --state-ref '<StateRef JSON>'
```

导出保留固定状态、科学材料、模型原始响应、Subject 调用审计及费用。完整论文交付包含英文 LaTeX、BibTeX、claim 追踪及 PDF；未完成状态不得标为科学完成。输出目录必须满足命令的空目录要求。

独立科学与上下文镜像及其 CLI 已移除。StateStore 内部引用表、检查点和检索索引可重建，权威审计与原始材料不修改。status、audit、export 支持完整 JSON 的 --state-ref；历史 status 不混入当前 campaign 账本。状态读取、导出和审计不调用模型。快速 status 的 full_audit_not_run 不表示完整审计通过。新 runtime 拒绝与源码清单不同的 run；使用历史冻结环境审计旧 run，不给旧记录补造新契约或新结论。

rebuild-index 从权威记录生成新的本地检索索引，完成后原子替换当前索引；原索引损坏或缺失不阻止重建。索引格式不符时明确要求执行此命令，不在旧表上静默继续。指定历史 --state-ref 时只建立临时索引，不覆盖当前文件。删除索引不删除历史事实、冻结的请求正文或调用日志。

## 排障与验证

活动 API analysis 启动前必须在 analysis plan 声明 `oracle_registry_id=mean-judgment-v1`。Harness 从冻结 observations 生成并保存 oracle registry（版本、来源、生成时间、analysis plan hash 和 registry hash）；implementation、Reviewer 和 trial/formal manifest 只接收去掉 expected 的 plan。registry 缺失或 hash/案例不一致直接阻塞。`known_cases` 只用于诊断，不能替代 registry。Claim 的值、单位、双边范围和 review outcome 仍由独立 Reviewer 复核，代码只做结构与冻结材料绑定检查。

先查看 status 的 reason_code、预算和未完成调用，再定位具体操作。科学拒绝通过研究修订或新证据解决；格式和绑定错误在对应操作修复；缺失资源保留真实状态。不要改写历史原始响应、失败尝试或 Reviewer 结论。

原生模型 HTTP 错误在 `control/provider_errors/<native-call-id>.json` 保存请求引用、账本调用 ID 和最多 64 KiB 的错误正文样本及哈希；共用 campaign 时也写入对应 run。此诊断不会将调用标为成功、释放未确认费用或授权重发。旧 run 缺少的正文记为不可观察，不通过再次请求补造。

用户明确切换到 AutoDL Reviewer 时，新配置 v2 使用 `https://www.autodl.art/api/v1`、模型 `GLM-5.3-flash`、`provider_endpoint_id=autodl-openai` 和变量名 `AUTODL_API_KEY`；凭据显式注入进程，不保存密钥。先核对官方模型目录和价格，再通过 `amend_usd_campaign_pricing` 传入新价格、当前账本 SHA-256 和授权原因。该操作只追加价格并保留旧账本快照，不能更新旧费率或增加预算；旧失败费用继续计入。冻结新配置后从原研究目标新建 run。返回身份和 usage 仍按原协议严格核对，不隐式回退至其他端点。

新运行使用 edara.agent-run-control/v2。程序异常的类型和消息与 engineering_failure 暂停一起提交；重启后 status 仍能读取诊断。恢复不删除该历史控制事件，旧状态查看仍能看到当时的错误。

2026-09-18 风险课题真实 run 在证据响应已收到、归约尚未提交时因重复 qualifiers 暂停。该 run 保持冻结且监测关闭；工作树中的输出规范化修复仅用于新源码的新 run，不能写入旧冻结包或修改 source manifest。再次真实验证应从原 topic 创建新 run，先核对共享 campaign 的累计费用和剩余授权；旧 run 的费用和失败不重置。本轮工程修复先完成离线验收，不自动启动真实请求。

pytest 统一使用：

```powershell
python tools/test_runner.py run -- tests -q
```

默认测试使用 fake provider 和固定 fixture。测试临时目录位于仓库外；失败保留目录用于诊断，确认无后续用途后再清理。完整离线闭环、实际 Docker 隔离、真实付费科研及论文 PDF 是不同的验证证据，分别报告。

PDF parser 子进程保持 `-I -B` 隔离，并由当前加载的 runtime 解析 package root 后通过固定 bootstrap 启动 `edara.pdf_worker`；不继承 `PYTHONPATH`，也不回退到旧 site-packages。`edara-agent preflight` 先执行同一 bootstrap 的 worker import probe。解析结果保留 PDF hash、parser fingerprint、错误 observation 和来源 StateRef；同一 fingerprint 的重复失败不会自动生成新的 parse node，只有输入、parser/runtime 或配置发生可审计变化时才由 Policy 选择显式重试。部分 PDF 成功时下游只消费成功子集，失败来源仍保留在 parsed index 中；全部失败进入 environment/resource/harness 路由。

大型 literature list 在首个模型请求前按冻结 work IDs 和 capability-specific 输出预算进行容量预检，超限时先提交稳定 parent/child partitions；顺序、source refs、hash、coverage 和 StateRef 不变。小列表保持单次请求，已完成批次恢复时不重发。

Parser retry identity now includes the acquired full-text index hash and parser configuration hash in the durable PDF parse execution, alongside the PDF hash, parser fingerprint, and source StateRef. A matching identity is terminal; only an audited input, configuration, or parser change can expose a new parse action.

P24-X15 的响应别名可通过 `amend_usd_response_alias` 显式追加：必须绑定准确端点、请求模型与返回模型，保留修改前账本及原因，不变更价格、预算或旧调用。原生消费与恢复仅接受该 run 冻结配置中的角色绑定和 `response_model_aliases`；共享账本后续增加别名不会扩大旧 run 的消费权限。AutoDL 请求保留 `GLM-5.3-flash`，其已观察到的返回名 `glm-5.3-flash` 需显式列入新配置；原始返回名始终保留，禁止自动转换大小写。
