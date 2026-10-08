# 评价与验收

本文件定义验证方法与证据边界；当前工作顺序见 [长期计划](../docs/plan.md)。[Feature Registry](manifests/feature-registry-v1.json) 绑定功能、实现提交、验收与回退，[Test Catalog](manifests/test-catalog-v1.json) 绑定测试源码。代码存在、组件通过、完整流程完成和科学有效性分别报告。

## 网络恢复与设计暂停验收

P24-X18/P24-X19 已完成离线工程验收。运行源码 `654c498` 的完整回归覆盖 102 个文件：1153 通过、2 跳过、3 失败。三处失败分别为测试目录误带真实 W7 完成标记、恢复说明与旧断言不一致、总计划遗漏 P24-X17 编号；修复后定点通过。补充了各角色中断后重开、Jev 循环消费、提交前后崩溃、已有待采集动作、新设计重新放行和保留替代链的直接场景。补验与全量分别记录，未执行第二次全量。

具体源码、测试节点、全部失败及补验、耗时和边界见 [联合验收制品](manifests/p24-x18-x19-recovery-acceptance-v1.json)。BGE 专用资源与 Tectonic 两项仍跳过。Jev 的补测重新装配 Store、循环、client 与 ledger；独立 OS 进程覆盖来自公共调用、传输与 CLI 测试，不声称单独完成了 Jev 子进程矩阵。测试使用 fake provider，不能当作真实网络延迟或科学完成。

上述工程验收阶段仅保留 run06 #547 的只读预览，未启动真实后继或新增 API 费用。随后获准推进真实研究：run08 从该稳定点继承 18 个接受原子，保存 77 条证据陈述，完成 108 个候选关系中的 54 个后，Reviewer 响应超时。替代准备因 native context 将原 StateRef 与当前状态混淆而失败，暂停于工程故障，未完成设计，Subject 为零。原失败、响应及费用保持不变；此次修复和补验单独记录，不能追溯算作原验收覆盖。

针对该故障的补验：篡改与绑定测试 14 项通过，原上下文 Gate 26 项通过、1 项因未准备 BGE 资源跳过；分批/摘要恢复首轮 6 项通过，补正摘要 fixture 的 native validator 后相关 4 项再次通过。受影响的 11 个文件回归 174 项通过、0 项跳过、0 项失败；此次未重跑全仓库回归。源码与证据哈希、原失败和覆盖限制见 [修复验收](manifests/p24-x18-managed-recovery-fix-v1.json)。

## 既有检查点验收（P24-X17）

| 验证 | 实际结果 |
|---|---|
| 完整离线回归，运行代码 bde9557 | 98 个文件：1089 通过、2 跳过、3 失败；17 项新增检查点/暂停案例全部通过，包含在总数中 |
| 文档修订后，0e21d73 | 14 项通过，替换两项要求禁止跨源码恢复的旧断言 |
| 相同运行代码单独复跑 | 恢复用例 1 项通过；原并行回归中子进程超过 180 秒，未修改时限 |

原失败保留，未执行第二遍全量。两项跳过依赖 BGE 专用资源和 Tectonic；本轮无真实 API 调用或真实后继研究。源码、命令、耗时及结果见 [P24-X17 验收制品](manifests/p24-x17-checkpoint-acceptance-v1.json)，不能据此宣称真实科学闭环完成。

## 单缺口补证与处理中间点验收（P24-X20/X21）

本轮完整离线回归覆盖 106 个文件、1218 项测试：1210 通过、6 失败、2 跳过。五项失败来自 fake Reviewer 扩大了原测试的可信证据集合，一项来自仍要求五个检查点的旧文档断言；修复后六项分别通过补验，另有 31 项直接消费者通过。未重跑第二遍全量，原失败及 BGE、Tectonic 两项跳过保留。

