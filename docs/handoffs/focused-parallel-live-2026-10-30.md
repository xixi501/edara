# E-DARA：聚焦检索、并行证据与真实运行交接（2026-10-30）

## 2026-11-01 18:47（北京时间）：Proposal v2 审核恢复范围修复并接续

本次状态检查发现第36步 Proposal v2 审核被隔离：前两位 Reviewer 完成且全部检查为 pass，各使用一次字段纠错；第三位原响应已保存，但三处跨来源引用未通过冻结检查。整个动作共用的两次纠错额度误挡第三位。审核进度又改变故障摘要，使同一审核排到第37步。已通过正常 control 暂停同一 execution，revision37→38，零在途；第37步尚未发出新审核调用。

修复复用 R1 独立 Reviewer 槽位和 R2 原 output-correction 次数，每个原 Reviewer 最多两次，容量恢复仍计入；不重买前两份有效审核、不重新生成第三位整份意见。故障材料摘要排除派生资格进度，历史摘要先按原冻结 observation 核验；技术恢复只允许原目标自身的审核进度变化，仍核验原 ReviewPacket、其他审核状态、授权、证据及依赖。普通任务重规划上限、科学 Gate、旧失败和费用不变。

离线相关检查530项通过，最终针对性12项及原恢复／候选到Plan Gate补验7项通过。真实数据库副本的 preview/apply 可接回原第36步且幂等，1348份调用、1349份raw／attempt／settlement、21份审核attempt及全部原失败、预算、配置保留；验证未调用真实模型。首次副本缺少配套topic.json时正确拒绝，补入原manifest后完整验证。验收为 `evaluation/manifests/review-recovery-scope-20261101.json`，源码版本 `9d2522defd2335d3994397f0ef56fa5178c8788eb6653db70e8cedcb4ea5fd56`。

本段记录验收时现场：真实run仍paused/revision38，Topic上限30美元，settled14770685、unknown hold5167090、available10062225 microUSD。原Proposal v2整体尚未通过，第三位只有字段纠错和正式消费通过后才能进入既有Gate。原Core、Idea及Method审核不重做。真实恢复入口与证据在 `staging_root/review-scope-20261101`；仍在独立Plan审核通过后、实验前停止。

修复代码 `30341e381` 已提交并同步。18:47真实只读预检通过后，既有technical recovery保存原失败并将revision38→39，正常resume将同一execution／run接续到running/revision40，worker及默认心跳有效，配置和预算不变。原第36步为technical_recovery_ready，第37步保留维护暂停状态；启动证据不表示第三位纠错或Proposal Gate已经完成。`resume.py`／`resume.sh` 是已消费的revision38启动脚本，不得重发。worker会话 `edara-review-recovery-live`，日志 `worker.log`，启动与预检回执分别为 `started.json`／`live-readonly-preview.json`。五分钟只读监测 `edara-mainline-monitor` 使用该目录的 `monitor.sh`，继续追加原 `mainline-recovery-20261031/monitor/candidate-v3-reports.md` 和 snapshots；仅服务器日志，无聊天定时推送或自动工程修复承诺。

## 2026-11-01 16:57（北京时间）：性能整改后接续原真实 run

性能整改已提交并同步为 `86e1f1a56`，验收见 `evaluation/manifests/local-execution-performance-20261101.json`。同一历史副本完整本地步骤从2822.71秒降到671.86秒；完整观察、审核包和下一Reviewer请求一致，未改变科学标准。验收终态的paused是当时现场，不代表此后未启动。

用户随后明确要求启动。真实库只读预检确认paused/revision36、inflight0、owner已过期、历史预算与冻结配置一致，原unknown占用授权仍有效。正常control resume将同一 `exec-a97e6277b5cf473f9e7e6de2e056ec80` / `policy-4a3fdf1fa90f89d8` 接续到running/revision37，无新run、无预算追加。启动时settled13133007、unknown hold5167090、available11699903 microUSD，总预算仍30美元。新性能索引由正常Runtime初始化建立，原Core、Idea及Method审核保留。

启动后的第34步为 `review_version`，接续已发布的Proposal草稿；启动确认只证明worker与心跳恢复，不能视为Proposal已审核或Plan合格。仍按 `research_plan/plan_reviewed` 在进入实验前停止。初次接续未发送新Reviewer调用，后续实际进度以实时账本和监测为准。

后续接续已实证：17:08首个Proposal Reviewer请求发出，17:10原响应落盘；字段／引用错误经既有第一轮output correction处理，17:11首位Reviewer任务complete，第二位已进入调用。原调用251664与字段纠错241881 microUSD均正常计费并留存，原科学判断和错误不覆盖。见同目录`review-response-confirmed.json`及`first-review-complete.json`；complete仅表示该Reviewer完成，不代表Proposal Gate已通过。

操作证据在部署 `staging_root/local-performance-20261101/live-resume`：`preflight.json`、`started.json`、`resume.py`／`resume.sh`、`worker.log`及结束时生成的`worker-end.json`。worker会话为 `edara-performance-live`，工作目录为源码仓库，仍使用默认真实心跳／租约，未继承离线测量的延长租约。此脚本绑定revision36且为一次性启动；不得照抄重发。后续恢复先核对当前控制版本与owner，经既有恢复入口接续。

五分钟只读监测 `edara-mainline-monitor` 继续复用原 `monitor/watch.py`，追加 `staging_root/mainline-recovery-20261031/monitor/candidate-v3-reports.md` 与 `candidate-v3-snapshots.jsonl`。它只记录、不恢复失败、不购买调用，也不是聊天定时推送服务；tmux不会在机器重启后自行恢复。下文均为此前现场。

## 2026-10-31 16:53 UTC：真实 worker 已恢复

9c4c0c902 已提交并推送。原后继 execution 从 waiting/revision 4 显式 resume 到 running/revision 5；原 run、Topic 和科研轮次不变。edara-candidate-live 的 Python worker 已确认，edara-mainline-monitor 已重启并按 300 秒间隔记录。启动记录为 route-recovery/start-state.json；日志、现场和继续命令见下段。启动时 settled 9685423、unknown hold 2315580 不变，后续按现有 R2 预算调用原剩余字段纠错。旧 result 中的工程错误仍保留为历史，running 状态不能据此判断为再次失败。目标仍是独立 plan_reviewed 后停止，无实验授权。

## 2026-10-31 16:52 UTC：原审核到正常 Policy 决策的恢复链路验收

