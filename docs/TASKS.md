# E-DARA 任务清单

## candidate-comparison/v2 修复（2026-11-12）

- [x] 澄清禁止执行与未来方法范围；显式 literature-only 约束继续保留。
- [x] 两候选先比较，双重复才第三候选；有据重复与未知状态分开。
- [x] 复用原独立 Review、有界修订、候选选择和 Plan 研究树；补齐真实输出契约与不可变比较回执。
- [x] 完成绑定源码的定向和相邻离线验收，登记结果。
- [ ] 另行冻结新真实 run，取得付费启动授权；不恢复 r1–r18。

源码 `9060c2860b`，见 [X160 离线验收](../evaluation/manifests/candidate-comparison-v2-20261112.json)。最终契约等定向回归 166 项通过，9 个闭环场景分轮通过，其中 7 个到达独立 Review 合格 Plan、2 个明确科研终止。相邻回归为 414 通过、3 失败，另有 14 项未完成；3 个失败已在起始 HEAD `c9d4dc571c` 复现，未声称在 `main` 复现。全 Feature Registry 校验仍受既有历史 ID 错误阻断，X160 的结构、基线、引用与结果单独核验。

## X151：目标传播与原生首步离线验收（2026-11-05）

- [x] 新轮次显式目标贯穿 preview/start/回执/树/执行；共享初始化及 fresh-derived 开题沿用原目标，拒绝重定向既有轮次。
- [x] 首步前错误保存消息和代码，Batch 可见；无 Policy 行时按原执行导出部分成果。
- [x] 两个目标的单题、双题、混合目标首步与一题失败另一题继续已通过第一组定向验证。
- [x] 原生重新开题、直接 Policy 入口、既有预算/控制/完整 Plan 相邻回归及默认导出边界通过；104 项不同用例分轮验证。
- [ ] 完成后讨论下一轮新身份；不自动启动付费或恢复封存身份。

修复源码 `f774815982`，见 [X151 离线验收](../evaluation/manifests/round-goal-entry-fix-20261105.json)。仅离线验收，未启动下一轮真实运行。

## 完整 Plan 四题真实试跑（2026-11-05，已收尾）

- [x] 用户确认后启动新四题；源码、材料、模型、指导和预算冻结，旧 run 不恢复。
- [x] 四题开题完成；共同轮次目标错配使首个 Policy 步骤前失败，0/4 完整或合格 Plan，全部封存。
- [x] 记录 9 次 HTTP、$0.033760、占款零；只读根因核对和单题无网络复现完成，历史失败保留。
- [x] 复盘明确当前没有阶段 Review 或科研修订，暂不能提炼新的 rubrics/作者指导规则。
- [x] 修复已获授权，由上方 X151 通用工程阶段接续；本历史批次保持封存。
- [ ] 修复验收后再确定新冻结身份；本批不恢复、不补跑。

证据：[脱敏收尾摘要](../evaluation/manifests/aiib-plan-delivery-r2-closeout-20261105.json)。

## 每题累计上限与四题准备（X150，2026-11-05）

- [x] 按用户选择取消阶段/收尾预留，保留原 R2 硬预算和实际占款。
- [x] 完成大上下文 $7 配置、收尾作者和费用/unknown 边界的离线验证；相邻预算/恢复/批次 112 项通过。
- [x] 四题 20 篇材料、12 个模型角色和原指导逐项核对；原冻结配置的两个目标均通过无网络首次请求检查。原阻塞冻结保留，10541 按用户决定暂缓。
- [x] 已获本批付费启动确认并完成收尾；结果见上节。旧 run 继续封存。

证据：[X150 离线验收](../evaluation/manifests/plan-budget-cap-20261105.json)。修复源码 `a98337d368`；132 项当前断言分批验证，初次夹具错误和修正后的结果分别保留。

## 通用恢复与交付（2026-11-05）

- [x] X147：分支作废与未发送 FIFO 释放；筛选原输入；来源/字段纠错；准备阶段论文身份核对。
- [x] X148：独立完整交付目标、原账本预算（收尾预留由 X150 取代）、草稿依赖、原用户问题续接及账户影响范围。
- [x] X149：不可变 Policy v6 / rubrics v7 校准及集成回归；初次 6 项失败均有归因及通过的定向补验。
- [ ] 单独讨论新 run 冻结配置与真实验收；当前没有付费或旧 run 恢复授权。

证据：[X147—X149 离线验收](../evaluation/manifests/plan-recovery-delivery-calibration-20261105.json)。不把完整交付、科学资格和真实模型效果合并成一个通过状态。

## 修复后 AIIB 五题复跑（2026-11-05，已收尾）

- [x] 冻结 `17f9c30454`，复用上一批模型、指导、题目和公开输入字节，新批身份与独立数据库。
- [x] 21 项启动前绑定核对通过；运行中未改源码/指导、未恢复旧身份。
- [x] 五题全部完成或按规则封存；0/5 合格 Plan，严格五题目标未通过。
- [x] 逐题原文、失败、评审和费用导出；400 次 HTTP、$5.438504、占款零。
- [x] 最终只读核对 77/78 通过，保留 MMLU/MMCU 文献身份错配失败；报告链接检查通过。
- [x] motivation 修订路径真实触发；其余指定恢复路径未触发/未获证明，不计作已覆盖。
- [x] 复盘修复范围已由上方 X147—X149 接续；本历史批次不恢复，新运行尚未授权。

证据见 [脱敏收尾摘要](../evaluation/manifests/aiib-recovery-rerun-closeout-20261105.json)；所有封存题禁止续跑。

## X146：公开来源有界重试（2026-11-05）

- [x] 复现 3 项失败并只读检查临时库，确认正常重试被任务隔离屏蔽。
- [x] 复用原生回执与已结束分支证明修复投影；原 3 项测试不改断言通过。
- [x] 补充 8 项重试权限和状态只读性测试；公开来源测试共 15 项通过。
- [x] 相邻回归完成：保留 152 通过／5 旧测试失败记录；修正测试后的相关 19 项通过，15 个完整流程场景通过。
- [x] 修复与 [验收记录](../evaluation/manifests/public-source-recovery-20261105.json) 分步提交并同步；无付费运行或封存 run 恢复。

## X145：通用工程恢复（2026-11-05）

- [x] 对照封存证据、当前源码与旧恢复能力，登记三个工作包及硬边界。
- [x] 固定响应复现正常等待误判、观察器快照竞争、修订依赖和诊断丢失。
- [x] 完成三个通用修复与离线回归；3 项公开下载恢复失败在未改基线复现，保留单独证据，不宣称全库回归通过。
- [x] 修复后讨论并获准以新身份复跑；结果见顶部，不续跑旧题。

## X144：AIIB 统一版本开发批次（2026-11-05）

- [x] 核对原生 bootstrap、Policy、R2、BatchService、来源边界和 delivery；避免复用旧 P2/P3 流程。
- [x] 官方五题元数据及 25 篇 inspiration PDF 固定来源、版本和哈希。
- [x] 接入公开输入准备、独占启动、逐题封存及完整成果导出。
- [x] 新适配最终 8 项通过；相邻组合 72 通过／1 失败，失败在原 b877 基线独立复现；记录边界后冻结源码和配置。
- [x] 在已授权 $35 生成上限内运行五题，持续记录且不修复失败题；5/5 封存、0/5 合格 Plan。
- [x] 交付五题成果、费用、工程错误及科研机制复盘；71 项最终只读边界/会计核对通过，结算 $2.340282、占款零。
- [x] 复盘后确定三项工程工作包，后续修复见 X145；封存题禁止续跑。证据摘要见 `evaluation/manifests/aiib-development-closeout-20261105.json`。


## 历史收尾与后续判定（2026-11-04）

本节保留当时状态；当前以顶部新批收尾和 [CONTEXT](CONTEXT.md) 为准，下方勾选项与通过数属于历史阶段。

- [x] 复核第二轮六题逐题诊断、终态、人工干预、分段源码和预算；保留 2／6 原生合格 Plan 及其中的科学漏检。
- [x] 保留已合入的重开、回执消费、陈旧稿、章节引用和免费恢复修复；不重新实现另一套调度。
- [x] X142 增加精确种子标题、所需祖先责任上下文，以及显式候选 Policy v5 / rubrics v6 / 作者指导；保持旧请求和 Gate。
- [x] 执行 DeepSeek/GLM 固定单步校准，保留全部实际调用、缺失及夹具问题；科学判断、原生结构有效性和判例质量分别报告。
- [x] 校准入口显式禁用网络自动恢复，增加总时限与单次传输离线验证；保留首次校准的两个 unknown，占款未核清前不恢复该调用。
- [x] 修正校准入口与完整判例，完成 48 个固定请求、每请求一次传输；保留缺失、原生无效与全部费用，生产指导未改。16 项离线检查及终态只读核验通过。
- [x] X143 补齐只读成果交付，保留未完成草稿、精确依赖、证据、Review、运行状态及费用；导出失败不掩盖原结果。
- [x] 复用已有纠错与任务隔离；仅补 Plan 字段含义指导和旧请求重放衔接，不新增 Policy/rubrics Gate。
- [ ] 来源条件、继承义务时限和多轮修订质量作为后续真实观察项目，当前不继续堆叠规则或付费校准。
- [x] 整理系统流程、五个设计特点和历史第 1／2 题案例，分别说明流程完成、科学正确性和人工干预边界。
- [x] 选定并离线冻结下一批共同配置：Policy v5 / scope v2 / rubrics v6 / Plan 字段指导，沿用 DeepSeek 与 AutoDL GLM 高思考。
- [ ] 绑定旧题回归与新开发题的准确清单、材料和逐题来源边界；在获准启动后核对费用/渠道并开展使用验收。当前不启动付费运行，benchmark 选择暂缓。
- [ ] 依据后续真实使用证据决定是否整体采用候选指导；本次配置选择不证明其收益。
- [ ] 为背景、支撑和反证建立有证据支持的补检职责与依赖失效方案；先做影响分析，不默认扩大检索或重评范围。
- [ ] 测量独立证据任务的串行等待与费用，再决定有界并行；不与科学边界修复混成一次未经验证的改动。
- [ ] 若增加计算核验，先明确授权与真实计算回执接口；不能将计算动作偷渡进 Plan-only 运行。

现有测试目录生成器仍有 5 条指向已退休文件的历史引用，基线已存在；后续单独维护历史索引，不删除旧验收。Feature Registry 的当前校验通过。

本次离线检查、源码绑定和同步结果记录在现有能力索引；不增加重复的 plan/status 文档，不删除仍用于重放的旧提示和规则。