[联合验收制品](manifests/p24-x20-x21-evidence-recovery-acceptance-v1.json) 绑定实现提交、实际测试源码字节、Git 行尾规范化差别、逐项补验及独立审查。对暂停的历史运行完整审计了 2193 个事件，数据库和 StateRef 不变。陈述提取与关系图检查点只表示处理完成，不能替代科学准入；单次审计计时不作为提速证据。本次是工程验收，真实后继及设计完成另行记录。

## 执行与记录

所有 pytest 通过 `python tools/test_runner.py run -- ...`，默认 fake provider 和固定 fixture。先定点验证，公共契约收敛后按影响回归；只有安装入口、依赖或打包变化时增加安装检查。测试通过且没有新疑点，不重复扩大范围。

每次记录实际命令、源码和材料 hash、配置、环境、资源限制、样本范围、失败、重试和跳过。全量与补跑分开，补跑不能抹掉初次失败，也不累计成额外覆盖。安装复用已有依赖不等于干净环境解析；离线容器检查不等于真实科研。

请求/返回模型、提示词和评分版本须可追溯。响应复用、索引/向量缓存、判断缓存和 provider 缓存分别记录，不可观察为 unknown。准备、网络、持久化与后续研究分别计时，重放不算真实延迟，不从多次输出中挑最好结果。

原始来源、真实 run、模型响应、费用、PDF 和本机日志保存在仓库外；仓库只收代码、声明及可共享的结构化证据。

## 恢复与控制验证

同版本恢复固定 StateRef、源码、配置、模型和输入身份。跨版本通过显式影响声明和稳定检查点，在独立执行分支完整重放；测试保持运行源码不变，文档修订与运行逻辑修订分别记录。

P24-X17 覆盖五个稳定阶段、最近兼容点、前缀复用、科学失效、阴性评审、源写锁、损坏材料、恢复提交前后中断和计费血缘。采集后恢复应不增加 Subject 调用；未知 Subject 阻止自动重做，原失败和预留继续保留。暂停测试检查响应先保存及请求/确认 ID 竞争。

P24-X22 绑定后继分支的完整 Skill 清单。核心 fake provider 路径保留旧版陈述提取，再以新版预览恢复并执行新版关系审查，最后完整审计通过。首轮为 3 通过、1 失败（新增测试暂停时漏填诊断），修正测试准备后受影响检查 23 通过；原日志保留，未重跑全量。验收只证明离线恢复契约，真实 restore 与研究启动留给后续交接。

journal 检查发送前后、响应落盘后和科学提交边界；已保存响应、成功批次不重发、不重复消费或计费。删除派生索引后，审计、固定历史及恢复仍可用。独立、同步与顺序 Subject 协议保持其冻结历史；不同重复不按输入相同而合并。

## 文献、上下文与 Jev

四源检索验证健康零结果、provider 不可用、无相关候选和全文失败的区别；metadata 不能晋级为 Evidence，科学补充须经过全文、原子和关系复核。补证停滞、开放问题及有限评审预算须有实际终止路径。

P24-X23 的空观察验收须覆盖：v1 和非证据集合仍拒绝空值；只有合法显式 open gap 的提取 v5 接受空 statements；错误绑定和初始全计划提取仍拒绝；关系评审 v4 零候选不调用 Reviewer，并提交空关系及 inconclusive 观察；既有有效图和完整 coverage 保留，连续两次无新增停止补证路线且缺口仍开放。历史 Skill、失败响应和累计费用保持原样。上述条件是验收要求，实际通过项以 Registry 绑定的新证据为准；空响应不能证明材料充分或真实设计已经完成。

大型上下文覆盖受审摘要、无损引用、列表拆分续批、非法条目局部修复和持续截断。末段反证遗漏或跨批矛盾应被发现并进入修订；覆盖必须基于完整原目标，不能靠缩小材料假装成功。固定 fixture 只证明工程路径，不证明真实摘要质量。

Jev 验证完整候选、完整章节、合法 ID/评分/模型身份、同分顺序、超限分批、缺批禁止提交、usage、费用和失败恢复。局部对照使用 run41 冻结的三篇、86 段和原问题，每篇最多六段，比较词项、普通模型及 Jev。旧选择不是答案，后来 accepted atoms 不进入输入。