容量恢复后，实际续跑暴露了两个相邻问题：路由回执的请求哈希不包含写入器后来附加的 round_id，验证器却按整个结果核验；原第 5 步审核未消费完成，但被当作已结束，后续新 Review 被重复科研准入保护拦截。修复统一三个程序路由的请求与轮次核验，继续原步骤、action job 和准入，绕过未完成的父子任务缓存。旧技术失败 outcome 不改写；复用既有 task_recovery_completion 回执，投影当前进度并沿用科研轮次与停滞计数。

最终回归 173 项通过，另有 pass／needs_revision／insufficient 三种原结论的完整恢复测试通过。最终源码真实副本复用原 Reviewer，只调用一次固定的剩余字段纠错，独立结论仍是 insufficient，旧第 6 步过期后进入下一次 Policy Selection。没有真实模型调用；原 1194 份 raw／attempt／结算、60 条 Core、9 个版本、255 个准入、212 个 outcome 和 9 个审核 attempt 全部保留。早期失败、修正及补验见 review-capacity-recovery-20261031.json 的 route_followup，不宣称所有初始运行一次通过。

真实执行 exec-a97e6277b5cf473f9e7e6de2e056ec80 当前 waiting/revision 4、inflight 0；只读预检确认原第 5 步可恢复、冻结路由可验证、剩一次字段纠错。费用仍为 settled 9685423、unknown hold 2315580、available 7998997 microUSD。用户已授权继续，仍须在独立 Plan Gate 后停止，不进入实验。

本次操作目录为既有 candidate-mainline-20261031 下的 route-recovery，保留 replay4.py／copy4、final-regression.log、verdict-matrix-final.log、history4.json、live-preview.json。resume.sh 显式核对 waiting/revision 4 后通过原 PolicyWorkerManager 恢复；worker.log 和 worker-end.json 保存运行结果。具名 worker 为 edara-candidate-live，五分钟只读监测 edara-mainline-monitor 改用本次 resume.py 识别进程；重启后不得照抄旧 revision 启动。

## 2026-10-31 16:05 UTC：Idea 审核字段纠错容量恢复已离线验收

新策略真实 run 已发布一份 Idea，完成三组候选依赖补证及激活。首次 Idea Reviewer 原调用成功，但四个引用字段不符合各自冻结范围；原 24 项判断为 17 pass、5 partial、2 insufficient。第一次字段纠错因 670101 输入 token 加 393216 输出预留超过 provider 1048576 上限而被 HTTP 400 拒绝。执行已合作暂停至 revision 3，无在途调用；原审核、Core Review、失败与费用保留。

修复沿原两次字段纠错槽位记录容量拒绝，在第二原槽位仅降低子调用输出上限至 196608；不重发原拒绝、不重买整份审核。R1 首次消费、恢复和资格检查共用原输出的纠错消费回执；派发与重放共用配置授权检查。真实副本只用一次固定字段回复完成消费，原 24 项判断仍为 insufficient；1194 份原 raw／attempt／结算、60 条 Core 记录、9 个科研版本均保持。原 settled 9685423、unknown hold 2315580、available 7998997 microUSD。

组合验证 603 通过、2 失败；两项分别是测试期间等价 import 清理引起的源码身份变化、旧无重试夹具误用新默认重试策略。最终稳定源码补验 12 通过，R1 再验 63 通过；初始失败记录保留。Registry valid 246。验收证据为 `evaluation/manifests/review-capacity-recovery-20261031.json`。实时库只读预检确认剩一纠错槽、零写入，后续已获用户授权复用并续跑到独立 Plan Gate。

现场目录 `/workspace/edara/staging/candidate-mainline-20261031/context-recovery` 保存 before.sqlite、replay3.sqlite、原错误与全部验证日志、history-check.json、live-preview.json。准备好的 `resume.sh` 复用 PolicyWorkerManager，具名会话 `edara-candidate-live`，工作目录仍为源码仓库，日志为该目录 `worker.log`；`monitor.sh` 复用原五分钟只读监测，具名会话 `edara-mainline-monitor`。启动后以实际 worker 日志和运行记录确认状态，不以本段作为已启动证据。没有实验执行授权。

## 2026-10-31 14:00 UTC：X131 已按用户授权转换并启动

用户随后明确授权按新策略转换、启动、复用已有成果、保留历史费用、恢复五分钟监测，并在独立 Plan 审核完成后停止，不进入实验。沿原 preview/apply 创建同 Topic、同科研轮次的后继 `exec-a97e6277b5cf473f9e7e6de2e056ec80` / `policy-4a3fdf1fa90f89d8`，原 execution 仍 paused/revision 8。转换新增模型调用为 0，原 raw、attempt、科研版本、Core 和结算摘要不变；后继由 paused/revision 1 显式 resume 到 running/revision 2，配置固定为 `idea-first-evidence/v3`、`research_plan/plan_reviewed`。

启动核验时累计结算 9,211,755 microUSD、unknown 占用 1,543,720、可用 9,244,525，上限 20,000,000 不变。具名会话 `edara-candidate-live` 使用原 `PolicyWorkerManager`；入口、日志、转换前快照及回执在 staging 的 `candidate-mainline-20261031/live`（`run.sh`、`worker.log`、`before-transition.sqlite`、`transition-receipt.json`、`start-observation.json`）。原五分钟只读监测会话 `edara-mainline-monitor` 按活动 round 跟随后继，追加 `mainline-recovery-20261031/monitor/candidate-v3-reports.md` 和 `candidate-v3-snapshots.jsonl`；监测器仅写报告，不改变研究状态。没有可用的聊天定时推送工具，本轮由代理持续查看和汇报。

后续错误按既定原则检查：临时故障有界恢复，科学否定走修订，来源不可获取换源或放弃；需要工程修复时保留现场，先离线验证再续跑。上述启动状态覆盖下文验收时“等待启动”的历史描述；运行进展以最新监测和数据库记录为准，不把启动或离线 Gate 当作真实科学完成。

## 2026-10-31 X131 离线验收完成（覆盖下文历史运行状态）

用户已授权实施“简化主链、统一约束与通用恢复”，要求离线验收后只读预览，等待后续启动指令。真实 Policy `policy-55f304787f54cfd1` / execution `exec-25627fca95b74922b06eb406c22efb47` 继续保持第 21 步暂停、revision 8，无 worker／在途调用。Topic 上限 20,000,000 microUSD；结算 9,211,755，unknown 占用 1,543,720，可用 9,244,525。原 Core Review `core-record-b4298d345cfb9562bab3ba041f995ded` 不重做。