- [x] 本地语法恢复衔接原字段纠错与正式消费者；561 项最终回归通过，历史副本保留原判断和付费历史，未重做 Core Review，发布一次后回到 Policy。参见 `evaluation/manifests/syntax-field-recovery-20261031.json`。

- [x] 来源审核有效否决直接进入科学修订，保留旧解释回执；210 项回归和原付费结果零调用副本重放通过，真实只读预检通过。

- [x] Core 修订处理冻结的受阻项；研究树读取任务隔离回执。591 项检查通过，包含独立 Plan Gate；历史副本新轮零调用且原记录／费用不变，真实只读预检通过。

- [x] 分组检索审核、Topic 剩余额度和 JSON 外附注恢复接通；批次失败成员沿原执行器恢复，原部分完成 outcome 和成功成员保留。
- [x] 当前真实副本原批次／付费提取零调用恢复，原历史和费用核验通过；组合故障流程达到独立 Plan Gate。
- [ ] 按原授权继续真实运行至独立 plan_reviewed；不得执行实验。

- [x] 同题多缺口约束收敛：来源、Core 和冻结审核材料保持完整说明；相关检查、独立 Plan Gate 及真实副本零调用恢复通过。

- [x] X130 修订清单的理由措辞不再阻断兼容评估复用；116 项检查和真实材料只读预检通过。

- [x] X130 后续修复空枚举纠错要求不可能取值的问题；477 项检查及真实库副本原结果恢复通过，科学判断和失败费用保留。

- [x] X127 后续修复客户端 PDF 重定向循环，复用既有来源级有界重试；90 项定向检查、完整独立 Plan Gate 和真实库副本原选择复用通过。

## 2026-10-31：X130 主链收敛

- [x] 统一查询额度与冻结字段；事务内复查和预留，旧 paid selection 保留原纠错计数。
- [x] 注册主链角色接通结构恢复，保留有效科学判断、部分补项、失败和费用。
- [x] 原命令账记录任务故障，批次隔离与重放、原消费者恢复和双回合上限接通。
- [x] gap 核验完整轨迹；Idea 前 CoreSet 修订、独立审核、激活和兼容评估复用接通。
- [x] 完成最终定向回归、历史副本核验、Feature Registry 验收。
- [x] 通过真实只读预检，回执恢复至 revision 6 后接续同一 execution 到 running/revision 7；五分钟只读监测启动。
- [ ] 持续核对真实推进，遇错作通用修复并离线验证后接续，止于实验前；历史和 Topic 20 美元额度不重置。
- [x] 识别普通问题评估与 Core Gate 的阶段错位，统一菜单及执行约束；真实第 23 步副本零新增调用转向重新观察，已付评估升级恢复测试通过。
- [x] 历史初始查询不足时有界补足；菜单到预留、独立评估及 Plan Gate 全链验证通过。耗尽修订按实际已审核轮次核验，不按一轮搜索对应一次评估猜测。
## 2026-10-29：通用主链稳定化与 fresh 验收（X114）

- [x] X75待处理来源先预选未决调用祖先，保留原精确归属校验；39项定向通过，真实只读结果一致、SQL 172→4。X54空占位恢复已由正常resume完成原17项响应消费及后续关系Critic，恢复调用0。

- [x] 真实Core原评估通过普通resume发布，原调用/费用保持，第37步正常stale，第38步转向未完成核心。X54新增严格结构证明的空占位重复集合恢复，148项检查通过；完整来源resume验证见empty_duplicate_members_20261030。
- [x] Core待消费检查和实际消费统一验证：正常动作自动追加已验证的本地解释回执；保留成功correction的优先权、原失败和费用。四类判词的正常消费及既有pending/独立Gate回归67项通过，完整resume场景另留证据core_saved_local_consumption_20261030。
- [x] X54/X105复用R2解释投影保留核心评估额外理由，当前及版本绑定上下文均可见；原判词、引用、失败、费用和全核心Gate保持。定向用例含四类判词、未知操作字段及缺少正式科学字段；阶段证据core_review_annotations_20261030。
- [x] 当前代码与只读真实库确认两处缺陷，先登记 X114；原 AGENTS.md 修改保留。
- [x] 两处通用回归用例在修复前失败：审核后端点未收口、已解析来源未发布命中绑定。
- [x] 统一端点投影、三条来源发布路径，拒绝/未知/中断/恢复定向验收通过；相关回归198通过/1 fixture失败，修正后该1项通过。
- [x] 固定模型与网络边界下，含拒绝项的 fresh 全链到 plan_reviewed（176.98秒），终态重放新增调用0；全部失败与补验分别保留。
- [x] 修复提交 cbe0cca 已推送；源码7d0a0300启动原 Topic 新轮 round-521550，bootstrap及8条检索完成，Policy exec-d6b9 在第二次决定因引用契约阻塞waiting；旧轮仍paused/revision7。
- [x] 登记X115，通用复现整理材料的problem_refs登记缺失及保存schema恢复；原响应和费用保留，真实原请求只读恢复校验通过。
- [x] X115定向回归143项通过；首次36通过/1错误文本断言失败，调整为验证同一operation_identity_conflict后补验通过。
- [x] X115提交09cc9f9并推送后，恢复同一新轮；引用纠正仅1次，原Policy与检索均未重买。
- [x] 新来源选择草案12核心+4辅助；独立审核原响应完整，但内层ReviewPacket ID回显被外层metadata契约阻塞。执行通过正常pause停稳，无在途；登记X54维护并完成零调用只读解释校验，4条findings和正文hash保持。
- [x] 本地解释130项回归及正/负判词2项补验通过，提交72007ab已推送；正式恢复和正常消费完成，source Review accepted，零新增费用，12篇核心来源进入处理。
- [x] 前3篇处理完成，第4篇关联草案的纠正槽在发送前触发execution_parent_conflict；通用复现确认作用域重绑错误，X60维护复用reference_existing，原任务和费用保留。
- [x] 纠正槽88项及来源关联23项回归通过，提交70b681d已推送；真实恢复仅新增1次纠正691 microUSD，原4个提取/关联操作未变，后续另一来源自动纠正也正常完成。
- [x] 当前81bb48bf源码完整离线fresh流程再次通过（177.73秒），到plan_reviewed且无实现/实验派发；新证据独立保存。
- [x] 真实初始来源12/12已处理、技术等待0，12命中精确绑定；55证据中53获准、2拒绝。新轮费用331521 microUSD，Policy17次/192417，提取与关联48次/11708；CoreSet尚待形成与独立审核。
- [x] 新CoreDraft提出15核心，独立Review在分组准确章节覆盖处阻塞；正常暂停revision5、在途0，Topic已结算3789974 microUSD、历史占用771860。先登记X116，共用逐atom/criterion投影；两项通用复现在修复前失败。
- [x] X116共117个不同受影响用例通过；初次114通过/2 fixture预期失败（外来ID已被wire schema提前拒绝），修正断言后6项补验通过。只读真实预览派生14缺项（13核心、1背景），调用0，预算上界173535 microUSD，实际token容量未核实。
- [x] X116提交d5d8667已推送；真实单child补审14项accepted、26205 microUSD，原5 findings/raw/失败/费用逐项保持；同轮恢复revision6，正式CoreSet消费待完成。
- [x] 当前0434d0dd源码完整离线fresh再次到plan_reviewed（178.53秒），终态重放调用0、实现/实验派发0。
- [x] 正常CoreReview消费原call-d44b，原5+补14共19 findings accepted，正式冻结15核心；没有重买整份审核。
- [x] 首个核心补证在DOI HTML处needs_resources，无在途或新增unknown；其余来源处理保留。X117先登记，通用复现原下载器失败；首次51通过/1集成失败揭示旧来源等待仍需新能力的有界恢复资格。
- [x] X117补齐有界旧HTML恢复后88项通过，包含原Policy/Runtime/Dispatcher恢复、已付查询/筛选复用、再次失败不重试及访问挑战保持；只读真实预览retry_ready，保护88个原模型操作。
- [x] X117提交bbbd803后正常恢复，原DOI声明PDF已完整下载；原失败与88个既有模型操作保持，当前源码离线全流程179.15秒通过。
- [x] X118先登记后统一来源作者契约：共享候选schema及原R2有界纠错；42项定向、83项回归通过。
- [x] X118共178项受影响用例及完整离线fresh链通过（178.70秒）；旧v1草稿自动纠错一次，暂停恢复不重买原调用，独立Gate后plan_reviewed。前次schema关键字、测试适配器和旧dispatch次数断言失败分别保留。
- [x] X118提交c571b43后真实resume；原任务被全局证据比较误判stale，另一筛选返回同值重复JSON字段。新费用508 microUSD，暂停revision11，无新增unknown。
- [x] X119任务依赖恢复和X54同值JSON解释先登记；155项定向与117项相关回归通过，完整fresh链178.70秒通过，包含旧stale自动重检和零付费本地JSON恢复。
- [x] fe9e654推送后正常resume，原stale任务自动重检；关系草稿仅纠正1次/2970 microUSD，14项独立关系审核完成。筛选同值JSON零付费解释后，检测到一处外来来源ID；暂停revision13，原记录保持。
- [x] X118维护先登记；8个通用来源筛选/选择复现修复前失败，修复后159项相关用例通过。原第一轮1个旧schema fixture断言失败及两次测试路径错误独立保留。
- [x] 来源草稿完整离线链通过：两次原槽纠正、暂停/stale自动重检后到plan_reviewed；前次fixture调用ID遮蔽导致的停滞及中断保留。定向来源/读取63项通过，与159项及全链去重共192项。
- [x] X75准确任务树查询使真实只读source_pending从11.82秒降至5.77秒，结果完全一致、数据库写入0；同样取样的完整观察从31.16秒降至25.29秒。
- [x] 5c1fd34推送后正常resume到revision14，原筛选仅纠正1次/860 microUSD，435个先前attempt与原raw/失败保持。两条保存补证收尾；首核心仍待独立探索评估。
- [x] 发现独立核心评估Offer缺少public目标，暂停revision15，无在途；X105维护先登记，通用复现修复前失败。
- [x] 核心目标展示82项受影响检查通过，真实原Policy包精确重放；新评估显示e24→准确核心，模型调用与数据库写入均0。
- [x] 正常resume已消费原付费选择及独立评估；首次正式探索结果为gap，后续修复与核验分别留证。
- [x] X105阶段提示补齐现有独立评估反馈循环；72项受影响用例通过，真实第26/27步原付费包只读重放一致，检索状态本来正确。仅提示更新，模型后续选择和科学结果待真实验证。
- [x] 第28步已选择独立核心评估，但此前目标展示接线遗漏最终类型校验；完整validator通用复现先失败，精确绑定修复后59项及完整fresh链（169.79秒）通过，错核心/错类型仍拒绝。真实原选择只读重放合法、零新增调用；待正常resume正式消费。
- [x] 原Policy选择已正常零调用消费，原48,465 microUSD响应/attempt保持；首次独立探索意见为gap，但重复Review ID抄写约束阻塞，暂停revision21、无在途。
- [x] X105维护改用既有准确事实→Review绑定，119项及完整fresh链169.79秒通过；原科学意见/显式引用不改，原失败保留，缺失/错误/非独立/拒绝/歧义审核仍拒绝。真实13条事实、4个漏抄ID已只读核验，零模型/库写，待正式消费。
- [x] X75纯构包入口接入原scoped_read；实际packet逐字段相同、29.77→7.29秒，58项读取/失效/核心边界检查通过。完整fresh链是加入该纯读取作用域前的独立源码证据，未把它改记成当前源码全量。
- [x] 首个核心检查点已保存：1/15 reviewed、1 gap，原意见/响应/失败/attempt/费用保持；本轮844740 microUSD、Policy494508，187调用无相同模型输入重复组、无多attempt操作。核对时下一Policy调用在途，临时占用独立记录。
- [x] X46未发出决策的冻结观察在恢复前比较当前科学快照；复现先1失败/1通过，修复后37项及完整fresh链168.27秒通过。真实第29步过期选择48490 microUSD保留，重复购买已纳入费用核算；第二枚核心原评估已返回sufficient，待正常消费。
- [x] 1946c76推送后正常恢复：第二枚核心sufficient正式发布，原call/operation/attempt逐项不变，恢复模型调用0。
- [x] 第三枚原意见needs_more附带问题说明，字段互斥导致阻塞；X105先登记后删除冗余限制。5项新复现先失败，126项相关检查和完整fresh链168.70秒通过；needs_more/technical_wait仍不合格、未变材料不重买评估。真实原包及全部意见只读重放一致，待正常发布。
- [x] fc4fa08推送后原needs_more正常发布，原意见/失败/attempt/费用保持、恢复0调用；系统自行追加补证，复用同轮来源，新增8事实和12独立关系审核，独立性未确立仍明确保留。
- [x] 新观察补清合格gap/sufficient的阶段含义与全核心覆盖优先级；61项定向检查通过，原第32/33步付费包精确重放。菜单、控制器及科学Gate不改；真实后续选择待观察。
- [x] 第34步更新后的独立gap正常发布，当前2/15合格；第35步仍选择已合格gap，真实行为证明提示不足。新观察暂时从补证目录移除当前合格核心，保留历史和旧付费恢复；3项复现先失败，75项相关检查及完整fresh链168.79秒通过。首次测试路径错误未运行用例，记录保留。真实新菜单13核心可补证、两合格核心排除，原付费包仍精确重放。
- [ ] 继续其余核心与Idea→Method→Proposal→ExperimentPlan，到首个合格plan_reviewed后停止。
- [ ] 终态合并必要审计与保存证据重放，分别记录工程验证、真实流程及科学资格。