独立 Reviewer 不知道方法身份，标注相关性、关键限定和反证并保留争议。报告漏选、选中文本量、下游有效原子、费用与耗时；严重漏选先修订，小样本不宣称总体性能提升。局部验证 1 USD 包含在总额 20 USD 内，失败及未知费用照计。

局部评价按原请求/响应 hash 只读复用；只有明确截断的调用可在新评价目录显式增加输出额度，保留替代关联与旧费用。完整成功或未知调用不得借此重发，缺失的历史计时保持 unknown。

### 方向检查点旁路小试（P24-X26/X27）

新版 capture_v2/preview_v2/run_checkpoint_v2 区分完整权威快照和四维评价视图，记录每维必需材料、来源、覆盖与未包含内容。Evidence 共享一次，包含适用证据、反证、限制及未决问题；过去预检只取检查点当时保存的材料。Jev 与盲审使用同一冻结视图，当前 Policy 选择单独对照，评价不写生产状态。 新版旁路盲审读取原 source capsule 的精确模型别名授权，并核对 billing_policy；旧旁路默认仍严格匹配。身份校验失败但响应已保存时，在离线补充源码上复用原响应，保留原失败报告及已结算费用。

json-utf8-bytes-plus-framing/v2 无损编码用于发送、输入上界计算和回放，24K 授权不变，旧默认 ASCII 算法保留。只按独立完整评价问题分批，不把片段分数平均为整体判断；单问题必需材料装不下记 input_capacity_exceeded。missing_material、budget_insufficient、no_valid_response、low_confidence 分别保留。新旧版本共用原小试次数和费用身份，恢复不重置0.10 USD额度。首试先用一个检查点、一个实际候选，缺可执行材料不评分该维；没有后续实验结果不声称预测准确。

`evaluation/direction_checkpoint.py` 从固定 StateRef 的已提交候选、方法、设计和分析提取当时可见材料；生产 Policy 选择单独保存，不进入 Jev 或独立盲审输入。四维评分分别保留分布、置信信息和分歧，缺必要材料标记 `not_evaluable`。调用设置须匹配来源 run 的冻结 campaign 和模型。

最多三个检查点、每点四个已有候选；没有完整设计或结果时不补造快照。新增费用 0.10 USD 内含于原局部与总预算，按实际与未知请求累计。同目录恢复复用保存响应；换目录不允许借机重发，当前不会自动定位其他目录的响应。报告保留原始回执、耗时和失败，没有后续结果时不宣称预测准确。fake 定点测试只证明工程隔离与恢复，真实小试另记。

## 科学分析与研究闭环

离线完整流程从原始 topic 进入实际 Policy、Kernel 和 journal，覆盖两种题材、联合设计评审、补证/局部修订、API 采集、主分析、独立复算及结果后的合法动作。论文路径另行覆盖；论文不是每次研究的强制终点，不用手工插入中间制品替代实际流程。

分析 oracle 在采集前检查完整定义，固定参考代码产生 expected，实现及代码 Reviewer 看不到答案。参考案例须检出共同错误；两个实现分别通过代码检查和案例后，在同一冻结 Docker 环境分析真实数据。复算使用冻结单位、分析单位、样本、缺失规则、比较、不确定性及容差，不一致不能平均或择优。

真实闭环要求真实数据、可核验分析、独立结果 Review，以及实际执行的合法下一动作。positive、negative、inconclusive 与 scientifically_valid 分开；科学拒绝经研究修订解决。工程阻塞和预算停止单独报告，不作为闭环完成。

真实运行只在当前授权、暂停状态和原累计预算允许时推进，修复后优先从兼容检查点继续。自然发生的路径与离线注入分开报告，未发生的恢复/拒绝不能编造成真实观察。真实续接已获准推进至设计复核；具体停点以绑定源码的运行记录为准，离线通过不能替代真实完成。