本次复用现有引用闭包、ReviewPacket、Policy/R2 输出处理、任务隔离和 technical preview/apply。归档的 Proposal 引用依赖与 Policy 反馈只作复用参照，没有恢复旧存储或建立第二套调度器。新策略把全局 CoreSet 作为索引；来源检查可精确复用，候选应用与反证检查仍独立。工作证据保存在仓库外 `candidate-mainline-20261031` 暂存区；仅数据库副本允许转换和本地消费测试，不影响真实库。

最终组合验收为 557 passed / 212.78 秒，日志 `candidate-mainline-20261031/acceptance.log`；来源暂停恢复及同轮后继到 Plan Gate 的补验为 2 passed，HTTP／输出恢复与状态检查为 54 passed。先前失败记录和定向补验均保留，详见 [X131 验收清单](../../evaluation/manifests/candidate-mainline-20261031.json)。实现提交 `2b7aeec26`，源码摘要 `029750935ec1d346d58dcf2ae7fa3f1df2885f5c0c08d094b15ec848569d574d` 绑定 51 份代码／测试输入；最终数据库副本 `replay-accepted` 使用同一摘要，转换及暂停幂等、两份原来源响应本地消费幂等，新增模型调用为 0。空的正文片段选择保留为无相关材料，不作为支持；原结算、unknown 占用、raw、attempt、科研版本与 Core 记录均保留。以已有 11 个核心构造的候选检查包保留 48 条查询记录，11 项来源检查可复用；相关反证和 needs_more 不改为通过。历史 2 份 Idea／6 份 Method 审核包按原冻结策略只读重放通过；这两项检查没有创建真实新 Idea。

真实 `live-preview.json` 已只读通过，数据库和 WAL 摘要未变；转换预计不调用模型、不释放负债、不追加预算，后继上限为现有可用 9,244,525 microUSD，原检索／纠错消耗继续计数。两个 selection 纠错已用完，不因转换恢复额度。apply 尚未执行；未来获得启动指令后须重新生成预览并绑定当时的 preview ID／control revision，沿原入口创建同 Topic、同科研轮次的暂停后继，再显式 resume。未开始的全局探索不继续购买，原 Core Review 不重做。本轮没有真实调用、真实转换、worker／监测恢复或实验；离线 Plan Gate 不证明真实研究已经通过科学审核。

## 2026-10-31 最新维护：X130

当前接续：第 12 步原 Core Review 已正式 accepted，一次字段纠错费用 13,887 microUSD，未购买新 Review；第 13 步因材料进展转 stale，第 14 步已保存 seek_evidence 选择。检查修复的 ID 时曾额外暂停 revision 6；冻结清单确认该 finding 是完整 CoreSet 级的 deduplication，附带引用不缩小系统检查范围，全部逐核心来源／单位检查、25 项判词及理由均未改变。只读核验见 `syntax-fields/live-scope-verification.json`，没有追加代码、模型调用或改审核状态。现已普通 resume 到 running/revision 7、epoch 85，会话 `edara-syntax-fields-verified`，入口 `run-syntax-fields-verified.sh`，日志 `mainline-recovery-20261031/syntax-fields-verified-worker.log`；五分钟只读监测已重启。结算 8,791,100、unknown 占用 1,543,720、可用 9,665,180 microUSD，上限仍 20 美元；继续原第 14 步，不实验。下文为前一次启动现场。

最新启动：语法／字段恢复实现 `236e6c1e4`、验收 `418342f18` 已同步。真实只读预检确认原任务仍余一次字段纠错、原费用和 20 美元预算不变；同一 execution 已普通 resume 到 running/revision 5、worker epoch 84。会话 `edara-syntax-fields-live`，入口 `run-syntax-fields.sh`，日志 `mainline-recovery-20261031/syntax-fields-worker.log`；启动证据 `syntax-fields/live-start.json`。Workbench 与五分钟只读监测已恢复，监测追加 `monitor/replanned-*`。先通过原消费者处理第 12 步已有响应，不重做审核；保持 `research_plan/plan_reviewed`，不实验。下文为启动前的维护现场。

本次维护暂停：关联新轮已自动处理一次连接超时与一份非 PDF，成功成员保留，经来源修订和独立审核取得替代来源；第 11 步完成 CoreDraft。第 12 步原 Core Review `call-1dc4adae34efed21990dd7a5` 的完整响应含损坏字段头和一处非法 atom 引用，第 13 步已付 inspect 选择保留。当前同一 execution 暂停 revision 4、无 worker／在途。语法恢复复用原 processing，后续字段缺陷进入原纠错；预览／写入标识共用一份映射。最终 561 项通过（206.98 秒），含组合缺陷到独立 Plan Gate；原失败测试、错误副本夹具及失败副本保留。最终副本使用一次固定字段响应，发布原 25 项审核为 accepted，随后第 13 步 stale 并在下一次 Policy 调用前暂停；没有真实模型调用或新 Core Review。全部旧付费表、失败和判断保留，仅指定引用通过纠错回执变化。源码 `fd2eb238`，证据 `evaluation/manifests/syntax-field-recovery-20261031.json`；staging 组 `mainline-recovery-20261031/syntax-fields`，快照 `before-syntax-fields.sqlite`。真实预算结算 8,759,370、unknown 占用 1,543,720、可用 9,696,910 microUSD，上限仍 20 美元。通过真实只读预检后普通 resume；不重审原报告，不实验。下文是此前启动现场。

最新接续：来源否决修复 `e2c680407`、验收 `a86ef279b` 已同步。原技术恢复从 revision 1 追加到 paused/revision 2，原启动器接续为 running/revision 3、worker PID 378715、epoch 83；同一新轮 execution `exec-25627fca95b74922b06eb406c22efb47`。会话 `edara-negative-review-live`，入口 `run-negative-review.sh`，日志 `mainline-recovery-20261031/negative-review-worker.log`；启动证据 `negative-review/live-start.json`。Workbench 与原五分钟监测已更新，仍按新 round 追加 `monitor/replanned-*`。启动时费用不变，先复用原否决再进入来源修订；保持 `research_plan/plan_reviewed`，不实验。下文为修复前现场。

