# Topic→Proposal 真实运行验证计划

> 入库整理：本机路径以 `EDARA_LEGACY_REPO`、`EDARA_LEGACY_DATA_ROOT`、`EDARA_LEGACY_LOCAL_ROOT` 代称；仅替换定位前缀，历史结论与标识保持。原文保存在仓库外整理备份中。

**文档位置：** `D:\E-DARA-framework-migration\docs\handoffs\topic-to-proposal-live-plan-2026-10-22.md`

> 当前指令：先复核 Policy 再次停止的原因，判断原 JSON 是否可无损恢复；只做通用确定性修复与必要定向验证，停在真实 run 之前。当前 run 仍为 output_blocked/waiting；本轮不应用真实恢复、不调用live。R5后续工作暂停，不追加预算、不提交或push。

### X59 原响应恢复与停止理由复核（不启动 run）

最新响应 `call-98681734ea72bcae62254cdf` 的logical及wire system确实含X58的新设计阶段说明；原观察也完整保留了 `conclusion_requirements_open`、两项履行错误及三个报告义务。Policy仍把更早的audit schema错误当作最新问题，并误称字段来自ConclusionTask。输入确有时序歧义：running execution携带旧output_blocked结果未标历史，step外层done而实际动作not_executed。X59只在新snapshot中明确标注这些层级，旧冻结观察不变。

原文关于停止的几项理由缺少事实支持：14次查询及14个inspect入口都在包内，输出却只处置首批6次，后8次没有消失；arXiv和Crossref各14次成功，部分平台403/429不代表所有路线不可用；224个hit仍是reference、3个已准入、无已记录的rejected或excluded论文，未准入不能等同已科学判为无用。未读本地种子、197个章节提取入口、评估与首次Idea仍可选。模型可以有依据地停止，但这些原文理由尚未形成有效的独立审计结论。

还有一个待用户澄清的科研约束：TopicBrief.inclusion[3]“明确区分……中的至少两类构念”被复制进TopicContract.user_constraints[10]，同一契约又允许指定种子提供间接机制材料。不能擅自把它解释成所有来源必须联合测量全部构念，也不能擅自删除它。本轮已询问其应约束研究设计、每篇来源（种子例外）还是所有来源；在明确前不修改科研scope或门槛。

真实raw只读穷尽检查了231个词法边界：唯一合法结构是在Unicode字符偏移11001（从0起）插入 `}`。所有原字符不变；包含重复键的结构也先参与唯一性判断；随后原冻结schema校验通过。`finish_reason=stop`，实际wire已声明json_object，但提供方仍返回不完整JSON，不能以模式名称替代本地校验。

通用修复追加独立的语法解释回执，保留原失败、raw、费用与科学要求，不重买决定。恢复不会直接执行conclude：仍需Offer编译、现有前提、14项搜索处置检查和独立行动审计。当前原响应只含6项处置，不因schema可解析就满足验证任务。实际库仅做只读preview，未追加恢复回执；不得直接启动旧 `execute_resume_x58.py`，其冻结源码属于X58。

X59 定向验证分批共 **103 个不同用例通过**：语法36、R2/共同输出63、新snapshot标注4；语法组最初2个case因pytest参数ID过长产生setup错误，改短ID后通过。未跑全量、浏览器或live。真实原响应可只读编译成conclude，但14个必需查询仍缺8项处置，且未获得新的独立行动审计；不能直接结束。源码指纹 **71aac41825ee8acdf7b1c1d13524ce375f9c5fa9094b1fcaef74d675aece45c1**（313 文件），证据在 `json_closure_validation`。真实库hash未变，38 calls、余额$8.845436、hold0；没有应用恢复或启动run。

### X58 真实恢复结果（北京时间 2026-10-23 22:52—22:57）

原审计通过正式 `output-recover` 追加解释回执，恢复执行为 `exec-2274b0cdcb2f464591b0b3aa5bd6ad4e`，模型调用0；恢复前后原 call、job、step 内容及费用核对一致。工作台在8781加载X58源码。启动器对已释放 worker=null 的检查曾在发送前报错，已修正并保留原stderr与前后hash；没有修改仓库源码或科研输入。

`policy-8814c78aa6bd4519` / `exec-9dcc07f01b3444d291d74f35b9bf793d` 随后成功 resume，同一窗口和累计费用没有重置。step0 的原 conclude 被记录为 `not_executed/conclusion_requirements_open`，2条输出要求与1条后续限制保留，没有提交结论或重买审计。step1 新 Policy 调用 `call-98681734ea72bcae62254cdf` 完整返回，但内容末尾最后一项 search_dispositions 对象缺闭合符，JSON 在字符11001处无法解析；`finish_reason=stop`，不是输出额度截断。原文仍在论证 inconclusive，但尚未形成有效、可派发的科研决定。

本次新增1次调用，花费 **64,950 microUSD**；当前累计结算 **911,142**、余额 **8,845,436 microUSD（$8.845436）**、hold 0，38 calls。仍无 Idea/Method/Proposal 或已提交 conclusion。原始响应和诊断保留，未购买格式整理、未重发。运行已无有效worker，五分钟监测在核对阻塞后删除。

下一步不能直接重发同一 Policy 请求。需先判断原 JSON 是否存在可证明保持全部科学字段的本地表示恢复，并另行评估其停止论证是否符合设计目标；修好格式不等于停止理由已经正确。真实回执与源码证据在 `run-manifest.json` 的 `x58-same-run-resume`、对应日志和 current-capabilities 的 `conclusion_audit_live_resume`。

### X58 调查与修复准备（历史准备记录）

X57 在北京时间 2026-10-23 21:14 左右停止推进：`policy-8814c78aa6bd4519` / `exec-9dcc07f01b3444d291d74f35b9bf793d`，step `pstep-11a2d9624e8a4769`。Policy 调用 `call-bbf156e0ee3bb4d05ba22a17` 提议 inconclusive；审计 `call-02ae4d912c7aafd705e1ba21` 返回 approve 和 2 条输出要求、1 条后续限制。旧报告目标规则为空，schema 拒绝这些非空条件，动作没有派发，结论没有落库。两次调用共花费 86,766 microUSD；当前累计结算 846,192、余额 **8,910,386 microUSD（$8.910386）**、hold 0，37 calls。

未进入 Idea 并非程序禁用或预算耗尽。原选择包有 514 个 enabled Offer，包括首次 Idea、证据评估、补检、15 个来源准入、1 个未读上传及197个章节提取入口；当时无技术 pending，策略窗口未关闭，目标明确为 Proposal。停止理由主要是缺直接经验支持和实验结果，未充分论证为什么不能继续做可检验设计。旧审计包遗漏了目标阶段、阶段必答 RQ、预算和可行替代动作，因此 approve 不能证明此停止决定符合设计目标。

材料也没有穷尽：指定种子 *Language Models (Mostly) Know What They Know* 尚未解析；3 个已解析来源仅提取 10/207 个章节，processed 表示选定范围完成。Policy 的14项查询记录是摘要，227个命中仅18项在当前目录，其余有详情入口；旧审计虽拿到完整查询metadata，也不能把元数据判断写成全体正文无用。这些事实不证明一定能产出有价值 Idea，但否定了“已经没有可继续工作”的程序性解释。

新 v4 审计包补齐目标与阅读范围，并绑定确定性 `proposed_report`。输出要求须有独立履行判断和报告字段引用；原要求、期限和后续限制不会被清空、改写或凭 approve 自动关闭。开放要求进入既有问题记录，下一次报告审计不重复列出也不会消失；已经到期的限制不能伪装为未来事项来完成 design_ready。

真实原回执已做零写入恢复预览：2条原输出要求与1条原后续限制全部保留，verification 均为 null，`conclusion_ready=false`，恢复所需模型调用为0；**本轮没有应用恢复或提交结论**。新合同只能解决工程承接，不能追认原停止判断正确。后续如获准，应先用 `output-recovery-preview --operation call-02ae4d912c7aafd705e1ba21` 核对 request/raw，再以共同 `output-recover` 显式追加本地解释；然后才能考虑对当前 waiting 的 `policy-8814c78aa6bd4519` 使用 `run --resume`（live/execute/10步/$2原子额度）。开放报告条件仍将阻止提交，Policy 应重新依据目标与实际反馈选择下一步。

不要重跑 `execute_prepared_capacity_v2.py` 或旧 `--continuation-from exec-9a867…`：它们已经消费且源码绑定属于 X57。不要使用旧 `--recover-audit-step`。工作台本轮未重启；五分钟监测已在阻塞后删除，未自动重建。

X58 定向离线验证分批共 **57 个不同用例通过**。首次运行出现夹具缺字段与默认协议断言过时，修正后定向补验；未跑全量。包括共同 CLI 零费用恢复、旧回执重验、空数组不能丢要求、精确报告绑定、已到期限制阻断，以及有效 R1 设计链的未来限制携带。源码指纹 **f34b92f6d158ff9c0afdcc2a3d1f892037644263371397a3a64eef325a2d440c**（309 文件）；详细记录在 current-capabilities 的 `conclusion_audit_validation`。真实数据库 hash 未变、余额仍为 $8.910386、hold 0；未应用恢复、未重启工作台、未启动 run。

### X57 真实启动记录（运行中快照，非终态）

2026-10-23 13:13 UTC 左右，工作台已沿原挂载在 8781 重启并返回 HTTP 200。源码保持准备指纹 `2c08d97e72a1dcd2bf74a0fdb86e01c6d5d1a38d18af20136d4f1629f29c131c`。新执行为 `exec-9dcc07f01b3444d291d74f35b9bf793d` / `policy-8814c78aa6bd4519`，前序仍为 `exec-9a867ebba3ab46ada68f9ed3e3951042`，未重复原审计恢复。

本窗口 10 步、2,000,000 microUSD 子上限；启动前剩余 8,997,152，hold 0。首次 Policy 调用 `call-bbf156e0ee3bb4d05ba22a17` 已获 R2 claim，状态 `dispatching`，预留 771,860；当前可用 8,225,292、unknown hold 0，新增费用尚未结算。此快照不代表调用已成功或已产生科研决策。实际完成状态以 `run-manifest.json` 最后一项 `capacity-v2-continuation`、其日志和数据库为准。

### X57 通用容量预检与预留已补齐（启动前准备记录）

新配置显式使用 `max_available/v2`，不要求专用 tokenizer。实际上下文计数未知时记录 `unverified`，不再因完整请求的 UTF-8 字节估算超过窗口而拒绝。费用使用有依据的配置输入窗口上限和请求输出上限预留，仍受 topic/run/action 三层余额约束；缺能力、价格或足额预留时禁止发送。已有上游授权继续如实标记，不冒称 AutoDL 端点实测。旧 `v1` 和固定请求的 wire、报价、hash、raw 及回执原样校验。

只读当前完整 Policy 包：518 个可用 Offer、wire **724,130 bytes**；输入计费预留上界 **1,000,000**（不是实际 token 数），输出上限 **393,216 tokens**，最高预留 **771,860 microUSD**，可被原 **2,000,000 microUSD** 执行子额度容纳。补检要求仍进入实际 packet：`required=true`、`search_completed=true`，终态处置 `search_disposition_required` 尚未完成。没有启动模型或删除必需材料。

提供方明确超窗记录为 `model_context_exceeded` 技术失败，保存 raw、计量和错误；不生成科学否决，不把来源改成科学准入失败，也不自动重发。账单未知仍保留 hold；传输 unknown 仍按原身份恢复。当前没有自动裁剪科研材料或自动重试超窗请求。

定向验证分批共 **74 个用例通过**：容量组首轮 24 passed、1 条新测试异常文案断言失败；改为核对 `outcome_unknown` 错误码后，该用例与共同输出/原审计回执组 28 passed；提供方超窗组 18 passed，历史 HTTP 失败回执补验 1 passed；最后复核补齐矛盾思考配置的预算检查，相关参数组 9 passed（新增 3 个用例）。未跑全量、浏览器、Docker 或 live。源码指纹 **2c08d97e72a1dcd2bf74a0fdb86e01c6d5d1a38d18af20136d4f1629f29c131c**（305 文件）；证据记录在 current-capabilities 的 `generic_capacity_validation`。

真实库只读核对：35 calls、35 operations、35 attempts、41 processing、4 continuations；累计已结算 **759,426**，hold **0**，余额 **8,997,152 microUSD（$8.997152）**，DB hash 未变。原审计及最大旧 Policy 回执用新代码读取通过。仍无 Idea/Method/Proposal；本次仅完成工程准备，不代表真实科研链已经跑通。

新验证根目录已新增 `config-capacity-v2/` 的 12 份模型配置和 `prepared-capacity-v2-run.json`，旧 `config-max/`、`launch-inputs.json`、原始记录和 parser 配置不改。新文件中的 `argv` 已通过正式 CLI 参数解析，但未执行。之后启动使用该文件保存的 `edara.framework.policy.cli:main` 参数，先记录当时源码/配置与启动回执，再调用正式入口；不要用仍读取旧 launch 的 `execute_cli.py`，也不要运行过时的 `prepared-recovery-run.json`。

前序为 `exec-9a867ebba3ab46ada68f9ed3e3951042`，通过 `--continuation-from` 创建新的工程执行（最多 10 步、$2 子上限，共享上述课题余额）。其失败 Policy job 没有 call/operation，下一步是新观察；已消费的原审计恢复不再次执行，**不传 `--recover-audit-step`**。`--skip-optional` 和原止于 Proposal 的 mandate 保持 R5 不启用。真正开跑前须再查余额、控制/owner、是否已有 continuation，并重启工作台加载同一源码。本轮不重启工作台、不创建 execution、不追加预算。

### X56 Offer 目标与首次 Idea 合同已补齐（历史准备）

新观察使用 `offer-input/v1`：Offer 的具体论文、章节、执行和历史记录通过 typed reference 可辨识，章节关联论文，分页提供目录、游标和页大小；模型仍不能重写事务参数。真实观察中的 25 组公开目标歧义已降为 0。合同版本只在冻结 Offer／观察包中保存，不在每个公开 Offer 重复发送。

首次 Idea 的非空 motivation 同时成为 schema 与编译器必填要求，其 RQ 与证据引用限制为当前目录中的合法类型。正式 Idea 作者使用 `idea-evidence/v1`，evidence_ids 必填、至少一条，且仅能引用本次包内已准入正文证据；作者 packet、共同输出合同和消费者共享约束。全局旧 P2IdeaDraft、旧原始请求及已完成修复回执可按原绑定读取，不能据此绕过新科学审核或补写缺失证据。

离线证据：Offer 新旧目标／motivation／历史回执 13 passed；作者合同与角色组 56 passed，补旧已完成修复回执后作者专项 10 passed；Offer、topic→proposal 和选择回执组 35 passed；最终证据／RQ 引用 schema 与编译器一致性及 Offer 组 27 passed。原始响应、job 时间、费用与旧公开合同摘要保留。当前源码 `6cf298c6c97ee67371e127403125a060ef616b1f290b4a4a9b48b6468c6a84d2`（303 文件），证据在 current-capabilities 的 `offer_input_contract_validation`。

补齐目标引用后的真实状态只读完整预检为 input_bound **725,154**、output_limit **270,750**，仍可通过当前配置。没有创建新调用或修改真实库；余额仍为 **8,997,152 microUSD**，hold 0，35 calls。该结果不是实际 tokenizer 计数。估算策略仅解决了重复输入和错误表述，**精确 token 计数及其与金额预留的分离仍未实现**；没有按历史倍率放宽预算。

本轮不重启工作台、不启动 live、不推进 R5、不提交或 push。之后启用仍须重启工作台加载统一源码，并从 `exec-9a867ebba3ab46ada68f9ed3e3951042` 建立工程续接；原审计恢复已消费，不重复使用旧 recover-audit-step。

### X55 输入前去重与观察窗口离线验证（历史准备）

按用户要求，新 Policy 包在发送前共享相同 task schema；默认材料页展示较新登记记录，只展开最近 5 个研究动作中的检查结果，同目录仅保留最新页。模型观察保留默认最近 5 个步骤、12 个 outcome，以及仍未决或被当前依赖明确引用的旧记录；最新一次显式 inspect 正文保留。历史配置、重复来源与 family outcome 改为摘要、hash 和真实可读引用。未读上传、当前科学内容、负面反馈和开放义务不被程序按关键词或结果方向删除。旧 DB、请求、响应和审核不改写。