纯写作修改不能重跑实验，方法或统计变化返回对应科学修订。实际 Tectonic 生成并核对 PDF 才证明论文交付可用；模拟编译只验证接口。独立质量 Judge 的输入与答案不进入研究 Store 或记忆，单题观察不与外部多题均分排名。

## 性能与历史证据

~~~powershell
python tools/state_store_v2_benchmark.py --output-dir <new-external-directory> --research-counts 1 10 30
~~~

基准记录权威/派生存储、正文读取与编码、请求估计、完整审计和重建耗时。无变化刷新要求零正文读取及新增编码；历史规模基准不证明语料扩大或整条研究流程的性能，并发负载不当作独占耗时。

| 历史记录 | 适用范围与结果 |
|---|---|
| [P24-X10](manifests/p24-x10-engineering-acceptance-v1.json) | 当时验收截止联合设计评审；早期分组失败及补跑保留，最终全量 772 通过、2 跳过。真实证据提取曾因重复 qualifiers 暂停，不能算研究闭环 |
| [P24-X11](manifests/p24-x11-context-acceptance-v1.json) | 上下文工程验收采用全量 812 通过、10 失败、2 跳过，再修复并定点补跑；不是一次零失败的全量 |
| 发布基线 a0a28f3 | 历史全量 998 通过、3 失败、2 跳过，修复后定点通过，未做第二次全量 |
| 迁移与早期阶段 | P24-X1—X8、T1—T13 及后续各阶段由 Registry 和冻结报告定义，不要求当前 runtime 执行已移除的旧入口 |

BGE 专用资源和 Tectonic 导致的跳过须注明，不能算通过。原始失败、旧运行和历史评价保持原样；历史限制不继续约束已经批准的新实现。

P24-X28 只做受影响范围验收：字段归属与补丁权限、真实规模无损输入、helper 子步复用及活动时限、逐响应草稿回放、完整历史修复续接与唯一谱系、预算及反馈接口。JUnit、独立复核与实际受测源码 hash 一同冻结；历史失败保留，最终通过证据不能用不存在的报告或重复次数代替。真实下一请求的零发送重建只证明容量可行；正式续接审计、真实生成和整体科学接受分别记录。

P24-X29—X31 的定点验收使用不同题材的固定 fixture 和 run18 冻结大输入。依赖覆盖须检查缺失、错误引用、非局部限定、传递依赖、真实请求超限以及 inherited execution/compound 次数耗尽；混合 Proposer/Reviewer 请求与回执按真实角色审计，成功 analysis 不重生成。Policy 已知无可执行动作时新增 Policy 调用为零，旧版本按原语义回放。

分批 Review 验证完整来源读取、独立覆盖、跨批反证与冲突指标、旧异议保留、必要原文回读、最终裁决来源及费用／次数跨重启累计。漏读、核验未完成、未解决冲突、处置无来源或最终输入超限都不得 accepted。测试只验证工程契约，不把 fake 模型的通过视为科学有效性或分批审查等效性的证据。

审计缓存验证完整与尾部结果一致、哈希正确但业务非法的尾部、旧对象／外置 blob／投影／checkpoint 损坏、源码与验证器变化、缓存中断、恢复费用和次数不重置。首次完整审计、命中扫描和尾部重放分别计时；共享机器上的定点测试耗时不作为真实 run 的提速结论。保留首轮失败及修复后补验，源码与结构化报告一并绑定，不重跑无关全量或 wheel 检查。

P24-X32／X33 分别记录开发工作策略和完整离线研究链的验收。至少覆盖首次工作超过历史 3／12、无进展重复、跨批反证、旧异议保留、科学拒绝与修订重审；repair、重启和重分包保留原工作、费用及失败。新 native 设计链必须实际消费新设计、依赖覆盖、分批 Review 和执行卡，旧长链不能代替。 格式转换回归须保留旧无效草稿和实际调用、拒绝改动科学内容，并验证新的步骤输入仍绑定独立覆盖。分析格式恢复要验证超过三次的不同实际修复，以及相同义务重复失败后 resume 零新增调用。设计停点源码升级要验证受审材料不变、同一 campaign 串行归属、完整审计与采集门禁；未放行科学修订须实际回到新设计停点。后续离线执行必须用正式 Docker 路径和独立分析参考验证，检查阴性／不确定结果与下一动作真正落地。真实 run18 的受审设计和实测费用独立记录，不能以 fake 测试通过代替。

