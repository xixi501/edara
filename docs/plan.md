# 后续演进计划

本文负责当前实施范围、依赖顺序和后续决策。功能状态与验收证据由 Feature Registry 及结构化运行记录维护。

## 当前实施：P24-X10 工程稳定化

当前工程验收覆盖 topic、检索、技术原子、证据关系、Proposal、实验设计及联合评审。实验和论文不作为第一阶段工程验收的必要条件。P24-X9 的 API 分析和论文能力保留，但不再作为本轮必须达到的终点。

保留 SQLite、不可变内容存储、追加事件、StateRef、单写入者和唯一 Policy 循环。StateStore 是原始材料、产物版本、执行、科学关系和实际请求的唯一权威。切块、FTS5、向量与查询缓存属于可重建索引。不整体迁移调度框架，也不增加数据库服务、消息队列、图数据库或并行研究路线。旧 run 使用原冻结 runtime 审计，不支持跨源码续跑或旧格式导入。

## 实施顺序

1. 固定 branch、HEAD、工作树基线，登记公开契约，修复 analysis_plan 必需字段及迁移边界；生产者、验证器、消费者和 fixture 同步修改。
2. 删除独立科学、上下文镜像及同步依赖。恢复执行完整契约和领域审计；快速状态读取明确不代表完整审计。保留现有摘要与检查点算法。
3. 统一输入版本、执行、决策与替代关系追踪，共用局部影响计算，增加 history、diff、explain 和指定 StateRef 历史查询。执行结果、适用性与科学结论分别展示。
4. 接通 revision preview/apply：preview 只读，apply 在持久暂停或完成状态按预期 StateRef 追加修订请求，同一 Policy 选择补证、修改、收窄或停止。新版本提交时重新核对影响；首次中断协作暂停，旧完成结论不改写。
5. 将 memory 切块移出权威历史，增量更新本地索引，按编码器身份与文本 hash 复用向量。请求 capsule 直接冻结实际消息、来源、片段、角色、StateRef、选中和省略记录，验证不依赖索引。Policy 概况有界，Reviewer 保留必要支持和反证；P24-X11 以冻结角色窗口、输出预留和安全余量计算输入预算，6000 仅为默认批次目标。必需材料超限后，由同一 Policy 选择受审摘要或能力声明的分批路线，不减少原始研究目标。
6. 收敛失败和恢复：区分程序错误、模型错误、科学拒绝、预算耗尽与未知发送；相同操作、实现和输入默认最多三次，保留其他合法动作。完成请求复用，响应落盘后继续归约，未知发送不自动重发。

每阶段交付实际改动、删除项、检查结果、限制和可暂停位置。阶段 0、1 验收后可分别暂停，不宣称后续阶段同时完成。

不为了通过测试减少科学检查，不改写旧失败或评审。局部工程修复优先复用已保存的数据和未变化材料；设计与统计方法改变则回到相应设计修订。

## 验收边界

两个不同题材的离线案例必须通过真实 Policy 从 topic 到联合设计评审，覆盖开放问题准入、补证、局部修改、失败后替代动作与完成后再修订，不能手工插入中间制品。来源缺失、依赖错误、必需反证遗漏或评审未通过均不能声明完成；设计完成不表示实验或科学结论成立。

删除派生数据后仍能读取、审计、恢复及查看历史请求。未提交对象不能出现在产物历史。修改只影响实际依赖，无关材料继续复用；历史视图不混入后来的产物或当前费用。中断检查覆盖发送前后、响应落盘后和提交前后，独立重复不因输入相同被合并。

扩展现有基准，测量不同历史长度下的存储、正文读取、编码次数、上下文和恢复成本，披露完整审计及状态摘要仍随历史增长的成本。

pytest 统一通过 `python tools/test_runner.py run -- ...`，先执行相关测试，最终完整离线回归。入口、依赖或打包变化补安装验证。工程总验收通过后才进行小规模真实模型验证，沿用冻结配置与剩余预算。

只在新格式新 run 验收；保留历史 run、原始来源、响应、失败与 Reviewer 结论。用户提供的参考链接是待核验线索，不预设研究结论。报告实际费用、失败与限制；离线通过不替代真实验收。

## 后续工作

## S4/W07：输出修复、上下文管理与调用恢复闭环