## 2026-10-29：Git 项目检查点

- [x] 纳入现有实现、测试、文档及必要登记快照，研究导出/数据库/凭据留在本地。
- [x] 166 项定向离线检查、独立克隆的 228 条登记校验、706 文件字节一致性和 wheel 11 个命令入口验证。
- [x] 用最少 13 个归档标签保留主分支之外 17 个登记引用提交；不改写旧 Feature 验收。
- 远端状态以 Git refs 为准；当前研究继续暂停，端点修复和重启方案尚未执行。

## 2026-10-29：atomize字段兼容（X54当前维护）

- [x] 确认X54归属，保留原baseline/result/implementation/历史tests，仅追加maintenance与current-capabilities独立索引。
- [x] atomize+冻结schema限定的singular完整单元素列表解释、歧义/错类型/错schema拒绝，首次23项通过；真实只读preview ready，3 atoms/1 statement与限制保持，零模型/库写。
- [ ] 显式apply原406 microUSD响应并经正常consumer继续；旧raw/失败/费用与科学Gate保持，不重买。

## 2026-10-29：CoreSet独立Review缺项追加（P333-X113）

- [x] 先登记并保存原函数/文件；validate_core_review按同一AST算法摘要d350b6...保持，原完整Gate不减。
- [x] 专属core-review-completion/v1授权及v6 wire接入，单child、原profile/R2预算、缺项check及服务器原findings hash绑定；完整原packet一次，旧Reviewer文本不进入补充输入。
- [x] 模块13项通过、额外/hash2项补验通过；旧C2 47项通过，新执行首轮7通过/2历史断言失败，修正只把合法新增processing误计为旧史改写的断言后2项补验通过，分次结果保留。
- [x] 真实child call-c6f2145cdfcb970c17c28842仅1 attempt、46824 microUSD settled；原5 findings不变，新21 checks完成，组合accepted。报价173535与实费分开，补充token数仍unverified。
- [x] policy-resume.json与resume-progress-21.json记录同exec9b3 running/run/revision4、epoch30、源码e21b0004，账本3209981/771860/16018159 microUSD。
- [x] 正常pipeline已正式消费原5+补21组合CoreReview并accepted冻结13核心/3 coverage gaps，记录core-record-cfc640aeab51172f7ddd42225780c307；原单份Review未被重写为完整。
- [ ] 逐一完成13个核心探索及独立评估；resume-progress-22时13 required/0 reviewed、usable_for_idea=false，首个核心4条目标绑定查询运行中，不将进行中等待记为全局故障，尚非Plan完成。

证据根new-round/core-review-completion：module-verification.json、execution-verification.json、original-capacity-evidence.json与actual-completion-proof.json分列纯模块、执行、容量及真实调用。X113仍in_progress、commits空、result null。

## 2026-10-29：来源Review强身份引用解释（P333-X112）

- [x] 先登记并保存相关前置字节；同round原输入raw SHA、ingestion/parser provenance及arXiv页眉证明原目录唯一selected工作，selected版本未知。
- [x] 显式字段投影、处理回执与现有消费者接线完成；模块9项、补充负例3项、最终模块/集成14项通过，早期collect/fixture失败保留。
- [x] 原消费/CLI回归17项及accepted/needs_revision集成2项通过：原raw/失败/费用不变、恢复零发送、科学改动拒绝，原needs_revision仍不具资格。
- [x] 内部resolved-round bool缓存5项通过；真实只读28篇权限矩阵和原Review packet逐字节/hash保持，不增加科研权限。
- [x] 实际CLI preview ready且零发送；publication_allowed=false、scientific_qualification=not_granted、existing_processing=false。
- [x] 真实CLI apply完成，actual-apply-proof.json证明四处引用解释、原判决/历史逐行保持、原单次attempt及预算不变、新模型调用0。
- [x] 05:43:15正常pipeline消费解释并发布原来源Review accepted，record为core-record-469472140d0f67d6d41d971164063638，原call-a114仍1 attempt/0.033738美元；证据actual-source-review-publication.json。
- [ ] 继续必要来源处理、原子筛选及CoreSet独立审核；UI-approved-source-selection.json为selected12、processed5/pending7/technical_wait0、441 unselected保留，CoreSet/Plan尚未完成。

模块与真实预览证据在new-round/core-source-limit12/source-review-reference-recovery；消费者日志保留原new-round/source-review-reference-recovery/consumer-integration-result.json位置，不搬历史。缓存证据在new-round/snapshot-profile-20261029/optimization-verification.json。X112仍in_progress、commits空、result null。

## 2026-10-29：最多12篇核心来源与同轮复用（P333-X111）

- [x] 先登记X111，核对旧reading_selection/AtomFocusPortfolio及当前CoreSet，保存719个修改前文件、摘要和dirty patch；旧225条登记保留。
- [x] 来源作者/Review输入保留完整候选，输出只需选中核心及必要显式辅助/候补，Review逐核心覆盖四维；系统派生unselected并保留原判断。种子计数、同篇别名不双占位、少于12不凑满，12不截断原子。新后端16项及相关合计85项通过（10.16秒）。
- [x] 辅助未读来源不阻塞Core，已完成同轮来源/原子复用，未选原子不能进入Core；CoreSet Review和全核心Gate保持。相关75/85项分次检查及最初测试自身错误保留。
- [x] 同轮显式preview/apply与R2原子接续，保留旧配置、原retained责任和预算；15项过渡、原API相关84项及R1入口补验1项分别通过。
- [x] v1真实apply后、worker启动前发现新执行复用了旧policy_run_id；保留原通过证据与v1回执。v2派生独立Policy run，未启动queued执行通过原子stop/submit窄替换保留前驱链；28项定向补验通过（3.57秒），含进入execution_scope后旧PolicyRun/paused step保全、同key重试、原预算/retained不变、额外未知及已有工作拒绝、半交接回滚。真实替换已在run-binding-repair/actual-replacement-apply.json与post-apply-proof.json留证：该替换快照中exec-e4d153使用独立run并queued，原fc停止、旧run/steps/预算不变，当时worker尚未启动。
- [x] 工作台相关候选/核心paper/Core原子分开，独立审核前无完成比例，详情按需读取；此前9个有效节点通过；紧凑输出后新增noncore/unselected摘要与原判断详情的4项窄验通过（4.23秒）。浏览器环境/选择器失败与补验分别保留。
- [x] 初次冻结Registry valid226；新bounded-core-sources单题组合1项通过（182.57秒），1核心来源/3核心原子、独立Source Review与全核心Gate到离线首Plan，初始辅助未读，实验为0。原通过证据未因后续run绑定修复重写或重复运行。
- [x] 真实transition只读预览和初次apply、未启动替换均有回执，原预算不变；CLI继承来源策略而不复制激活标记的窄验1项通过（0.38秒）。
- [x] 主执行冻结run绑定修复后的源码b470464，final-freeze-run-binding/registry.stdout再次完整校验valid226；worker-start.json记录唯一worker启动，resume-progress-11.json核对running与有效租约。真实来源选择与科学链仍待完成。
- [x] 首个真实Policy响应已结算，但reason隐藏max2000与发布schema不一致；OfferSelection/PolicyDecision两字段统一min1无max，保留原完整输出。原Offer测试12通过、新fixture失败2项分别保留；修正后短/长reason两项零发送回放补验通过。
- [ ] 在exec-e4d153 paused/revision1下按正常控制消费原保存响应，再继续核心选源；不重复购买该调用。
- [x] source_identity结构对象按canonical digest判重、无效引用先类型检查；SourceChoice/CoreSet允许部分覆盖与同RQ剩余gap并存，scope并集/独立Review/Gate保持。相关85项通过，随后键序及漏题8项窄验通过，旧断言删除0。
- [x] 原已付12来源/3gap草稿通过本地validator；精确当前packet复用证明为零模型/零库写，原科学字段不变，未科学审核或发布。
- [x] 补齐record_output发布边界：两边同validator规范化后精确比较，原捕获→unpublished→R2接续→正式草稿/幂等的临时SQLite检查9项通过；强化精确错误码后5项科学改动拒绝补验通过。前次85/8纯消费者记录保留，不冒充已覆盖发布。
- [ ] 既有失败前驱协议已启动exec-00e6b22/policy-cd5dde3e395dd192，running/run/revision0且唯一有效租约；继续复用原call-8bee5eca2139a4710d2f837f并独立审核。原作者仍单次0.088554美元，前驱Policy另0.024174美元，原失败全部保留；最新resume-progress-14.json。
- [x] 精确复用完成partial中的原合法admitted子项，同时识别candidate_id/paper_id，并只以当前必要来源wait决定停止；13项定向通过（14.52秒）。真实只读12/12 processed、pending0，可提供12来源/33候选原子的core_draft，CoreSet未建、Idea仍blocked；原partial/rejected、3个非core等待和预算保持。
- [x] 同exec-9b3def已恢复running/run/revision2、唯一有效租约epoch28，源码9f508b；resume-progress-19.json及worker-resume.json留痕。
- [ ] 在core_selection中形成CoreDraft并独立审核CoreSet，再满足全核心探索Gate；33个候选原子及12/12来源处理完成不等于冻结核心、Idea或Plan完成。
- [ ] 首条合格plan_reviewed后合并终态审计与保存证据重放；旧paused/revision8、原费用/占用和未选材料保持。