修复前维护：新轮第 3 步来源 Reviewer 有有效 `needs_revision`，因覆盖检查仍要求全部接受准则而被隔离；第 4 步已下载一份候选。现合作式暂停到 revision 1，无 worker／在途。来源否决共用既有 Core Review 原则，接受覆盖与引用检查不变；旧解释回执继续核验。源码 `03dbca18`，最终 210 项通过（217.06 秒），含否决→科学修订→独立审核→Plan Gate；首次 208 通过、2 条过时测试失败已保留。副本复用原 `call-2082f3d06bd6641a0468410f` 零调用发布 `needs_revision`，原失败、费用和全部付费历史保留，后续第 4 步正常 stale。真实只读预检通过。证据在 staging 的 `mainline-recovery-20261031/negative-review`，快照 `before-negative-review.sqlite`；预算结算 8,550,336、unknown 1,543,720、可用 9,905,944 microUSD，总额 20 美元不变。下一步沿原 technical recovery apply 和同一 execution 恢复，不新建轮次，不重审原报告，不实验。下文为此前启动现场。

已启动关联新轮：实现 `9aed1dc21`、验收 `1b54c103a` 已同步；原零调用新轮命令创建 `round-772760576daaeb5ee06e7f4a6ce12ae0`，新启动规划／审核完成后进入 `exec-25627fca95b74922b06eb406c22efb47`、`policy-55f304787f54cfd1`，running/revision 0、worker PID 376608、epoch 82。具名会话 `edara-mainline-replanned-core` 执行 `run-replanned-core.sh`，日志 `mainline-recovery-20261031/replanned-core-worker.log`；原 run 仍 paused/revision 24。源码 `a5041adc`，启动证据在 staging 的 `core-progress/live-start.json`；Workbench 已受管更新。五分钟只读监测仍为 `edara-mainline-monitor`，按新 round 跟随 execution，追加 `monitor/replanned-reports.md` 和 `monitor/replanned-snapshots.jsonl`；不属于聊天推送。启动核验时累计结算 8,460,825、unknown 1,543,720、可用 9,995,455 microUSD，总额 20 美元不变。保持 `research_plan/plan_reviewed`，不实验；继续推进，不把启动当作完成。下文为此前现场。

最新现场：原批次成功恢复，第 45 步评估 sufficient；共 3 sufficient、4 gap、4 个探索／评估耗尽。第二轮 Core 修订仅增加一个核心，保留了全部受阻项，原两次提案不能重置。已在第 46 步合作式暂停到 revision 24、无 worker／在途。新请求冻结必须降级／移出的核心，历史提案仍按原契约保留；全链测试发现候选激活仍被已隔离任务阻断，已接入原隔离回执及静止／费用检查。

源码 `a5041adc` 最终 591 项通过（193.36 秒），含隔离、科学修订、独立 Review、候选激活到 Plan Gate；首次测试 125 通过、1 项发现研究树遗漏，补验 484 通过、1 项为测试初始化遗漏，失败记录均保留。历史副本沿原 `research_rounds.preview/start` 建立关联新轮，零模型调用，原 calls、raw、attempts、settlements、processing、reviews、Core、Policy、jobs 和命令前缀不变；旧轮仍无剩余修订机会。真实只读预检通过。证据位于 staging 的 `mainline-recovery-20261031/core-progress`，快照 `mainline-recovery-20261031/before-core-progress.sqlite`。Topic 仍为 20 美元：结算 8,458,830、unknown 1,543,720、可用 9,997,450 microUSD。按用户允许新 run 的授权，在同一 Topic 中沿已有新轮机制推进；新科学清单仍须独立审核，不改旧结论，不实验。下文为较早现场。

任务边界修复已提交并同步（实现 `78fb014e6`、验收 `54d05b1c6`）。真实只读预检通过后，原批次恢复回执把 revision 21 接到 paused/revision 22，原启动器接续到 running/revision 23；预算、原第 39 步 partial outcome 和故障回执不变。具名会话 `edara-mainline-live-boundaries`，日志 `mainline-recovery-20261031/live-boundaries-worker.log`，worker PID 373756、epoch 80；Workbench 与五分钟只读监测已重启。启动先接回原失败成员，不能据此宣称科学完成；继续以 `plan_reviewed` 为目标，不启动实验。以下为修复前及离线验收现场。

本段优先于下列旧启动快照：第 38 步第二轮 Core Review 已接受；第 39 步一个来源提取因完整 JSON 后附注被隔离，第 42 步另一核心评估 sufficient。第 43 步普通搜索菜单漏扣 Topic 已用额度，第 44 步分组检索准备审核时误用单条 ID，当前 failed/revision 21、无 worker。修复共用检索成员／额度契约，并把审核准备故障接入任务隔离；原技术恢复支持批次成员，旧 partial outcome 和成功成员保留。来源按同任务 HTTP 回执和字节哈希接回已解析文档，不重新下载；块外限制说明保留在处理回执，原科学判断不变。

源码 `d4af313a` 完成 589 项通过、1 个测试编排错误，相关夹具更正后 427 项补验通过；最终组合链 1 项通过（167.38 秒），历史副本 0 模型调用／0 新审核，原 calls、operations、raw、attempts、settlements、reviews 和 partial outcome 摘要不变，停在下一节尚未付费 atomize 前。早期副本因尚无下载／解析绑定而触及禁止网络边界，该失败日志保留；修复后最终副本通过且加载源码摘要始终一致。证据在 staging 的 `mainline-recovery-20261031/boundary-recovery`，快照 `mainline-recovery-20261031/before-boundary-recovery.sqlite`。累计结算 8,346,334 microUSD，unknown 占用 1,543,720，可用 10,109,946，总额仍为 20 美元。下一步完成真实只读预检后应用原技术恢复并续跑；不新建科研记录代替旧结果，不实验。下文为历史现场。

同题多缺口修复已提交并同步（实现 `a86834fa4`，验收 `952f3aa36`）。原恢复 apply 到 revision 20，启动器正常接续到 running revision 21；费用仍为 7,777,889 microUSD，unknown 占用 1,543,720。具名会话 `edara-mainline-live-coverage-gaps`，日志 `mainline-recovery-20261031/live-coverage-gaps-worker.log`；worker PID 362181、epoch 79，Workbench 和五分钟只读监测已重启。先复用第 36 步原草案，再进行后续 Policy 和新清单的独立审核；原已通过 Review 不重买，实验仍禁止。以下为修复前现场。

