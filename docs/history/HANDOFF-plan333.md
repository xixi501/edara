# E-DARA 交接：第31次已停止，直接修复完成，暂不启动新 run

更新时间：2026-10-17（Asia/Shanghai）。

## 1. 新对话先遵守的最新指令

用户最后要求：“先不用再跑新run了，目前的问题你修复一下，然后收尾当前工作，写一个用于给新的对话看了继续工作的交接文档。”

因此当前停在**修复、定向验证、记录和交接完成**。不得因历史启动授权、旧脚本或本文件中的后续建议直接启动第32次，也不恢复任何旧停止 run。等待用户明确授权继续真实运行。

长期主目标仍是：框架迁移后跑通真实流程，得到完整、当前版本、独立审核通过的 Proposal。候选被有效否决属于正常科研过程；科学问题交 Policy 补证、修订和独立复核。程序不能改 verdict、代填科学结论、关闭问题或降低 Gate。

保持五篇原始 PDF、原 campaign 和共享账本；生成／外评／总额24／6／30 USD累计约束不变。失败、摘要、格式修复、未知请求与预留都计入。不开真实科研实验，不新增案例、付费探针或消融，不推进在线 Rubrics 演化，不启用定时唤醒／自动重启／跨尝试自动接续，不 push／merge。

本文件已清理旧交接中相互冲突的“当前”叙述。历史事实保留在运行目录、已有 manifests 和 Git 历史中。

## 2. 当前仓库与源码

- 实际工作仓库：D:/E-DARA-framework-migration。不要误在 D:/E-DARA-autoresearch 的旧实现上修改。
- 分支：codex/framework-migration。
- 本轮直接容量修复提交：4255c17e4b2f23f9f1726eaf027846dff324e3a0。
- 当前生产源码指纹：43604c195ae0c99699443fe0194f4af5e4eedfb0275276b1aecba0bb92c58af8。
- 最后交付记录提交：e62ab00693eb3a04d29132dbf450ab6419a41d79；后续若只有文档／manifest变化，生产源码指纹不变。
- 收尾时工作树应干净；本机交接文件 HANDOFF-plan333.md 被现有 ignore 排除，留在本机供新对话读取。
- 旧第31次冻结源码是 da62ee9d2a1c81332c2a611b661f35509db24f05／409d3ca567fa6a2976a5e3c21c418edf3e350889ab3cadf5d8df340d59ca7992，不能当成当前修复已安装。

先读 AGENTS.md、docs/docset.json，再按需读以下权威入口，不必重扫全部历史：

- [README](D:/E-DARA-framework-migration/README.md)
- [当前计划](D:/E-DARA-framework-migration/docs/plan.md)
- [架构契约](D:/E-DARA-framework-migration/docs/ARCHITECTURE.md)
- [操作与恢复](D:/E-DARA-framework-migration/docs/OPERATIONS.md)
- [评价说明](D:/E-DARA-framework-migration/evaluation/README.md)
- [P333-X13工程记录](D:/E-DARA-framework-migration/evaluation/manifests/p333-raw-source-review-engineering-v1.json)
- [真实运行记录，现含第31次](D:/E-DARA-framework-migration/evaluation/manifests/p333-stage6-live-pilot-v1.json)
- [Feature Registry](D:/E-DARA-framework-migration/evaluation/manifests/feature-registry-v1.json)，本次登记 P333-X13。

## 3. 本轮已经修复的内容

### 3.1 只有文字、缺结构字段的来源审查完整重提

实现提交929c1a0c65c92c4dc1b8044f0536fa7be0f26c49，已本地集成。