证据根为data_root/topic-core-round-20261028/new-round/core-source-limit12；registration-baseline、backend-verification.json、activation-verification.json、ui/verification.json和pause.json分别记录原字节、分次后端/接续/UI检查及切换前停点。run-binding-repair/finding.json、source-before.zip与verification.json单列启动前发现的run绑定缺陷、修改前源码和28项窄验，不覆盖此前证据。X111仍in_progress、commits为空、result为null；工程检查不能代替真实科学完成。

## 2026-10-28：Topic核心前置与同Topic新轮次（P333-X103–X106）

- [x] 保存源码/工作树、旧线数据库一致副本及费用基线，实现前登记三个增量。
- [x] Reviewer短引用唯一解释及旧Method 6临时副本零发送恢复；不改失败和费用、不继续旧线。
- [x] 同Topic轮次预览/创建、科学隔离和原责任承接代码落盘，分层定向验收已有结果。
- [x] Topic论文筛选、CoreSet独立审核、逐核心评估及全核心Idea Gate代码落盘，防跳过分层检查已有结果。
- [x] UI核心/引用闭包分开、按需历史和轮次草稿/阅读隔离，API及Linux Chromium定向验收。
- [x] 薄runner预览/创建零发送、一次R2 Policy提交、原Topic预算和凭据预检离线验证。
- [x] 用户改为完整重跑后先登记X106、保存新基线；原始PDF-only、启动规划/Audit重做、派生身份/缓存隔离及累计责任定向验收。
- [x] fresh单题完整固定HTTP链到首plan_reviewed（170.84秒）；旧记录不改、零实验、终态重放零新调用。
- [x] fresh双Topic并行离线闭环通过，首条合格Plan即停，实验派发零；未真实跑多题。
- [x] 一次冻结完整framework回归：2419通过、7失败、1跳过；失败后定向38通过/1失败，再1通过，原证据分别保留。
- [x] X107加入前完整Registry 221条通过；新增后的完整校验另行记录。
- [x] 真实新轮次零发送预览及启动完成，新TopicContract/Audit和8条partial查询已保存。
- [ ] 同Topic新轮次重新完成必要检索、独立核心选择和逐核心探索，再到首条合格plan_reviewed。
- [ ] 合并一次终态审计与保存证据重放；重载工作台只读核对新旧轮次、旧暂停案例和性能。

机器侧证据根为data_root/topic-core-round-20261028。各增量检查不等于真实新轮次完成。下列X98–X102保留原阶段现场，继续旧科学线的步骤由本轮方案取代。

## 2026-10-29：公共PDF来源级技术等待（P333-X110）

- [x] 先登记并保存原源码；public-source-http/v1来源回执、挑战/冷却分类及原PDF全部保护，31项通过。
- [x] 来源等待局部化、其他合法来源继续、全必要读取不可执行才停；原question保留answered=false，不假称资源到位。
- [x] 同round/规范URL按终态HTTP回执累计最多3次，直接Admission/CLI/原子补证共用获取预检；挑战/无hint/legacy202不自动重试。
- [x] 合法到期重试以持久回执摘要/attempt_count绑定工作输入，不改变上传、科学caps或预算；5个主场景通过（9.35秒）。
- [x] 相关40项通过及1项旧下载job集合断言失败分别保留，更新后单项通过（1.33秒）；原collection错误及RetryAfter去重循环诊断中断记录保留。
- [x] 真实只读：原问题SHA/answered=false、85项已选/78项待处理及费用不变，12项其他来源可执行，零GET/模型/库写。
- [ ] 统一登记校验/源码冻结后恢复exec-7d19当前暂停执行，实际获取/继续读取另留回执；旧202/header离线分类不冒充真下载成功。

证据为new-round/public-source-wait/http-receipt-ready.json和pipeline/verification.json；较早下载摘要对应其当时源码，共同预检最终源码以pipeline摘要为准。旧202失败及needs_resources历史保留，不进入实验、不增加Topic预算。

## 2026-10-29：已选来源读取优先与阶段义务（P333-X109）

- [x] 核对并复用material_window、pending_refs、分页及原子义务投影，先登记后实现，保留修改前字节。
- [x] 已选未读来源/sections优先，默认窗口仍12项、accepted可见0→12；完整82项已选/79项待处理不变。新增3项及原分页6项通过，早期fixture失败保留。
- [x] 前置阶段不激活未来原子义务；当前必需读取/Core任务优先，初始/零结果/独立修订/真实源缺口保留检索。先34关联通过，窄修后16阶段测试通过。
- [x] 历史选择按原R2冻结菜单/所选Offer/observation/selection及实际query、round绑定验证；新派发门禁不变。新增7项、相关35项通过，初次fixture错误保留。
- [x] 真实只读核验33条query及5个search step仍属本轮，原partial不变，初始Topic Gate有效；处置缺口及来源待处理分别保留。
- [x] 已捕获完整结算且selected未变的原Policy选择可零发送消费；23项先通过、11项补验通过，unknown/selected变化/发布控制仍拒绝，旧fixture失败保留。
- [x] fresh单题离线闭环1项通过（168.36秒）：all_core_before_author、old_history_unchanged为true，终态plan_reviewed，重放新增调用及实现/实验均0。
- [ ] 统一登记校验与源码冻结后恢复当前真实Policy；离线终态不代表真实题已完成。

证据位于new-round/selected-source-window、core-source-handoff/phase-final-integration-ready.json和core-source-handoff/historical-decision/verification.json。修复无真实模型调用或库写入，旧响应/判断/费用不改；后续实时状态以R2为准。

## 2026-10-29：本地JSON冗余闭合符恢复（P333-X108）

- [x] 核对X59原单闭合符契约、现有解析器及R2恢复消费者；保存修改前相关源码字节后登记X108。
- [x] 复用现有解析器，以独立新规则/processor证明有界冗余closer删除的唯一最小结构；旧v1回执继续按旧算法验证，所有其他原字节和科学标量不动。
- [x] 73项定向检查通过，含真实原assessment临时副本R2零发送恢复；真实库只读preview为ready，原库未改。
- [ ] 统一登记校验/冻结后按原执行协议apply并消费assessment；新Core缺项另走C2，不混入JSON科学解释。

代码及定向验收已完成，证据为new-round/json-closer-recovery/integration-ready.json；实际原库恢复待主执行回执。exec-c58前缀执行技术暂停revision1，费用仍计入原20美元Topic额度；不改原响应/失败/费用，不因此产生科学通过。

## 2026-10-29：同轮缺项补漏与自主续跑（P333-X107）

- [x] 保存用户暂停现场；收到继续授权后沿用现有fresh轮次、原20美元Topic上限及0.771860美元责任。
- [x] Core消费精确元数据投影、原响应绑定及原任务菜单阻塞；同轮已付结果不重买。
- [x] missing-items/v1冻结、v5缺项传输、完整原候选输入、系统合并/摘要与原C2槽位；51项定向检查通过。
- [x] 仅child输出上限的core-completion-output-cap/v1冻结、derived profile/R2校验及旧回执重放；47项通过，新351候选完整wire容量预检通过，真实C2待执行。
- [x] Core进入output_pending、轮次合同判断、现有等待门禁及恢复消费；新增4项和相关14项通过，fixture失败与补验保留。
- [x] 组合验证已改成实际Policy→Dispatcher恢复发布，再推进core_draft；不再以手动record_output中间步骤作为端到端证明。相关11项通过，先前fixture失败及旧组合记录保留。
- [x] 正式恢复入口真实只读容量/报价预检通过：wire 577330字节，保守上下文含输出及余量975666低于1000000，报价上界0.771860美元；原账本未变。
- [ ] 完成X107登记完整校验并冻结本次恢复源码和配置。
- [x] 一次真实C2补齐263项，新增0.042237美元，原262项/响应/失败/费用保留。
- [x] 恢复读取性能修复55项通过，真实只读pending 1.985秒、snapshot 4.583秒，零写入；因耗CPU形成的技术暂停revision3保留。
- [x] 正常actions/Core消费者复用唯一同轮原输出，R2 continuation零发送发布路径定向验证。
- [ ] 恢复当前fresh轮正常发布初筛，形成核心集合、逐核心探索，再推进至首条合格plan_reviewed。
- [ ] 终态合并审计与零发送保存证据重放；同步工作台并核对旧paused/revision8、历史与费用。

## 2026-10-28：保留责任的工程续跑（P333-X102，历史阶段）

