# 配置、运行、恢复与审计

当前唯一公开入口为 `edara-framework`，也可用同一环境的 `python -m edara.framework`。工作区、配置、冻结环境、原始材料与测试输出均放在源码仓库外；不从旧工作区隐式导入配置或费用。

当前真实 run 和自动监测保持暂停，本轮只做系统收敛及离线验证，不部署、不恢复或新建真实 run。开发树的模型传输恢复适配尚未应用；当前 campaign 授权为生成 30 美元、外评 0 美元，未来执行前重新核账。路线见 [计划](plan.md)，现有停点见 [pilot.latest_observed](../evaluation/manifests/p333-stage6-live-pilot-v1.json)。

## 环境与离线入口

核心使用 Python 3.12。在仓库外创建并激活独立虚拟环境后，安装精确依赖和项目：

```powershell
python -m pip install --require-hashes -r requirements/framework-stage0.lock
python -m pip install --no-deps --no-build-isolation -e .
edara-framework --help
edara-framework workspace-init --workspace ../framework-data/demo-workspace --campaign demo --limit-microusd 10000
edara-framework demo --workspace ../framework-data/demo-workspace --campaign demo --profile proposal_supported
```

当前格式为 `edara.framework-workspace/v6`。`workspace-init` 只创建新目录；`campaign-add` 必须提供额度，不能借同名创建重置费用。`demo` 默认 fake provider，实际付费为零；账本金额为合成测试值。返回 JSON 中的 `run_id` 用于后续查询，不能只凭进程退出码判断科学完成。

PDF 解析使用独立环境和 `requirements/framework-parser.lock.txt`。通过 `tools/framework_parser_prepare.py --resources <new-resource-root> --download` 显式准备资源并保存 manifest hash；运行时使用固定资源、禁止隐式下载。parser 配置包含精确 `python`、`resources`、`resources_sha256` 和超时，原文及解析结果保存在运行目录。资源准备可访问网络，不属于普通离线测试。

Docker 和报告编译是独立准备项：实验依赖使用 `requirements/framework-experiments.lock`；`resource-prepare/resource-check` 绑定显式端点及固定镜像，`compiler-check` 核对显式编译环境。当前实验与报告仅保留固定 profiles 的工程验证，本轮不部署为通用真实科研能力。

## 查询、暂停与普通恢复

```powershell
edara-framework status --workspace <workspace> --run-id <run-id>
edara-framework diagnose --workspace <workspace> --run-id <run-id>
edara-framework inspect --workspace <workspace> --run-id <run-id> --kind review
edara-framework inspect --workspace <workspace> --run-id <run-id> --kind span --id <span-id>
edara-framework account-limits --workspace <workspace> --show
edara-framework pause --workspace <workspace> --run-id <run-id>
edara-framework resume --workspace <workspace> --run-id <run-id>
```

`status/inspect/diagnose` 不执行 Agent 或新模型调用。`inspect` 支持来源、文档、科学制品、候选、比较、Proposal、依赖、失效及已有实验／报告对象；具体类型见 `--help`。`diagnose` 区分材料获取、实际阅读、审查、Proposal 版本、费用及外评分母，不建立第二套科学 Gate。

`pause` 阻止新的发送和任务启动，已到达响应仍须保存与结算；暂停不等于取消在途实验。`resume` 会继续执行，须使用原有效源码、依赖、配置和 checkpoint，且只能在相应运行授权内使用。当前真实 run 的暂停不因本文列出命令而解除。

冻结真实 attempt 的只读观测使用：

```powershell
python tools/framework_live_attempt.py observe --run-dir <frozen-attempt-dir>
```

该入口使用 attempt 的冻结解释器及绑定 collector。SQLite 采集采用 `mode=ro`、`query_only=ON` 与读事务，不因 WAL 暂为空而改成 immutable；并发变化返回 `snapshot_changed` 后重新采集。源码／解释器不匹配、状态不足或读取期间变化须保留诊断，不能改用当前开发包解释旧 run。`classify` 会写分类记录，不能当作只读命令。

## 真实配置与零发送准备

`LiveRunConfig` 固定公开问题、材料协议、检索范围、模型端点、模型家族、凭据环境变量名、价格、容量、账户限制和各预算。配置写环境变量名，不保存密钥；端点实测能力与获准采用的上游资料分开记录。`max_available/v1` 基于完整请求、上下文、输出及累计预算分配容量，实际请求和报价进入账本。

材料协议分别声明初始材料来自检索还是用户 PDF，以及是否允许补证。用户 PDF manifest 是文件导入授权，不能导入旧科学判断。全文、解析、正文读集、实际投递和独立审查必须分别核对。

```powershell
edara-framework live-preview --config <config.json> --parser-config <parser.json> --papers-manifest <papers.json>
```