对同一个冻结失败观察包进行只读完整 wire 预检，保守输入上界从 **1,134,977** 降至 **637,200**；用当前状态构造的新观察包为 **670,304**，输出分配 **325,600**，可以通过当前 1,000,000 context / 4,096 margin 检查。每包 task schema 仅 6 份，历史详情引用逐项可读取，受保护科学/费用/未决字段相等。这里只验证程序请求构造；没有发起 live，也不证明 provider 实际 token 数。

另只读比对全部 35 条已有调用：Policy 的字节估算为实际 prompt_tokens 的 3.15–3.51 倍，提取约 5.97–8.19 倍。当前公式执行与历史记录一致，但属于保守启发式，不是已验证的 tokenizer 计数或普适数学上界。暂不按经验倍率放宽 R2 预算，结算仍采用真实 usage；将来精确计数应绑定当前端点、模型、tokenizer、模板及工具/schema 协议，并保留旧请求的冻结估算器。

离线证据：共享选择包 13 passed；观察投影 12 passed；材料窗口 5 passed，另补历史分页与原有分页各 1 passed；topic→proposal、原审计续接和容量组 28 passed。本轮没有重新运行全量、浏览器或 Docker。当前源码 `b34bf208c61ad70b9dfa13543758bdaf2e1b85b426ae750d52d14c35afcd9e71`（300 文件）；详细测量在 current-capabilities 的 `policy_input_projection_validation`。

真实研究库保持 X54 终态：35 calls、余额 **8,997,152 microUSD**、hold 0，仍无 Idea/Method/Proposal。若之后授权继续，应使用同一工作区和新的工程 continuation，前序为 `exec-9a867ebba3ab46ada68f9ed3e3951042`；不要再次使用已消费的 `--recover-audit-step pstep-d425e164d5614679`，也不要重买原审计或重复已完成的论文准入。工作台运行进程本轮未重启，需下一次启用时重新加载源码。R5 不推进，不提交或 push。

### X54 已续接，下一次 Policy 请求在发送前容量超限（最近真实运行）

用户明确授权后，工作台已按原挂载配置在 8781 重启。相同源码指纹 `205dfc41b3f4c7b9d5b969a4b3d24e9d78e7aa1a1f6456320004c7e8c720afc0`（297 文件）启动 `policy-3d391e95bbd34885` / `exec-9a867ebba3ab46ada68f9ed3e3951042`。原 step `pstep-d425e164d5614679` 的 Policy 与审计回执已复用，恢复模型调用为 0；旧失败、jobs、calls、raw 与费用逐项核对未改写。

原获准的补检论文 arXiv 2604.02460v2 准入已完成，新增 6 条已准入 evidence（当前 3 篇、18 条 evidence）。实际仅提取其 71 个解析 section 中的 Abstract、5.2、5.3 三节。新增 3 次 atomize、1 次 link，全部使用冻结输出契约并有 R2 归属，实际通道仍是转发端能力未声明的 prompt；不能声称严格 schema 已 live 验证。尚无 Idea/Method/Proposal 或阶段 Review。

随后 step 1 的 Policy 决策在 `LiveModelClient.prepare_json → plan_maximum` 发送前失败，终态为 `dispatch_failed / failed`，该失败 job 没有 call。533 个 Offer 的用户包为 1,007,970 bytes，system 30,131 bytes；当前 UTF-8 字节保守输入上界为 1,134,977，超过 1,000,000 context（margin 4,096）。这是本地估算，不能等同于实际 tokenizer 计数或提供方返回超限。重复 task_schema 共 163,822 bytes，实际只有 6 种；历史 runtime 配置也仍重复进入观察包。

本次新增费用 **1,025 microUSD（$0.001025）**；该库累计已结算 **759,426**，hold **0**，剩余 **8,997,152 microUSD（$8.997152）**。仍有 14 个成功补检 query，终态处置未完成，`validation_complete=false`。本次未修改实现、未重跑离线测试、不推进 R5、不提交或 push；工作台保持可用，研究执行已停止。

下一步先修复 Policy 程序元数据投影：共享 task schema、历史配置摘要及可读取的原记录引用；保留科学内容、审核意见和当前约束。现有容量测试绕开了 X54 的合同 wire 构造，须改走完整 `LiveModelClient.prepare_json` 离线路径。不得删除必需材料来凑容量，不得重用已经消费的 audit step 再次续接。运行报告在原根目录，启动前快照保存在 `checkpoints/pre-x54-live-20261023T105602266783Z/`。

### X54 续接前准备（历史快照，随后已启动）

本轮最新授权仅为实现、离线验收和续接准备；前文的历史启动授权不作为本轮再次启动指令。新调用已经接入共用输出契约，实际 schema、通道和元数据规则纳入原请求及报价。当前科学有效性仍未验收，真实库仍无 Idea/Method/Proposal。

只读重放确认 `call-7f15bc629cdd11618346ff71` 的 `protocol` 回显等于原请求的 `semantic-policy-audit/v3`。它按明确声明的程序元数据处理，原科学 payload 不变：`approve`、三项输出要求、一项后续限制均保留。原请求仍是历史 prompt-only 请求，不能因新处理器而声称当时采用了严格输出。完整原 Policy 决策、科学快照和审计语义核验均通过；恢复本身需要 **0 次模型调用**。

真实库以 SQLite `mode=ro&immutable=1`（确认无活动 WAL）核对：**31 calls、7 executions、32 processing、2 continuations**，数据库字节 hash 前后不变，写入数 0。累计已结算 **758,401 microUSD**，hold **0**，可用 **8,998,177 microUSD（$8.998177）**；没有追加预算，也没有创建新的真实恢复回执。

后续明确授权启动时仍使用当前工作区，前置执行只读 `audit-recovery-preview`，然后通过原包装器 `continue --predecessor exec-0b06994dbe18444f90dd80ea7fea61d1 --recover-audit-step pstep-d425e164d5614679`。不要复用旧 X53 已消费的 step 或准备命令；不要新建库绕过失败。原终态保持 failed，第一步复用原 Policy 与 audit 回执，后续正常科研动作仍计费并受剩余额度约束。启动时重新核对原回执、科学输入、控制、余额和冻结配置；本段是准备说明，不代表已启动。

运行解释器需具备新增明确依赖 `jsonschema==4.23.0`；本轮离线验收使用已具备该依赖的 Anaconda Python，没有改模型端点、thinking 或 `max_available`。严格 schema 的真实端点能力未做 live 验证，转发端未声明时仍明确使用 prompt 通道。当前可证明的格式变换全部本地完成，不另买一次整理来产生相同内容。测试分组、源码指纹与已知限制记录在 `evaluation/manifests/current-capabilities-v1.json` 的 `structured_output_validation`，不把历史全量通过数当成本轮结果。

### X53 原回执续接已实跑（历史结果，2026-10-23）

用户随后明确要求启动。源码/config与准备版本一致，按原命令在同一工作区启动 `policy-6a62502024c44def` / `exec-0b06994dbe18444f90dd80ea7fea61d1`。原Policy选择及审计通过2条R2 continuation复用，追加1条不可变空字段处理记录；原failed run、raw与费用不变，未重买这两次调用。

原定Methodology读取完成，正文evidence从10增至12。随后Policy检查了匹配计算预算的单/多agent论文和SCM-Arena风险配置来源，再申请准入arXiv 2604.02460v2。新审计 `call-7f15bc629cdd11618346ff71` 多出非空 `protocol: semantic-policy-audit/v3`，不属于null-only恢复范围，严格拒绝后以audit_failed/failed结束；未删除字段或重抽审核。当前无后台Policy继续运行，仍无Idea/Method/Proposal。

本轮新增费用286,935 microUSD；新库累计 **758,401 microUSD（$0.758401）**，hold **0**，剩余 **8,998,177 microUSD（$8.998177）**。31次调用均live且有真实job/execution；14个补检query保持，终态处置未完成。当前报告与状态已写回原验证根目录。准备命令已经执行，不能再次拿旧准备文件重复续接。后续若允许protocol标识，须显式声明并验证冻结协议，不能把非空未知字段静默丢弃。

### X53 启动前准备（历史快照，随后已启动）

用户最新要求是补齐后完成准备并停下，暂不真实 run。实现已加入可审计的顶层未知 `null` 字段本地恢复：保留原 raw、原协议及全部科学内容；非空未知字段、已声明字段和嵌套字段不删除。恢复事实追加到原 R2 processing，新执行以唯一命令及 continuation 回执消费原 Policy 决定和审计，旧 failed run 保留，不重新调用这两个模型。

真实工作区只读预览通过：源 execution `exec-95201f62bc6845b3a87f71818864b0b6`，step `pstep-bc75e312bcfb46b3`，audit operation `call-70829b5927b2b01a048013a5`；仅 `risk_note:null` 需要恢复，原 `approve`、四项输出要求和一项后续限制不变。科学快照仍匹配，数据库 hash 未变。现有25次调用、6个execution、25条model-json processing、0条continuation均未增加；原终态仍为failed。

剩余 **9,285,112 microUSD（$9.285112）**、hold 0。准备文件位于原验证根目录：`audit-recovery-preview.json` 与 `prepared-recovery-run.json`，后者保存源码/config指纹、完整启动argv和环境。包装器已支持 `--recover-audit-step`，但本轮没有执行该启动命令。将来明确开始时，使用同一workspace、`continue --predecessor exec-95201f62bc6845b3a87f71818864b0b6 --recover-audit-step pstep-bc75e312bcfb46b3`；启动仍重查科学输入、控制、资源和预算，不凭准备文件跳过检查。

必要离线证据：31个纯恢复参数例通过；7个真实SQLite/PolicyLoop/Dispatcher续接实例已有通过证据（首轮6通过/1个fixture入参错误，修后单例通过）；既有审计回放与要求用例首轮30通过/1个缺历史continuation表的兼容拒绝错误，修后单例通过。没有重跑全套或开启live评估。真实预览只读验证恢复所需模型调用为0，未向真实库写入任何恢复回执。

### X52 引用契约修复后续接（历史运行结果）

行动审计已使用 `semantic-policy-audit/v2`，source/upload、evidence、problem 的引用规则与实际目标进入审核包，schema/compiler 同源校验；旧 v1 请求与 raw 精确回放不受影响。必要定向验证通过：审计与要求18项、新旧回执及受影响离线闭环5项、引用正负例10项；未重跑全套。

同一工作区续接 execution `exec-95201f62bc6845b3a87f71818864b0b6`、Policy `policy-0a97855e61934eb5`。实际完成第二、第三篇种子的正文准入，共2篇、136个解析section、10条evidence，仍无Idea/阶段Review/Method/Proposal。两次v2审核批准目标一致的准入；一次正确退回了“选择第一篇入口却要求读取第二篇”的动作，未派发。没有将解析数量当作完整科学阅读或阶段资格。

step3准备继续读取第二篇Methodology时，审计 `call-70829b5927b2b01a048013a5` 返回schema外空字段 `risk_note:null`，严格解析失败，run以 `audit_failed` / execution `failed` 结束。不是新的引用类型错误或科学否决。当前公开恢复入口不能将failed Policy审计从原raw免费恢复并续接step；本轮未手改终态、删字段或另起run重购同一审计，未扩建恢复框架。

当前新库累计已结算 **471,466 microUSD（$0.471466）**，hold **0**，剩余 **9,285,112 microUSD（$9.285112）**。25次调用均live且有真实job/execution；旧五库和受保护用户文件hash保持一致。补检仍有14个成功query，终态处置未完成，`validation_complete=false`。当前无后台Policy派发。

当前交付仍为新验证根目录的 `run-manifest.json`、`validation-report.md`、`final-state.json`；pre-X52结果另保存在其 `checkpoints/`，原run/raw/失败/费用不变。最终源码摘要 `dc7ad7a36478b45eed8bb470a555bae488ec023e0145993681c7a0b0a9d0f11a`（282文件）。下一步范围是显式、可审计的空字段本地表示恢复及原回执技术续接，科学字段和非空未知字段不能自动改写。仍不推进R5、不提交或push。

收尾补齐了已解析paper的section读取目标，当前新审计使用v3；v2实跑的四份请求仍能精确回放。追加小范围验证14 passed / 2.84s，未再次运行live。真实run源码保持上文摘要；当前收尾源码为 `f844a3233abaeeb5ace1f0374dcd1e415fb4f7aec9444343c0ef1ae18b24ce43`（282文件），不把v3离线补充冒称已实跑。

### 首次验证结果：X50/X51（历史快照）

真实验证已启动并以**技术阻塞**收尾，尚未贯通 topic→proposal。完成了自动拆分 RQ、独立启动审计、契约与 mandate 冻结、14 个可核验成功补检 query，以及 Policy 自主选择一篇补检论文准备正文准入。当前没有已解析论文、正文 evidence、Idea、阶段 Review、Method 或 Proposal；检索命中不是科学证据。

最新执行 `exec-01bc3e1fe91c4b50ad31ee9a32f09cc1`，Policy `policy-7956aef368f641ff`。行动审计 `call-b0a45e780f7de7a7a5e67a4d` 完整返回，但将未准入的 source alias `r22` 用作 `admitted_evidence` 前提及非制品限制的 problem 目标，编译器拒绝，正文任务没有派发。原 raw、失败、费用均保留；没有删条件或重抽审核。

本次新库已结算 **174,828 microUSD（$0.174828）**，在途和 unknown 预留 **0**，剩余 **9,581,750 microUSD（$9.581750）**。9 次模型调用均为 live 且关联真实 job/execution；五个旧验证库与受保护用户文件的 hash 与本轮起点一致。补检状态 `search_completed=true`，终态处置尚未完成，`validation_complete=false`。没有后台 Policy 继续运行。

新配置已使用 `max_available/v1`：DeepSeek Flash 的 context/max output/margin 为 `1,000,000/393,216/4,096`，GLM 为 `1,000,000/131,072/4,096`；按完整输入及实际 R2 余额计算本次可用额度。旧固定 profile 保留。输入估算是 canonical wire UTF-8 字节数加 1024，不是精确 tokenizer。

结果、源码/config/seed 指纹、各次故障与工程续接保存在新验证根目录的 `run-manifest.json`、`validation-report.md` 和 `final-state.json`；不存在当前 Proposal，未导出 `proposal-current.md`。最终源码摘要 `b133b378ff032b6b053b99313f5dbf83425d9a158a713c202dcaf16eddf9ca45`（281 个框架/测试 Python 与 pyproject 文件）。本次是多组定向验证，不能沿用旧 700 passed 或把有重叠的补验数字相加为一次全量结果。

继续前先离线修复版本化 `semantic-policy-audit/v2`：展示真实 source/upload target 和材料，schema 与 compiler 同源列出合法引用组合；旧 v1 的 system/packet/compiler 保留精确回放。`requirements.verified_source` 当前依赖全局最新常量，不能直接换 prompt 破坏旧证明。此次错误涉及审核含义，不能作为普通格式修复。验证通过后再以最新 failed execution 为 predecessor，续接同一 workspace 和余额，不重建课题或刷新审核机会。

## 1. 验证目标与授权

暂停 R5 后续开发，使用现有低概率事件预测与 MAS 课题，在**全新研究工作区**验证：

**用户 topic＋可选论文 → 自动拆分 RQ → 冻结研究契约 → 文献准入与自主补证 → 候选比较和修订 → 独立审核 → Method → Proposal。**

执行方式已经确认：

| 项目 | 决定 |
|---|---|
| 主入口 | CLI 执行，工作台观察和控制 |
| 初始材料 | 沿用三篇指定原始论文；本次验证必须实际完成补充检索 |
| 起步方式 | 自动拆 RQ、独立启动审计后，由 Policy 自主决定先读种子还是搜索；执行者不预写候选、假说或方案 |
| API 硬预算 | 原验证活动累计 **20 USD**；扣除五个旧验证库已结算与未决预留后，新工作区可分配上限为 **9,756,578 microUSD＝9.756578 USD** |
| 工程缺陷 | 允许最小通用修复、定向离线验证，再续接原研究链 |
| 科研决策 | 补证、修订、比较、选择、换候选和科学停止均交给 Policy |
| 终点 | 当前精确版本链达到 `design_ready`，或形成有依据的停止记录；本次验证完成还必须有实际补充检索及结果处理证据 |
| 不执行 | ExperimentPlan、实验 Executor、P4b、论文生成、旧库迁移、commit/push |