- [x] 保存用户新授权及修复前源码/失败证据，先登记X102
- [ ] 精确验证保留责任，复用工程successor；防止旧请求重发、未知传输放行和额度重置
- [ ] 固定响应/临时SQLite测试、零发送preflight和完整Registry校验
- [ ] 启动新修正执行，在原20美元内推进到首条合格plan_reviewed
- [ ] 核对工作台当前执行/研究树及Topic占用；旧paused8、失败、费用保留

## 2026-10-28：两层检索约束与服务器首轮（P333-X98，历史阶段）

- [x] 核对服务器、branch/HEAD及dirty/untracked；保存源码和旧暂停案例基线
- [x] 实现前登记X98；用户确定推理时计算扩展、20美元及多平台近期优先规则
- [x] Topic初始检索、关键来源原子闭包与防跳过Gate；待审草稿可返回补搜
- [x] 工作台入口/投影、按需详情及失败/未知状态同步
- [x] 定向防跳过测试、先单题后双题组合、冻结源码完整framework回归与Registry校验
- [x] 公开输入/五篇全文/解析/显式模型与检索配置冻结；不提供目标答案
- [ ] 自主运行新题并通用修复到第一条合格plan_reviewed
  已完成bootstrap、普通Topic检索、来源准入及一个原子需求的三轮补搜；X99来源合同、作者依据菜单和X100公开PDF/原轮次恢复已验证。最新Policy请求收到上下文超限HTTP400，实际费用未确认；保留0.771860美元占用并停止真实派发，累计已结算0.322488美元。尚无Idea或Plan；X101输入投影已完成53项定向补验、原8请求精确回放和先单题后双题离线闭环。原失败/费用/查询和审核全部保留。
- [x] 保存当前停止状态、费用与失败历史；工作台已重载并只读验证，旧案例不变
- [x] 用户已明确调整本笔停止边界；后续可审计恢复见X102，不进入实现实验或真实多题

## 2026-10-27：到计划独立评审的离线闭环（P333-X97）

- [x] 先登记 X97，复用已有研究树、Plan Gate、独立 Review 和批次机制
- [x] 显式 research_plan 权限及 plan_reviewed 目标，禁止实现、资源准备及实验入口
- [x] 新单 Topic 从 bootstrap 到精确合格 Plan；首次满足即停，终态重放不重复调用
- [x] 单题通过后再运行两个新 Topic 的并行 fixture；各题独立预算/owner/结果，未探索候选保留
- [x] 工作台 profile、批次和研究树展示新目标及本次/既有交付来源
- [x] 相关82项回归通过；各增量独立补验及全部失败记录保留
- [x] 新增后完整Registry 212条校验通过；服务器工作台重载后原库摘要、暂停状态、两级预算与历史入口保持一致
- [ ] 确定真实单 Topic/benchmark 条目和 API 预算，再另获授权试跑
- [ ] 后续到 preparation 的显式成果/权限交接及实验 Backend 接通，当前不实施

结果、源码绑定与失败/补验见[本轮离线证据](../evaluation/manifests/plan-review-offline-20261027.json)。

## 2026-10-27：登记一致性修复（P333-X96）

- [x] 修正X42/X43维护结构，原状态事实及历史结果保留
- [x] 明确49个旧P333实现/测试的Git归档来源，当前引用不作隐式回退
- [x] 28条dirty基线原输入复原；9条按用户授权新建当前基线，旧记录完整保留
- [x] 完整登记211条通过，校验器边界测试86项通过，原失败及补验分别保存
- [x] 当前课题保持paused/revision8，无真实模型、实验、提交或push

结果与范围见[登记修复报告](../evaluation/manifests/registry-repair-20261027.json)。下方旧章节的X42阻塞描述仅对应当时状态。

## 2026-10-27：本地收尾与服务器迁移（工程验收完成）

- [x] 用户确认服务器作为活动开发与运行位置，本地暂时保留全部副本
- [x] 只读确认个人容器身份、持久化挂载、资源可见性、SSH转发与基础工具；可见资源不等于独占配额
- [x] 收尾当前文档入口，核对X92–X95 Registry与源码绑定证据，保留原失败和补验记录
- [x] 固定HEAD/index/dirty/untracked与受保护文件摘要，核对旧worktree内容和路径绑定
- [x] 按清单分批复制代码、完整历史工作区、材料、配置记录与证据，逐文件SHA256验证
- [x] 在服务器副本检查SQLite完整性、来源/实验资产与暂停状态；不修改原库或历史身份
- [x] 独立Python3.13.5框架/PDF环境、解析资源清单、Playwright Chromium及依赖检查
- [x] Linux定向测试、冻结源码framework回归及已有论文副本解析；失败与补验分别保存
- [x] 工作台通过SSH隧道访问，核对批次/研究树/历史详情、大字段完整读取与真实库性能
- [x] SSH断开/重连、服务停止/重启、两次独立远程开发会话及一次快照恢复验证
- [x] 验收后切换活动开发位置并停止本机工作台；本地数据继续保留，不自动清理
- [ ] 实验Backend待负责人提供明确入口、认证、公钥、暂存目录、资源/计费、隔离能力和镜像/GPU支持
- [ ] 后续真实模型或Docker/GPU试跑另行确定范围和预算；当前案例继续paused/revision8，不自动入批次