`--papers-manifest` 仅用于用户提供材料的模式；检索模式省略。预览验证技术配置，不发送研究模型请求，也不授予运行权限。需核对完整历史请求容量时，在同一入口显式提供 `--workspace`、`--run-id` 和 `--capacity-operation-id`，保留原请求 owner 与预算归属。

真实 attempt 的冻结由 `tools/framework_live_attempt.py prepare` 完成，输入包括精确源码、配置模板、parser、材料清单、新输出目录及工作区；`start` 执行其冻结入口。准备会创建环境与本地输出，不是只读观测。完整参数以各子命令 `--help` 为准；启动前必须同时核对冻结源码、安装包、账本、未结算项和运行授权。

完全独立科研配置使用 `scientific_validation.mode=independent_research` 和新 `validation_scope`，不设 origin 或 predecessor；工作区、campaign 与 parser 缓存均须新建且为空。重新解析、检索、阅读和审查，只允许本次准备产生的解析成果供启动复用，不继承旧候选、读集、记忆或账本。

同课题工程接续使用 `prepare --continue-compatible-predecessor`、`--predecessor-run-dir` 和 `--continuation-changes`，封存逐文件及依赖兼容依据。旧正式成果、原审查和累计预算保留；来源或验证器变化只使实际受影响闭包失效。材料限定验证沿同一 validation scope，不能反复借新建或删配置刷新科学机会。

## 故障、维护与费用

先核对原请求、响应、attempt、发送事实和费用，再选择恢复。已保存响应幂等结算与消费；缺失计量保守预留。普通 `resume` 不刷新格式修复次数、科学修订机会或资金上限。

| 事实 | 允许的处置 |
| --- | --- |
| `not_sent`，有 HTTP 前连接失败证明 | 冻结配置启用 `confirmed_unsent_recovery` 后，在原 operation 内有界恢复 |
| 完整响应已保存 | 复用原响应，完成未结算或未消费步骤 |
| `unknown` 或响应不完整 | 保留原 attempt 与费用 hold；不能推断未收费或作为未发送重发 |
| 结构／字段错误 | 绑定原稿的有限纠正和新 attempt，保留原失败及次数 |
| 科学拒绝或依据不足 | 按具体问题补证、修订并独立复审，或保留不完整结论 |

局部执行修复复用 `maintenance-preview/apply`，不建立另一套运行流程：

```powershell
edara-framework maintenance-preview --workspace <workspace> --run-id <run-id> --input <specification.json>
edara-framework maintenance-apply --workspace <workspace> --run-id <run-id> --input <saved-preview.json>
```

维护要求 paused、owner 已退出且没有活跃发送或未结算响应。通常要求非终态；仅由精确未知传输失败导致的工程 stop 可通过下述显式证明恢复。specification 绑定原源码、完整 inventory、运行依赖、逐文件兼容依据、诊断、修复证据及精确操作。跨源码时必须提供 `original_source_root`，指向原冻结包的 `edara` 目录；同源码可省略。程序只读原 Python 字节，不执行旧代码，按原指纹布局与运行依赖验证 `from_source`，再从同一批字节核对 inventory。`apply` 及幂等应用都会重新核验，因此必须保留原冻结字节；伪造清单、文件损坏和越界链接均拒绝。仅已审计执行文件可变化；科学 schema、parser 或依赖变化走完整兼容接续，不能热改旧冻结包。

`catalog_screening_guards` 仅接收已保存、完整结算的作者稿及其精确目录筛选失败：冻结材料目录中有该来源、没有解析文档，稿中使用 `catalog` 与空引用，且全稿没有其他越权绑定。预览同时验证原 task、正常 worker 请求及真实 wire；unknown、未结算、格式修复引文和混合越权均不能借此准入。此 guard 只更新执行绑定，不生成失败任务 replay、重试 grant 或新任务；已有后继从自己的 checkpoint 继续，旧稿、失败和费用全部保留。

`module_mapping_guards` 是M4中已离线验证、**尚未部署且其专用部署方案已被用户新方向搁置**的实现，不应据本段自动应用。它绑定最新完整结算的正常作者稿、实际wire、原HTTP与归一化稿一致性，以及当前有效的漏映射失败。原始失败和维护后新失败分别保留；共享模块结构校验继续拒绝重复、越权、缺读、不可靠引用等混合缺陷。此入口只切换执行源码，不修改旧稿、不重放失败任务、不授新次数或预算；已有后继保持原冻结包与checkpoint。新输出的未映射atom、statement或relation由原ToolStrategy逐项反馈给作者，程序不替作者选择模块或补科学关系。后续先按[计划](plan.md)收敛系统内自动恢复，再决定该专用入口的合并或删除。

