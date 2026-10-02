# 配置、运行、恢复与审计

本文件说明操作方式；研究顺序及授权预算见 [长期计划](plan.md)，领域规则见 [架构](ARCHITECTURE.md)。原始 run、来源、响应和费用放在仓库外。P24-X18/P24-X19 已完成离线工程验收，结果见 [恢复验收](../evaluation/manifests/p24-x18-x19-recovery-acceptance-v1.json)。当前已授权真实续接至设计复核；按下述流程继承稳定成果、登记设计停止条件并继续，Subject 采集仍未放行。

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

## 启动

~~~powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run>
edara-agent research status --run-dir <run>
~~~

run-dir 必须为空，Windows 使用 D 盘仓库外的 ASCII 路径，避免隔离 PDF parser 的路径限制。topic 原文和 reference URL 保存为未核验线索；preflight 通过不代表网络可达、Reviewer 接受或科学有效。

evidence-prefix 和 proposal-prefix 不要求分析镜像或论文编译器；实验目标须核对冻结 Docker 环境及其断网、只读输入、身份和资源限制。Docker 不可用时保留暂停诊断，不在宿主机执行替代分析。具体实验范围由 Policy 提出并经审查，不能由配置模板预定科学结论。

## 暂停与恢复

### 同版本继续

~~~powershell
edara-agent research pause --run-dir <run> --reason <reason>
edara-agent research resume --run-dir <run>
edara-agent research audit --run-dir <run>
~~~

pause 向运行中的新 runtime 提交持久请求；当前响应保存后，在下一发送或调度边界停止。请求/确认按 ID 区分，不吞掉后来的请求。旧进程不能热补此能力。首次 Ctrl+C 同样请求协作暂停，再次中断强制退出后仍按 journal 判断请求状态。

普通 resume 使用该执行分支已冻结的源码、配置和权限，并进行完整审计。已完成调用、已保存响应和批次按绑定复用，不重复结算；索引缺失不影响权威恢复。程序修复需要更换源码时，使用下面的检查点流程。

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

statements_extracted 和 relation_graph_built 使用 v2 检查点描述符，影响声明仍归入 evidence_ready 阶段。新增 Skill 版本只处理后继新操作；已完成前缀必须按其原版本完整审计，不能用新版本继续旧的 prepared invocation。

preview 的 inherited_controls 显示设计边界的继承结果。源分支已有当前有效放行、选定检查点保留同一有效执行卡及生产执行/StateRef、依赖仍有效且当前 oracle 支持时，restore 继承该放行；其他情况保留停止条件并清除旧放行，记录原因。子分支无论是否继承放行都保持 paused，须显式 resume。

以下情况须先处理：不兼容的配置/存储/Skill 契约、损坏材料、后续已作废成果、未知已发送 Subject，以及仍活动的源写入者。恢复中断留下 checkpoint-building.json 时禁止 resume，不手动删标记冒充成功。没有兼容点时再从原 topic 新建 run；当前机制不做任意 Schema 迁移。

### 自动有界恢复（P24-X18）

确认未发送的可恢复连接故障自动等待，沿原请求和预留累计最多 600 秒；等待窗口持久化，重启不清零。符合条件的未知研究调用可在有效恢复策略 v2 下自动建立最多两次同输入替代，分别等待 5、30 秒。旧策略 v1 仍走显式恢复；Subject 未知调用不自动重采样。预算或次数耗尽、非适用故障时保留暂停和诊断。600 秒只约束未发送的连接等待；已发送后的响应读取超时由冻结模型容量对应的 transport 配置决定，另行记录。分批或摘要恢复保持原请求及已成功结果，仍检查当前工作是否允许继续。

旧运行先按检查点流程建立独立 continuation，再在 paused 状态追加明确恢复授权；该入口不改祖先 config，不扩大原总预算，也不解除设计讨论边界或自动 resume。每次自动替代记录原因、原请求和替代链；保留未知调用的原预留，新请求独立计费。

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

真实续接核对独立 continuation、恢复授权及 design_ready 停止条件，沿用原 20 USD campaign，局部验证 1 USD 包含于总额，不能重建账本清零。设计就绪前不放行采集；工程故障时保存实际停点和费用。若修复更换源码，重新预览最近兼容点并创建独立后继，旧分支的失败与尚未提交的响应原样保留。不能在源码已变更后对旧分支直接 resume。

## 材料与上下文排障

Jev 只增强自由选段；完整章节请求保持全文。每篇最多六段，六段以内不调用模型。发送前冻结全部合法候选、批次和费用；每批最多十六题，完整段落不拆分，输入预留 24k、输出核算 4k、余量 4k。超限、缺批、非法答案或预算不足明确暂停，不缩小候选或降级。

已观察到的 score/概率分别保留两位小数，验证按每项 ±0.005 的舍入区间检查可行分布与均值；排序保留原 score。局部评价可在新目录按原请求/响应 hash 只读 replay；截断调用的显式容量补做保留旧失败及全部费用，完整成功或未知调用不能借此重发。