Structured wire validation checks exact JSON types, Unicode, list order, reserved-key literals, reference integrity, canonical reconstruction, historical wire replay and unchanged work accounting. Request byte savings are measured separately on frozen real inputs; engineering checks do not establish scientific equivalence of model reading behavior.


### P24-X34 通用容量与金额预算验收

定点测试使用 `test_unified_capacity.py` 与 `test_unified_capacity_native.py`：两组端点容量配置、累计调用／token 仅统计且美元预留仍硬阻止、未知请求费用继承、空正文／部分正文截断、共享扩容与无进展停止、正式 repair 继承失败 Reviewer 和成功材料、旧对象损坏仍由完整性扫描检出。历史模型预算、既有容量授权、有效预算投影、审计缓存与明确端点拒绝路径按影响范围回归。所有 pytest 均经 test runner；失败与修复后复测分开记录。

`test_finish_interrupted_repair.py` 覆盖 repair 已提交后发布中断的独立进程恢复：沿原 claim、同一冻结源码完成审计和发布，拒绝源码或标记漂移，保留费用、调用和源头；重复完成不创建新的后继。

真实验收单独保存源码冻结、最新暂停头、repair preview/apply、实际请求参数、供应商输入／推理／最终输出用量、结束原因、费用和耗时。fake/native 测试不证明真实端点接受容量，也不证明科学审查通过。查询计时分别记录首次与同快照重复读取的次数、字节数和耗时；完整审计及端到端准备时间另外实测，不用查询倍数替代。受审设计之前保留科学阻塞，实验放行前保持真实 Subject 为零。


P24-X35 的定点验收覆盖完整来源生成、超限分批选择、直接整体审查与历史异议保留、正式修复继承、连续科学轮次及重复动作后的 Policy 选择。原生测试使用两种题材和 fake provider，包含拒绝、修订、重审、执行卡和设计阶段持久暂停。真实输入的容量探针与端点实际执行另行记录；工程测试不能代替独立科学裁决，也不能证明分批审查与单次全文审查的科学效果等价。

P24-X36 使用 `test_received_review_repair.py` 验证已收响应的正式 repair、零新增调用消费与消费后容量重绑；`test_policy_evidence_need.py` 验证原文绑定、实际补证和返回；`test_evidence_need_progress.py` 验证来源进展与累计金额；`test_probability_analysis_registry.py`、`test_subject_schedule.py` 验证概率主／参考计算及统一请求轨迹；`test_joint_design_native.py` 验证两种题材的完整设计链。旧请求的真实保存响应须单独重建并核对，真实最终科学接受须由真实 Reviewer 回执证明。fake 测试不授予实验 release。


Evidence-pair ranking preview (P24-X39) freezes the full candidate pool, rubric, top-three tie order and per-need payload batches before scores are available. The dedicated prepare/execute/replay runner writes only append-only paused-evaluation grants and results, using the existing journal, transports, network records and campaign ledger. Production selection remains disabled until quality and efficiency gates pass. Every known accepted pair must survive top-three selection; a failure stops further evaluation and activation. Reviewer requests contain no scores or selection-method labels. Only explicitly authorized limit amendments may increase the comparison suballocation or network ceiling, without changing the original cumulative budget. Admission must include the possible blind-review union and the predeclared omission audit, reusing identical existing judgments. Record exact scoring request counts separately from score-dependent review upper bounds. A work-quota failure blocks execution even when the monetary campaign has remaining funds. No evaluation result is a scientific relation or Gate outcome.
