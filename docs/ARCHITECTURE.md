# 架构与制品契约

本文描述运行机制及已批准的契约；功能状态与验收绑定见 Feature Registry，研究顺序见 [长期计划](plan.md)，具体命令见 [操作说明](OPERATIONS.md)。P24-X18/P24-X19 已完成离线工程验收，证据见 [恢复验收](../evaluation/manifests/p24-x18-x19-recovery-acceptance-v1.json)。真实推进的阶段与预算见长期计划；离线验收不代表真实研究阶段完成。历史运行由其冻结源码和契约解释。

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

## 检索与上下文

本地 SQLite 索引保存切块、FTS5、关系映射和向量缓存，按 changed_keys 增量更新。向量按编码器身份、维数和文本 hash 复用；相同 StateRef 不重复读取正文。历史检索使用临时索引，显式重建原子替换当前索引。完整审计及部分元数据扫描仍随历史增长。

研究聊天的 context capsule v4 固定实际 messages、角色、StateRef、ObjectRef、字段、片段位置与文本 hash，以及选中/省略内容；审计和响应复用不依赖检索索引。必需正文、限定和反证不能因预算不足被静默省略。

输入上界为 min(request_input_token_bound, model_context_window - output_reserve - safety_margin)，包含 system 和封装；目前采用保守 UTF-8 字节估计而非真实 tokenizer。context_batch_target 是可变列表目标，不是完整请求上限，且不超过输入预算的四分之一。

context-manager/v3 在原 context_plans/schema v3 内优先拆分支持的结构化列表，再续批或修正。批次绑定原目标、来源、父操作、实现和完整工作项；单项只超批次目标可执行，完整请求超硬上限则阻塞。原子、声明、原子评审和关系评审的全部成功批次由原 Skill 统一归约，并与科学提交一同消费；缺项、重复、错源和额度错误不能释放父任务。

服务商明确截断后使用有界完整重生成，不拼接半截 JSON：单项原操作最多三次 context.output_compact，拆分子项使用 context.list_compact。原响应与费用保留，非法输出修正必须保留已接受条目和反馈；它们过大时明确阻塞。

摘要只作用于允许的长描述字段，保护字段保持原文。摘要按句/段边界切分，生成和独立覆盖检查同时受预算限制；连续三次拒绝可选择 retain_source 保留原文。跨操作复用要求来源 hash、位置、额度、实现和模型配置一致且原摘要已获独立通过。摘要检查不是任意语义完整性的证明；假设、方法和设计须整体综合、整体联合评审，跨批冲突不能靠局部通过消除。

Policy 只选择提示中所选 Skill 的 material_id。完整 fixed view 在 prepared 事务写入 policy_catalogues；模型仅见目录 ID 和必要说明，atom.focus 额外显示不可当作 ID 的 compatibility_group。超限目录分页，选择只核对当页，所有导航响应最终原子消费。非法 ID 不自动映射内部 gap/parsed 引用；相同计划、材料和合法动作下三次失败进入 policy_output_stagnation。

## 设计、采集与分析

实验设计为 edara.experiment-plan/v1。Policy 显式选择 exploratory 或 complete，并绑定 scope_reason、scope_state_ref_sha256 和 Policy view hash。探索设计说明有限问题、成功标准和升级条件；完整设计覆盖变量、对照、重复/采样、分析、停止规则和执行前提。范围绑定贯穿执行卡、采集、评审与研究循环。

P24-X14 的分析计划 v2 由模型提出指标、分析单位、比较、缺失处理、结构化参数和验证输入。权威 expected 由 harness 固定参考实现生成，模型和代码 Reviewer 看不到它；known_cases 只作诊断。oracle 在 Subject 采集前核对完整定义，不能仅凭 mean 字段判断支持。目前固定 registry 为 mean-judgment-v1；未支持的科学计划保存为能力缺口，不能为了适配 oracle 改成均值演示。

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

模型输出错误按操作、实现与规范化输入版本计数，连续三次后停止同一操作；服务商截断进入上下文管理，存储/程序错误不伪装成模型纠错。工程异常在可提交时保存 engineering_failure 与诊断；状态已不可写时不声称暂停成功。科学拒绝通过补证、研究或方法修订处理。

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