20 美元涵盖启动规划、Policy、行动审计、材料准入、证据评估、作者、三个 Reviewer、仲裁及技术修复调用。所有工程续接共享同一课题余额；不自动追加预算。

2026-10-23 已按 R2 账本只读核对五个验证库；calls 投影与 operation attempts 不重复计费，未发现跨库重复调用身份：

| 原验证目录（均位于 `verification/`） | 已结算 microUSD | outstanding hold microUSD |
|---|---:|---:|
| `topic-to-proposal-20261022` | 7,116,643 | 99,714 |
| `topic-to-proposal-20261022-rq1-rq3` | 1,342 | 0 |
| `topic-to-proposal-20261022-rq1-rq4` | 1,745,799 | 0 |
| `topic-to-proposal-20261022-rq1-rq4-clean` | 1,023,661 | 0 |
| `topic-to-proposal-20261022-rq1-rq4-q2` | 256,263 | 0 |
| **合计** | **10,143,708** | **99,714** |

剩余计算：`20,000,000 − 10,143,708 − 99,714 = 9,756,578 microUSD`。这是原 10/22 验证活动的余额，不是新授权。五库各自存储的 20M limit 不能相加，也不能据此给新库再开 20M。

99,714 的预留属于旧主库 `call-dbefe34d33a3ae50bab12548` 的 `policy_audit`：传输结果与计费均 unknown，没有保存 raw。旧库保留该责任，不释放、不盲重发。更早的 10/21 课题库按原计划作为只读对照，其历史费用与 unknown 另行保留，不用于增加本次授权。

实际开跑前重新读取五库累计占用；若占用增加，向下调整新库额度。当前 R2 不跨数据库自动合并预算，执行者必须保存本次开账依据，仅启动一个新验证工作区。新库的 bootstrap、全部 Policy execution、重启和工程续接共用同一 R2 topic 上限，不因换 run 刷新余额。

本轮允许得到“流程技术阻塞”或“科学上仍不确定”的结果。不能靠执行者手工补出 Proposal，制造自主运行成功。

## 2. 工作区、课题和三篇种子

### 新工作区

在以下新根目录创建课题：

```text
D:\E-DARA-framework-data\verification\topic-to-proposal-20261023-offers-v2\
```

2026-10-23 预检时该目录不存在，随后已按用户启动授权通过正式 bootstrap 入口建立独立 workspace、输入和配置目录。以后续接必须先读取已有 manifest、execution 和账本；不得覆盖或另起课题隐藏历史。工程 continuation 保留失败 predecessor，共享同一 topic 额度。

上述五个旧验证库保持只读，不 resume、不迁移、不追加预算；不能把旧 `rq1-rq3`、`rq1-rq4` 或 `q2` 的范围裁剪当作新契约。新运行重新生成 RQ 和研究链，只复用核验过的种子文件与配置值。

旧课题仅作只读对照：

```text
D:\E-DARA-framework-data\topics\low-probability-forecasting-bias-in-sing-88e9da8c
```

只允许复用经过 hash 核验的原始论文，不导入旧候选、Review、promotion、Method、Proposal 或资格状态。

### 用户给定的研究意图

研究低概率事件预测中的偏差，以及单 agent 与 MAS 的交互是否改变偏差、过度自信与风险配置。

初始约束必须进入 TopicContract：

- 不预设偏差必然存在、必然高估，或 MAS 必然放大问题。
- 区分事件概率、模型自信、概率校准和风险配置行为。
- 不把低概率 token、罕见模型输出或罕见模型故障，直接等同于外部事件预测偏差。
- 使用具体非赌博风险配置场景；禁止 casino、真实赌博、真实交易和真钱操作。
- 风险配置偏离须相对于明确的损失、成本、预算和决策基准判断。
- 文献结果、拟检验假说和本系统实际观察分别表述；本轮没有实验结果。

RQ、阶段必答集合和研究范围由 TopicPlanner 生成并经独立启动审计检查。执行者不得把预期答案写进契约，也不得为通过审核降低核心问题要求。

### 指定种子