W07 收口已有的 `call_journal`、`model_recovery`、`connection_recovery`、`output_feedback`、`output_composition`、`context_management` 和 `model_budget_state` 生产链。结构化输出错误才进入固定输入修复；输入超限和服务商确认的截断进入独立上下文管理；已保存响应、已完成批次和提交前中断按原调用身份恢复，不重复发送或计费。已发送但结果未知的调用保留不确定性，只有显式授权才能创建有界替换调用。容量调整只作用于新请求，并同时受 provider 能力、角色授权、上下文窗口和任务预算约束，不改变实验参数。服务商确认截断产生带参数调整审计的 v2 model request，旧请求保持只读。W08 已完成实验后研究循环的正式接入。

## S5/W08：实验结果后的研究循环与有效结果收尾

有效 `analysis.result.review` 作为任务级 Policy 输入，继续使用现有 `propose_finish`、`research_request`、`propose_plan_delta` 和 `task_control` 菜单，不增加第二套调度器。实验设计统一使用 `proposal.experiment.design`/`edara.experiment-plan/v1`，由 Policy 在 `exploratory` 与 `complete` 中按当前不确定性、证据缺口和成本选择；旧 minimum schema 只兼容读取。范围、理由、scope_state_ref_sha256、源 StateRef 和 Policy view hash 贯穿 Proposal、执行卡、结果评审和研究循环。Policy 可显式选择结果补证、诊断实验、研究修订、论文、关闭或切换方向，以及结束并报告结果；`scientifically_valid` 与 `positive`/`negative`/`inconclusive` 分离，`prepare_paper` 需通过 `paper_ready`。有效阴性结果属于正常科研结果，可直接形成任务级报告，不要求修改结论或强制进入论文。所有继续研究的 `research_cycle` 记录绑定父结果 StateRef、具体 `next_objective`、理由、保留前缀、受影响后缀和完成条件，并与选中 turn 原子提交。新执行设计形成新的实验版本、执行卡、调用和结果；旧结果、旧分析、旧执行卡和旧论文材料保持只读。论文准备始终是 Policy 的显式动作。

## S6/W09：证据关系 v2 与独立配对

新运行的 Evidence relation 使用 `edara.evidence-relation/v2`。每个 evidence need 独立从声明集合中选择最多三个候选，同一声明可以针对多个 need 分别审查；pair 身份包含 `target_atom_id`、`statement_sha256` 和 `requested_need`，不再使用全局一次性声明分配。v2 relation 显式记录引用位置、命题支持、条件与机制充分性、跨句跨段完整性四项检查；accepted 要求四项通过并匹配 need，insufficient 只影响当前 pair。coverage 按 `(atom_id, requested_need)` 判断，未满足 need 继续形成明确 gap。历史 v1 run 不迁移、不改写，由其冻结 runtime 读取；当前新链只生成和消费 v2。

## W10：分析 Oracle 与论文 Claim 绑定

活动 API analysis plan 必须声明固定 `oracle_registry_id`，并包含 harness-owned `external_validation_cases`。当前 registry 是 `mean-judgment-v1`：由固定参考实现从冻结 observations 生成 expected，记录版本、来源、生成时间、分析 plan hash 和 registry hash；实现模型、Reviewer 和执行 manifest 只看到去掉 expected 的 plan。Reviewer 生成的 `known_cases` 只作诊断，不能定义期望值或绕过 registry。至少一个案例要能区分两个实现共同犯的简单错误；不一致时保留两份执行结果和具体差异。历史 v1 plan 仍可由旧消费者读取，活动分析缺少 registry 时直接阻塞。

Paper claim 同时绑定正文 `section`/`paragraph`、`execution_sha256`、`quantity_key`、unit 和具体值或允许范围。确定性检查验证定位和结果量仍在冻结材料中；探索假设、`accept_limited` 或范围外表述不能通过 `supported`/`refuted` 伪装成已验证事实。写作问题只产生局部 revision，研究问题则返回科学修订路径。

## W11：状态摘要、策略操作表与首个真实 Run

StateStore 继续使用现有 `running`、`paused`、`completed` 控制和唯一 Policy/Kernel/Skill 调度链；`edara.agent-run-summary/v1` 作为同一 StateStore 的版本化摘要，与 control、turn 和 execution 提交一起写入。摘要记录任务、方向、阶段、等待原因、下一条件、最近有效材料、研究决定、实际问题状态、争议回合、未解决调用、候选动作及排除原因、预算和进度分类。摘要同时记录本次提交的 `target_state_sequence`；提交层要求它等于实际事件序号，status 再从事件链解析完整 StateRef，避免摘要正文和最终 StateRef 形成自引用。`diagnose_actions()` 仍是统一诊断入口；Policy 选择、Kernel 合法性、Harness 恢复和开发修复保持分层，STR-01～STR-24 没有对应能力的项标记为能力缺口。连续三次相同语义错误的既有暂停规则不变。