- 来源 Reviewer 原稿缺少 kind／reviews 等字段时，派生 review_shape 精确反馈。
- 若已有格式纠正，按 format.original_operation_id 找唯一原稿；失败格式稿单独保留、完整交付，不能把它当原稿或正式结论。
- 原冻结任务包、对象和原文必须实际出现在原逻辑请求及 provider-facing 请求中。截断、歧义、外来对象／引用、已有正式结论不能取得新抽样机会。
- Policy 从原 review 菜单选择完整重提；Reviewer 自己补齐和修正未提交判断。程序只报告字段路径、类型、覆盖和来源约束，不从叙述推导 verdict／理由／引用。
- 原模型、工具权限、对象范围和预算作用域不变；模型、摘要、格式及明确未发送的历史尝试、工具和费用都从剩余额度继承，已用纯格式机会不刷新。
- 相同缺陷按对象＋字段＋类型识别，换措辞／顺序／ID不刷新机会；严格缩小的缺陷可继续。有效科学负评进入原补证／修订流程。
- 没有新建重试控制器、跨run恢复API、SQLite表或另一套科研返工系统。

关键文件：

- src/edara/framework/storage/source_review_feedback.py
- src/edara/framework/storage/review_corrections.py
- src/edara/framework/storage/review_diagnostics.py
- src/edara/framework/domain/science.py
- src/edara/framework/domain/science_output.py

### 3.2 可读却未分配对象的误审

第30次暴露的直接修复提交ba2bf5482362dd9be38cd3cdc7989b998aa870cd。

- package.artifact_ids 中可读、但不在 review_artifact_ids 的额外判断，记为 review_coverage／not_assigned，可走原范围完整重提。
- 真正越过可读授权的对象仍为 review_scope，未送达的引用仍拒绝。
- 不由程序删掉额外判断，不扩大assigned集合，不给额外端点正式verdict。
- 实际工具schema枚举原assigned IDs；原必要 uncertain 引用仍逐项检查。

### 3.3 第31次重提输入的重复正文容量阻断

修复提交4255c17e4b2f23f9f1726eaf027846dff324e3a0；当前生产指纹43604c…58af8。

原问题：ContextBuilder 的必读正文已经去重，但 original_source_review_submission.readings 又对每条原回读附上相邻完整正文，产生大量精确重复。

直接修复仅复用现有“唯一 ref／text 正文＋context_span_ids”的表示：

- 新增公共纯函数 unique_readings，同用于必读正文和原审查回读。
- original_reading_span_ids 保存原回读顺序。
- readings_encoding=unique-span-bodies/v1 说明还原方式。
- 全部正文、完整引用、来源质量标记、字符映射、邻接关系、原审查回复和诊断保留。
- 只出现在邻居中的正文也保留；同不可变段落的正文、ref或邻接冲突即拒绝。
- 不改存储记录、输入估计器、模型能力、输出上限、超时规则或账本。

主要改动：src/edara/framework/context/builder.py；对应测试见 test_context_science.py、test_raw_source_review_rework.py。

## 4. 第31次真实运行的准确停点

- run_id：06fdd1e08cca424b892830172a89b1e6。
- 启动根目录：D:/E-DARA-framework-data/runs/stage7-provided-20261017-attempt31。
- 共享workspace：D:/E-DARA-framework-data/runs/stage6-live-20261014/workspace。
- campaign：stage6-proposal-development-20261014。
- 前驱第30次：8ed24e4a8f634c02ba6fc42b38d632f7。
- 第31次主进程session76680已经exit0，run stopped=true；没有后台真实运行，也未创建第32次。
- 真实模型仍为DeepSeek生成／Policy／摘要、AutoDL GLM独立Reviewer。
- 新容量修复没有安装进第31次环境，没有对它执行旧任务恢复／重发。

实际链条：

1. 五篇导入，形成38条science_artifacts，296条science_reads。
2. 第一次来源审查分配15对象；稿件虽然有结构字段，却对5项仍含必要 uncertain 原引用的对象尝试 accepted，整批提交被来源Gate拒绝。
3. 正确的失败码是 uncertain_source；这份稿件没有成为正式科学结论。
4. Policy确实选择了同15对象、同GLM的完整重提，继承64→63次模型额度及64次工具额度。
5. 完整原稿和5条诊断进入prepared_context，但重提第一个请求因 context_capacity 在发送／入账前阻断；child operations=0。
6. 因而不能说重提Reviewer已经收到原稿或已经完成复审。0正式来源审查、0可用关系、0候选、0Method／Plan／完整Proposal。
7. 本轮没有acquire、外搜、fetch或格式修复。Policy停止理由中所述外搜／旧材料历史来自先前run；也错误地把两个任务都说成context_capacity。以实际记录为准，原始停止文本保留不改写。
8. 最后保存的合法菜单只有stop。没有完整Proposal，不具六请求外评资格，外评0/6、缺失分数null，不填0。