Policy紧凑观察和工程记忆使用同一只读失败视图，明确原失败、当前失败及维护回执。旧`handled/superseded`不能盖住维护后的新失败；旧工程摘要在状态指纹变化后仅作为历史，不能继续充当当前错误解释。该视图不改变任务菜单权限、正式Review状态或科学Gate。

`local_read_batch_guards` 绑定原 `operation_id`、最新 worker `checkpoint_id` 和 `error_task_id`。只有完整结算的正常 worker 本地读取批次、全部既有工具准入记录，以及该 checkpoint 保存的工具节点 `database is locked` 错误共同成立时，才允许部署已验收的本地执行修复。它不生成任务重放或传输重试额度；原 checkpoint 继续未完成工具，已保存的模型响应和成功 ToolMessage 复用。未知响应、未结算、非本地工具、错误 checkpoint 或普通 scope 拒绝不能借此恢复。

新生成的 `resume.py` 分别保存 stdout、stderr 与原 CLI 退出码。CLI 的错误JSON即使只写入stderr，也会保留为失败结果；警告不取代错误，空或非JSON输出产生明确的包装器诊断，不再用空stdout解析错误掩盖原故障。旧冻结脚本不热改，读取旧运行时仍应核对其原stderr。

P24-X18 适配通过 `unknown_operations` 和 `enable_model_recovery=true` 明确授权同 run 的有限传输恢复。它保留原 task、operation、request、checkpoint 和累计次数，旧未知预留逐 attempt 保存，新尝试另行预留和结算；总准入包含原 hold 与新请求上界。历史无传输证据的断流须显式诊断，后续自动恢复须有绑定 dispatch 的证据。阶段4的M3已在精确回执授权后恢复原摘要操作；这不向其他旧run授予恢复权限，也不代表原未知费用已对账。绑定源码的离线与实际恢复证据见 [X43 适配记录](../evaluation/manifests/p333-materials-validation-v1.json)。

整次 deadline 的恢复复用同一协议：新请求仅在传输已关闭后保存真实阶段、状态和已接收字节；普通调用者取消不冒充 timeout。正文完整但关闭期间达到截止时，先保存并复用原响应。旧冻结请求缺少传输捕获时，须在 `legacy_deadline_operations` 显式列出精确操作，核对原 deadline 诊断、attempt、实际 wire、配置和已释放槽；记录 `capture_available=false`，不能声称已证实零响应或零费用。

若该未知导致 Policy 已 stop，`engineering_stop` 必须绑定最新原 stop 的 `decision_id` 与 `decision_sha256`。原停止快照只能有 stop 菜单，其失败事件必须精确对应获准恢复的 unknown；任务、科学快照及原 checkpoint 必须保留，预算仍须支持旧 hold 加新完整预留。apply 在原不可变维护回执中保存原 stop 决策与原因，仅恢复当前执行标志，保持 paused，随后才由原 resume 入口继续原 task。原 stop、失败、请求、费用和累计次数不删除；完成的 Proposal、科学终态、预算不足、不同原因或过期快照均不能借此重新启动。

账户槽与资金 hold 是不同资源。只有核验 owner 和真实请求进程已退出后，才可按原 `account-limits --release-leaked` 接口释放精确本地槽，填写 account、operation 和原因；此动作不退费用、不解决 unknown，也不授予重发。部分 headers／正文只能支持诊断，不能冒充完整模型答案或服务商账单。

## 定向排障与交付检查

先查看当前任务、阻断 finding、未读引用、实际投递、原始失败和预算。来源 accepted、当前菜单可见、工作摘要或进程结束都不能单独证明 Proposal 完成。`resolve_gap/close_gaps` 仍须消费精确、有效且独立审查通过的解决记录。

`tools/framework_context_audit.py --workspace <workspace> --run-id <run-id> --output <report>` 只测量保存请求的字节、重复量和 hash，不输出正文或凭据，不调用会写入读集的 ContextBuilder。请求大小不是 tokenizer 精确数量；重叠部件不能简单相加。保存输入的提交重放使用 `tools/framework_submission_replay.py`，不能将重放结果写回旧科学历史。

普通修复使用定向检查；完整一致性审计用于最终交付或证据异常，冻结源码与终态不变时合并保存证据重放，避免反复扫描旧 run。测试方法见 [评价与验收](../evaluation/README.md)。

旧运行流水、v1—v5 命令、旧 Agent 操作及历史容量说明保存在 [固定 Git 版本](https://github.com/xixi501/E-DARA-autoresearch/blob/a025370d9b3869695df9fa363912bba8705ed516/docs/OPERATIONS.md)。离线查看：`git show a025370d9b3869695df9fa363912bba8705ed516:docs/OPERATIONS.md`。历史运行仅由其原冻结包及依赖读取和恢复，当前 v6 不自动迁移旧工作区。