最新维护：第 31 步第一轮修订 Core Review 已接受并生成 4 项旧评估复用回执；第 32 步正常完成实际 PDF 下载／解析／独立关系审核，第 33–35 步完成探索评估。第 36 步第二轮草案因同一 RQ 有两条缺口说明被隔离，整体自动进入第 37 步；维护已暂停 revision 19、无 worker，第 37 步已付选择保留。小修复删除来源清单、Core 清单和冻结 ReviewPacket 的重复问题限制，保留全部理由。原测试 145 通过、2 条失效断言更新后来源套件 30 通过；新增完整 Plan Gate 1 通过（159.63 秒）。真实副本正式发布原第 36 步、零调用零新 Review，旧费用／原始响应／失败不变，后续第 37 步因新增草案转 stale。副本首次缺少 bootstrap 清单被正确拒绝；补齐后链路成功，另修正验证脚本的 recorded 状态断言，所有日志保留。只读真实预检通过，下一步按原回执接续；不启动实验。源码 `e2a95ca9`，证据 `evaluation/manifests/coverage-gap-contract-20261031.json`；部署 staging 的 `mainline-recovery-20261031/coverage-gaps`，快照 `mainline-recovery-20261031/before-coverage-gaps.sqlite`。累计 7,777,889 microUSD，unknown 占用 1,543,720，可用 10,678,391，总额仍为 20 美元。下列段落为较早现场。

理由措辞复用修复已提交并同步（实现 `13e6c0f5c`，验收 `891f662ce`），只读预检确认原 20 美元预算、原 run 和 `research_plan`／`plan_reviewed` 授权后，已从 revision 17 正常恢复到 running revision 18。当前会话 `edara-mainline-live-core-reuse`，日志 `mainline-recovery-20261031/live-core-reuse-worker.log`，五分钟监测及 Workbench 已更新；第 31 步继续首次修订清单的独立审核，启动时费用未增加。以下为修复前现场。

第 28 步已零调用恢复成功，第 29 步按材料变化失效并保留费用，第 30 步完成第一轮 CoreSet 修订草案（10 项中替换 2 项）。第 31 步已选择新清单的独立 Core Review，尚未发送；发现后续复用错误地比较入选理由原文，已暂停 revision 17、无 worker。小修复只排除 `reason` 比较，所有科学约束和材料继续校验。116 项检查通过，真实只读预检表明 4 项可在独立审核接受后沿用，3 项因限制变化不可复用。证据 `evaluation/manifests/core-reuse-rationale-20261031.json`，源码 `b10c1666`，staging 同组 `core-reuse`。累计 7,252,452 microUSD，unknown 1,543,720，可用 11,203,828；原审核保留、预算不变、仍禁止实验。以下为较早现场。

空集合修复已提交并同步（实现 `6b6272813`，验收 `887e29106`）。真实库只读预检与副本一致，原技术恢复 apply 到 revision 15、正常 resume 到 running revision 16；费用仍为 7,109,681 microUSD，unknown 1,543,720。当前具名 worker 会话 `edara-mainline-live-collections`，日志 `mainline-recovery-20261031/live-collections-worker.log`，五分钟只读监测已重启。优先恢复第 28 步原消费者，再继续第 29 步及后续正常决策；不新建 run、不重审原 Core Review、不启动实验。

最新维护：第 26、27 步均已发布，第 28 步错误引用失败读取 ID，`read_refs.items.enum=[]` 却生成逐元素填值纠错，两个槽位均不可能通过。任务隔离生效，整体已自动进入第 29 步；维护暂停到 revision 14、无 worker，第 29 步原选择已付费返回。修复按冻结 schema 确定唯一合法空集合，将原成员保留为元数据；组合缺陷使用有合法答案的集合修复，旧槽位请求照原字节核验。459 项恢复检查与 18 项科学链路检查通过，包含两条完整 Plan Gate 流程。真实副本经原技术恢复回执发布第 28 步 `needs_more`，零调用、零新 Review，原两次失败、费用和记录不变。证据 `evaluation/manifests/empty-collection-recovery-20261031.json`，源码 `f0004482`；快照 `mainline-recovery-20261031/before-empty-collections.sqlite`，staging 同组 `empty-collections`。暂停时累计 7,109,681 microUSD，unknown 占用 1,543,720，可用 11,346,599，总额仍为 20 美元。以下为较早维护现场。

PDF 修复已提交并普通同步（实现 `819c90a7d`，验收绑定 `6cfd5cc6c`）。只读预检确认暂停 revision 12、无 worker、原预算与授权后，原 execution 已接续为 running revision 13；具名会话 `edara-mainline-live-redirect`，启动日志 `mainline-recovery-20261031/live-redirect-worker.log`，五分钟只读监测 `edara-mainline-monitor` 已重启，Workbench 也已更新。第 26 步复用原付费选择继续独立 Core Exploration；启动瞬间费用和 unknown 占用不变。继续至 `plan_reviewed`，不运行实验。下文为修复前证据。

后续最新维护（优先于下列 revision 11 启动快照）：真实第 24 步对三个历史短查询核心继续补证并完成，第 25 步普通候选失败后自动继续；第 26 步已选择 Core Exploration。检查失败 HTTP 回执发现 arXiv 重定向被客户端追加 `.pdf` 改回原地址，已合作式暂停到 revision 12、无 worker。X127 小修复将身份规范化与实际重定向分开，并通过旧回执证明恢复资格，仍共用每来源三次上限。第 26 步原付费选择在真实副本复用到下一个未付评估边界，零调用、零费用变化；16 个来源重新可有界尝试。90 项相关检查和实际下载器到 Plan Gate 的完整测试通过。原同篇公开 PDF 探测成功约 12 MB，仅在 staging 保存，未写研究库或作科学准入。

源码 `ee1b04cf` 的验收见 `evaluation/manifests/public-pdf-redirect-recovery-20261031.json`；快照 `mainline-recovery-20261031/before-redirect-recovery.sqlite`，检查和探测保存在 staging 的 `mainline-recovery-20261031/redirect-recovery`。暂停时已结算 6,963,984 microUSD，unknown 占用 1,543,720，可用 11,492,296，总额 20 美元不变。原来源失败和原 Core Review 保留；下一次正常接续须使用当前控制 revision，不能重复旧启动命令。