证据提取输入的 parsed_index_sha256s 决定完整来源范围：初始提取绑定所有有效解析集合，定向补读仅绑定选定集合。诊断漏读时检查依赖和这份清单，不能只看最近的解析结果。

单缺口补证还须核对新提取与关系评审中的 evidence_gap_sha256，以及它在原计划中匹配的 atom 和 need。新调用只评审该范围，旧版调用仍可能评审全计划；范围外仍有效的 accepted 关系继续用于 coverage，旧 insufficient 判断保留在历史中。新结果必须覆盖绑定候选全集，不能省略不足的配对。不能把候选池缩小误报为完整计划已满足，也不能按原文相同继承不同陈述的 Reviewer 结论。

显式缺口提取返回空 statements 时，先核对 prepared 中的 gap、atom、need、parsed_index_sha256s、实际批次及已保存响应。合法空结果与来源绑定错误、非法响应、截断或 provider 故障分别诊断。P24-X23 的新提取 v5 可将合法 open gap 的空结果保存为集合 v2；关系评审 v4 以 no_statement_candidates_to_review/inconclusive 返回，不发送 Reviewer 请求。既有有效图参与完整 coverage，连续两次无新增仍按原机制停止该补证路线，缺口不关闭。旧版提取的同版本恢复可复用已 received 响应，但仍会因旧非空契约失败；实现变化须从兼容检查点建立独立后继，旧失败、响应与费用保留。新增 codec 仅复用存储已有的 superset 检查：旧 codec 不得缺失，validator 与 durability 必须相同；复制的 metadata 和事件哈希保持原样，后继仍需完整恢复审计并严格绑定冻结源码。

provider 认证失败 quarantine，限流与暂时故障有界等待；发现和全文能力分开。补证区分 provider 不可用、无种子、无相关候选和全文不全。连续两次无新增 accepted pair 后停止该路线，带开放问题进入设计评审；材料充分、收益低和预算耗尽不能混成一个成功状态。

context-manager/v3 保持 schema v3，优先对支持的列表拆分/续批。history 的 work_coverage 显示工作项、来源与成功/剩余批次；received 批次等待父 Skill 提交，不代表应重发。完整请求仍需满足硬上限，成功批次不能丢失，全部覆盖后才提交父结果。

摘要和独立覆盖响应从 StateStore 复用；跨操作复用还须匹配来源 hash、位置、额度、实现与模型配置。单项不可分割内容过大时可能 context_management_blocked，保留原目标和材料；实现修复后从兼容检查点继续，不能改旧配置或删必需材料绕过。

Policy 选择只能使用所选 Skill 的目录 material_id；compatibility_group 不是 ID。失败反馈应核对 frozen fixed view，不把内部 gap/parsed 引用自动改成目录 ID。相同计划、材料和动作下三次输出错误进入 policy_output_stagnation。

Proposal 实验的结构输出 repair 保持原先冻结的 experiment_scope、scope_reason 及来源绑定，菜单仅提供对应原范围。改变 scope 应通过新的设计决策，不在格式修复中改写。

X27 新决策保存完整 campaign 账本和授权证据，Policy 使用 task 与真实 campaign 的共同余量。状态中的历史 task 余额与捕获时 effective_budget 分别展示，后者标注 as_of_state_ref，不能当作此刻供应商账单。新实验在采集启动和恢复时重新保存 collection-budget-admission，预算不足保留原承诺、已有响应及诊断，新增 Subject 为 0；改额度须重新经过 Policy 决策。未收到且可能已发送的请求保持未知费用，不自动重发。

P24-X26 新版实验在设计前要求 Policy 提交实验承诺。`research status` 和导出中的 `execution_preflight` 汇总当前有效设计的规模、同卡响应复用、费用估算与能力缺口；原实验和修订的科学内容不由预检改写。采集达到承诺上限会保留已有响应并暂停，普通恢复或结构修复不能提高额度。新版本路径仍须经过联合科学审查与原 `design_ready` 放行边界。

新版主动补证把具体问题、用途、目标字段、完成条件和返回节点写入原子 research request；模型响应、返回和预算身份都保留在原账本和状态历史。同方向、同制品类型和字段共享语义额度，改名或换哈希不重新分配费用。普通 chat 与 Jev 检索调用都绑定该额度；实际查询尝试还计入 campaign，因此从较早检查点恢复不能增加三次查询额度。已收到响应按原请求复用；未知调用保留费用，不能作为零成本重试。查询额度归属从 prepared_state_ref 的历史状态读取，原始请求则按调用日志的精确引用读取；请求在该状态之后创建，不能在之前的固定视图中读取它。