必要引用的来源质量仍需模型依法处理：加一条可靠视图不能取消仍被采用的原不可靠必要引用。不得直接清除uncertain标记或把未提交accepted稿当成正式通过。

## 5. 容量故障量化与修复后的零发送证据

第31次原输入：

- 98条原回读，207条邻接边。
- 305次正文出现，实际127个唯一正文；29个仅在邻居中出现，必须保留。
- readings原占415115 bytes；完整prepared_context占961591 bytes。
- 按原系统消息／工具／参数投影，即使只留1个输出token，wire仍1043563 bytes，保守input_bound1044587；含4096 margin后超过1,000,000边界48684。
- 这是本地保守UTF-8字节＋framing估计超限，不是供应商返回“实际tokens满了”。不能混称模型实测输入token数。

当前修复后的保存输入零发送预览：

- 全部127正文、98顺序、207邻接边精确还原，其他完整上下文字段与原稿逐字段不变。
- readings降至180965 bytes；prepared_context降至732127 bytes。
- input_bound=796180（仍是保守字节上界）。
- GLM max_tokens=131072，使用当前已授权上游能力的最大输出。
- timeout_seconds=1800，费用预留上界149289微美元。
- 原剩余模型63次；原24／6／30 USD、旧未知预留和当前账本继续生效。
- 0发送、0新预留、0费用变化、0新run，旧checkpoint不变。
- 该预览证明这份保存输入可以准备，不证明未来不同上下文一定放得下，也不证明Reviewer会给出正确科学判断。

证据：

- [第31次只读停点索引](D:/E-DARA测试/p333-attempt31-readonly-review/stopped-rework-capacity-index.json)，SHA256：5f2c58aa976dbd53fd95e82e31892bf32afe5186dc663969bc3e340c99063811。
- [去重后零发送预览](D:/E-DARA测试/p333-attempt31-readonly-review/unique-readings-zero-send-preview.json)，SHA256：e3fa5db1b9a103856ccb07dcb42c9ff6d02a0e97ee0aa2c0388a5cc944438624。
- 可复现预览脚本：D:/E-DARA测试/p333-attempt31-readonly-review/preview-unique-readings.py。它只读旧公共输入和账本，不执行旧任务，不是运行授权。

## 6. 测试与唯一终态核验

最新直接容量修复运行：

    .venv/Scripts/python.exe -X utf8 -B tools/test_runner.py run -- tests/framework/test_context_science.py tests/framework/test_raw_source_review_rework.py tests/framework/test_source_review_rework.py::test_real_worker_receives_feedback_and_insufficient_review_opens_existing_gap_route tests/framework/test_source_review_assignment.py --junitxml D:/E-DARA测试/p333-review-readings-first.xml -q

结果：34 passed。使用仓库外runner自管目录、fake provider，没有真实科研模型调用。覆盖完整原稿／失败格式稿交付、Policy／Agent重提、原额度继承、summary／恢复、原范围与来源Gate，以及正文／ref／邻接冲突。

启动测试前曾有一次默认目录sandbox拒绝和一次--basetemp参数被runner拒绝；这两次没有开始pytest。随后标准命令成功。不要自行向runner传--basetemp。

P333-X13此前65个不同节点最终通过，保留原失败与补验；最新34含11个新增受影响节点，增量合计76个不同节点最终通过，不等于当前源码重跑了全部76。原120项及更早74项未无故重跑。未改打包入口／依赖，因此未重新build/install；这是停在新run之前的明确状态。