本节优先于下面的 2026-10-30 历史现场。用户已授权实施通用主链恢复，并在离线验收及只读预检通过后继续原 execution；预算仍为 Topic 20 美元，禁止重买已接受 Core Review，普通论文不可获取不向用户索要。

原现场：`exec-cbf8653c72264266a875f942f74e322a` / `policy-6fdb4f9daced1d30`，第 13 步失败，control revision 5、无 worker。第 11 步 gap 和第 12 步评估均有已付原始输出；第 13 步选择已消耗一个纠错槽位。累计已结算 6,258,721 microUSD，未知预留 1,543,720 microUSD 保留。

已在隔离副本把第 11、12 步原输出正式消费，第 13 步仅用最后一次固定 HTTP 纠错 fixture 后派发 4 条查询；未调用真实模型，没有新增 Core Review。全 Topic 的 3 份历史 Core Review 与当前轮的 1 份不能混淆。逐表前缀摘要核验旧调用、operation、raw、attempt、settlement、processing 和科学记录不变。这一结果仅证明离线恢复链，不代表真实研究完成。

旧系统复用：归档的 policy feedback／failure 分类提供设计线索；不恢复旧存储。新字段修复、任务故障和核心修订只扩展当前 correction slots、execution_commands、科学记录及原 Gate。`needs_resources` 继续用于实际授权／资源条件，不用于普通论文下载失败。

最终验收、源码绑定和失败补验记录见 `evaluation/manifests/mainline-recovery-20261031.json`；实现提交 `4ccfdcb37`、验收登记 `3a54d3121` 已普通 fast-forward 同步到 `origin/codex/framework-migration`。用户原 `AGENTS.md` 修改保留。

2026-10-31（北京时间）只读预检通过后，已有 preview/apply 回执把原 execution 从 revision 5 恢复为 paused/revision 6；启动前快照保存在部署 snapshots 的 `mainline-recovery-20261031/before-same-execution-resume.sqlite`。原启动器随后接续到 running/revision 7，预算与未知费用占用未变。原第 11、12 步已付输出待正常消费，第 13 步仅剩一次纠错；是否消费、后续科学状态须看实时记录，不能据启动成功认定已通过。

启动后第 11 步已复用原付费 gap 完成正式发布。随后发现历史任务图查询没有父任务索引，状态构建反复扫描大 payload；经原控制面暂停到 revision 8，补充一个父任务索引和材料窗口确定性排序。36 项升级／窗口检查、34 项冻结恢复／独立 Plan Gate 回归及三份历史付费结果重放通过；原全 Topic 有 3 份历史 CoreReview，当前轮 1 份，重放核验已按正确范围检查。源绑定补充证据为 `evaluation/manifests/mainline-recovery-index-20261031.json`，实现 `88f199461`、验收登记 `dc6722050` 已同步。仅索引的同进程只读快照对比内容完全一致，约 44 秒降到 12 秒。

最新启动：原回执和材料只读预检仍有效、原纠错仅余 1 次、费用不变；`run-live-index.sh` 从 revision 8 接续到 running/revision 9，日志 `live-index-worker.log`。索引已由正常 R2 初始化安装。第 12、13 步在此次接续启动时仍待处理；监测与 Workbench 已重启，不把已保存的旧失败摘要当作当前状态。

开发、验收、只读预检和启动记录在部署 staging 的 `mainline-recovery-20261031`。运行会话 `edara-mainline-live` 执行 `run-live.sh`，日志 `live-worker.log`，工作目录为源码仓库；五分钟只读监测会话 `edara-mainline-monitor` 运行 `monitor/watch.py`，保存 `monitor/reports.md` 与 `monitor/snapshots.jsonl`。监测只记录，不自动修改控制状态或购买调用，也不是聊天推送服务。恢复前先核对现有 worker、控制 revision 和回执，不能原样重复执行已消费的启动脚本。Workbench 已通过受管入口重新加载。

用户最新授权：持续推进到实验启动前，遇错先诊断、作通用且尽量简化的修复，离线验证后继续；必要时可开启有历史关联的新 run。当前接续保留原 `research_plan/plan_reviewed` 停止条件及 Topic 20 美元总额；不得执行真实实验或把新 run 当作重置预算。tmux 不会在容器或宿主机重启后自动恢复。

revision 9 实际推进：第 11、12 步原付费输出发布，第 13 步最后一次纠错后执行 4 条查询；第 16 步数量越界自动纠错，普通下载失败被保存并跳过。第 19、20、22、23 步多次选普通问题评估，理由误把它当作 Core Exploration；现有共享约束漏掉该阶段前置条件。已合作式暂停到 revision 10、无 worker、在途为 0，已结算 6,769,372 microUSD、unknown 占用 1,543,720、可用 11,686,908。

本次小修复新增约束版本 `mainline-task/v2`，普通问题评估和作者动作共享 Core Gate 前置条件；原 v1 菜单不改写。副本重放第 23 步自动 stale 后重新观察，提供 Core 清单修订入口，0 模型调用、费用和全部付费历史摘要不变；已有付费评估跨版本恢复亦保持原判词。快照 `mainline-recovery-20261031/before-stage-alignment.sqlite`，测试与副本记录在 staging 的 `mainline-recovery-20261031/stage-alignment`。当前是否已接续以实时状态为准；完整 Gate 验证和下一次启动另记。

随后相邻检查确认四个历史核心的初始查询为三条，首次评估门槛为四条，旧“先评估才能再搜索”使二者互锁。同一查询约束现允许首次评估前补足差额，仍累计原轮次、查询和费用；新菜单同时提供这些核心的补证与已耗尽核心的修订入口。新首轮最低四条和独立科学 Gate 不变。

本次最终源码 `78e88f7d` 上 328 项检查通过，包括历史短查询补足到独立 Plan Gate；阶段前置条件版本另有五条既有付费恢复／来源失败／fresh Gate 流程通过。最终真实副本重放 0 调用、原全部付费记录和费用不变，旧第 23 步转 stale，四个短查询核心重新获得补证入口。曾出现两次测试夹具接线遗漏和一次回执字段位置检查失败，均保留失败日志并修正后补验，未合并宣称首次全绿。验收见 `evaluation/manifests/mainline-stage-recovery-20261031.json`。只读预检确认原 `research_plan/plan_reviewed` 授权和 revision 10；后续接续沿 `run-live-stage.sh`，不能重复使用已消费控制版本。