安装、访问和验收步骤见[OPERATIONS远程开发与迁移](OPERATIONS.md#linux-远程开发与迁移2026-10-27工程验收完成)。完成证据见current-capabilities-v1.json#server_migration_validation；原全量18项失败、后续补验及一份旧安装包/旧测试临时目录保留本地的范围均明确记录。实验Backend和真实运行授权仍未完成。


## 2026-10-27：原子证据、DFS与批次增量

- [x] 只读核对当前run暂停、owner释放、监测停止、v9头及原费用/响应/候选
- [x] 固定X91源码、工作树差异和验收证据，保留用户修改与未跟踪文件
- [x] 新增[原子证据、DFS与批次交接](handoffs/evidence-dfs-batch-2026-10-27.md)，附新对话开场指令
- [x] P333-X92：原子驱动补证，目标、正文提取、独立关系审核与有界缺口更新；153个不同定向案例最终通过，组合144通过/3失败后相关17例补验通过
- [x] P333-X93：单Topic按优先级DFS，科学受阻回退，首条preparation_ready即停；阶段组合67 passed，保留修复和补验历史
- [x] P333-X94：跨Topic持久批次、共享账号/计算容量；双Topic实际组合闭环到准备完成，subject0、重复工作0
- [x] 工作台入口、共享资源预览、研究树与证据卡接入；同9.2MB数据实际HTTP工作台1.513→0.353秒、SQL减少92.63%，前端独立请求并行及无变化DOM保留，权威读取保持实时
- [x] P333-X95：当前任务轻首屏、完整历史分页与按需详情、超大字段显示分页；真实库只读验证和原暂停保护
- [ ] 后续单独确定真实小批的Topic、资源、各项预算和授权；当前暂停案例不默认加入

最初交接只收尾文档，随后三个增量已按授权顺序实施并独立离线验收。用户选择不同Topic并行、同Topic串行深入一条路径，不采用“所有分支先到Proposal再比较”。服务器迁移已完成，后续在远端开发，不默认启动真实小批。

## X91：当前状态与合格后交接

- [x] 当前版本/Review/阶段要求/准备任务共用读模型，旧诊断仅作历史引用
- [x] 合格Plan直接交接授权准备；科学重开绑定真实新来源
- [x] 原文要求分类、精确定义引用和评审字段差异说明
- [x] 旧消息/响应/费用回放，当前客户端与历史暂停组合的定向回归
- [x] 后续已另获授权重新加载工作台并完成X95只读检查；研究案例仍暂停
- [ ] 已搁置：恢复同一暂停run仍需另行授权；当前v9仍需Designer修订及独立Review，不作为迁移默认任务

证据与准确验收范围见R5交接§32及能力索引current_state_handoff_validation。下节保留各增量当时的交付边界。

## X77：实验自主准备与资源界面

- [x] 统一资源读模型及全局登记入口，API/计算/材料与实际验证分别呈现
- [x] 结构化缺口、“补充并继续”与用户选择修订，追加绑定不刷新费用/额度
- [x] preparation独立授权与持久Implementation工具委派，原响应/工具结果优先恢复
- [x] 公共获取、固定仓库、Python依赖、离线环境构建、SSH/GPU接口
- [x] compute原回执、有限模型slots、实际I/O校验、subject材料隔离及完整包络报价
- [x] 本地资源登记/缺口界面浏览器fixture验证
- [x] 最终组合测试、打包入口与源码绑定证据收口（结果见R5交接§18）
- [ ] 后续另行授权的真实准备运行；X77交付当时未下载真实材料、未连接SSH/GPU、未调用科研模型或执行实验。当前服务器迁移授权不等于科研准备恢复

## X76：执行准备与 Bridge 首次登记

- [x] 复用共享请求/契约/R2登记，保留显式续接、unknown、控制和预算检查
- [x] 同run原raw恢复后child正确收口，保留旧错误、原响应、attempt和费用
- [x] 38项定向检查；固定响应15槽位闭环与合成算术dry-run通过
- [x] 执行规格草案、模型清单、条件报价和未修改原库证明已保存；交接§17
- [ ] compute前置回执、subject资源隔离、条件/多模型/多轮槽位编译及实现schema消费
- [ ] 第三模型与全部subject不可变配置、明确评分标签/token匹配、实际场景与环境验证
- [ ] 冻结完整试运行报价后另获授权；当前不启动新run、不运行实验

## Plan-only真实阶段最终核对（2026-10-25）

- [x] Plan v3精确版本与Idea→Method→Proposal依赖链有效，最终单人独立Review1/1
- [x] 三版原意见保留；15pass/1执行前partial，不伪称待办已完成
- [x] 正式plan_reviewed、execution completed、owner释放、监测删除
- [x] 本阶段10份原wire/raw/profile回执及费用核验，旧Proposal8导出未变
- [x] Plan v3、三版评审原文、冻结材料、正式报告和验证索引已导出；研究库未写入

执行前模型集合/场景数量/预注册参数/dry-run/资源与实现仍待后续授权；本轮不推进实验、不调用模型、不提交/push。证据：current-capabilities-v1.json#plan_only_final。


## X75：读取性能与原校验语义

- [x] 正式暂停当前Plan-only run，保存已发在途响应/费用，worker释放并停止监测
- [x] 消除引用目录对整包证据的重复遍历，保持短引用及绑定完全一致
- [x] 单次读取共享快照、按绑定复用历史证明；事务/写入/回滚/连接变化不复用旧结果
- [x] R3窗口共享原记录；检索验收不再加载无关writer的大正文
- [x] 52与101两组定向测试通过，同库性能与输出逐字节对比通过

历史性能任务边界：当时保持paused。随后经明确授权续跑并完成；见本页最终核对，离线性能证据仍单独保留。


## X74：Plan设计/执行边界与原回执恢复

- [x] 设计schema与本地model提示词要求一致，精确任务绑定共用schema
- [x] 执行profile与调用硬上限由独立配置绑定，缺项/冲突/预算不足在副作用前阻断
- [x] 新Plan作者接入原两次有界纠正，旧v1无追补权限
- [x] 已付原响应显式零费用解释、原消费者续接和独立Review的离线闭环
- [x] 35项新增定向测试与model节点闭环、原回执只读恢复预览收口（plan_design_recovery_validation）；实验Bridge旧登记问题保留

历史修复交付时曾保持waiting；后续原回执恢复与真实完成见本页最终核对，原边界证据保留。


## X73：Plan-only 接线

- [x] 确切Proposal绑定、Plan-only正式授权与只读CLI/HTTP预览，不增加预算
- [x] typed Plan作者与RQ子集、保存后程序安排单人Review，不自动仲裁
- [x] 原Proposal有效评审绑定保持不变，正常plan_reviewed不授权实施或执行
- [x] 原检索完成按正式授权关系复用，继续核验原查询和Policy处置回执
- [x] 82项定向验收及真实调用预览收口（结果见current-capabilities-v1.json#plan_only_validation），未应用或启动

真实run不恢复；无科研模型调用、Docker启动、实验、commit或push。


## X72维护：阅读状态事实与R5预检

- [x] 分开元数据样例、实际提取、准入证据、作者输入和显式引用；deferred不再隐含未读
- [x] 全组统计先于分页，少量已处理来源具有实际inspect入口；历史来源不明保持unknown
- [x] 第8组追加导出事实勘误，备份旧文件；研究库、原报告、三评和费用不变
- [x] R5已有服务、Plan-only接口缺口和Docker不可达记录于原R5交接；不启用R5

定向检查见 `current-capabilities-v1.json#source_reading_validation`。本项不重审Proposal、不调用科研模型、不提交或push。


## 本次真实 Topic→Proposal 最终交付

- [x] 当前Idea2→Method4→Proposal1精确链与三评资格核对
- [x] 正式proposal_reviewed、40/40分组处置、R2终态与余额核对
- [x] 113个原调用回执、5个PDF hash、30条引用区间验证
- [x] 从当前R1版本导出Proposal、三评原文、验证报告与终态JSON；备份旧导出
- [x] 报告披露第8组未读正文表述与已有提取记录的矛盾；不改原报告/资格
- [ ] R5真实实验：未授权、未推进

证据：`current-capabilities-v1.json#live_topic_to_proposal_final`；本次不是无人干预或多候选充分比较的证明。


## X72：真实结果分组处置

- [x] 核对step37的40条查询/引用均可见，区分查询目录与分页论文详情
- [x] 派生事实分组、明确覆盖计数、冻结组成员及多查询共同理由
- [x] deferred保留待后续处理的结果；来源/零命中/全覆盖仍验证，不自动接受
- [x] 保留旧单查询回放；正常报告缺口可纠正，科学停止拒绝不重开
- [x] 定向及分组报告离线闭环通过，真实库只读准备；未live

证据：`current-capabilities-v1.json#grouped_search_disposition_validation`。


## X71：正常交付不强制替代方案

- [x] 同源区分正常交付、提前科研停止与运行事实字段要求
- [x] 保留原wire schema、响应、科学Review和费用；不补造alternatives
- [x] 定向验证及已付正常收尾响应的同run离线重放，零重买
- [x] 只读恢复准备，明确另有37个检索处置未覆盖；真实执行保持waiting

证据：`current-capabilities-v1.json#normal_delivery_validation`。


## X70：冻结字段结构的 JSON 恢复

- [x] 定位step33漏闭合符、多种字段归属及实际Method修订意图
- [x] 通用结构消歧、版本化追加证明与原消费者完整复验
- [x] 59项定向验证；原raw/失败/费用及重启消费无重复调用
- [x] 真实原回执只读预览和Offer编译通过，未应用或续跑

证据：`current-capabilities-v1.json#contract_json_recovery_validation`。


## X69：修订后直接评审

- [x] 单独程序 Review step/job/回执；沿用 1／1／3 与 R2 原操作恢复
- [x] 版本绑定反馈、target 差异、原样返回及实际材料重复检查
- [x] 旧未派发决定安全处置；人工编辑不自动购买审核
- [x] 定向测试、含无变化与三处中断恢复的完整离线闭环
- [x] 真实库只读接入预览，余额核对；保持暂停，未 apply 或 live

验证：`current-capabilities-v1.json#author_review_validation`。X68 以下结果保留原源码适用范围。


## X68：精简 Policy 输入与说明性契约

- [x] v3局部说明和单候选精简选择；旧v2可重放
- [x] v2观察与Offer目录分页，保留当前科学材料、限制和确切详情
- [x] 统一纠正分类、原选择响应零费用解释与消费者复验
- [x] 必要定向测试及完整离线闭环；停止于真实run之前


验证见 `current-capabilities-v1.json#concise_policy_validation`；真实选择响应尚未应用恢复。

## X67：轻量审核与流程交付

- [x] 统一 1／1／3 阶段策略、动作审计分层和核心门槛
- [x] 短引用、原回执局部恢复及独立槽位继续
- [x] `proposal_reviewed`、程序检索处置验证和重复结束防护
- [x] 旧评审新策略评估、最小界面与正式接入预览
- [x] 定向离线验证、同库只读准备；不 live、不改旧研究库


> 维护规则：每完成一项改为 `[x]`，并在"证据"列写 commit、文件、run 目录或命令；未验收的阶段不得勾选阶段 gate。
> 当前维护：**阅读状态事实投影（P333-X72维护，未提交）**，45项定向验收通过，证据见 `current-capabilities-v1.json#source_reading_validation`。真实Topic→Proposal已完成；本轮仅导出勘误与R5只读预检。下列历史通过数不作为当前R5能力证明。路线见 [plan](plan.md) §0，契约见 [ARCHITECTURE](ARCHITECTURE.md)。

验证按源码绑定保存在 `current-capabilities-v1.json#light_review_validation`；真实库仅预览，新策略尚未应用。

## X49：Offer 与 topic→proposal 离线闭环

- [x] 单次选择与科研任务编译，冻结引用、显式协议，保存原选择及机器决定
- [x] 正文证据到首次 Review、拒绝后修订、候选比较及 Method/Proposal 闭环
- [x] 通用启动、来源去重与分页、语义审计要求、完整报价及原响应恢复
- [x] 冻结源码集中回归：700 passed、3 skipped / 272.11s；首轮 696 passed、4 failed、3 skipped，修复后 19 项补验通过，再做最终回归。源码指纹与跳过原因见能力记录，不借用旧通过数
- [ ] 真实模型研究质量与科学有效性评估（不属于本轮授权）

## R1：版本、审核资格与 promotion

- [x] 不可变 Idea/Method/Proposal 版本、head、依赖 hash；修改状态不改变科学 hash
  - 实现：`research/models.py`、`research/store.py`、`research/service.py`
- [x] TopicContract/scope 与三名综合 Reviewer、逐项仲裁、实际调用绑定
  - 实现：`topic/contract.py`、`domain/review_packet.py`、`research/reviews.py`
- [x] 统一 eligibility 与事务 promotion；稳定选择一个 eligible 候选，不自动 merge
  - 实现：`research/service.py`、`p2/state.py`、`p2/agents.py`、`p3/agents.py`
- [x] 只读 research-state/版本/审核/资格/job API，精确写命令与幂等冲突处理
  - 实现：`ui/research_api.py`；API 契约见 [OPERATIONS](OPERATIONS.md) §4.2
- [x] CLI/Policy/UI 共用完整 reviewer profile 配置；缺配置失败，不回退 fake
  - 实现：`policy/runtime.py`；`--review-model-config` 三次及 `--review-arbiter-model-config`
- [x] 改造复用归档 proposal_facts 的版本/依赖逻辑、TaskPackage 原则及 ArtifactRead/RevisionRecord；保留旧审核/失败/费用
- [x] 完成 R1 定向及受影响回归的离线验收，记录实际结果与源码绑定
  - 最终 `python tools/test_runner.py run -- tests/framework -q`：**328 passed / 82.64s**；先前完整回归为 312 passed / 4 failed，经修复后补验及全量复核；追加 HTTP 来源保护后再次确认最终源码。
  - 范围含 `test_research_versions.py`、`test_research_reviews.py`、`test_research_api.py`、`test_research_pipeline.py` 及现有消费者；未提交源码摘要与前序失败说明保存在 [验证记录](../evaluation/manifests/current-capabilities-v1.json) 的 `r1_validation`。

**边界**：以上勾选表示代码已落地；`eligible` 只授予下一阶段资格，不表示科学有效。真实课题未在本轮启用。

## R2：运行可靠性

- [x] root job/实际 job/operation/attempt 完整归属，所有调用入口统一接入
- [x] topic/run/action 原子预算，历史未归属费用计入，unknown hold 保留
- [x] pause/stop 请求与生效分离，owner epoch 与独立心跳，过期 worker 禁止发布
- [x] 精确 raw/回执恢复与同 operation 续接，不使用制品数量或新 ID 重发
- [x] R1 审核追加恢复、选择回退/历史新版本、只读查询与命令 API
- [x] 并发、控制竞争、崩溃点、迁移与受影响消费者离线验收，结果绑定最终源码

证据：最终 **436 passed / 294.21s**，首轮 421 passed / 2 failed 后修复并追加故障测试；见 [R2 验证记录](../evaluation/manifests/current-capabilities-v1.json)。外部账单真实性验证器未接入，unknown 不凭金额声明释放。代码尚未提交，未启用真实课题，也不构成科学验收。

## R3：具体科研决策（`P333-X46`，`in_progress`）

以下勾选表示实现及离线工程验证完成。最终 framework 为 550 passed / 155.10s；源码摘要、前序失败与补验见 r3_validation。它们不表示模型判断或科学有效性通过。

- [x] 科研快照与具体 action 循环：observe/decide/validate/audit/fresh-check/dispatch/outcome
  - 代码：`policy/research_observation.py`、`models.py`、`validator.py`、`loop.py`、`actions.py`；新 Policy 不派发整个 P2/P3，旧协议只供冻结恢复或明确 fake 回归。
- [x] 单次作者、独立 Review、逐项比较选择、补证与科学跟进分开
  - 代码：`policy/actions.py`、`dispatch.py`、`p2/supplement.py`；精确 R1 版本/父链与 R2 job 绑定；不自动 review/promote/merge。
- [x] 早期资源预检不占 scientific admission；上传按不可变字节快照进入 P1a；metadata rejected 仅凭真实批准审计读取正文
  - 代码：`policy/actions.py`、`materials.py`、`scout/admission.py`；读取和来源准入均不授予阶段资格。
- [x] 最多一次持久计费作者格式修复，同原 admission/action scope；未知调用与科学否决不重抽
  - 代码/验证入口：`policy/authoring.py`、`test_policy_authoring.py`；原响应保留，恢复不新增修复 slot。
- [x] mandate、family、稳定问题和策略窗口；累计科学工作不靠换 run/改名/fork 重置
  - 代码：`policy/science.py`、`science_models.py`；默认最多 3 个活跃 Idea artifact，fork 占位；候选/整族/路线放弃分开，重新激活检查审计与容量，资金只由 R2 管理。
- [x] 区分技术完成、科学内容变化、审核资格和已核实进展；默认同问题/策略连续 5 次独立核对无进展关闭路线
  - 同一作者修订及其进展审计、阶段 Review 只计一轮；原始失败、费用、审核与技术 unknown 保留，技术未决不计科学失败。
- [x] 已提交 action/child/原子命令回执恢复 step/outcome；撤销选择只走真实审核绑定的禁止发送维护边界
  - 代码：`policy/loop.py`、`actions.py`、`execution/context.py`；不重复生成版本、购买调用或放松 R2 控制。
- [x] 默认 100 步持久 checkpoint 与同 execution 条件续窗；短窗口手动续接，编号/额度/历史不重置
  - 窗口竞争、拒绝动作计数、恢复和继续条件已离线核对；不宣称真实无人值守能力。
- [x] 持久用户待办、回答、分类结论与 R5 交接；最小 API/UI 可查看决定、材料、审计和方向进展
  - 代码：`ui/policy_api.py`、`ui/static/app.js`；回答不自动拨款或调用模型，`design_ready` 仍为 `empirically_validated=false`。
- [x] R3 定向、完整消费者回归、失败修复记录和最终源码摘要统一登记
  - 测试入口包括 `test_policy_actions.py`、`test_policy_research_loop.py`、`test_policy_authoring.py` 与材料、科学状态/API 用例；不把 R1/R2 旧结果写成本轮通过。

**R3 离线工程 gate：通过。** Registry 保持未提交的 `in_progress`；全量 Registry 工具仍受原 X42/X43 历史字段格式阻塞，R3 条目单独检查通过。本轮未修改真实研究数据库、未运行 live pilot、未提交或 push；科学有效性与实验闭环没有完成。

## R4：本机研究工作台（`P333-X47`，离线工程验收）

- [x] 人工合法动作、版本/契约 preview、精确版本详情，提交仍由 R1/R2 执行
- [x] 真实证据分页与 quote 定位，三原始评审、仲裁和未完成要求展示
- [x] 浅色五页 ES modules 界面、深链、响应隔离及不覆盖草稿的状态更新
- [x] IndexedDB 草稿、分段编辑、409 冲突处理和历史恢复预览
- [x] 执行控制回执、费用 scope/分页、配置版本及显式 data-root 空工作台
- [x] 人工编辑后的安全重新观察，pause/stop/unknown 边界不变
- [x] Playwright 实际浏览器、三种视口、键盘与来源安全、安装包静态资源验证

**R4 离线工程 gate：通过。** 框架 582 passed / 159.74s，浏览器 13 passed / 32.40s，三视口与实际截图已复核；wheel 的 11 个静态资源和入口已核验。源码、前序失败和修复见 r4_validation。未启用真实课题、未跑 live、未提交或 push；全量 Registry 历史字段错误仍未解决，R4 条目单独检查通过。

## R5：部分实施，待最终验收

用户要求于 2026-10-22 停止扩展并交接，准确进度见 [R1–R5 交接](handoffs/r1-r5-2026-10-22.md)。实验服务、R2 effects、Policy/API/UI 已有实现，收尾 18 项离线集成通过；完整回归、R5 浏览器、实际 Docker 及部分界面能力尚未完成，不勾选最终验收。

- [ ] ExperimentPlan、资源接口、执行、结果审计与回流；受控验证后另授权真实 pilot

## 历史清单说明

下面 P0–P4b、旧 UI 和收口记录仅对应原 handoff/source/run。旧阶段 gate、预算或“当前正式版本 v4”不覆盖 R1–R5；旧 249 passed 对应 R1 前 `5cc4b7a`。

## P0：文档对账与基线冻结

- [x] P0-01 只读核对当前 run 的 decisions/science/reviews/proposal/reads/operations/费用
  - 证据：`4ee7e52b...`：8 decisions、0 science、0 review、1 problem_anchor、1,304 reads、284 model ops、202 summary ops、3,555,788 spent、477,771 held
- [x] P0-02 记录 branch/HEAD/工作树/用户修改
  - 证据：branch `codex/framework-migration`；HEAD `460d4cd475fd00c89081cdd110f1b236ec55261d`；仅 `docs/GROUP-MEETING-2026-10-19.md` 用户修改
- [x] P0-03 归档当前 run，确认不再 resume/开维护包
  - 证据：本文件/`docs/handoffs/phase0.md`；运行目录未写入
- [x] P0-04 重写 `docs/plan.md`
  - 证据：本 commit；三份主文档链接有效
- [x] P0-05 新建 `docs/CONTEXT.md`
  - 证据：本文件同 commit；含 ADR-001..015
- [x] P0-06 新建 `docs/TASKS.md`
  - 证据：本文件
- [x] P0-07 重写 `docs/ARCHITECTURE.md` 为当前/目标架构
- [x] P0-08 重写 `docs/OPERATIONS.md` 为 P0/P1 操作与安全边界
- [x] P0-09 重写 `README.md` 当前状态/能力/限制
- [x] P0-10 更新 `evaluation/README.md` 证据分层/历史状态
- [x] P0-11 标历史 `docs/HANDOFF-2026-10-20.md`、test-catalog、feature-registry
- [x] P0-12 新建 `docs/history/README.md` 历史索引
- [x] P0-13 新建 `evaluation/manifests/p0-baseline-20261020.json`
- [x] P0-14 更新 `docs/docset.json` 文档职责
- [x] P0-15 检查文档链接/JSON 合法性
- [x] P0-16 写 `docs/handoffs/phase0.md`
  - 证据：`docs/handoffs/phase0.md`
- [x] P0-17 本地提交 P0 文档改动（不 push/merge）
  - 证据：`ddac4f7`（docs: establish phase 0 plan, context, and tasks）

**P0 gate**：P0-04..P0-17 全部完成，用户以“继续”授权进入 P1a（2026-10-20）。

## P1a：单篇 Evidence Map（≤$0.4）

- [x] P1a-01 建立薄 runner：jobs/lease/幂等提交
  - 证据：`src/edara/framework/p1a/runner.py`；jobs input_sha/attempt；reconcile
- [x] P1a-02 建立最小 `research.db` schema
  - 证据：`src/edara/framework/p1a/db.py`；10 表 + migration
- [x] P1a-03 Scout：本地 ingest/解析/PaperOutline（外部检索 P1b）
  - 证据：`src/edara/framework/p1a/ingest.py`；Docling markdown + argument-spine selection
- [x] P1a-04 Atomizer：按 section 提取 atom/statement + exact quote
  - 证据：`src/edara/framework/p1a/agents.py`；exact/unique quote gate
- [x] P1a-05 Linker：supports/contradicts/bounds/extends 边
  - 证据：`src/edara/framework/p1a/agents.py`；endpoint 校验
- [x] P1a-06 Evidence Card + claim 硬 Gate/覆盖软 Gate
  - 证据：`rule-source-fidelity/v1`；accepted_with_limits + coverage_gap
- [x] P1a-07 partial admission（有效对象先入库）
  - 证据：`tests/framework/test_p1a_slice.py::test_evidence_map_partial_admission_and_quote_gate`
- [x] P1a-08 关闭 summary/memory；按 section/chunk 读
  - 证据：P1a 无 summary/memory 表/调用；按 section 读
- [x] P1a-09 删除 sync 栈及 4 个测试
  - 证据：`runtime/graph.py`、`policy.py`、`workers.py`、`domain/kernel.py`、`storage/repository.py`、`storage/calls.py` 及 4 个测试已删除
- [x] P1a-10 单篇 fake golden slice
  - 证据：`tests/framework/test_p1a_slice.py` 9 项 + `test_p1a_live_ledger.py` 3 项；LERF PDF fake run `runtime-data/p1a-slice-20261020-v7`（6 admitted/1 relation/7 reviews/$0）
- [x] P1a-11 单篇真实 run（≤$0.4）
  - 证据：`runtime-data/p1a-live-20261020-03`；3 atom + 2 statement / 4 relation / 9 reviews；4 calls all received，attempt=1；cost 7,217 微美元 ≤400,000；无 unknown/not_sent
- [x] P1a-12 `docs/handoffs/phase1a.md`
  - 证据：`docs/handoffs/phase1a.md`；记录 fake 通过、live 阻塞、P1a gate 未通过

**P1a gate**：2–3 atom、3–5 edge、1 份 Evidence Map、1 次 Review；≤$0.4；0 外部维护；0 有效对象丢失；0 summary；崩溃/重启幂等。**工程 gate 已达到并验收（带限制；用户 ok，2026-10-20）**：live 03 为 3 atom / 4 edge / 9 reviews / 7,217 微美元；Review 是机械 source-fidelity gate；崩溃/重启是单测 reconcile，不是真实 kill 注入。

## P1b：Decision Brief + 两个 idea 分支（≤$0.6）

- [x] P1b-01 GapFinder：gap motifs
  - 证据：`p1b/agents.py`；live 2 gaps（measurement_gap、transfer_gap）
- [x] P1b-02 NearestWork：每个 gap/idea 的最近邻检索
  - 证据：arXiv Atom 检索；10 条 work：6 条 gap 级 + 4 条 idea 级（继承 gap 检索）
- [x] P1b-03 Ideator：2 个 idea 分支 + operator/prediction/falsifier
  - 证据：2 branches：measurement / combine
- [x] P1b-04 Critic：独立评审 idea/edge
  - 证据：GLM-5.3-flash 2 条 idea + 4 条 edge reviews；scores 绑定 target hash
- [x] P1b-05 Branch/Statepoint/Budget：spawn/compare/promote/prune
  - 证据：2 branches，每支 300,000 微美元 budget；1 compare、1 promote、1 prune 保留；statepoints before_promote/promoted；现有 live 的 spent 追踪为 0，全局 8,162 为权威
- [x] P1b-06 Decision Brief 装配
  - 证据：`decision_brief.md`/`.json`；最新 brief `brief-d96bf9615802139618288987`
- [x] P1b-07 分支失败/剪枝保留证据/费用
  - 证据：pruned branch 保留；失败 critic 格式调用 512 微美元保留；unknown/not_sent=0
- [x] P1b-08 单篇 fake/真实 run（P1 合计 ≤$1）
  - 证据：P1a 7,217 + P1b 8,162 = 15,379 微美元；live 9 calls，1 次格式失败后显式重跑
- [x] P1b-09 `docs/handoffs/phase1b.md`
  - 证据：`docs/handoffs/phase1b.md`；记录 live、限制和 P2 入口

**P1b gate**：1–2 gap、2 idea、1 NearestWork 表、1 compare、1 promote、1 prune、1 份 Decision Brief；≤$0.6；0 有效对象丢失；0 summary。**工程 gate 达到（带限制，待用户验收）**：2 gaps / 2 ideas / 10 works / 4 edge reviews / 1 compare / 1 promote / 1 prune 保留 / 1 最新 brief / 8,162 微美元；第二个 gap 未生成分支；idea work 继承 gap 检索；NearestWork 未语义审核；Critic 非同行评审。

## P2：多篇证据图 + 方向树 + Method/Plan（≤$5）

- [x] P2-01 3–5 篇检索/解析/证据图
  - 证据：5 篇本地 PDF / 27 admitted evidence
- [x] P2-02 canonical mechanism + Condition 对齐
  - 证据：8 mechanisms / 8 conditions
- [x] P2-03 2–3 gap、2–3 idea、method 分支
  - 证据：3 gaps / 3 ideas / 1 method
- [x] P2-04 best-first；promote/prune/merge/stale/rollback
  - 证据：1 promote / 1 merge / 1 prune；受控 stale+rollback drill
- [x] P2-05 完整 subagents；Critic 独立模型家族/context
  - 证据：DeepSeek 生成 + GLM Critic
- [x] P2-06 Review 4–8 条/批；partial admission
  - 证据：3 idea + 1 method = 4 条 review，batch `batch-c655f675b034cc0db46c`
- [x] P2-07 一张 recovery 表；删除 lane/guard/attempt/continuation
  - 证据：`p2_recovery` 4 行；`jobs.phase=p2` + reconcile
- [x] P2-08 CLI 9 命令；冻结 study/report/experiment
  - 证据：10 命令（run/status/export/rollback/stale/papers/graph/gaps/ideas/methods）
- [x] P2-09 测试 100–150；真实多篇 run（≤$5）
  - 证据：P2 collected tests 102；真实 run 78,491 微美元
- [x] P2-10 `docs/handoffs/phase2.md`
  - 证据：`docs/handoffs/phase2.md`

**P2 gate**：3–5 篇、2–3 gap、2–3 idea、1–2 method、1 promote/merge、1 prune、1 stale/rollback；0 unknown 重发；0 未入账；0 外部维护。**本地五篇 gate 达到（带限制）**：102 P2 collected tests / 10 CLI / review batch 4 / recovery 4 行 / 78,491 微美元；stale 为受控演练，无实验。

## P3：Proposal + UX

- [x] P3-01 选中/merge 分支 → Designer Method/Plan
  - 证据：P2 promoted branch + method
- [x] P3-02 Editor 装配 Proposal
  - 证据：中文 `proposal.md` / `proposal.json`
- [x] P3-03 Final Reviewer 终审
  - 证据：accepted_with_limits；incomplete 不得 accepted；14 项 Rubric 全部评分；16 P3 tests
- [x] P3-04 CLI 11 命令 + `tree` + export
  - 证据：run/status/export/show/review/tree/ledger/claims/sources
- [x] P3-05 可读性/可追溯性验收（不宣称科学有效性）
  - 证据：12 claims 全部带 evidence ID；Final Review readability 5/traceability 5
- [x] P3-06 `docs/handoffs/phase3.md`
  - 证据：`docs/handoffs/phase3.md`

**P3 gate**：一份可读 Proposal 或明确 incomplete；人能回答缺口/依据/验证/反证；无 fake acceptance。**P3 最小可用版达到（带限制）**：accepted_with_limits / 12 claims / 11 CLI / 14 tests / 14 Rubrics 全部评分 / 14,144 微美元；动态 rubric 未自动激活。

## P4：可选能力（单独授权）

- [ ] P4-01 人工盲评/baseline
- [ ] P4-02 JEV 选段
- [ ] P4-03 memory
- [ ] P4-04 外部评委
- [ ] P4-05 真实实验/报告/Study

## 文档维护

- [ ] 每阶段开始：更新 plan 当前阶段、CONTEXT 当前状态、TASKS gate
- [ ] 每阶段结束：写 `docs/handoffs/phaseN.md`；更新三份主文档
- [ ] 每个 ADR：追加到 CONTEXT，不删除旧 ADR
- [ ] 历史文档/manifest：只追加索引，不改写
- [ ] 用户文件 `docs/GROUP-MEETING-2026-10-19.md`：不覆盖、不提交


## P4b：Baseline + multi-topic

- [x] P4b-01 B1 一次性强模型 baseline
- [x] P4b-02 B2 P2 Brief-only
- [x] P4b-03 B3 无 evidence baseline
- [x] P4b-04 结构指标与随机顺序盲评
- [x] P4b-05 report/manifest
- [x] P4b-06 multi-topic harness（manifest + 聚合）
- [x] P4b-07 AI Idea Bench row adapter（public-only；3–5 refs；private answer 拒绝）
- [x] P4b-08 真实 3 topic（row-13/560/3067）
- [x] P4b-09 一键 `run-row`（row → P2 → P3 → P4b）
- [x] P4b-10 row-6215（code）P2/P3 + P4b（6-paper 含 Scout JaCoText）
- [ ] P4b-11 第 4–5 个 topic
- [ ] P4b-12 人工盲评（deferred）


## UI-1：只读流程台

- [x] UI-1-01 FastAPI 只读 API（runs/pipeline/evidence/proposal/ledger/baseline）
- [x] UI-1-02 静态 6 页面 + 运行切换
- [x] UI-1-03 SQLite `mode=ro`，无写 API
- [x] UI-1-04 3 个真实 workspace smoke + 2 UI tests
- [x] UI-2-01 Proposal HITL approve/reject/request_revision/annotate + append-only audit
- [x] UI-2-02 Rubric candidate 审批（approve sandbox/reject/request validation）
- [x] UI-3 多 run/topic Comparison 页
- [x] S-01 Scout v1：topic 检索→reference，0 evidence
- [x] S-02 选中 reference 的 PDF→P1a evidence admission（live 4 admitted）
- [x] FF-01 row-6215 完整真实流程（6 papers→Proposal→P4b）
- [x] FF-02 P2 受控增量：archive + rebuild（live 7-paper 验证）
- [x] FF-03 P2 targeted retarget：impact + 重评 affected ideas + 新 method/brief（live）
- [x] FF-07 P3 v3：retarget 后版本化重跑（v3 11 claims；v1/v2 保留）
- [x] PS-01 Policy auto-supplement：一次请求→一次 admission→retarget（fake）
- [x] PS-02 live auto-supplement 成功（OpenAlex，8 papers，3 affected ideas）
- [x] PS-03 live auto 后 P3 v4 / P4b v4（v4 9 claims）
- [x] REL-01 冻结 row-6215 的历史 Proposal v4
- [x] REL-01b `--allow-new-version` 版本锁
- [x] REL-01c 误入论文 `quarantine` 审计隔离
- [x] POLICY-01 mission state inspector + UI
- [x] POLICY-02 DeepSeek PolicyLoop + GLM 高风险审计
- [x] POLICY-03 v4 stop live + shadow p3/p4b live
- [x] POLICY-04 p2/supplement dispatcher + fake tests
- [x] POLICY-05 pause/resume/cancel + UI controls
- [x] POLICY-06 run lease, idempotency, action budget validation
- [x] POLICY-07 in-process UI worker; no per-resume subprocess
- [x] TOPIC-01 topic intake + optional PDF upload
- [x] SCOUT-01 reference-only scout + single-paper admit
- [x] TOPIC-02 DeepSeek topic brief + GLM coverage judge
- [x] REFACTOR-01 remove duplicate Scout query planner
- [x] BUDGET-01 run hard cap + stage soft target
- [x] BUDGET-02 paused_budget + explicit budget grants + UI recovery
- [x] BUDGET-03 skip optional / switch profile / rollback decisions
- [x] UI-04 Versions 页与 Policy next action
- [x] QUERY-01 query planner 离线测试
- [x] REL-02 一条命令恢复 P2→P3/P4b（fake；P2 已存在）
- [x] REL-03a raw row→P2→P3→P4b 一条命令（fake）
- [x] REL-03b auto-supplement 路径端到端跑通（full-row-6215-rel03b；P4b provisional_negative；需显式 query）
- [ ] REL-03c 无显式 query 的稳定 auto 触发
- [x] FF-04 live P2 supplement（7 papers，旧 Proposal 保留）
- [x] FF-05 P3 版本化重跑（v2 创建，v1 归档保留）
- [x] FF-06 新旧 Proposal + P4b 对比
- [ ] UI-2-03 pause/resume（需要 runner 控制面）


## 系统收口

- [x] SC-01 计划对账（原始 vs 实际、extensions、停止条件）
- [x] SC-02 P3 命令面正式调整并写入 plan
- [x] SC-03 provider 兼容层集中化 + 回归测试
- [x] SC-04 legacy test debt bounded audit（5 failed/1 passed，旧 ScienceRepository）
- [x] SC-05 旧 ScienceRepository hard retired（tag `archive/pre-legacy-retirement-20261020`）
- [x] SC-06 旧代码/测试删除，`edara-framework` 入口移除；tag 保留快照


本次最终交付证据：`current-capabilities-v1.json#evidence_dfs_batch_final_delivery`。最后科学闭环3 passed；终态11个功能案例通过后的测试服务器退出异常已单独补验。新增Feature条目定向校验通过；全库Registry存在基线自带X42历史格式限制，保留原条目并在交接中说明。无真实运行或服务重启。