W09、W10、W11 受影响定点测试、状态审计/恢复、fake provider 的 evidence→proposal 链路、compileall、diff 检查和 JSON 解析通过后即可准备真实 Run；只有跨大量模块修改或出现新的未解释失败才扩大为全量回归。首个真实闭环使用新的 ASCII-only 空目录、现有 API topic 和 12 USD 预算上限，从 Evidence/Proposal 进入 `exploratory-experiment`；具体实验范围由 Policy 每次在 `exploratory` 与 `complete` 中选择。真实 provider、权限、预算、未知发送或工程条件触发时立即暂停并保存完整状态；scope、理由、Proposal 版本、实验执行、独立 Review 和下一动作均绑定 StateRef。此 Run 只验证工程闭环和真实阶段推进，不宣称科学结论成立。进入实验前另行通过冻结 Docker digest、断网、资源限制、身份和结果审计探针；Docker 不可用时暂停，不提供宿主机 fallback。

## S3/W06：Proposal-prefix 有限评审与阶段准入

W06 只处理 Proposal-prefix 的有限 Reviewer 回合、异议回应、Policy 裁决和阶段准入。每个争议最多三组 Reviewer→回应/修订，之后最多一次 `proposal_adjudicate`；评审、回应、裁决都绑定用途、用户约束、争议 fingerprint、来源 StateRef 和累计预算。旧版本制品只读保留。`accept_limited` 只开放现有探索实验设计节点，保留限制，不进入 Evidence、不产生科学有效结论；硬阻断、权限、来源、预算和状态完整性错误只能暂停。W07 的输出/传输恢复和 W08 的实验结果闭环不属于本阶段。

## S2/W04-W05：任务控制与主动信息需求

W04 使用单活动方向记录，支持重新考虑、关闭、切换和结束探索；方向控制与未执行节点处置、下一 planning request 和 run control 原子提交，任务预算继续沿用原 TaskRoot。W05 通过 Policy 可见的 `research_request` 动作连接 Proposal、实验分析和论文安全点，复用现有检索与证据 Skill，只把具体材料、候选或 source-bound Evidence 返回父任务，不自动关闭 gap 或重跑父研究。

## P24-X12：稳定论文检索与补充证据

P24-X12 在新 run 中引入可配置 provider registry、主题范围 SQLite 索引、显式 stale
fallback、跨进程 provider 健康记录和有界检索阶梯。当前新 run 默认使用 arXiv、OpenAlex
和 Crossref；Semantic Scholar 在有效凭据恢复前不加入配置。先精确查询，再做术语变体/有限放宽，
最多进行一次引用扩展；单源故障继续其他来源，认证或权限故障在当前 run 隔离，所有来源故障标记
`inconclusive_provider`，不能写成没有论文。OpenAlex 使用可选免费 key/mailto；arXiv、
Crossref 和 Semantic Scholar 使用各自的限速与 Retry-After 规则。MCP 只作为工具接口，
不承担上游配额或召回保证。

各阶段均可由 `EvidenceGap` 创建 `LiteratureRetrievalRequest`。补充论文默认是
`triage`/`identity`；若要支持设计或联合评审命题，必须提升为 `evidence`，经过全文、
解析、原子、原子复核和证据关系复核后生成新的 coverage revision。metadata-only、被拒
候选和全文失败候选不能关闭缺口；proxy/transfer 必须降低结论权限。旧 graph、旧 run 和
旧 Reviewer 结论不可变，只重算实际依赖变化的下游节点。

P0 先验证契约和 fake provider 的失败终止；P1 稳定现有 arXiv/OpenAlex；P2 接入
Crossref；Semantic Scholar 仅在重新验证凭据后恢复；P3 接通 gap retrieval 到
atom/relation/coverage 的补证闭环。
全程不增加 campaign 预算、不采集实验、不写论文。验收只执行与改动相称的 targeted tests，
并分别报告工程进展、科学评审和真实费用。

工程阶段只调整 Skill 接口，不同时改科研方法提示词。验收后用冻结案例分别评价检索解析、原子提取、证据关系与联合设计评审，再引入成熟实现。每次替换明确删除哪些自研代码，并比较质量与费用。

优先评价已有 Docling 集成与实验设计方法，检查研究问题、实验单位、独立重复、对照、混杂和结论边界。最后分别推进小规模 API 课题与无需实验的调研课题，交付按课题需要确定，不默认强制写论文。历史功能验收保留在 Feature Registry 与原证据中，不作为新主线兼容分支。