真实接续已执行：实现 `d0cb7f22c`、验收登记 `b11450bd4` 已同步原远端分支，245 项 Feature Registry 登记校验有效。原启动器从 revision 10 恢复到 running/revision 11，启动时费用未变；worker PID 355788、会话 `edara-mainline-live-stage`，日志 `live-stage-worker.log`。Workbench 已受管重启，五分钟只读监测 `edara-mainline-monitor` 追加原监测记录。启动核验时第 23 步正在重新观察，尚不代表新科学工作完成。
> 本文是给新对话的当前状态交接，不是新的研究授权。先读部署根目录和源码仓库的 `AGENTS.md`，再读本文。运行状态以最新维护节及实时只读核验为准。

## 0. 先看结论

用户要求实现并验证：

- X120：聚焦检索范围，最多 8 篇核心来源、10 到 20 个 core atom。
- X121：最多 3 路有界并行来源处理和 atom evidence batch。
- X122：科研记忆与运行诊断分层。
- 原暂停 execution `exec-d6b9d32c4d7242e28d033f38d7162fd3` 保持 `paused / revision 39`。
- 不重写历史响应、失败、费用或 Review。
- 真实新轮只在离线验证通过后启动。

上述代码与离线验证已完成，真实 focused round 也已启动。当前运行停在 `needs_resources`，原因不是预算、unknown 或科学 Review，而是已选核心来源无法取得可读取正文，同时系统缺少正式的“来源不可用后替换或人工补件”恢复协议。

当前最重要的系统问题：

1. 已选来源被独立 Review 接受后，如果公开正文不可访问，系统没有来源替换、合法替代 URL 或用户补件流程。
2. `access_blocked / retry_eligible=false` 后没有可执行恢复 Offer，execution 保持 `waiting + desired_control=run`，但没有任何 worker 可以推进。
3. parser 规格只有单槽位，但来源批次按 3 个 worker 启动；一个 worker 解析时，其他 worker 会以 `workspace parser slot is occupied` 失败。后续只能通过新的 Policy step 重试，产生额外 Policy 费用。
4. blocked source 已从 runnable batch 中过滤，不再无限占用后续 batch；但过滤后暴露出的恢复动作缺口仍未补齐。
5. 真实 Workbench 进程曾在较早提交后重启，后续源码更新没有再次重载；使用浏览器或 UI 前应先通过受管脚本重启 Workbench。研究本身不依赖 Workbench 进程继续运行。

## 1. 仓库、服务器和同步状态

正确服务器：

```text
SSH alias: edara-zhongkaixi_tailscale_jmp
repo:      /workspace/edara/repos/framework
branch:    codex/framework-migration
HEAD:      266c0f1cadce1a2c41d5772fd5963f7d722bb728
```

正确远端仓库：

```text
https://github.com/xixi501/edara.git
```

不要使用 `xixi501/E-DARA-autoresearch`。该仓库是旧工作目录，曾因错误工作目录发生过一次无关 push；不要继续向它同步本任务。

当前同步边界：

```text
server/local HEAD: 266c0f1
origin branch:     abdd410
local/server ahead of origin: 14 commits
```

未获得明确 push 授权前不要推送。服务器工作树只有用户原有的 `AGENTS.md` 修改，必须保留。

最终源码指纹：

```text
fd568c7902c3e7649da17a32b6b81936eccf49e7589af20a7c06b8e53fd7962c
```

## 2. 当前科研状态

### 2.1 旧 execution

```text
execution_id: exec-d6b9d32c4d7242e28d033f38d7162fd3
status: paused
desired_control: pause
control_revision: 39
acknowledged_revision: 39
inflight: 0
```

该轮没有被恢复、改写或重新解释。

### 2.2 当前 focused round

```text
round_id: round-c464a27b297660d183de4b5d38898a4f
execution_id: exec-1cb92abd25434188a68839101c229f5f
policy_run_id: policy-f5dc87f186691c46
status: waiting
desired_control: run
control_revision: 12
acknowledged_revision: 12
policy result: needs_resources
error: Required selected sources have no executable reading action
```

当前没有研究 worker、有效租约或研究 tmux 会话。

核心来源进度：

```text
selected: 8
processed: 7
pending: 1
technical_wait: 1
```

当前抽取到 18 个已准入技术原子，但尚未冻结 CoreSet，因此 18 不是最终 core atom 数量。

阻塞来源：

```text
sh-69e595eb6a3b333cf927
https://arxiv.org/pdf/2603.15377.pdf
status=access_blocked
retry_eligible=false
error=ConnectTimeout
```

```text
sh-feaf1d2fbe753eb0f178
https://doi.org/10.2139/ssrn.6562298
status=access_blocked
retry_eligible=false
error=HTTP 302 redirected to HTML, no PDF body
```

第一个是尚未完成的 selected core source；第二个也是当前 required source work 的阻塞项。

预算：

```text
topic limit: 20,000,000 microUSD
settled: 5,394,306 microUSD
outstanding hold: 771,860 microUSD
unknown hold: 771,860 microUSD
available: 13,833,834 microUSD
new unknown: 0
```

其余 771,860 是此前明确保留的历史 unknown，不是本轮新增。

## 3. 已完成的主要实现

实现提交：

```text
abdd410 Focus research scope and parallelize core evidence batches
```

后续证据与 live-run 修复提交：

```text
be7d905 Record focused parallel browser validation
40888cc Fix core source batch cost preflight
6cb59be Fix core source admission round binding
a60865e Align core source admission regression test
8a14be1 Authorize exact core source batch reads
e0dc5cd Correct core source read authorization imports
81db0da Initialize core source authorization fixture schema
f6ad2ea Pin core source authorization fixture policy
e390490 Bind core source authorization fixture decision
d847b69 Fix core source authorization fixture indentation
ad71cb0 Diagnose core source authorization refusals
ac784ff Authorize each core source batch member
944a01d Skip blocked sources in core source batches
266c0f1 Record focused live resource boundary
```

### X120：聚焦检索

- 新增 `edara.research-scope/focused-v1`。
- 核心来源最多 8 篇。
- core atom 目标下限 10，硬上限 20。
- 每核 4 到 8 个新查询、2 轮、4 次读取、2 次独立评估。
- Core evidence 阶段硬顶 120 查询、60 读取。
- 少于 10 个核心必须产生结构化 `core_count_gap`，不能弱原子凑数。
- Core Exploration v2 增加四类关系覆盖账。
- search 后必须先独立 exploration，只有 `needs_more` 才能继续搜索。