真实零结果、来源不可用和覆盖仍有缺口分别返回；返回包含材料引用与原完成条件，不能自动关闭科学缺口。未发送请求撞到金额或跨恢复次数上限时保留明确暂停，不伪造执行或模型回执。扩展实验生成新的承诺和设计；修订与最终联合审查都接收绑定结果及 Policy 目的。先补证再修订可以来自同一结果，各消费者绑定其决策时的意图。 无新增材料的返回沿不可变 Policy turn 绑定原结果动作；请求创建于选择提交之后，不能要求这两个 StateRef 相等。后续修订或扩展仍须产生新的 Policy 决策。以上路径已完成 P24-X26 本轮定点检查；真实设计和反馈闭环单独报告，Feature Registry 在真实交付完成前保留实施中状态。

P24-X25 的新版 Proposal 先生成完整分片，材料和步骤批次截断时优先二分；不可再分的片段才在授权内提高请求额度。每个叶片最多三次实际生成，同一复合操作最多十二次额外恢复调用。新版骨架反馈列出缺少、多余字段及执行目标的错误值；片段仅在自身契约要求的位置携带 schema_version，不自动移除模型多写的字段。反馈版本持久化在原始请求中，审计按保存版本重建；无标记的旧分片仍使用原提示和错误文本。叶片格式修复留在同一组合操作内，保留成功前缀；同一 invocation 重启从原日志复用响应，计数不清零、不重新付费。旧分片版本的整体契约失败仍按原规则标记耗尽。X27 的 parts/v4（设计 v10、修订 v6）按字段责任重开实验与联动修订的局部草稿：完整未验证候选及来源进入反馈，已接受内容只能修改诊断涉及的字段；不可定位的错误不能猜测修复。成功二分决策、叶片计数和额外恢复计数均保留；跨 repair invocation 不另起整轮刷新额度。新版联动修订将完整有效的假设、方法绑定到每个实验片段；假设变化由代码重绑方法引用，受影响片段失效并保留累计调用。旧 parts/v3 的请求、局部诊断和最终失败顺序保持原样。科学材料或修订输入改变后才能开启新组合。每次请求仍经过原日志、费用预留和响应保存；达到次数或额度上限时保留阻塞，不能重复相同请求期待通过。

容量变化使用 `research model-capacity preview --run-dir <paused-successor> --profile <profile.json> --output <preview.json>`，再用 `research model-capacity apply --run-dir <paused-successor> --preview <preview.json> --expected-state-ref '<StateRef JSON>' --reason '<reason>'`。preview 不调用模型；apply 追加独立分支的不可变容量授权，不改冻结配置，也不自动启动。只允许暂停且无活动请求的新后继，绑定原配置、预算、模型身份、状态和能力来源。当前 profile 保留 Proposer 初始 32768，授权上限 131072，窗口 1048576、输出预留 131072、余量 512；输入上限、模型、推理参数、其他角色、Subject 及累计预算不变。

授权、上下文、请求验证、预留、客户端超时和状态使用同一个有效额度入口。实际请求还受剩余上下文、role/任务 token 与 campaign 余额限制。历史状态按当时授权审计；同目录重启保留分支授权，跨目录 restore 后必须重新 preview/apply，不能隐式继承。状态 `model_output_capacity` 显示当前授权引用与有效 Proposer 额度。


PDF parser 使用同一固定 bootstrap 做预检和 -I -B 隔离运行，不依赖 PYTHONPATH。重试身份绑定 PDF、获取索引、配置、parser fingerprint 与来源状态；相同失败不反复建立新解析节点。部分成功只消费成功子集，失败继续作为缺口。

## 科学修订、分析与结果

分析计划 v2 不接收模型提供的权威 expected。采集前 oracle 检查结构化定义；当前参考 registry 为 mean-judgment-v1，支持范围以 oracle_capability 为准。缺口保存为 analysis_capability_unavailable，补足最小参考实现后冻结源码，从兼容点重新通过受影响准入；不能把原课题改成均值示例来绕过缺口。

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

status/audit/export 支持固定 --state-ref；历史查询不混入当前费用。普通运行读取要求源码匹配，跨版本检查点入口提供显式历史检查，不给旧事件补造新契约。rebuild-index 从权威材料重建；指定历史 StateRef 时只建临时索引，删除派生索引不删除请求与事实。

导出包含科学材料、原始响应、调用审计和费用。论文交付包括英文 LaTeX、BibTeX、claim 追踪及 PDF；未完成状态照实导出，不标成科学完成。

## 诊断与验证

先看 status 的 reason_code、未完成调用和预算，再定位制品/请求。engineering_failure 保留异常类型和消息；原生 HTTP 错误在 control/provider_errors 中保存请求引用、账本 ID、错误样本与 hash，旧缺失正文记 unknown，不以再次请求补造。

~~~powershell
python tools/test_runner.py run -- <affected-tests> -q
~~~

默认使用 fake provider 和固定 fixture，临时目录在仓库外。先定点验证，公共契约收敛后按影响范围回归；只有安装、依赖或打包变化时增加安装检查。全量、补跑、Docker 隔离、真实付费研究和论文 PDF 分别记录，具体证据见 [评价与验收](../evaluation/README.md)。
