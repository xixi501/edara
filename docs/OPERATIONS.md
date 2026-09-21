# 配置、运行、恢复与审计

P24-X9 新运行使用 edara.api-research-config/v1。配置模板为 configs/evidence-prefix.json、configs/proposal-prefix.json 和 configs/exploratory-experiment.json，分别声明证据、设计和完整 API 科研目标。模板不包含凭据、已核实价格或本机资源，填写后才能进行真实运行。

## 配置

研究端口固定为 policy、proposer、scientific_reviewer。每个端口显式声明模型身份、HTTPS 地址、凭据环境变量名、请求参数及调用和 token 上限。凭据不写入配置、请求上下文或 Git。独立 Reviewer 的身份不能与提出者混同。

P24-X11 的角色 limits 增加 model_context_window、output_reserve、safety_margin 和 context_batch_target。模板默认分别为 131072、32768、2048 和 6000；结合 request_input_token_bound=120000，单次完整 messages 的保守输入上界为 96256。这些是冻结配置值，不是服务商窗口探测结果；实际运行前须核对对应模型。批次还受有效输入预算四分之一约束，管理调用使用同一角色和原授权余额，不增加预算。

被测端口统一配置为 subject_api 下的 edara.subject-api-catalog/v1；ports 以明确名称映射到每个模型的身份、地址、凭据环境变量、请求参数、token 上限、billing_policy 和独立 ledger_path。实验计划按名称选择端口。单模型也使用该目录，不再接受另一套顶层单端口格式。

hard_budget 限制整个 run 的模型调用、输入输出 token、费用、节点与计划变更；control.limits 限制决策步数、执行和网络消耗。研究模型使用冻结 campaign，Subject 使用各自账本，二者都计入 run 总预算。发送前预留，响应后记录实际费用；未知调用保留预留。不得通过重启、修改旧配置或重建账本清零额度。

memory 声明 hybrid 本地资源或明确的 lexical_baseline。parser 声明固定版本、资源路径与清单 hash。Windows 的运行、缓存、模型与解析资源位于 D 盘仓库外。

P24-X12 的 `literature_sources` 可以使用 `arxiv`、`openalex`、`crossref` 和
`semantic_scholar` 的任意非空子集。provider 凭据只通过环境变量注入：
`OPENALEX_API_KEY`、`OPENALEX_MAILTO`、`CROSSREF_MAILTO` 和可选的
`SEMANTIC_SCHOLAR_API_KEY`，不得写入 config、run 或 Git。每个来源独立记录速率、
Retry-After、cooldown、失败类别和缓存命中。跨进程 journal 属于新 run 的运行证据，旧
run 不读取新 provider 状态。

补充检索失败时按以下顺序处理：继续健康来源；完成有界的查询改写和一次引用扩展；
最终写入 `inconclusive_provider`、`no_seed_found`、`no_relevant_candidate` 或
`partial_fulltext_unavailable`。补充查询达到确定性上限仍未闭合时，保留 `accepted_with_open_questions` 和完整缺口记录，允许 Proposal/设计继续，但缺口只能作为限制或未决问题，不能写成支持性证据；后续检索入口仍保留。只有证据级补充完成全文、原子和关系复核后才能关闭
缺口。工程进展、科学评审和真实费用分开报告；preflight 或 fake provider 通过不等于
真实论文检索成功。

analysis.container 明确 Docker executable、context、image digest、cpus、memory_bytes、pids_limit，analysis.timeout_seconds 声明超时。镜像预先具备 Python、numpy 和 scipy。执行时断网，不安装依赖。paper 使用英文，tectonic_executable 明确指定编译器。

## 启动

```powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run>
edara-agent research status --run-dir <run>
```

run-dir 必须为空目录。Windows 下完整运行路径还必须只含 ASCII 字符：隔离 Docling 进程在 run 下建立临时目录，原生 PDF 解析不支持中文路径；创建 run 时在建库和模型调用前检查此项。topic 原文字节保存到运行输入；topic 中的 URL 或重复提供的 --reference URL 是未核验线索。preflight 检查资源和冻结分析镜像；预检通过不证明 API 可达、Reviewer 接受或科学有效。最终 PDF 编译器缺失会报告，不能以草稿代替 PDF。

指定 evidence-prefix 或 proposal-prefix 配置时，预检不要求 Docker 分析镜像或 PDF 编译器；实验目标仍检查冻结镜像。研究端模型凭据、解析器资源、价格和 campaign 剩余预算须在启动前核对。模板研究目标与所选终点一致。

新运行捕获完整源码清单、配置、模型及 Skill 契约。修改源码后应创建新 run；本轮不提供跨版本迁移。历史 P24-X8 等运行始终使用原冻结 runtime。