| 论文 | 已核原文版本 | 作用与边界 |
|---|---|---|
| [Language Models (Mostly) Know What They Know](https://arxiv.org/abs/2207.05221) | `2207.05221v4` | 概率自评与校准的基础材料；不直接证明现实低概率事件上的表现。 |
| [When Two LLMs Debate, Both Think They'll Win](https://arxiv.org/abs/2505.19184) | `2505.19184v3` | 交互中信心变化的材料；须核查测量方式，不能把下注量直接解释为概率，也不能复制赌博实验。 |
| [An Empirical Study of Group Conformity in Multi-Agent Systems](https://arxiv.org/abs/2506.01332) | `2506.01332v1` | 群体从众的机制材料；不直接证明低概率预测或风险配置偏差。 |

获取原文时记录实际版本、来源、PDF hash 和选取理由。已有本地原文可在核验后复用。

三篇是本次初始配置，不能成为代码中的固定数量或充分性门槛。系统应支持零篇或多篇用户材料。种子可以被判为间接支持或不适用，不要求全部成为正式证据。

### 自主顺序与补充检索完成条件

Bootstrap 先生成 RQ 并冻结契约，不替 Policy 读取正文或选论文。此后由 Policy 自主决定先读取种子还是搜索，以及何时补证、使用哪些查询、检查和准入哪些来源；不强制把搜索设为第一个科研动作。

本次验证必须实际完成补充检索，不能未经搜索就仅凭三篇种子结束并宣称验证完成。完成条件为：

1. Policy 针对当前 RQ、证据缺口或待区分解释提出至少一项具体补充查询及理由。
2. 本次新工作区通过正式检索动作实际请求检索来源，并保存成功返回的结果；可以是零命中。只写查询、只读种子、仅导入旧库检索记录、fake 响应或失败/unknown 的请求均不算完成。对本次已成功执行的同一查询，恢复时应复用原结果，不为验收重复请求。
3. Policy 根据实际返回结果记录后续处置：检查/准入哪些来源，哪些不适用，或为什么未发现可用补充材料。记录应能追溯至原查询、来源结果、真实 job 和 Policy 决定。

这是本次运行任务及验证完成条件，不是论文数量 Gate，也不是新的 R1 科学资格。检索命中不等于正文证据，不强制新增一篇非种子论文或采纳不相关材料；零命中或全部不适用也必须如实记录。缺少上述证据时，即使已有三篇种子支持的 `design_ready` Proposal，也只能报告“设计链已合格，补充检索验证尚未完成”。

开跑前确认这一显式用户任务要求能够进入 Policy 的冻结输入，并在终态独立核对检索回执。当前通用 Offer 协议并未硬编码“必须先搜索”或“至少搜索一次”；不能只把要求留在执行者的提示词中，也不能由执行者另跑检索脚本补验收。若任务传递或终态核对缺接线，先做最小通用衔接与定向离线验证，再启动 live。

## 3. 开跑前准备与必要修复

### 先固定当前基线

先读：

- `AGENTS.md`
- [R1–R5 交接](r1-r5-2026-10-22.md)
- [R5 补验记录](r5-verification-2026-10-22.md)
- [当前运行契约](../OPERATIONS.md) 与 [能力记录](../../evaluation/manifests/current-capabilities-v1.json) 的 `offer_contract_validation`；旧交接只代表其对应源码

检查 branch、HEAD、未提交及未跟踪文件，保留其他对话全部修改。

讨论时已核对基线如下；执行前须重新核对，不能假设工作树没有继续变化：

```text
branch: codex/framework-migration
HEAD: d63d41cef37fcfdaf23bcf136b0531dc07d54536
source SHA-256:
50214c58e5aaeca780aefbfad8ff12d9a45c183f6203f77b3eb8e9d8a33bd2be
source files: 271
policy_protocol: research/offers-v2
```

上述指纹覆盖框架 Python、框架测试与 pyproject，规则见能力记录。当前离线验收为 700 passed、3 skipped；两组浏览器测试因缺少 Playwright 跳过，一项真实容器测试因未配置 Docker 环境跳过。旧 637 passed 及浏览器通过数只绑定旧源码，不沿用。2026-10-23 预检已确认源码与当前验收指纹一致；无需仅为启动重复全量，离线通过不证明真实科研链或判断质量。

### 核对已接通的 topic 启动

当前正式 `bootstrap` 已接通以下流程，执行者应复用并检查实际回执，不重新搭建启动脚本：

1. 在 R2 execution 内创建真实 TopicPlanner job。
2. 输入用户 topic、约束和材料协议，生成结构化 RQ、scope、阶段必答集合和检索方向。
3. 独立启动审计检查是否忠实覆盖用户意图、保持中立、是否存在必须询问的歧义。
4. 审计通过后，经 R1 契约服务保存，并同步默认止于 Proposal 的 mandate。
5. 恢复时复用已保存结果和回执，不重复购买启动规划。

复用现有 TopicPlanner、R1 服务、R2 job/operation 和审计机制。不要恢复旧 Panel，或用临时脚本直接写数据库。缺模型、空 RQ 或 fallback 不能伪装为启动成功。

先调用 CLI 的 `bootstrap` 子命令，再在其返回的 workspace 调用 `run`，不是把 bootstrap 参数附在 `run` 后。已有契约不得自动覆盖；启动审计要求修订或拒绝时保留结果，不手写 RQ 以制造成功。若发现确需新的通用接线，按仓库规则登记和定向验证。

### 模型、解析与正文入口预检

明确冻结以下角色及实际配置：

- TopicPlanner、Policy、独立行动审计；
- 来源准入与证据关系评估；
- Idea/Method 作者、Proposal 作者；
- 三个独立 Reviewer 和 arbiter。

优先复用现有 DeepSeek Flash、GLM 配置及已有凭据引用，不增加新服务。三个 reviewer 必须是独立调用槽位、首轮互盲；如实记录模型家族，不宣称三个不同家族。

不能整包复制旧 execution config：旧配置带 `research/v1` 和冻结标记，现有加载器不会替它自动升级。只提取核验过的角色/profile/parser 配置值，重新冻结 `research/offers-v2`，不携带旧 run/execution/resume 身份。预检已确认最新配置的实际输出额度为：DeepSeek Policy/Topic/作者/arbiter 16,384；DeepSeek reviewer 1、2 为 4,096；GLM audit/assessor/admission/reviewer 3 为 4,096。凭据存在性与解析资源静态检查已通过，不表示远端连通性已经验证。

启动前只检查凭据是否配置，不输出值。确认价格、上下文能力、实际请求输出上限和完整报价。新工程续接使用 `capacity_policy=max_available/v2`，不沿用早期固定 4K/16K 输出上限，也不以字节估算扣减上下文。没有可靠计数时明确标记未验证，按已声明有依据的输入计费上限和有界输出预留，缺钱或缺能力依据时阻塞。不能裁掉必需材料或扩大预算。旧 v1/fixed profile、请求、响应和费用保留。配置中的能力依据与日期应如实记录，不能将引用的上游能力冒称本次端点实测。

同时检查：

- Docling Python、资源目录、manifest/hash，以及新 workspace 的解析目录。
- 所有准入配置明确为 live；不能沿用默认 fake admission。
- 补充检索复用已有 arXiv、OpenAlex、Semantic Scholar、Crossref；各来源分别记录 HTTP 成功、失败与限流，部分来源失败不能冒充全部成功。正文准入仍只使用实际可下载和解析的来源；其他来源的元数据、DOI 或落地页不算已读正文。无需为启用多源检索购买新服务。
- PDF 默认只选部分 section，必须记录实际阅读范围；不能宣称整篇覆盖。关键证据未被读取时，使用或补齐明确 section 读取/提取入口，不由执行者代写证据。
- 缺 parser 应在科学准入前报告资源缺口；修复 `parser_required` 等错误分类，避免失败后靠删除 admission 恢复。

本次选择 CLI 主跑，因此不扩展工作台保存配置的 parser 功能；工作台用于观察与控制。

### 离线启动验收

开跑前至少证明：

- 提供零篇和三篇材料均可初始化，均允许补充搜索。
- 自动生成的契约经正式服务保存，失败恢复不重复调用。
- 缺 parser、模型、凭据或预算时，零发送且无错误科学准入。
- 默认 mandate 不含 R5 动作。
- 启动和后续所有模型调用均有真实 job/operation 归属。

通过后记录新的源码指纹和配置指纹，再启动 live。

## 4. 真实运行、修复与停止

### 启动与观察

以下是未来获准启动时使用的参数，不是本轮执行指令。当前 shell 没有 `edara-policy` 命令，且默认 `python` 指向 Windows Store 别名；应使用已核验的 `C:\Users\35099\anaconda3\python.exe`，将 `PYTHONPATH` 显式指向当前仓库的 `src`，通过 `-c "from edara.framework.policy.cli import main; raise SystemExit(main())"` 调用同一正式 CLI，不能误用其他安装目录或仅运行无入口 guard 的模块。

先以第 2 节新根目录执行 `bootstrap`，显式给出 topic、三篇 `--file`、原科学约束、planner/audit 配置、稳定幂等键和 `--mode live --budget-microusd 9756578`。若开跑前余额下降，使用重核后的更低整数。新空库由 R2 正式开账；bootstrap 与后续 run 共用这个 topic 上限。

bootstrap 成功后，`run` 显式指定：

```text
--mode live
--execute
--budget-microusd 9756578
--supplement-admission-mode live
--parser-config <冻结解析配置>
--supplement-source arxiv,openalex,semantic_scholar,crossref
<bootstrap 返回的 workspace 与完整角色配置>
```

这里的 run 额度是子上限，不是第二笔资金；R2 topic 余额已经扣除 bootstrap 支出。可以在不改变 topic 总上限的前提下设置更小的 run 子额度。五旧库累计责任加新库占用始终不得超过原 20 美元，不以每库已有 limit 代替该约束。

挂载新 workspace 到工作台。不得将 standalone P2/P3、flow full、手工作者或手工评审脚本用于补齐本次自主验证。

Policy 按 R1–R3 自主决定：

- 阅读或拒绝种子、检索、准入、补证；
- 创建少量不同候选，初始目标 2 个、最多 3 个活跃候选；
- 修订、三人审核、逐项仲裁、比较和 promotion；
- Method、Proposal 的编写、审核及修订；
- 合格结束、放弃方向、形成不确定结论或请求必要用户决定。

执行者只核对本次补充检索完成条件及工程边界，不规定检索必须排第一步，不指定查询、候选或通过结果。Policy 若尚未执行补充检索就提出结束，本次验证不能标为完成；保留原决定与当前 R1 资格，按未完成的运行任务处理，不能手工改写科学审核状态。

论文数量、分数提高、版本增加或某次翻票不算科研进展。未来实验资源尚未落实，可以作为限制；不能因此要求 Idea 阶段已拥有 Executor 或 GPU。

### 运行中的工程修复

遇到可修复工程问题时：

1. 保存失败、原始响应、费用、科学状态和执行身份。
2. 到达 R2 安全边界后，做最小通用修复和定向离线测试。
3. 记录前后源码、改动理由及是否影响科学绑定。
4. 兼容时续接原 execution；不兼容时创建有明确来源的工程 continuation，共享课题余额和研究历史。

不得修改原 Review、删除失败、清空修订计数、换 ID 重发 unknown、降低 Gate，或让编码对话替 Policy 选题。

需要科学内容变化时，交回 Policy 产生新版本并按 R1 重审。涉及方向歧义、资源越权或增加总预算时才询问用户。

### 停止条件

满足任一项即收尾：

- `design_ready`：精确、当前合格的 Idea→Method→Proposal 链成立，当前到期要求已落实；本次验证完成另须满足补充检索及结果处置条件。
- Policy 形成经行动审计支持的 `inconclusive` 或方向放弃结论；若未完成补充检索，保留该停止记录，但将本次验证标为未完成。
- 缺少必须由用户决定的方向或资源。
- 新库达到重核后冻结的额度（目前最多 9,756,578 microUSD），或整个验证活动达到 20 美元累计占用上限，或余额不足以预留合法下一步。
- unknown 或工程阻塞尚无法按原操作恢复。
- 用户 pause/stop。

100 步窗口只是 checkpoint，不自动视作研究失败；是否继续仍受既有授权、预算和合法动作约束。

预算、资源、unknown、技术阻塞或用户 pause/stop 可以在补充检索前终止工作；必须明确报告“补充检索未完成”，不能为满足验证条件绕过这些边界。

通过 JSON 状态、R1 资格、检索回执和数据库事实判断终态，不仅看 CLI 退出码。当前 CLI 已将 `design_ready`、`inconclusive`、`checkpoint` 等有效状态正确分类，但命令成功仍不代表本次验证的全部条件满足。

## 5. 验收证据与交付

分别报告以下四个维度：

| 维度 | 判据 |
|---|---|
| 工程运行 | 真实调用归属、预算、恢复和状态准确；全链无 fake 替代，无人工脚本代科研决策 |
| 自主科研流程 | Policy 自主决定阅读/搜索顺序；实际完成至少一次补充检索并处理结果，再根据材料与反馈推进或有据停止。未经检索只靠三篇种子结束不满足本次验证 |
| Proposal 设计 | 当前精确链取得 R1 资格；内容忠实回答必答 RQ、引用实际证据、限制和审计要求 |
| 经验结论 | 本轮未运行实验，始终不得宣称假说或 MAS 放大效应已获实验证实 |

至少保存：

- 用户输入、三篇种子版本/hash、自动生成与审计后的契约、mandate；
- 每次检索的 Policy 任务理由、实际 query/source、请求与成功返回记录（包括零命中）、关联 job、结果处置及准入理由；实际读取范围、证据引用及 RQ 支持/反证/未知关系；
- Policy 决定、审计、版本差异、原始三票、仲裁和选择比较；
- 所有 job/operation/attempt、raw、费用、hold、故障与续接记录；
- 最终精确版本资格，或未完成原因和恢复条件。
- 开账时的五库费用/hold 快照、新库冻结额度与累计占用；补充检索要求的完成状态，未完成时的阻塞或停止原因。

终态进行一次集中核对：调用有真实归属、无 fake、无重复购买 unknown；新库占用不超过其冻结余额且整个验证活动占用不超过 20 美元；原始记录未改写、旧研究库未被修改；实际补充检索及结果处置条件有可核验证据。分别保存 R1 设计资格和本次验证完成状态，不能用其中一个替代另一个。

从当前 R1 Proposal 版本确定性导出可读 Markdown，标明版本、契约、来源和限制；不得误用磁盘旧 `proposal.md`。报告排版与证据收集可以由执行对话完成，不能因此补写科学内容或调用额外模型“润色通过”。

最终交付到新验证根目录：

```text
run-manifest.json          # 源码、配置、输入、运行/续接身份、原授权与余额开账依据
validation-report.md      # 完成了什么、失败什么、补充检索验收及科学限制
proposal-current.md       # 仅在存在当前 Proposal 时导出
final-state.json          # R1 资格、验证完成状态、补充检索证据引用、阻塞、余额与 unknown
```

另更新现有权威文档中的必要运行记录，保持 R5 后续开发暂停。报告明确区分“产出了文本”“通过设计审核”“自主流程完成”和“科学结论有效”，不承诺必须得到正面或完成结果。

## 2026-10-24：统一动作契约及有界纠正，停在真实 run 之前

本轮落实 `P333-X60`，未启动或续接真实 run，未改真实研究数据库、预算或配置，未重启工作台、未提交/push。最新代码与原工作台进程可能不同，下一次运行需重新核对源码和冻结配置，不能直接执行旧指纹启动脚本。

已实现：共享动作定义供 Offer/schema/引用/执行/audit 使用；用户约束与 Planner 筛选建议分来源和适用对象；新未提交 Policy 任务、Idea/Method/Proposal 作者草稿最多两次 R2 计费纠正；独立 Reviewer、arbiter、行动审计保持保义恢复边界。新的非空未知字段没有声明的唯一映射时仍阻塞，不提供任意搬字段或删除要求的“万能修复”。旧请求不自动取得新纠正权限。

离线验收通过真实 PolicyLoop、Dispatcher、R1/R2 和 SQLite；外部模型/检索/材料边界使用固定响应。完整用例从 topic bootstrap 起步，包含补充检索、正文准入、一次 Policy 参数纠正、Idea 科学拒绝后修订、一次 Method 草稿补全、独立阶段审核及 Proposal，最终 `design_ready`、`empirically_validated=false`。这证明离线控制闭环，不证明本课题已有 Proposal 或模型科研判断有效。

首次完整用例711.43秒在结束报告发布时丢失执行权，未计为通过。只读采样显示一次 Proposal 资格计算重复编译3份 schema 共36次，schema元校验占64.8%。新增有界不可变 schema 编译缓存与 SQLite 短暂锁竞争后的心跳重试，原120秒租约、epoch、CAS和科学校验不放松；重跑同一完整用例92.08秒通过。首轮失败会话保留，未包装成无失败的首次验收。定向组及源码指纹见 `evaluation/manifests/current-capabilities-v1.json#unified_contract_correction_validation`。

真实工作区只读核对：

- `policy_run_id=policy-8814c78aa6bd4519`，`execution_id=exec-9dcc07f01b3444d291d74f35b9bf793d`，execution=`waiting`、control revision=1。
- 38条 calls、47条 execution_processing、0个 R1 Idea/Method/Proposal 版本；未因本轮离线验证增加真实制品。
- 课题上限9,756,578 microUSD，已结算911,142，hold/unknown均0，可用 **8,845,436 microUSD（$8.845436）**。
- 数据库 SHA-256 `7f75737f46b169b34f10c8a3772dc81d97ecd7395429a6fa68a2914b24cace98`，只读检查前后相同。
- 原失败 `call-98681734ea72bcae62254cdf` 的本地 JSON 恢复预览仍为 ready；旧输出合同不允许付费纠正，尚未 apply。其 conclude 仍须完整检索结果处置和独立结束审计，不能补括号后直接结束。

用户已明确“至少区分两类构念”约束研究设计，单篇论文可以提供部分或间接支持。已通过正式 `_contract_preview` 只读构造具体改版预览：

- 当前契约 `rtc-8d9902176315307c02e25aabbc2336a86ad9a670f5b353958800bea28f756780`。
- 预览契约 `rtc-e818d2f437dab729ddd3c0ed80bb614d2ef700a1e5cceeb5b424538cf2e83e69`，尚未保存，qualification=`not_evaluated`。
- 将该条明确绑定为用户对 Idea/Method/Proposal 设计的要求；其他未明确来源的旧文本保持 `legacy_unspecified/legacy_unscoped`，不批量认定为用户要求。
- 当前没有科学版本，预览 affected_versions 为空；但应用新契约会使绑定旧契约的未执行 Policy 决定过期，应重新观察，不能将原 conclude 静默套到新契约。

下一次经用户指令续跑时，先用正式版本命令落实上述已确认澄清并同步 mandate，核对控制与预算，明确旧决定的适用性；已有 raw 仍保留和复用其可审计事实，不能重买原审计或让新合同替旧合同背书。补充检索已执行但终态处置要求未关闭，继续保留。

Registry 全量校验仍被既有 `P333-X42` 的 `implementation.maintenance` 格式阻断，本轮不顺带改历史登记。X60 单项按 registry validator 独立核验，权威文档与必要测试节点一并登记。

## 2026-10-24 10:14（Asia/Shanghai）：X60 同一执行真实续跑已启动

用户再次明确授权启动。已通过正式本地恢复 CLI 解释原 `call-98681734ea72bcae62254cdf` JSON，再经工作台版本接口保存前述 `rtc-e818d2f437dab729ddd3c0ed80bb614d2ef700a1e5cceeb5b424538cf2e83e69`。同步 mandate=`mandate-f98be7a087db54ed0392c0b9eed029c8c967b1d272980da999f0b28f8f6ad78b`，目标仍为 Proposal，补充检索要求保留。这两步新增模型调用0，原 raw/hash与费用保留。

预检发现旧步骤可能先购买审计才发现 contract 已变，已补发送前过期检查并完成14项定向验收。随后使用正式 CLI `run --resume policy-8814c78aa6bd4519`，原 execution=`exec-9dcc07f01b3444d291d74f35b9bf793d`、2,000,000 microUSD累计子上限、10步窗口保持不变，不增加课题授权。启动源码 SHA-256=`52fdbb5239daee9e581879ffa26fe430f61fce4e5c8ea4f308a1774012a8112f`，322个文件。

启动核对：execution=running、control revision=2、owner epoch=13且lease有效；旧step1已记录stale、audit_job仍为空，新step2进入deciding。新Policy调用=`call-1e4b8edee1d57f41fa7edb28`，此时dispatching，预留771,860 microUSD、尚未结算，unknown=0。启动前课题可用8,845,436 microUSD，原窗口可用1,848,284；预留后课题暂可用8,073,576。预留不是已经花掉的费用。

工作台重新启动于 `http://127.0.0.1:8781/`，只挂载本次工作区。启动器=`execute_resume_x60.py`，冻结参数=`prepared-x60-resume.json`；完整身份、实际日志和费用写入运行根目录 `run-manifest.json` 的 `x60-same-run-resume` 项。启动时进程PID25056，工作台PID53740；监测必须核对命令行与owner，不仅凭PID。真实run结果尚未产生，不宣称已有Idea/Method/Proposal。本轮没有新增监测自动化，不自动续接下一窗口，不推进R5、不提交/push。

## 2026-10-24：X61 作者交付要求修复，尚未真实续跑

X60 本次启动器于10:18:40（Asia/Shanghai）以 `output_blocked` 返回。原 execution=`exec-9dcc07f01b3444d291d74f35b9bf793d` 为 waiting、owner已释放；step3为 `author_artifact/idea` 的 `audit_blocked`，尚未创建作者 action job。随后用户要求的5分钟监测 `topic-proposal-5` 已保存为 PAUSED；本轮不恢复监测或科研执行。

失败审计=`call-f86497ed0d395a1e46bb56f2`、audit job=`job-c45442f240ae4441bdf85729a0ba387d`，GLM-5.3-flash，finish_reason=stop，费用9,973 microUSD。实际有4条输出要求，前三条 `target_ref=action_output/deadline=action_completion` 不符合v5的具体目标规则；第四条 `before_method` 合法。实际packet/system重建与冻结请求相同。生效schema与compiler一致，未引用的通用 `$defs.OutputCondition` 仍包含该枚举，增加了提示歧义；更根本的缺口是产物交付与独立Review核验没有分开表达。

X61新增v6产物交付语义并贯通所有消费者：原 `action_completion` 保留为 `delivery_deadline`，对应当前Idea的 `required_by=idea_to_method`。当前草稿必须呈现这些内容，独立Review逐项核验；保存draft之后仍open，不能自动获得资格。新包清理未引用定义并附实际合法时限含义，旧v5请求保持原样。

原回执恢复只读预览已通过，仍未apply：4条输出要求、4条carried limits、7条prerequisites、2条required_changes全部保留；3项交付时限没有改成this_stage，`publication_allowed=false`、`scientific_requirements_fulfilled=false`。恢复不新增模型调用，不改原响应、失败或费用；不是新的一票。

绑定证据：

- raw_id=`raw-a430367d3137a8b6675dc37cdad455dc`
- raw_hash=`0e0b8b95936818006790d42d9db404eea5b2707716b65493185365093a95aa65`
- 原packet SHA-256=`0a8403ab985bb7dae6bcf3fc3121c242e64822f24888b34a6cfb5c7830907e5b`
- 原schema SHA-256=`76f0c039df783776b6ed1e5d6763adf3d6dd77f015b9f65db778214b9cd5b09e`
- research.db SHA-256=`ff6968e6782f6611fac8fd87e4ae565b69da75984a8d34c4d2ec1bd9c520c5ae`，本轮只读检查前后相同。

103个不同定向案例分批通过（14+22+67）；没有重新运行整条topic→proposal或live。新增回执测试覆盖原消费者零重发、字段/原回执/命令篡改、unknown/截断/控制、全部要求保存；新交付测试证明未审/漏项/partial不能晋升，旧v5包与旧Requirement hash不变。

当前课题已结算1,058,738 microUSD，可用 **8,697,840 microUSD（$8.697840）**，hold/unknown均0。当前新契约的补充检索仍 `search_completed=false`，不能把旧契约检索直接计为本次完成；四篇材料共解析255节，仅抽取13节，不能称为全文已读。

下一次经用户授权继续时：先核对源码和控制/余额，用正式恢复预览及本地 `output-recover` 为上述原审计追加解释，再 `--resume policy-8814c78aa6bd4519`。Policy会消费原审计回执并绑定全部要求，不能新买此审计或清空要求。旧X60启动脚本固定旧源码指纹，不直接复用；工作台需加载新代码才可显示X61预览。本轮未改真实库、未启动运行、未增加预算、未推进R5、未提交/push。

## 2026-10-24 10:58（Asia/Shanghai）：X61 原回执恢复并真实续跑

用户明确授权重启工作台、恢复原审计、同库续跑及恢复5分钟只读监测。已核对完整命令行后重启工作台，端口8781，启动PID31940。正式CLI本地恢复 `call-f86497ed0d395a1e46bb56f2` 已完成：原响应和费用不变，新增模型调用0，全部4/4/7/2项审计内容保留，要求仍未被宣告满足。恢复记录见运行根目录 logs/20261024T025746963671Z-x61-audit-recovery.json。

随后以 `execute_resume_x61.py` / `prepared-x61-resume.json` 经正式CLI续接原 policy-8814c78aa6bd4519 和 exec-9dcc07f01b3444d291d74f35b9bf793d。源码SHA-256=`1f9b569c708a69305078d34108a20153bc26cd2997849cfbf82ab8ed9b85ddf3`，325个文件，与103项离线验收记录一致；没有重跑测试或修改科研代码。原2,000,000 microUSD累计执行子上限和10步窗口保留，未增加课题预算。

首次核对 execution=running、control revision=3、owner epoch=15且lease有效；step3已从audit_blocked进入author_artifact运行，原审计调用数仍为1。Idea作者调用=`call-d164181bf0dea71644474ee2`，当时dispatching，预留771,860 microUSD，尚未结算。续跑前课题可用8,697,840、原窗口可用1,700,688；该预留后课题暂可用7,925,980。unknown=0，预留不等于已花费用。

真实启动器PID35048，仅作身份线索；当前日志以 run-manifest.json 最新 `x61-same-run-resume` 项为准。原步骤error可保留历史诊断，不应无视已恢复回执把它误判为新失败。监测 `topic-proposal-5` 已更新为ACTIVE，每5分钟只读检查本次x61；确认结束、失败、暂停/停止、checkpoint或异常退出后报告并暂停自身。监测不自动修复、重试或续跑，不重买审计，不推进R5，不提交/push。

## 2026-10-24：X62 作者跨字段纠正与检索证明，停在真实 run 之前

X61 启动器已于11:11:34（Asia/Shanghai）返回 checkpoint，execution 为 waiting、owner 已释放；监测已停止并删除，本轮未恢复。step3 的作者输出处于 `output_waiting`，真实库仍没有 Idea/Method/Proposal 版本。

两个根因均已核实并修复：

1. 原 Idea 的 `experiment.baseline` 写成描述文字，而非已声明的 condition label。JSON schema 允许字符串，跨字段校验才发现引用不合法；该错误原先被包装为普通 FrameworkError，丢失结构诊断，也未进入纠正判定。X62 保留字段、规则、原值和合法集合，原作者可按原任务使用其已有两次纠正权限。程序不猜 baseline，不把错误草稿直接入库；新草稿仍须独立 Review。
2. 检索验收将发送给模型的紧凑 observation 与数据库完整 observation 直接比较，误拒了当前契约下的有效检索。现复用 `verify_saved_selection` 和共同消费回执验证器，仍核验原 Offer、完整输入投影、编译决定、job、契约/mandate、来源及传输回执。真实库已有40个有效查询，现在 `search_completed=true`，但 `completed=false`、`search_disposition_required`、已接受处置0条；没有把结果处置自动判为完成。

恢复入口也已贯通：原作者等待槽位可在原 checkpoint 内继续，复用原 decision、audit、admission、job。原任务的10条证据绑定仍有效；全局证据目录后来增加无关材料，不会替换原任务输入。原引用或父版本变化仍拒绝发布。恢复旧槽位后追加真实 checkpoint，**不自动开启下一窗口**。已有纠正 raw 先本地消费，不重新报价或购买；unknown 不重发。

验证使用仓库外隔离 SQLite、固定模型响应和 HTTP mock transport。最终集成 **60 passed / 172.72s**，包括开启 `require_supplementary_search` 的 topic→Proposal 闭环、原作者参数纠正、科学拒绝后的新版本审核、由 Policy 提出处置并经独立审计核验，以及旧窗口、pause、unknown、依赖变化和原回执重放。另有先前52项消费者/选择契约定向验证；这些批次有重叠，不相加为新总数。早期夹具字段和 JSON roundtrip 断言失败，以及恢复旧窗口前出现的 `window_receipt_missing`，均保存在结构化证据，不描述成一次无失败验收。

当前准备状态（全部只读）：

- 原作者 operation=`call-d164181bf0dea71644474ee2`，`consumer_valid=false`、`consumer_correctable=true`、剩余纠正次数2、预算阻塞0；新预览的原待办为 ready。**尚未实际纠正原草稿**。
- 原审计 `call-f86497ed0d395a1e46bb56f2` 仍只有一次模型调用。原响应、4条输出要求、4条后续限制、7条前提、2条修改建议与全部费用保留；恢复可用不代表要求已满足。
- 课题上限9,756,578 microUSD，已结算1,525,149，可用 **8,231,429（$8.231429）**；在途/unknown预留均0。原执行累计子上限2,000,000，可用1,234,277。纠正报价上界771,860是未来发送前的预留依据，未发生新支出。
- research.db SHA-256=`2cf8b1e2879a5f7a60e4f26acb2dcde6ffda78e892b2b27f4db46af41aea8459`，本轮读前读后相同，SQLite `total_changes=0`。
- branch=`codex/framework-migration`，HEAD=`d63d41cef37fcfdaf23bcf136b0531dc07d54536`。未提交源码/测试指纹=`8f7208a353e42a4c86ccde3c77bc37bb3080d9580c40168b1ba2e6e951df686b`，328个文件；算法与范围见 `current-capabilities-v1.json#author_search_contract_validation`。

本轮未启动 live、未修改真实库或资金、未重启工作台、未恢复监测、未推进R5、未提交/push。工作台现存进程可能仍加载旧X61代码。下次获授权续接前需加载新源码并核对控制、余额及原精确依赖；不能直接使用绑定旧源码指纹的启动器，也不能绕过原消费者手写一个 baseline 或新买原决策/审计。科学资格仍未取得，离线闭环只证明工程控制与契约接线。

## 2026-10-24 12:44（Asia/Shanghai）：X62 原作者任务续跑及只读监测

用户已明确授权重启工作台、同库续跑原任务及恢复5分钟只读监测。启动前重新核对原精确依赖、两次未使用的纠正权限、控制、凭据存在性和余额；源码仍为上述X62的328文件指纹，冻结执行配置SHA-256仍为 `c8b20d196466cf55be7ef7f0e970990520cbbc7ba22dedd55e49dcdf8558a517`。未重新跑测试或修改研究代码。

工作台经完整命令行核实后从PID31940重启到PID46596，端口8781返回HTTP200。新启动记录为运行根目录 `prepared-x62-resume.json` 与 `execute_resume_x62.py`，保留旧启动文件；12:44:52正式CLI续接原 `policy-8814c78aa6bd4519` / `exec-9dcc07f01b3444d291d74f35b9bf793d`。启动PID32996仅为线索，日志以 `run-manifest.json` 最新 `x62-same-run-resume` 为准。

首次核对 execution=running、control revision=4、owner epoch=16且lease有效。原 step3 的作者纠正子操作为 `call-0ba0de862d0f9b55c9bf168d`、job=`job-correct-02dd36df7ec02e8b9584e705`。它消费原作者输出 `call-d164181bf0dea71644474ee2` 的纠正权限；原决策job和审计job仍各只有一次调用。当前尚无科学制品版本，step保留output_waiting直到原任务成功消费，不能把纠正启动当成Idea通过。

启动前课题可用8,231,429 microUSD，原执行子额度可用1,234,277；没有追加预算。第一次纠正开始后，已结算仍为1,525,149，新增在途预留771,860，unknown=0，课题暂可用7,459,569。预留不等于实际支出，最终结算以后续R2账本为准。

监测 `topic-proposal-5` 已重新创建为ACTIVE，每5分钟只读检查本次X62。有实质变化、费用变化、阻塞或终态时报告；确认结束、checkpoint、暂停/停止、失败或启动器退出后立即暂停自身。监测不修复、不重试、不释放unknown、不自动续接下一窗口。科研运行仅恢复当前未完成窗口；原任务处理完后返回checkpoint。没有推进R5、提交或push。

## 2026-10-24：X63 元数据继承修复、原已付费响应恢复及续跑

X62实际于12:47:32（Asia/Shanghai）返回checkpoint，监测随后停止并删除。两次纠正共结算18,417 microUSD，余额8,213,012，在途/unknown均0，原决策与审计各一次。第一次 `call-0ba0de862d0f9b55c9bf168d` 已修正baseline，却因子合同漏继承原合同合法的 `author_contract_version` 被误拒。第二次 `call-1116d1bbd02734d54f95c76d` 确实收到第一次修好的previous_output，但模型重新返回旧baseline；异常处理又拿带子协议元数据的raw按父合同检查，错误归为未知内容。第一份响应在原作者结构/引用校验下可用，不等于独立Review通过。

X63通用修复：新纠正请求v2继承父元数据/表示规则，冲突值拒绝，科学同名字段保留。异常路径统一按响应自身合同分离已核验元数据，保留无效草稿及准确诊断；旧请求仍冻结读取。旧v1漏继承通过现有输出恢复CLI/API追加 `correction-metadata-recovery/v1` 解释，原raw、失败、两次slot和费用不改；原作者消费者和只读预览共同验证该回执。没有新增付费纠正权限。

离线验证分批通过53项纠正链/冲突测试、9项原回执恢复测试，以及1项开启补充检索要求的完整topic→Proposal闭环（116.70秒）。恢复正例实际走CLI零预算命令和原消费者，原+两次旧纠正总调用数不变，raw/失败/attempt/settlement等原事实逐项相同；负例覆盖冲突、未知非空、截断、slot和processing篡改。闭环包含合法作者及子协议回显、第一次纠正修baseline但缺falsifier、第二次基于其科研payload补齐，以及原partial保留、新版本独立Review和检索处置审计。首轮曾因误读不存在的 `execution_commands.request_json` 列产生19个定向失败及1个闭环失败；修正为原operation请求/精确request hash恢复后补验通过。完整记录见 `current-capabilities-v1.json#correction_metadata_recovery_validation`。

13:17经正式 `output-recover` 零费用命令恢复第一份已付费响应，execution=`exec-9d3e51128c1d472496c86b236d72b1f8`、processing=`process-6d7be6a12c41b3f4ae289d3caf5c1867`。恢复日志保存于运行根目录 `x63-recovery-result.json` 所引用位置。原响应、失败、审计及费用哈希核对不变，新增模型调用0；父预览 `corrected_pending_consumer/consumer_valid=true/remaining_attempts=0`，独立Review仍必需。

13:20重新加载工作台：旧X62工作台已退出且8781无监听，新PID26488返回HTTP200。使用 `execute_resume_x63.py` / `prepared-x63-resume.json` 正式续接同一policy和execution，启动PID34964；日志以 `run-manifest.json` 最新 `x63-same-run-resume` 为准。初次核对running、control revision=5、owner epoch=18且lease有效；调用总数仍60，余额仍 **$8.213012**。仅恢复原未完成窗口，不能自动进入下一窗口。

本次绑定源码/测试SHA-256=`d263e91709e646f968bc0055d1e4624268793c0d000cbf3ca2328161b3cb422a`（330文件），原配置SHA-256仍为 `c8b20d196466cf55be7ef7f0e970990520cbbc7ba22dedd55e49dcdf8558a517`。课题上限9,756,578与原execution子上限2,000,000均不变；原响应、科学要求及历史费用保留。不推进R5、不提交/push，用户组会文档保持原样。

13:24:10真实续接返回checkpoint（exit 0、`resumed_existing_window=true`），execution=waiting、owner已释放。原作者step3已done，Idea=`research-idea-72e4e799858f1aba2808f2fb`，确切版本=`rv-21b8470037cd6394a36c0547b52158b12df68b2523ac68fb140471f025cd73d0`，baseline为第一次付费纠正的合法条件引用。R1资格 `undetermined/reviews_missing`，Review bundle为0，没有promotion、Method或Proposal；原交付及后续要求随原管道保存，不能据草稿入库声称已履行或科学通过。调用总数保持60、原决策/审计各1次、两次旧纠正不重买；余额仍 **$8.213012**、hold/unknown均0。

下一窗口仍有独立的记账限制：当前checkpoint为 `completed_steps=9/decisions=10/output_waiting_steps=0/next_step=10`。step1已stale，但没有有效decision；现有计数排除它，`PolicyScienceService.open_execution_window` 又要求完整窗口计数达到10。因此不能直接宣称下一窗口已就绪，需后续统一“未执行但已过期槽位”的结案/续接语义，保留原失败而非虚构一次有效决策。本轮没有修改这项策略、开启下一窗口或恢复监测，原已结束监测保持停止。

## 2026-10-24：X64 取消步数与窗口限制，未启动真实 run

用户明确要求不再设置 Policy 步数。当前生产调度不按10/100步停止，不按“完成9/10”准入，也不在窗口之间创建新运行。原未完成任务按回执恢复，已完成或过期任务不重复执行，新动作使用递增step编号；编号只用于审计和幂等。旧checkpoint、窗口、原配置与失败均保留，不伪造缺少的第十个决定。

CLI移除 `--max-steps`，新API拒绝 `max_steps/auto_continue`；新执行配置不携带它们。旧配置中的10与旧mandate中的100保持原样，但不再控制调度，也不进入当前Policy观察里的研究约束。新科研授权不设置窗口字段。历史窗口接口仅保留兼容的授权、控制、绑定和预算校验，当前主循环不调用它；数字完成条件已取消。

每轮仍检查执行owner/epoch及pause/stop；新决策须有已授权课题和execution余额，实际网络请求仍由R2原子reserve/claim。原paid回执的零费用adoption可继续本地消费，不因此获得新调用许可。unknown不重发；资源/预算不足、技术阻塞、用户问题和科学结论正常结束或等待。对明确provider超窗保留原技术原因，不再误送作者纠正并遮蔽为operation_not_processed。

本轮最初的广泛删除补丁被自动审批拒绝。最终通过的修订显式保留上述每轮/每调用护栏及历史兼容接口，只移除数量限制。没有绕过审批、扩大预算或启动真实研究。

验证：入口44项、连续调度与科学授权相关34个不同案例、行为/恢复迁移230个不同案例分批通过；其中完整两文件11项通过（254.66秒），包含无步数参数的真实PolicyLoop、mandatory supplementary search、纠正、科学拒绝后的修订、独立Review与处置审计。越过100编号、旧9/10历史续接、零预算不购买新决定和用户pause/stop均有明确用例。旧有限夹具改用真实用户暂停，不在产品藏测试步数。首轮旧断言/夹具及零费用adoption、context错误分类问题均保留记录，未当作一次无失败全量回归；详见 `current-capabilities-v1.json#continuous_policy_validation`。

最终源码/测试SHA-256=`224347c6eb1c49db7c7c3cdd63d6fdf4013846bb978d9623a7325146c85d9614`（332文件）。真实库只读核对前后hash=`c71c2566a4f00da353fa5e6334aad4bfdbda83f70b3d60daaea53ff654378b45`，`total_changes=0`，仍waiting/checkpoint、60次调用，余额 **$8.213012**、hold/unknown均0。40个有效检索仍被识别，处置仍未完成；原Idea仍需独立Review。

本轮未重启工作台、未续跑真实课题、未恢复监测、未推进R5、未提交/push。下次获得启动指令时须加载X64源码，使用不含旧 `--max-steps` 的新启动记录，原execution和累计预算继续沿用。旧X63启动器不能直接用于新CLI，也不应修改旧启动证据。取消步数不等于本次已获新的运行启动指令。

## 2026-10-24 14:03（Asia/Shanghai）：X64 同一 run 连续续跑

用户明确授权重启工作台、同库续跑及恢复每5分钟只读监测。重新核对X64源码指纹332文件未变、原执行配置hash未变、Idea版本和恢复回执有效、原作者step3已done、原决策/审计各1次、凭据已配置、owner已释放。课题可用8,213,012 microUSD；原execution子上限2,000,000、剩余1,215,860均保留，没有追加资金或修改旧配置。

经完整命令行确认后，工作台从PID26488重启为PID28832，8781返回HTTP200。新增 `prepared-x64-resume.json` / `execute_resume_x64.py`，旧启动证据保留。新argv删除 `--max-steps 10`，其余使用原正式CLI `run --resume` 身份与预算；不另建研究run。

14:03:10启动 `policy-8814c78aa6bd4519` / `exec-9dcc07f01b3444d291d74f35b9bf793d`，启动PID37564。首次核验running、control revision=6、owner epoch=19且lease有效；原调用总数60、已结算1,543,566、hold/unknown均0，余额仍$8.213012。后续实际费用以R2动态账本为准。日志以 `run-manifest.json` 最新 `x64-same-run-resume` 为准，不能用旧启动器退出结果判断当前运行。

监测 `topic-proposal-5` 已恢复ACTIVE，每5分钟只读检查实质进展、费用及阻塞；整体结束、阻塞无法继续或启动器返回并释放owner后停止。单个科学否决或可并行处理的子任务等待不自动视为整个run结束。旧10/100步与9/10checkpoint只作历史，不再是监测或调度的停止条件。监测不自动修复、重试、resume、另起run，不推进R5、不提交/push。

启动后的首次新动作已进入step10 `review_version/audited`：Policy自主选择审核当前Idea，该新动作的独立行动审计已完成，不是重买旧作者决策或审计。此时最新新审计call=`call-ecedf4f26a61525c8d96adf8`，课题累计结算1,662,828 microUSD，可用8,093,750，hold/unknown均0；Idea阶段独立Review资格仍以之后真实bundle为准，不能把动作审计当作科学通过。

## 2026-10-24：X65 Review交付目标与结论附注修复，停在真实run之前

X64于14:07:29返回 `output_blocked`，execution=waiting、owner已释放，监测随后删除。step10的审计批准了Review，并要求审核输出逐项说明既有h1/h4/h5的判断及依据；原wire明确使用 `target_ref=action_output/deadline=this_stage`。旧动作目录却将review_version登记为产出artifact，编译器和Dispatcher将该要求写入Idea内容要求表，导致同一Idea被标 `stale/policy_requirement_missing`，预检抛 `audit_requirements_unbound`，三个Reviewer均未调用。

随后step11选择拟提交inconclusive结论，但输出多了 `research_task.reopen_conditions_note`，因此未完成编译或行动审计。该句并非可确定性删除的逐字重复；本轮保留其完整原文，按显式表示规则追加到原4项reopen_conditions之后。没有去重、改写、补造判断或允许其他未知字段；格式恢复不是结论接受，旧结束理由所依据的stale状态需重新观察。

X65的新审计默认v7，保留v1–v6原冻结解释。Review交付要求与真正的制品内容要求分开：前者绑定确切版本的审核包、原引用映射和必答输出条目，不改变Idea内容或版本；后者显式指向版本时仍要求改版并独立审核。本次一条输出要求及两条required_changes全部进入Review交付义务。Reviewer须引用其实际科学评审条目和制品字段；交付缺项/未完成不能取得资格，科学partial/insufficient/misaligned也不能被交付完成抵消。

旧错误绑定通过 `review-output-binding-recovery/v1` 追加解释，原错误行、raw、批准意见、失败和费用保留。原未执行Review任务能复用原决定和审计后继续，仍检查原依赖并执行真正的独立Review。结论附注通过 `policy-list-note-recovery/v1` 追加原回执解释；原决定若已不适用于当前科学状态，会在购买行动审计之前标为过期并重新观察，不直接发布旧结束报告。

必要定向检查分批通过，最终两份新增契约文件 **12 passed / 9.21s**；相关恢复、引用、独立Review和结论检查另有51、33、67、25项批次通过（范围重叠，不相加为独立总数）。首轮5项旧策略断言已按新的目标语义更新；一个fixture未先按真实保存的JSON顺序冻结观察，被原请求验证器正确拒绝，修正fixture后通过；另一次误写测试节点导致0例运行，已纠正。没有弱化原请求验证或重跑无关浏览器、Docker测试。结构化记录见 `current-capabilities-v1.json#review_output_obligations_validation`。

真实课题只做原生CLI的只读恢复预览，均ready且 `existing_processing=false/publication_allowed=false/model_calls_required_for_recovery=0`：

- 审计 `call-ecedf4f26a61525c8d96adf8`：保留全部三项Review交付义务；原误绑定行 `audit-3b946cc737cb5d7299677842` 不删除。
- 决策 `call-b466844a31b5bf7c18bdecb2`：附注逐字追加到 `reopen_conditions[4]`，原4项及其他内容不变；仍须当前状态、行动审计与检索处置复验。

**本轮未对真实库应用上述恢复，也未重启工作台或运行Policy。** 所以当前库仍保留原blocked/stale投影，不能说它已经恢复或通过Review。原调用总数63，累计结算1,770,444 microUSD，余额 **$7.986134**，hold/unknown均0；库SHA-256=`ea6d1df177488d8c6a7680f97ab15a1f41eb68d9ac7a31cc0827c743880da17b`，读前读后相同。源码/测试SHA-256=`b5d79e12dc7f9f951df36899a4ed0d647655fbd6610c090fa558594ae15d63ea`（336文件）。

下一次明确授权恢复/启动时，先加载新代码，用既有 `output-recovery-preview` 和 `output-recover` 对以上两份原响应追加零费用解释，再续接同一研究run。原Review任务优先消费原批准；旧结束决定不能因附注恢复就直接执行。原累计预算及子额度不刷新，独立Review仍未购买/完成，不推进R5、不提交/push。

## 2026-10-24 15:29（Asia/Shanghai）：X65 两份零费用恢复及同run续跑

用户明确授权应用恢复、重启工作台、同库续跑并恢复5分钟只读监测。启动前只读核对：execution waiting/desired run/owner已释放；课题余额7,986,134 microUSD，原execution余额988,982；调用总数63，hold/unknown均0；两份预览均ready、existing_processing=false、model_calls_required=0、publication_allowed=false。

15:29经正式CLI顺序应用：

- `call-ecedf4f26a61525c8d96adf8` → `review_output_binding`，recovery execution=`exec-336ca2fd61eb4cd2b66f70c1d7a809b1`，processing=`process-0d1182abf3135617238f1620298de236`；一项原输出要求及两项required_changes全部保留为Review交付义务，原误绑定行保留。
- `call-b466844a31b5bf7c18bdecb2` → `selection_list_note`，recovery execution=`exec-6ea8e09ab0884bfaa7a4291c3652a4f2`，processing=`process-5c41ccc9a1d1d21020ae29cea0071c4b`；附注逐字追加到reopen_conditions索引4。

两个recovery execution额度均为0、completed；模型调用新增0，课题和原execution结算/余额不变。应用后两份预览均existing_processing=true且仍scientific_requirements_fulfilled=false/publication_allowed=false；Idea变为 `undetermined/reviews_missing`，并未科学通过。旧raw、错误处理记录和历史费用保留。

工作台从PID28832重启至PID24912，8781返回HTTP200。新增 `prepared-x65-resume.json` / `execute_resume_x65.py`，绑定源码指纹=`b5d79e12dc7f9f951df36899a4ed0d647655fbd6610c090fa558594ae15d63ea`（336文件），原执行配置hash不变。15:32:41使用正式CLI启动同一policy/execution，启动PID14788；首次核验control revision=7、owner epoch=22、lease有效，调用和费用尚未增加。

X65启动器要求原step10/11及两份recovery processing存在。调度应先消费原Review任务的保存decision/audit并执行真正独立Review；旧step11即使结构恢复，也必须因科学状态变化在行动审计前stale/重新观察。监测 `topic-proposal-x65-5` 已ACTIVE，每5分钟只读检查；整体结束或阻塞后删除，绝不自动修复、重试、resume或另起run。

本次运行继续沿用课题上限9,756,578和原execution子上限2,000,000，不追加授权，不推进R5、不提交/push。工作台/启动器日志以 `ui-x65-restart.json`、`run-manifest.json` 最新 `x65-same-run-resume` 和logs目录相应时间戳为准，不能以旧run退出结果判断当前状态。

## 2026-10-24 15:29–15:34（Asia/Shanghai）：两份X65恢复应用，Review预检因execution子额度停止

用户明确授权应用两份零费用恢复并同run续跑。启动前预览再次为ready。经正式CLI应用：

- Review输出绑定：execution=`exec-336ca2fd61eb4cd2b66f70c1d7a809b1`，processing=`process-0d1182abf3135617238f1620298de236`；
- 结论附注：execution=`exec-6ea8e09ab0884bfaa7a4291c3652a4f2`，processing=`process-5c41ccc9a1d1d21020ae29cea0071c4b`。

两者额度均0、completed，模型调用新增0。原raw、失败和费用保留；应用后仍 `scientific_requirements_fulfilled=false/publication_allowed=false`。Idea回到 `undetermined/reviews_missing`，不是科学通过。日志路径见同时间戳 `x65-review-output-recovery` / `x65-selection-note-recovery` 文件。

工作台由PID28832重启至PID24912。新增 `prepared-x65-resume.json` / `execute_resume_x65.py`，绑定X65源码指纹与原execution/config。15:32:41启动同一policy/execution，PID14788，control revision=7、owner epoch=22。监测 `topic-proposal-x65-5` 已创建，随后按终态规则删除。

启动没有重买原response/decision/audit，也没有直接执行旧结论。运行在原Review发送前返回 `paused_budget`：课题总余额 **$7.986134** 足够，但原execution子额度仅余 **$0.988982**。确切ReviewPacket及原R2 scope只读报价为：

- DeepSeek reviewer 1：$0.771860；
- DeepSeek reviewer 2：$0.771860；
- GLM reviewer 3：$0.173535；
- 三名独立Reviewer完整预留：**$1.717255**；execution缺口：**$0.728273**。

因此系统在发送前拒绝，Reviewer调用0、Review bundle 0，调用总数仍63，课题结算仍1,770,444，hold/unknown均0；原execution结算1,011,018、可用988,982。启动器14:34:09返回exit 1 / paused_budget，execution waiting、owner释放。没有调整子额度、自动修复、resume或另起run。旧step11虽有保义解释，但未被执行或购买audit。

下一步需要用户另行决定是否在**不增加课题总上限**的前提下，把execution子上限增加至少728,273 microUSD；考虑后续Method/Proposal仍需调用，若继续完整Topic→Proposal，应另行决定更合适的子额度，而不是只补本次Review最低差额。本轮依用户要求停在阻塞处，不推进R5、不提交/push。

## 2026-10-24 15:52（Asia/Shanghai）：课题与execution各追加$10并续跑

用户确认开发阶段提高两层额度：课题scope追加10,000,000 microUSD，grant=`grant-2d36727454e14088a19a157e15960660`；原execution scope追加10,000,000，grant=`grant-68276681a29b4de4ab24ad9db9d8acb2`。幂等记录见同时间戳 `budget-grants.json`；两笔grant只扩大授权上限，不产生模型费用。

追加后：课题limit=19,756,578、结算1,770,444、可用17,986,134；execution limit=12,000,000、结算1,011,018、可用10,988,982；hold/unknown均0。execution是课题内的子限制，不是额外资金，费用只结算一次。

新增 `prepared-x66-resume.json` / `execute_resume_x66.py`，绑定两笔grant、X65源码和同一policy/execution。15:53:37启动PID19996，control revision=8、owner epoch=23且lease有效；启动时调用总数仍63，未重买原响应/decision/audit。工作台继续使用已加载同一源码的PID24912，无需重复重启。

监测 `topic-proposal-x66-5` 已ACTIVE，每5分钟只读检查。新增长期规则：任何topic/run/action scope不足，或余额不足以容纳一个已知完整动作时，必须通知用户并列出limit、settled、hold、available、动作完整预留及缺口，说明应增加哪个额度；不得自动grant、减少Reviewer、裁材料或重启。整体结束/阻塞后删除监测。仍不推进R5、不提交/push。


## 2026-10-24 X67：轻量审核已离线验证，停在真实续跑之前

本次采用用户确认的新策略 `research-stage/light-v1`：Idea/Method 单评、Proposal 三评；额外行动审计只用于开题和提前结束整个研究。`proposal_reviewed` 表示流程完成，设计资格、异议与经验结论分别记录。既有模型要求保留原文和开放状态，按新策略区分核心阻断与建议；补充检索处置由 Policy 说明、程序验证原查询及引用，不伪造独立审计通过。

源代码指纹 `507bd17e9154960b0119ddcc873ce61f5a3363ead27ae96f3d1e6eefd47009e8`（232 个 src 下 Python/JS/HTML/CSS 文件，算法见 `current-capabilities-v1.json#light_review_validation`）。分组定向用例累计 337 项通过，含修正夹具和集成漏点后的复验，不是一次无失败全量回归。完整离线闭环从空工作区启动，包含补证、参数/作者纠正、核心 RQ 拒绝后修订，最终三份 Proposal 意见为 partial；流程完成但设计未通过。未跑无关全量、浏览器、Docker、R5 或 live。

已在真实研究库的隔离副本完成零费用原回执重放，网络发送被禁止：两份 raw 恢复 → 原 Review 首槽消费 → 新策略追加资格评估。旧三人 bundle 保持 pending/1份有效意见；新策略为 1/1、Idea eligible，同时保留三项建议。调用仍78次、费用不变。进一步在副本中验证原step10变为done_recovered、旧step18变为stale，并抵达新Policy决策边界后主动停止；该探针的offline_boundary_reached/dispatch_failed是测试停止信号，不是原研究run新失败。副本已清理。

**真实库未应用恢复或策略切换。** 当前仍是原policy/execution，status=waiting，owner epoch23已释放，78次调用。只读核对 query_only=1、total_changes=0：

| scope | limit microUSD | settled | hold / unknown | available |
|---|---:|---:|---:|---:|
| topic | 19,756,578 | 2,757,536 | 0 / 0 | 16,999,042 |
| 原 execution | 12,000,000 | 1,998,110 | 0 / 0 | 10,001,890 |

两份原响应的恢复预览均ready：

| operation | raw | 原请求 hash | 解释 |
|---|---|---|---|
| `call-912a1fe30bdfe87df2cf8382` | `raw-af597fd9a85ba478f591f960a1ec7821` | `57617914aab0ea06f2a812675828a77b3c860affb8fdc3e4ca3b3d49a0702038` | 唯一缺一层的packet字段引用 |
| `call-cdb073164d717847be08dbfa` | `raw-8b09b75e34e45f328c0a708de4460a57` | `05fa679ee9fb11fe45fc8766e2fe2e20e1c7d9ba948d945a2ab58f6cd04037c3` | 与原wire严格一致的channel/contract回显 |

后续明确授权启动时，顺序如下：

1. 重启工作台加载新代码；重读原工作区的控制、余额和原回执，不重建工作区、不追加预算。
2. 对上表两份操作重新执行 `output-recovery-preview`，再用既有 `output-recover`，绑定表中 request hash/raw ID 和各自稳定幂等键。它们是零费用解释，不购买新审计，也不允许执行旧结束决定。
3. 使用正式 CLI 消费原 Reviewer 槽位：

   ```text
   edara-policy review-recover --workspace <原workspace> --bundle rrb-b939345b892410bfe490e7e4e8c8afd0 --expected-binding-fingerprint b939345b892410bfe490e7e4e8c8afd0269731cf0a85cd2bf0d55235e38d91c9 --idempotency-key x67-review-slot-recovery
   ```

4. 消费后重新生成 `review-policy-preview --policy-version research-stage/light-v1`，保存其完整JSON；用 `review-policy-apply --preview-file <该JSON> --idempotency-key x67-light-policy` 追加新策略适用性回执。不能用消费前的preview冒充新资格；这些命令不自动resume。
5. 核对当前Idea的资格、建议和40次原检索的真实处置状态。检索响应不是处置完成，不能自动关闭待办。
6. 复用原冻结模型配置，续接 `policy-8814c78aa6bd4519` / `exec-9dcc07f01b3444d291d74f35b9bf793d`。旧Review动作复用提交回执，旧结束决定先过期；后续科研选择由Policy重新观察决定。不重买已有响应、决策或审计，不自动执行R5。监测仅在用户明确授权时恢复。

以上是准备步骤，本轮没有执行到真实库；没有启动器、监测、预算grant、commit或push。组会用户文件hash仍为 `99eb704f89e28958c491e7866075f1c08ae19cfdb4ad0a39b4efa1e0bd1d01d6`。


## 2026-10-24 18:51（Asia/Shanghai）：X67零费用恢复及轻策略同库续跑已启动

用户明确授权本次真实live续跑，可在现有课题与execution余额内调用模型及写入原库。先前启动请求被自动审批拒绝时未执行；收到本轮再次明确授权后才成功启动，没有绕过拒绝或更换run。

工作台已重启为PID46540（8781，原配置、新源码）。正式CLI零费用恢复两份原响应、消费旧Review首槽、应用light-v1，详见原运行根目录 `x67-applied-recovery.json` 及日志。模型调用新增0，原raw/attempt/费用核验不变；Idea新策略1/1 eligible且保留三项建议，旧三人bundle未改为完成。

新增 `prepared-x67-resume.json` / `execute_resume_x67.py` 只封装原CLI。18:51:15隐藏启动PID24628，18:51:24写入 `run-manifest.json` 的 `x67-same-run-resume`；同policy=`policy-8814c78aa6bd4519`、execution=`exec-9dcc07f01b3444d291d74f35b9bf793d`，control revision9，owner epoch27/独立心跳有效。源码指纹仍为 `507bd17e9154960b0119ddcc873ce61f5a3363ead27ae96f3d1e6eefd47009e8`，原模型配置hash未变。

启动前78调用，topic limit19,756,578/结算2,757,536/可用16,999,042；execution limit12,000,000/结算1,998,110/可用10,001,890；hold/unknown均0。CLI保留的旧参数2,000,000不会覆盖账本既有子限额，不追加资金、不重买既有决策或审计，不直接执行旧结束决定。

监测 `topic-proposal-x67-5` 已ACTIVE，每5分钟只读检查进展、费用和阻塞。完成、失败、暂停/停止、整体阻塞或启动器返回释放owner后停止监测；不自动修复、重试、resume或另起run。仍不推进R5、不提交/push。当前运行状态以后续真实账本、进程、manifest及日志为准，不以本启动快照代替终态。


## 2026-10-24 X68：选择说明与 Policy 输入已简化，停在真实恢复之前

X67最终在step21的候选选择响应处停止，原调用 `call-7b0bb8ddcbba9ee9b56c136a` 完整结束但含可恢复JSON表示问题及候选内uncertainty。Idea v2已eligible，未promotion，尚无Method/Proposal。原run/execution仍waiting、owner释放，83次调用；本轮没有修改真实研究库或启动live。

本次通用修改：新offer-input/v3允许候选/criterion的uncertainty、limitations、notes；唯一eligible候选可省comparison/criteria，不编造比较。新packet/projection v2去掉重复候选及family输入快照，复用来源/章节/历史分页；模型只可选择本次实际投递的Offer。完整观察和旧请求留存，旧packet-v1仍可核验。共享任务schema仅投递一次，错误分类与纠正准入使用同一套规则。

原已付费选择可用 `output-explanatory-projection/v1` 零费用解释：六条说明保留原候选/路径/文字，不取得执行权限、不变成自动满足的要求，也不改变选择目标。原输出和纠正输出的备注合并去重并保留来源；当前选择及criterion备注进入下一次精简观察一次。预算、引用类型、版本与科学资格仍检查。

同一原冻结观察只读测量：Offer **718→54**；用户JSON UTF-8 **1,209,832→193,791 bytes（减少83.98%）**。这是字节测量，不代表已测得新的token、费用或延迟。30份科学evidence payload（含条件/限制）和所有problem ID保留。对应源码和分组测试在 `current-capabilities-v1.json#concise_policy_validation`，源码指纹 `d891aff90f98b0bc539a44c61de7ad59eb6c94374b4ce1c35109371a40c47084`（233个src文件）。

两种完整离线闭环均通过（2 passed /135.05s）：简洁单候选选择、候选级说明；均从空工作区进入TopicPlanner/启动审计、补检索及正文准入、核心RQ拒绝后的修订、Method单评、Proposal三评。最终proposal_reviewed，三评partial和设计非eligible保留。诊断压缩/回执一致性、包装后的作者纠正权限及说明合并问题在定向验证中修复并复验；不是首轮无失败全量回归。

原响应的隔离副本验证也通过：完整原topic.json清单与SQLite副本，禁止provider发送；正式CLI追加本地解释，经原PolicyModel/PolicyLoop消费者及当前validator得到同一个select_candidate决定。六条说明解析到确切Idea v2，调用仍83、费用不变；未派发promotion。第一次仅复制DB而缺种子清单时程序正确判stale，补齐隔离材料后复验通过；真实库旧/新科学快照token本就相同，没有放宽CAS。副本及已解决的失败测试临时文件已清理。

**真实恢复仅预览ready，尚未应用：**

- operation：`call-7b0bb8ddcbba9ee9b56c136a`
- raw：`raw-af04c57b8c8bad4232570df2d061abd0`
- request hash：`b086e7482afe809688f309e581393049b2df9ee8aca06286cdc660e9fe21bebb`
- correction状态：`local_recovery_available`；quote=null、所需新增模型调用0。
- 当前科学快照：`c9de1c3c569d01ee7175a168e67523210596d67739550a1f359f3583fe5a4dc3`。
- 课题limit19,756,578/结算3,147,482/可用16,609,096；execution limit12,000,000/结算2,388,056/可用9,611,944；hold/unknown均0。

后续明确授权时：重启工作台加载新代码；重读当前状态与预算；先重新执行原 `output-recovery-preview`，再用原 `output-recover` 绑定上面的operation/request/raw与稳定幂等键（例如 `x68-selection-explanations`）。不再重复X67策略切换或旧Review，不重新购买step21的决策。随后续接同一policy/execution，由原消费者重新检查CAS/资格并提交选择；如果科学材料已变，按真实stale处理，不强行套用原选择。新决策使用v3任务和v2分页输入。

本轮没有新启动器、监测、预算grant、真实promotion、R5、commit或push；X67监测已在上次整体阻塞时删除。是否恢复live与监测留待用户明确授权。

X68最后补验了直接受影响的共享schema/旧packet回放文件：15个案例分批通过。发现审计恢复消费者手写旧投影，已改为复用统一原请求验证器；inline和shared-v1原响应、费用与调用数保持不变的断言保留。


## 2026-10-24 20:31（Asia/Shanghai）：X68原选择零费用恢复并同库续跑

用户明确授权本次真实live调用与原库写入。工作台由PID46540重启至PID7036，8781可用，原模型/解析配置不变。正式CLI恢复 `call-7b0bb8ddcbba9ee9b56c136a`，新增processing=`process-7180840dc9222a0843f3c2ae158cd312`；六条说明原文与候选作用域保留，原raw/失败/费用hash核对不变，调用仍83、追加费用0。具体回执及日志在原运行根目录 `x68-applied-recovery.json`。

`prepared-x68-resume.json` / `execute_resume_x68.py` 绑定已验证源码 `d891aff90f98b0bc539a44c61de7ad59eb6c94374b4ce1c35109371a40c47084`、原配置hash与该恢复回执。20:30:59隐藏启动PID31344，20:31:06记录 `x68-same-run-resume`；沿用policy=`policy-8814c78aa6bd4519`、execution=`exec-9dcc07f01b3444d291d74f35b9bf793d`，control revision10、owner epoch29心跳有效。首次核对step21已validated/select_candidate；这不是直接改写promotion，实际选择由原消费者重新验证并提交。

启动基线：topic limit19,756,578/结算3,147,482/可用16,609,096；execution limit12,000,000/结算2,388,056/可用9,611,944；hold/unknown均0。没有追加预算、新建科研run或重买旧决策/审计；原CLI的2,000,000历史参数不覆盖账本既有12,000,000子限额。

监测 `topic-proposal-x68-5` 已ACTIVE，每5分钟只读检查进展、费用和阻塞；结束、失败、暂停/停止或整体阻塞后停止监测，不自动修复、重试、resume或另起run。不推进R5、不提交/push。后续状态以原库、准确进程及manifest对应日志为准。

## 2026-10-25 X69：作者后评审与无变化修复，真实库保持暂停

X68 在用户请求后已通过正式控制暂停，owner 已释放，5分钟监测已删除。当前 Method v3=`rv-e41884c6cfb30edf2b9152843f41fad484c005ca3cee677949dca0e68d7801b9` 未评审；step27–30 原始作者输出均与其相同，任务/证据选择并非完全相同。旧反馈缺少版本适用性，且 changed_paths 误比较父 Idea，造成循环。

X69 实现自动作者保存→独立 Review step→Policy；不购买中间 decision/audit。旧评审意见按来源版本投影；target-diff/v1 修正读模型，旧响应/版本/outcome/费用保留。原样返回结束本次改写，已审复用，未审首次评审。真实库没有应用新策略。

定向验证及失败后修复记录见 `evaluation/manifests/current-capabilities-v1.json#author_review_validation`；没有重跑无关全量/浏览器/Docker/R5。包含真实SQLite/PolicyLoop/Dispatcher/R1/R2和mock外部transport的闭环，经历核心拒绝修订、作者原样返回、Review提交回执中断、作者保存后暂停和原样任务后的同run恢复；最终proposal_reviewed，设计异议保留。

只读准备文件位于 `${EDARA_LEGACY_DATA_ROOT}/tmp/user/x69-author-review/`：`review-routing-preview.json`（正式接入preview）、`prepared-resume.json`（源码/控制/余额/step31检查）。preview applicable=true、database_changes=0。step31=`pstep-b01d328b8f3845bd` paused，action子树无作者operation；未来明确续跑时先正式零费用apply路由，旧决定追加不再执行回执，再对当前Method首次单评，不能直接发第五轮旧改写。若届时出现raw/unknown/已提交事实，必须优先原回执恢复。不得复用绑定旧源码指纹的X68启动器而跳过检查。

当前policy=`policy-8814c78aa6bd4519`，execution=`exec-9dcc07f01b3444d291d74f35b9bf793d`；控制paused/pause，revision11。调用102，topic上限19,756,578、结算3,472,653、可用16,283,925；execution上限12,000,000、结算2,713,227、可用9,286,773 microUSD；inflight/unknown均0。补充检索处置仍须Policy完成，本轮没有Proposal或经验结论，没有live、预算追加、R5、commit/push。

验证后源码 SHA-256：`7dddf26f810581114b2088f54e94b06aba6751c5b77911a75aae9ff49ee54b66`，src 下 Python/JS/HTML/CSS 共 235 文件；算法为路径排序后的 `[path, SHA256(bytes)]` compact JSON（ensure_ascii=false、sort_keys=true）的 SHA-256。

最终源码补验：`test_light_policy_loop.py -k routing_recovery` 为 1 passed / 2 deselected，141.56秒。定向组47项、37项、20项均通过，组间有重叠不可相加；Python AST、views.js语法和定向diff检查通过。前序新增导入错误、夹具误识别、恢复证据变更分类及旧X68投影断言修复均记录，未表述为一次无失败全量回归。

## 2026-10-25 02:11（Asia/Shanghai）：X69显式授权同库续跑

用户明确授权本次live调用及原库写入，沿用既有余额，不追加预算。启动前源码7dddf26f810581114b2088f54e94b06aba6751c5b77911a75aae9ff49ee54b66、冻结执行配置、暂停状态、102调用和topic/run余额均与只读准备一致。8781旧监听已不存在，新工作台PID39340，HTTP200；加载原执行的冻结配置，不输出凭据值。

正式 `review-policy-apply` 命令使用幂等键 `x69-author-review-routing`，零费用启用author-review/v1，记录在原根目录 `x69-applied-routing.json`。前后calls、raw、attempts、科学versions和原Review记录hash不变，原execution仍paused，余额不变。随后新源码绑定启动器 `execute_resume_x69.py` 于2026-10-24T18:11:28Z进入同一policy/execution，PID41496。配置和启动记录分别为 `prepared-x69-resume.json`、`x69-launch.json`、manifest中的 `x69-same-run-resume`；没有另建科研run。

首次状态核对：control revision12、owner epoch30心跳有效，step31已stale，追加author_review_required处置并保留原decision，原作者任务未发送。各受保护的原决策、选择和审计仍各1次调用。此刻尚未新增模型调用，等待协调者构造Method v3独立Review；不能把程序安排或恢复本身当作评审通过。

监测 `topic-proposal-x69-5` 已ACTIVE，每5分钟只读核对真实阶段、费用、原操作与阻塞；结束或整体阻塞后暂停/删除，不自动修复、重试、resume或另起run。起始topic可用16,283,925，execution可用9,286,773 microUSD，hold/unknown为0；后续以账本和最新manifest日志为准。没有追加预算、推进R5、commit/push。

随后核对step32=`pstep-a56d0ff8f0d74290`已建立为review_version/validated，program route回执绑定当前Method v3；decision_job和audit_job均空，符合直接评审契约。该检查点尚未新增模型调用或预留，调用仍102。后续实际发送与审核结果由只读监测报告。

## 2026-10-25 X70：step33 JSON诊断与只读恢复准备

X69于02:24返回output_blocked，execution waiting、owner已释放；只读监测已删除。Method v3在step32完成一次独立评审，light-v1 eligible，保留identifiability/partial建议；没有Proposal。step33原操作call-f50cf6439a9bac40f70fba92（raw-05976b8f41e666a5e95fe27da200f8cd）已结算22,884 microUSD，响应保留。请求带response_format=json_object、max_tokens=393216，provider返回finish_reason=stop、completion_tokens=1841；回执无输出上限截断证据，但正文6730字符少一个对象闭合符。

纯语法存在10个可插入位置、8种结构。提前闭合research_task会把expected_information/approach/evidence_refs/change/motivation移到顶层；提前闭合motivation会把reason或rq_refs移到任务层。原冻结字段结构排除这些7种错位，只剩末尾6728/6729/6730三个等价位置，生成完全相同JSON。新证明选择末尾6730追加一个}，不更改原字符。即使移除enum/const、数值/长度等值约束，仍只有一种字段结构；不是凭科学好坏选答案。

Policy原意是继续author_artifact修订当前Method v3，补齐辩论轮次、成员数/异质性、发言顺序、从众源/强度、聚合规则与操纵检查；它知道Method eligible，但主动优先处理非阻断建议。Proposal create同时enabled，原reason中的“only enabled route”不是实际菜单事实。短键v2指向精确Method v3，并非读到了旧Method。未把原选择改成Proposal或结论。

通用修复复用旧单闭合符扫描和R2，新增结构证明规则json-contract-closure/v1及processor=model-json-contract-closure/v1；旧v1记录/算法保持。59项定向测试通过（3.84秒），包括五类角色原回执恢复后再消费零重买、负面判断/要求不改、值约束不能消歧、重复键/真正多解/缺字段/错误引用/截断/unknown拒绝、原schema与请求身份验证。未跑无关全量/浏览器/Docker/R5。

真实库始终mode=ro/query_only：原请求投影验证、原Offer编译及当前前提检查均通过，预览ready、database_changes=0。准备文件：`${EDARA_LEGACY_DATA_ROOT}/tmp/user/x70-json-recovery/output-recovery-preview.json` 与 `prepared-recovery.json`。未执行output-recover或resume；未来明确授权后先重查并按原operation/request/raw使用正式零费用恢复，再从原Policy job继续，不重买决定/审计。恢复后原意仍是修Method，不自动变成生成Proposal。

调用104；topic结算3,513,640、可用16,242,938；execution结算2,754,214、可用9,245,786 microUSD；在途/unknown均0。原响应、科学意见和费用不改，未live、未追加预算、未提交/push。

本轮源码SHA-256：`ffa564001533ae57676e4652902d0d64b9bfe68743dfeb6b06de85f2463088c4`（235个src Python/JS/HTML/CSS文件，沿用X69路径/字节hash算法）。

## 2026-10-25 10:00（Asia/Shanghai）：X70原响应恢复并同run续跑

用户明确授权本次live调用和原库写入，沿用余额，不改写Policy选择。启动前核对源码ffa564001533ae57676e4652902d0d64b9bfe68743dfeb6b06de85f2463088c4、原请求/raw、waiting状态和余额一致，凭据已配置但未输出值。工作台PID39340精确核验后重启为42952，8781返回HTTP200，继续加载原执行冻结配置。

正式 `output-recover` 使用幂等键 `x70-step33-contract-closure`，原操作call-f50cf6439a9bac40f70fba92追加processing=`process-3e14cc4eed657e1dfc8fc7e43283460b`。原request/prepared/raw/attempt/原失败和科学payload前后相同；调用104、费用和余额不变，未购买替代决策/审计。完整回执在原运行根目录 `x70-applied-recovery.json`。

首个启动器PID40352在进入resume/任何模型发送前因已释放owner=null检查退出；保留 `logs/x70-launcher.stderr.txt` 及manifest维护记录，仅校正启动脚本空值检查，科研源码未变。实际启动PID32220于2026-10-25T02:00:07Z进入 `x70-same-run-resume`，同policy/execution，control revision13、owner epoch32。准备与启动记录为 `prepared-x70-resume.json`、`execute_resume_x70.py`、`x70-launch.json`；当前日志以 `x70-launcher-ready` 和manifest对应输出为准，不把准备失败当作研究终态。

随后step33=`pstep-fbf5f6a3fd574c39`已validated/author_artifact，target为Method v3，原decision job-609d093d49934d689eba97c346e6a387仍仅1次调用，无audit job；没有把原选择改成Proposal。该核对点调用仍104，尚无新预留。topic limit19,756,578/settled3,513,640/available16,242,938；execution limit12,000,000/settled2,754,214/available9,245,786 microUSD，hold/unknown均0。后续费用以R2实时账本为准。

监测 `topic-proposal-x70-5` 已ACTIVE，每5分钟只读核对进展、费用、原回执及阻塞；结束或整体阻塞即删除，不自动修复、重试、resume或另起run。不追加预算、不推进R5、不提交/push。Method v3已有单评资格并保留建议；当前选择是继续修订该方法，不代表Proposal已生成或经验结论成立。

## 2026-10-25 X71：正常proposal_reviewed误用提前停止校验

X70于10:53:55返回output_blocked，execution waiting、owner已释放，监测已删除。当前链为Idea v2→Method v4→Proposal v1；Proposal=`rv-c8c642bec9ea7390462c163a29e6328755db7379af4749857a681d9566c9de58`已三评eligible。step37=`pstep-6775cce7dc2b4205`原操作call-50a367a6eae8d3a5cca6fcad、原job job-b8cd2ed2cb374de0801ac351873e68ca，raw=`raw-1bacac3d6fb87a0fe4b07fb48f6fd6fd`，request hash=`41dc13ecec4e765dd0930dfaa8ae32816b109655a00e738dbaf8d7088065a454`。

原JSON及冻结schema有效，任务字段含scope/evidence_refs/limitations/unresolved/reopen_conditions/search_dispositions，无alternatives；冻结schema仅要求scope，alternatives默认空。旧validator却对所有conclude一律要求scope和alternatives，因此这是消费者接线错误，不是模型违反原输出契约。

X71仅统一状态相关字段规则：正常proposal_reviewed/design_ready允许无alternatives；inconclusive/direction_abandoned仍要求考虑过的替代行动；运行事实不要求伪造方案。规则复用于Offer编译、Policy验证和Policy结论提交；原schema不变，缺失列表按既有默认值为空，不编造内容。原版本链、有效Review人数、真实查询与处置验证不改。

定向组29 passed/2 deselected（含正常交付闭环，101.41秒）；检索边界9 passed/7 deselected（5.70秒）。补充的原回执恢复闭环1 passed/2 deselected（79.14秒）：固定外部响应走真实PolicyLoop/Dispatcher/R1/R2/SQLite，先模拟旧消费者在已付正常收尾上误拦截，再同run消费原决定完成交付；全部calls/raw/预算前后相同，无新决策或审计。正常报告alternatives为空、三评partial及经验验证false均如实保留。组有重叠，不汇总成一次全量通过。

真实库mode=ro/query_only复验：原请求投影、Offer编译和字段校验通过，数据库修改0。但原报告只提供3个有效检索的处置；当前要求下40个不同(query_key,original_search_job_id)，还有37个未覆盖。此处未放宽、不自动填充，原报告仍不足以正式完成检索处置与收尾。准备文件位于 `${EDARA_LEGACY_DATA_ROOT}/tmp/user/x71-normal-delivery/`：`original-output-preview.json`、`prepared-replay.json`（含37个未覆盖查询引用）。字段恢复ready不等于publication_ready。

本次不需要补括号或改写JSON；未来如获授权可从原job重放，但应先处理剩余报告处置需求，不能把本次修复等同于直接完成。当前calls112，topic结算3,645,430/可用16,111,148，execution结算2,886,004/可用9,113,996 microUSD，hold/unknown均0。未应用真实恢复、未续跑、未追加预算、未推进R5、未提交/push。

源码SHA-256：`5ce12f7c9f4dd873655e53807f7de146cdce6a0e686526d2f9cd8fad3cbee5a1`，235个src Python/JS/HTML/CSS文件，沿用X69哈希算法。

## 2026-10-25 X72：40条查询的可见性与分组处置

直接核对step37原operation请求：冻结观察、实际wire里的run_requirements.searches均40条，references中search类型40条。不是分页把查询清单截成3条；论文详情确实分页（search_history首12/62、literature_hits有567条省略），但不能据此推断模型只看见3个查询。旧提示缺少明确剩余覆盖计数，处置接口只支持单条search_ref；模型仅写3个查询的理由，未覆盖全部。

X72在已通过 `_query` 原请求/实际返回证明的查询上派生8个批次/来源状态组，大小6、8、8、7、2、1、1、7。保留arXiv失败/历史disabled、Semantic Scholar失败及OpenAlex/Crossref的实际返回状态，不把partial说成所有平台都成功。分组仅技术事实，不自动判断相关性。新输入显式显示全部待办、覆盖数、组成员、有限元数据样例及省略范围。

search-dispositions/groups-v1允许Policy用search_refs明确选择查询或组，为一组结果保存一段共同理由；也保留原单查询语法。deferred表示保留待后续阅读/评估，不等于无用。编译器只展开冻结成员，不补写理由；最终仍核验真实查询、source_ids、零命中及Policy/job来源，部分报告不自动完成。缺覆盖在派发前给可纠正的短引用反馈；正常交付处置缺口保留旧拒绝但允许正确的新报告，科学性提前停止拒绝不重新开放。没有新运行框架或账本。

定向/闭环分组27 passed、4 deselected（100.40秒），分组/旧packet/紧凑输入33 passed（9.36秒）；组有重叠不能相加。完整离线闭环包含原Offer内修复缺覆盖、一个明确deferred分组覆盖两个实际查询、Proposal三评partial后流程交付，未购买处置审计。首轮发现旧审计测试误用轻策略却期待检索处置依赖audit，已将历史用例显式切到legacy策略；当前轻策略仍要求真实Policy/job回执，伪造job不能完成处置。旧step37原请求投影验证、3条原处置编译均通过且未改写。

只读准备：`${EDARA_LEGACY_DATA_ROOT}/tmp/user/x72-grouped-dispositions/grouped-input-preview.json` 与 `prepared-grouped-report.json`。实际输入含8个组短引用、40条查询，accepted coverage仍0/40；原稿的3条只是未提交的说明，不能由程序扩成40条。未来如获授权，原报告可按原回执消费并保留不完整反馈，再由Policy在新契约下提出明确分组报告；不得替模型填写理由、在旧冻结包下解释新组短键或自动判完成。

当前执行waiting、owner释放，调用112，topic可用16,111,148、execution可用9,113,996 microUSD，hold/unknown均0。本轮数据库修改0，无新模型调用、真实恢复/续跑、预算追加、R5、commit/push。

源码SHA-256：`0c16c3b96f2fded488e5c8dcb6934ea5c9fd61c7810bcd6048795f0ed055e1dc`，236个src Python/JS/HTML/CSS文件，沿用X69哈希算法。

## 2026-10-25 12:35（Asia/Shanghai）：X72显式授权同run分组报告续跑

用户明确授权本次live调用与原库写入、使用既有余额。启动前源码0c16c3b96f2fded488e5c8dcb6934ea5c9fd61c7810bcd6048795f0ed055e1dc（236文件）、waiting/无owner、112调用与准备余额完全一致。Proposal v1仍三评eligible。原step37请求投影/原Offer编译通过，原3条说明保留；无需再次格式恢复或购买原决策。

工作台旧PID42952经命令行确认后重启为22228，8781 HTTP200；使用原工作区及冻结执行配置。源绑定启动器 `execute_resume_x72.py` 于2026-10-25T04:35:48Z进入同一policy-8814c78aa6bd4519 / exec-9dcc07f01b3444d291d74f35b9bf793d，PID39080，control revision14、owner epoch33。准备及日志索引在原运行根目录 `prepared-x72-resume.json`、`x72-launch.json`、manifest的x72-same-run-resume。

首次核对step37已validated/conclude，原decision job-b8cd2ed2cb374de0801ac351873e68ca与其他受保护旧决策/审计仍各1次调用，总调用112、无新预留。该原报告不完整不能自动结束：协调者按原回执消费后，保留缺覆盖反馈，由Policy在新groups-v1契约内补充分组理由。程序不把3条理由扩成40条、不编造理由、不直接判完成。

启动基线：topic limit19,756,578、settled3,645,430、available16,111,148；execution limit12,000,000、settled2,886,004、available9,113,996 microUSD，hold/unknown均0。没有新增科研run、预算追加、R5、commit/push。

监测topic-proposal-x72-5已ACTIVE，每5分钟只读检查真实进展/费用/阻塞；只有已保存正常结论且真实检索处置completed才报告流程完成。结束或整体阻塞后删除，不自动修复、重试、resume或另起run；单个报告因覆盖不足未执行不误判整个执行停止。后续以原账本与最新日志为准。

## 2026-10-25 最终核对与确定性导出

X72于2026-10-25 13:02:47（Asia/Shanghai）正式返回proposal_reviewed/exit0，execution completed，owner epoch33已释放，监测topic-proposal-x72-5已删除。step38结论为conclusion-c55048cc1eaa31cfc35ccd7b89b9abe02eee101c51e9db1faa18687ec83da197，run_requirements.completed=true，40/40查询被8组显式deferred处置覆盖。未推进R5，没有实验或经验结论。

当前精确链：Idea revision2 `rv-4fcc433fbe4bf52e0687754cefb1eb16b9f613b4ee96254a7620d670f774d2c8` → Method revision4 `rv-cf48c7d6c70fdc70b7812751b4f3951da4ad8a2c33a404a4ef373459634eadb7` → Proposal revision1 `rv-c8c642bec9ea7390462c163a29e6328755db7379af4749857a681d9566c9de58`。三者当前head且eligible；不能把模型短键v2/v3当数据库修订号。

Proposal bundle=`rrb-02d1365852f6d1c02258a7670b70a1fb`，三个槽位各14项pass、required_changes为空。前两份为同配置deepseek-flash，第三份GLM-5.3-flash，两种模型家族；同一冻结科学输入hash、不同调用，不是三种模型或人类同行评审。第三位Reviewer保留执行前准备及结果阶段解释的两条future carried_limits。三评合计44,150 microUSD。

本次最终只读核对：SQLite quick_check=ok；113个模型operation的原request/raw/model/config绑定全部通过；calls均live且有job/operation；30条证据quote区间与章节hash全部吻合，3份种子及5个准入PDF hash匹配。唯一多attempt操作call-095fa79fcd286435cd7c0e83为明确ConnectError/connect/HTTP前not_sent，按冻结enabled/max_attempts3恢复，未发现unknown盲重发。核对前后research.db文件hash相同；未写研究库、未调用模型。

实际材料：3篇种子+2篇补充论文、16/279章完成模型提取、30条accepted_with_limits证据。最终8条claims引用10条证据，来自4篇论文；其中SAS/MAS等token预算论文来自较早查询并被引用，不在当前40条查询集合内。实际仅1个候选、2个Idea版本，并非两条独立候选充分比较；流程经历多次工程修复和授权策略调整。

**最终核对发现，不能遗漏：**第8组处置理由写“未读正文”，但其中query job-c4894da459f143a2a047e67c875aef21返回的 `sh-393963bedeeab597289b`（What Drives LLM Self-Reflection?…，paper-live-2026645b26e3）已提取3章、形成6条准入证据。该论文未被Proposal引用，但“未读正文”的统述与真实准入记录不一致。原报告/Review/R1资格未修改；最终核对状态为completed_with_reporting_finding。结构40/40通过不保证自然语言处置陈述全都准确。

正式导出位于原运行根目录：
- `proposal-current.md` / `proposal-current.json`：当前R1精确版本正文、绑定及引用定位，未改写科学内容；不是旧磁盘proposal.md。
- `validation-report.md`：实际链条、三评、未完成事项、报告表述问题、费用和核对边界。
- `reviews-original.md` / `reviews-original.json`：三份原意见、证据和future限制；不包含隐藏推理。
- `review-materials.json`：三评共同使用的冻结输入。
- `research-conclusion.json`：原已提交终态报告及分组处置原记录。
- `final-state.json` / `export-manifest.json`：可核验终态、原回执证明及全部导出hash。

旧validation-report.md与final-state.json已按原hash保存在export-history/，没有丢弃旧记录。run-manifest.json仅追加final_export索引，旧launch/失败保留。

累计费用以当前工作区R2为准：topic结算3,675,508/可用16,081,070；当前execution结算2,916,082/可用9,083,918 microUSD，两层不能相加；hold/unknown均0。113个operation/114个attempt。Policy selection50次、3,174,756 microUSD，占86.4%；已含开发中的失败与恢复成本。旧其他工作区费用/责任未重审，不加到这里。最后X72仅新增30,078 microUSD。

后续仍待明确模型集、每格情景数、提示词、聚合规则、预注册、基准可行性、dry-run与操纵检查。原报告open_questions/unresolved/r5_todos为空不代表这些工作已完成。没有自动创建R5或新run；本次未提交/push。


## 2026-10-25 X72维护：阅读状态事实勘误与R5只读预检

本次按用户确认方案只修复阅读状态表达，真实run保持completed/proposal_reviewed；没有模型调用、研究库写入、预算增加或R5启用。第8组论文 `paper-live-2026645b26e3` 已提取摘要、4.2和5.1三节，6条证据均admitted/accepted_with_limits。最终Proposal `rv-c8c642bec9ea7390462c163a29e6328755db7379af4749857a681d9566c9de58` 的显式payload引用不含这6条；确切创建job对应 `call-b512b9b78f06ef6829ae2205` 的原作者packet也不含它们。Policy最终 `call-09e78c97cbfc99750740c4b9` 已看到source processed/evidence_count=6及全部6条证据，因此不能归因为完全分页不可见；也不能推断作者看过后主动排除。未采用的科学理由仍不明。

通用修复复用原source_state、准入映射、版本payload及创建job原请求，新增 `source-reading/v1` 只读投影：目录样例只指展示形式；实际提取、准入、原作者输入和显式引用分别计数。分组先统计全体来源，至多展示6个已处理来源且有真实inspect入口。缺记录或作者packet冲突标unknown；继承evidence_json不等于显式引用。deferred表示留待后续处理，不是未读/未准入/无关判定。没有新审计、Gate或处置理由生成。

原回执复验曾发现直接修改组标签会改变旧Offer身份，因此标签按reading_projection区分：新快照用metadata samples，旧冻结快照保留metadata only。修复后真实已提交报告的40/40处置重新只读验证通过，completed=true；没有把旧输入补成新投影，也没有改写旧报告。

已在原运行根目录的validation-report.md第10节、final-state.json.factual_errata及export-manifest.json追加事实勘误，原报告/结论/三评/费用与原源码绑定保持不变。旧3份导出按原SHA保存在export-history；此处的追加记录不是新的Policy科学判断。真实数据库前后SHA-256均 `ba277290c2a2a3718d154c3ba268d1128216f72bebeda9c8305ee82869c8f1bf`。

当前预算仍为topic结算3,675,508/可用16,081,070，execution结算2,916,082/可用9,083,918 microUSD；113个operation/114个attempt，hold/unknown为0，两层不相加。Idea1/1、Method1/1、Proposal3/3均eligible，未变更评审资格。

R5只读预检清单已写入原 `r5-verification-2026-10-22.md` §9：现有Plan/R1/资源/执行服务可复用；Policy typed Offer、Plan作者→Review及Plan-only授权尚未接通，不能为通过检查直接扩大到writing_ready。当前库没有experiment_*表，resource_grants=0，mandate仍只允许Idea/Method/Proposal。Docker客户端29.8.0存在但实际Linux引擎不可达；未启动、下载或运行。下一阶段先明确Plan-only接口与评审策略，再经授权生成/评审Plan，不恢复本次已经完成的run。

本轮定向验收的最终结果见 `current-capabilities-v1.json#source_reading_validation`。保留原live源码指纹，新修复源码另记；不沿用旧R5验收证明当前能执行实验。未提交或push。

最终定向验收45 passed / 102.00s，含10项阅读状态测试和1条固定外部响应的SQLite/PolicyLoop分组收尾闭环。新修复source SHA-256为 `df971c6c4c601d237ff05363f9a09b3eb11abf61ed715e186a566a1b5cb002b8`（237文件），与原live的236文件指纹分别保存。最终组覆盖此前定向组，不累加报告为更多独立测试。

文档/登记检查：本次reading_state_fix条目schema与证据单独验证通过，相关文件diff --check通过。全局Registry校验仍被既有P333-X42的implementation.maintenance字段阻断（与HEAD相同）；X72既有live_validation状态名也不属于Registry枚举。本轮保留这些旧记录，没有把全局登记校验报告为通过。


## 2026-10-25 X73后续边界：Plan-only离线接线

原Topic→Proposal run及Proposal/三评/费用未修改，数据库与8份导出hash仍与最终勘误时一致。后续Plan-only代码已通过82项定向离线验收，但没有在本库应用新mandate、Review selector或创建run。真实预览见tmp/user/x73-plan-only-preview，正式后续应创建新execution，不能resume本已完成run。授权仅到Plan写作/单人独立Review/计划报告，无自动仲裁，无实现或实验权限；详细接口和验收见既有r5-verification-2026-10-22.md §10及plan_only_validation。余额仍topic $16.081070、原execution $9.083918，不相加；本轮无实际调用或费用。


## 2026-10-25 X74边界说明

原Topic→Proposal完成记录及导出保留。后续X73 Plan作者已付响应尚未提交Plan，因旧执行绑定校验而等待；X74完成离线设计/执行绑定分离与Plan纠正接线，并准备原raw零费用解释预览，但未对真实库应用。后续只可在明确授权后按原operation恢复，同一Plan-only执行继续独立Review；不能重买原决定或作者。详见既有R5交接§12、plan_design_recovery_validation及tmp/user/x74-plan-recovery。


## 2026-10-25 后续Plan-only已正式完成并导出

原Topic→Proposal完成记录、原报告及8份导出不变。后续同工作区的Plan-only run已于19:07:37完成plan_reviewed：Plan v3精确版本rv-1d748d5d6f6b8459909cf19e61297992a37c21609be6684a1aa445cbf6ae0b50、最终单评1/1有效，R1 eligible，但执行前义务仍partial/open，无实现/实验授权或经验验证。3版各单评一次，不是最终Plan三评；旧partial意见保留。

Plan原文、三版评审、冻结Review材料、正式报告与验证索引以运行根目录plan-*文件导出，详见r5-verification-2026-10-22.md §16和plan_only_final机器证据。课题累计$3.933233（Plan阶段$0.257725已包含），可用$15.823345；Plan execution可用$8.826193，hold/unknown0。监测已删除，不自动推进下一阶段。本次最终核对无模型调用、无研究库写入、无commit/push。