### X121：有界并行

- `max_parallel_tasks=3` 已接入实际调度。
- 来源处理和 atom evidence batch 有独立 worker context 和 SQLite connection。
- child jobs、R2 预算、unknown 不重发、结果稳定排序均复用现有执行体系。
- 真实运行观察到 3 个 `core_source_batch_item` 同时运行，worker cap 生效。
- 核心来源读取授权只允许：
  - 当前 exact `organize_evidence` Policy action；
  - 同一 PolicyRun 和 execution；
  - 已独立 Review 接受的 core source batch；
  - 当前批次中的 member hit。
- blocked source 不进入 runnable batch。

### X122：科研记忆分层

- focused round 使用 `policy-observation/v4`。
- 默认上下文只带科研事实、关系、限制、Review findings、gap、必要动作码和预算。
- provider error、JSON 修复、重试、stale 和旧失败仍保存于 jobs/calls/raws/processing。
- 增加窄范围 `model-json-empty-key-array-member/v1` 恢复。
- 原 raw、失败和费用不变。

### live run 暴露并修复的接线问题

1. `process_core_sources` 曾被普通成本预检误要求存在 CoreDraft。
2. Policy science admission 曾把 keyword-only `round_id` 当位置参数传入。
3. core source worker 的 metadata read 授权原本只支持 `admit_evidence`，不支持已审核的 `organize_evidence` batch。
4. 授权曾把整批 hit 集合和单个 worker hit 比较，导致每个 worker 都被拒绝。
5. `core_source_batch` 曾继续返回 `access_blocked` 来源，使 Policy 反复选择同一不可执行工作。

这些均已修复并有回归测试。

## 4. 文档与证据

已更新：

```text
CHANGELOG.md
docs/CONTEXT.md
docs/OPERATIONS.md
evaluation/manifests/feature-registry-v1.json
evaluation/manifests/focused-parallel-memory-20261030.json
```

Feature Registry：

```text
P333-X120 in_progress
P333-X121 in_progress
P333-X122 in_progress
```

保持 `in_progress` 是正确的。工程 Gate 已通过，但没有完成真实 scientific plan_reviewed。

机器侧配置和证据：

```text
/workspace/edara/data/focused-parallel-20261030/launch.json
/workspace/edara/data/focused-parallel-20261030/runtime-config.json
/workspace/edara/data/focused-parallel-20261030/reports/
/workspace/edara/data/focused-parallel-20261030/evidence/
/workspace/edara/data/focused-parallel-20261030/evidence/logs/
```

不要删除这些目录。

## 5. 验证结果

当前源码上的 live-fix 定向套件：

```text
71 passed in 7.31s
```

覆盖：

```text
tests/framework/test_core_source_selection.py
tests/framework/test_policy_source_admission.py
tests/framework/test_policy_science.py
```

当前源码上的 focused fake-provider 全流程：

```text
1 passed in 170.72s
```

目标：

```text
tests/framework/test_fresh_topic_workflow.py::test_focused_parallel_fresh_round_reaches_first_plan
```

当前源码上的 legacy 12 来源 fake-provider 全流程：

```text
1 passed in 219.46s
```

Feature Registry：

```text
48 passed in 0.15s
```

更早还有：

```text
264 passed related suite
128 passed adjacent execution/context suite
17 passed browser read-only suite
```

这些较早结果在 live-run 修复前生成，只能作为历史证据，不能替代当前源码上的 71 项和 focused 170.72 秒重跑。

## 6. 为什么停下来

Policy 最后需要读取全部已选核心来源。当前来源状态：

```text
7/8 processed
1 selected source remains access_blocked
```

系统同时有：

- `process_core_sources` 已不再生成 blocked source worker；
- 普通 `admit_evidence` 对 blocked URL 被 source wait 禁止；
- 没有 replacement source transition；
- 没有用户补件或替换 URL 的恢复 action。

因此没有任何 enabled reading action，最终返回：

```text
needs_resources
Required selected sources have no executable reading action
```

这是系统的恢复协议缺口，不是科学结论。

## 7. 下一步建议

优先顺序：

1. 设计 blocked selected source 的正式恢复路径：
   - 用户提供同一工作的可访问 PDF；
   - 用户提供合法替代全文 URL；
   - 或在明确授权下执行 source replacement，再走独立来源 Review；
   - 不能直接修改旧 source selection，也不能把访问失败写成科学 gap。
2. 修正 parser 容量调度：
   - 单槽 parser 必须排队；
   - 可以并行的下载/admission 前置步骤仍可并行；
   - 不要用 worker 失败后新开 Policy step 代替资源队列；
   - scheduler 应读取 workspace parser concurrency，而不是只读模型账户并发。
3. 把 `needs_resources` 做成可操作状态：
   - 返回具体 source request、原因、哪些是 selected、哪些只是 auxiliary；
   - UI/CLI 提供补件入口；
   - 用户补件后恢复原 execution，不重开 Topic 预算。
4. 处理完来源后继续同一 execution 或按正式来源替换协议派生新执行，重新运行 CoreDraft/CoreReview。
5. 18 个候选原子需要语义去重。当前有多个重叠组，合并后可能少于 10 个独立 core，届时应结构化提交 `core_count_gap`，不能为了数量抬高弱原子。

## 8. 不要做

- 不要自动重试 `access_blocked` 来源。
- 不要手改 source wait、execution status、Review verdict 或费用。
- 不要删除原失败、raw、operation、attempt 或 logs。
- 不要把 18 个候选原子直接称为 18 个 core atoms。
- 不要绕过 Core Review 或 scientific Gate。
- 不要在未授权时 push、merge、改写历史或切换/删除 branch/worktree。
- 不要覆盖服务器上的 `AGENTS.md` 修改。
- 不要把真实 run、日志、PDF、模型响应或凭据提交到 Git。

## 9. 接手后的第一组只读命令

```bash
cd /workspace/edara/repos/framework
git status --short --branch
git log -8 --oneline

PYTHONPATH=src /workspace/edara/runtime/core/bin/python -B -c \
  'from edara.framework.version import source_version; print(source_version())'

/usr/bin/python3 /workspace/edara/runtime/ops/workbench_service.py status
```

然后查询当前 execution、core source projection 和 source waits，再决定恢复路径。不要先启动新 round，也不要先 resume。