## 恢复

```powershell
edara-agent research resume --run-dir <run>
edara-agent research audit --run-dir <run>
```

只在原源码和配置下恢复，恢复默认完整重放审计并执行领域验证。已完成模型调用和已保存响应复用原记录，不重复付费。Subject journal 中 prepared 表示尚未发送；dispatched 无完整响应表示结果不明，不能自动重发；captured 已保存服务商字节，可继续完成提取与结算；received 可复用规范响应。

研究模型的已发送未知调用同样不盲重试。现有 recover-unknown-model-call 只处理其明确的研究模型调用，要求原状态 hash、调用 ID、理由及冻结恢复授权；它不授权重发未知 Subject 调用。操作前查看实际诊断，不通过改写 journal 解除状态。

上下文管理的原请求、原始研究目标、来源快照、批次、摘要及管理结果存于权威 StateStore。已保存的摘要及独立覆盖检查响应按调用日志复用；最终释放原执行和最后一次管理结果原子提交。检索索引不是恢复前提。history/explain 可查看管理过程，固定历史状态不会混入后来完成的摘要。四类列表能力支持按冻结工作项拆分和续批，history 的 work_coverage 显示已完成和剩余项、来源状态与实际调用。成功批次不重发，最终科学提交只发生一次；未知发送不自动重发。context_management_blocked 表示没有满足契约的管理路线。不能通过扩大旧 run 配置、忽略必需材料、缩减研究目标或修改冻结 runtime 解除。

摘要批次上限同时考虑生成模型和独立检查模型。跨操作复用仅适用于来源全文 hash、片段范围、摘要额度、实现和冻结模型配置一致的已审摘要；history 中的 source_summary_ref 指向原审查记录，当前复用没有新调用及费用。不同的来源或配置必须重新处理。

列表批次的非法输出反馈只属于该分区；修正时保留已接受条目，不能把其他批次的回答当作修正依据。同一来源此前已提取的原子身份随请求冻结，重复原子在输出适配层处理。查看成功批次时，received 表示响应已经保存且等待父 Skill 的最终科学提交，并不表示请求需要重发。

连接恢复仅用于能够确认未发送的请求，沿用持久化等待窗口和原预留。HTTP 200 不证明正文完整；不完整字节保留为诊断，不进入科学材料。已收到的空正文或非法 JSON 保留实际费用，并向对应操作提供输出修订反馈。科研模型的服务商确认截断进入 output_management_required，由 Policy 授权紧凑完整重生成；新调用仍受原角色与 campaign 预算约束。截断调用在上下文管理记录中消费，完整调用在科研执行中消费，两者均保留费用，不重复计费。Policy 自身的输出截断也使用有界重生成链，完整目录超限可分页；已保存的导航和决策响应复用，发送未知仍禁止自动重发。

Docker 恢复核对既有容器身份、输入和操作记录；不能因为暂时查不到状态而建立替代容器。编译失败保留已接受稿件，修复编译环境后恢复，不重跑实验。

科学拒绝后的局部修订由 Policy 选择，再经联合设计评审。只修改分析计划时可复用该拒绝记录绑定的原采集；修改假设、方法或其他实验字段则重新采集。分析与论文均核对原采集卡，避免把不同题目、条件或重复的数据混用。事后分析修订必须在论文中披露。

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

先查看 status 的 reason_code、预算和未完成调用，再定位具体操作。科学拒绝通过研究修订或新证据解决；格式和绑定错误在对应操作修复；缺失资源保留真实状态。不要改写历史原始响应、失败尝试或 Reviewer 结论。

新运行使用 edara.agent-run-control/v2。程序异常的类型和消息与 engineering_failure 暂停一起提交；重启后 status 仍能读取诊断。恢复不删除该历史控制事件，旧状态查看仍能看到当时的错误。

2026-09-18 风险课题真实 run 在证据响应已收到、归约尚未提交时因重复 qualifiers 暂停。该 run 保持冻结且监测关闭；工作树中的输出规范化修复仅用于新源码的新 run，不能写入旧冻结包或修改 source manifest。再次真实验证应从原 topic 创建新 run，先核对共享 campaign 的累计费用和剩余授权；旧 run 的费用和失败不重置。本轮工程修复先完成离线验收，不自动启动真实请求。

pytest 统一使用：

```powershell
python tools/test_runner.py run -- tests -q
```

默认测试使用 fake provider 和固定 fixture。测试临时目录位于仓库外；失败保留目录用于诊断，确认无后续用途后再清理。完整离线闭环、实际 Docker 隔离、真实付费科研及论文 PDF 是不同的验证证据，分别报告。