本次P333-X13及相关15项依赖的限定Registry核验已通过：D:/E-DARA测试/p333-raw-source-review/registry-readings-validation.json，SHA256为fbe46ff10f165791b0198084b42ad3a946b4d15c5ae5f8924c3f4f140e046599。这里只对限定投影使用规范排序／格式，不宣称整个历史Registry已清理。

第31次唯一终态一致性检查＋零新增调用重放已在原冻结环境完成，session90610 exit0：

- [终态报告](D:/E-DARA测试/p333-attempt31-delivery/terminal-consistency-zero-send.json)
- SHA256：79f5e50d0d065db4fea4d60c66a17d74bc0806a579365a995d01a0993f164fe7。
- verifier SHA256：980f333f908ba1e1ed0bb8be86c346f7f18c38f7915d997296f06d6ed4eabdf4。
- replay=1，新增发送／费用／预留变化均0；application、blobs、checkpoint事实不变。
- 已结束，**不得例行重跑第31、30、29或更旧终态审计**。
- [第31次交付摘要](D:/E-DARA测试/p333-attempt31-delivery/summary.json)，SHA256：acd9d8e8392e7e235d922b000308c8cf77ecccde56e7af18bd0bdeb98b524f24。

## 7. 预算与材料、环境入口

账本当前值（微美元）：

| 项目 | 数值 |
|---|---:|
| 第31次费用 | 466534（$0.466534） |
| campaign累计spent | 8927519（$8.927519） |
| 原历史未知held | 55155（$0.055155） |
| 生成剩余（扣spent与held） | 15017326 |
| 外评额度 | 6000000 |
| 总额剩余（扣spent与held） | 21017326 |
| 第31次新增unknown／预留 | 0 |

费用依据为保存响应用量与已核实价格，不等于独立核对供应商账单。第31次约436.21秒，依据launch-intent时间至原generation-result文件mtime，包含材料导入。前30次manifest条目逐条保持不变。

检索余额沿用启动前search22/200、unique fulltexts7/100；第31次无新增检索。未来启动前重读账本，不沿用本表作发送授权。未知结果不重发、不释放旧预留；明确HTTP发送前not_sent才可按原协议显式恢复同operation，且仅适用于尚未停止并有合法恢复资格的run。本轮没有not_sent恢复。

原五篇：3DGS、LERF、SAM、weakly supervised 3D、Contrastive Lift。

- 材料清单：D:/E-DARA-framework-data/materials/stage7-provided-20261015/papers-manifest.json。
- SHA256：d475e9286f266e2d51f9184506292fb770579d3477fae5690341d63c004133e4。
- 第31次配置：D:/E-DARA-framework-data/config/stage7-provided-20261017-attempt31-maximum/config.json。
- SHA256：66cea82a694803074b7bafb4e426d8dbcf2bf189bbaf7e513150679cc7d1f19c。
- parser.json在同目录，SHA256：ff062c08745a19b8f3859cdb63a3756f56a6a37f6cd932297613a44d15333b04。
- parser wrapper未变，已按哈希复用第28次parser-workspace；250个可靠数字视图与原uncertain正文并存。不要假称重新OCR，也不要修改原文标记。
- 七模型角色均max_available/v1；DeepSeek已授权context1m／output393216，GLM按用户授权官网依据context1m／output131072，margin4096；推理计入输出。AutoDL代理能力依据显式为upstream_documented_authorized，不宣称端点实测。
- 第31次准备时DeepSeek官网状态正常、只读余额CNY900.70；AutoDL模型钱包未独立核实，没有付费探针。这些是当时状态，未来启动需要重新只读核对。
- 凭据只使用显式DEEPSEEK_API_KEY／AUTODL_API_KEY环境引用，不输出密钥，不查其他钱包。

查看旧31只读状态的入口（不执行start/resume）：

    & 'D:/E-DARA-framework-data/runs/stage7-provided-20261017-attempt31/environment/Scripts/python.exe' -X utf8 -I -B 'D:/E-DARA-framework-data/runs/stage7-provided-20261017-attempt31/observe.py'

其他status／diagnose也须用对应旧冻结环境；新代码不能执行旧源码绑定的任务。SQLite读用mode=ro／query_only；status／diagnose不隐式迁移。

## 8. 将来获得启动授权后怎么继续

当前不执行以下步骤。

1. 先核对branch、HEAD、干净状态及本文件生产指纹。只读确认没有遗留owner。
2. 以当前修复源码准备新的独立冻结环境，显式以前驱第31次绑定，沿原campaign与累计谱系／额度。不要重开31，也不要让新run刷新旧失败审核机会。
3. 参考D:/E-DARA测试/p333-prepare-attempt31.py与p333-prepare-maximum-attempt31.py，但它们硬编码旧commit／run／前驱／预算，**不能直接运行旧脚本**。先适配新身份，再集中一次安装、安装源码与依赖／CLI、配置与材料哈希、完整请求零发送预览、只读服务与账本核对、SQLite backup。普通状态查询不重装。
4. 保持五PDF，哈希一致解析缓存可复用，重新形成筛选、原子、科学判断与方案。历史结果只能作为历史依据，不冒充新run正式过审。
5. 重点观察原范围重提是否真正送出并提交。科学负评由Policy依法补证／修订／独立再审，不让工程Agent替科研角色挑verdict或引用。
6. 有新的直接工程阻断才修；同类问题经两轮实质修复仍无进展时集中讨论。不要预先扩展工程范围。
7. 生成结束，完整当前Proposal的候选、比较、选定方案、Method／Plan、十四项终审与必要挑战一致、有效阻断项解决，才可执行两家族×三维度共六请求外评。open_issues含当前有效阻断时不算完整过审。
8. 新冻结新终态的一致性检查和零新增调用重放合并一次。旧31的verifier绑定旧源码／身份及旧readings表示，不能直接套用新源码；只准备必要窄适配，待新终态owner退出后执行一次。

私有参考路径（当前从未读取）：
D:/E-DARA-framework-data/evaluation-private/stage6-live-20261014/answer.json。
未满足外评资格不得读；私有答案／正式外评分数不进入生成、Policy或规则学习；缺分null，不以评分返修同一输出。

## 9. 保留设计、后置问题及不应扩大范围的事项

继续保留：条件化原子、真实来源／实际读集、反证和未知验证义务、有向组合检查、完整Rubrics与版本绑定、原审查全文交付、逐问题回应与独立关闭、版本依赖失效、拟通过前独立挑战、campaign工作谱系、最大容量与累计账本。

LangGraph／LangChain负责图执行、checkpoint和Agent工具循环；应用负责科研判断、来源、权限、版本、预算和真实进展。阶段7／8既有工程验收不等于全部旧科研设计已迁移，也不等于真实Proposal完成。

已知但本轮不扩展：
- 关系直接采用旧已审端点的接口、整个任务读集引起的关系依赖膨胀。
- 在线Rubrics演化、通用裁决、同topic重复验证、跨topic／消融研究。
- Study入口依赖固定profile，live实验未开放；实验资源／分析指标有限，报告作者仍fake。不得用工程夹具代替真实实验或报告能力。
- 历史Registry格式和P222旧文件缺失单列；只核验本次P333相关依赖，不全面清理历史。
- Policy停止文字偶有历史归属／失败类型叙述错误，必须对照当前任务、操作、实际菜单和正式制品；不要改写历史模型原文或据其叙述替代事实。

最终状态：工程直接修复和离线验证完成；真实完整过审Proposal仍未得到，六项外评未执行；当前按用户要求停在下一次run之前。

## 10. 可直接发给新对话的接续提示

请先阅读 D:/E-DARA-framework-migration/HANDOFF-plan333.md，核对当前分支、HEAD、工作树、P333-X13记录及第31次停点。第31次已停止，原回复／费用／未知预留保留，唯一终态审计已完成。原回读上下文去重已通过34项定向检查和零发送预览，但尚未新冻结真实执行。先向我汇报你核实的状态；未经我新的明确指令，不启动第32次或恢复旧run，不启自动接续。主目标仍是框架迁移后形成完整过审Proposal。
