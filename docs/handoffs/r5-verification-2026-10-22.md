# R5 补验记录（2026-10-22）

> 入库整理：本机路径以 `EDARA_LEGACY_REPO`、`EDARA_LEGACY_DATA_ROOT`、`EDARA_LEGACY_LOCAL_ROOT` 代称；仅替换定位前缀，历史结论与标识保持。原文保存在仓库外整理备份中。

> 本文记录阅读 `docs/handoffs/r1-r5-2026-10-22.md` 后实际执行的 R5 补验工作。
> 不改写原交接结论，不把定向测试当成最终验收，不声称真实 Docker、live 模型或真实课题已经启用。

## 1. 起点

依据交接文档第 8 节：

- R1–R4 有各自冻结源码的离线验收。
- R5 已部分实施，尚未完成最终验收。
- 优先补 R5 核心正确性和验证。
- 保留全部未提交工作树，不 reset、不 clean、不 checkout。
- 不调用付费 live、不启用真实研究库、不 commit、不 push。

当前基线：

```text
branch: codex/framework-migration
HEAD:   5cc4b7a
工作树: HEAD + 156 个已修改/未跟踪文件
```

## 2. 实际改动

### 2.1 修复 EnvironmentService 初始化缺陷

发现：

```text
EnvironmentService.prepare()
→ store.put("environments")
→ experiment_environments 不存在
```

独立调用 `EnvironmentService` 时会直接报：

```text
sqlite3.OperationalError: no such table: experiment_environments
```

修复：

```text
src/edara/framework/experiments/environment.py
```

在 `prepare()` 开头初始化 experiments store schema：

```python
store.initialize(self.conn)
```

这是实际运行缺陷，不是测试内部问题。

### 2.2 新增 EnvironmentService 直接集成测试

新增：

```text
tests/framework/test_experiment_environment.py
```

覆盖：

- 固定 base image
- 未授权的 base image
- dependency tmpfs 容量
- 唯一 pinned wheel
- wheel 文件名路径安全
- requirements/hash 生成
- 离线 materialize
- 不执行宿主安装

### 2.3 新增同 Plan 二次执行负例

修改：

```text
tests/framework/test_experiment_research.py
```

新增：

```text
test_same_plan_cannot_execute_again_under_a_new_key
```

验证：

```text
同一 Plan 已有 execution
→ 换 idempotency_key 再次执行
→ duplicate_experiment
```

## 3. 测试结果

### 3.1 R5 核心定向

```text
54 passed, 1 skipped
```

命令范围：

```text
test_experiment_research.py
test_policy_experiments.py
test_experiment_api.py
test_experiment_effects.py
test_experiment_resources.py
test_experiment_backend.py
test_experiment_bridge.py
test_experiment_environment.py
test_experiment_contracts.py
test_experiment_cache.py
```

skip 为真实 Docker，当前宿主没有可用的 Docker daemon。

### 3.2 R5 真实浏览器

```text
2 passed
```

使用 Edge，真实 loopback API 和 SQLite。

备注：

```text
首次执行 pytest 自身 2 passed，但 test_runner 清理时遇到
WinError 32（Edge 临时文件仍被占用）而返回 exit 1；
重跑后干净通过，未修改测试断言或生产 Gate。
```

### 3.3 R4 workbench 浏览器

```text
13 passed
```

### 3.4 全量框架（排除 browser）

```text
637 passed, 1 skipped
194.34s
```

命令：

```powershell
python tools/test_runner.py run -- tests -q `
  --ignore=tests/framework/test_workbench_browser.py `
  --ignore=tests/framework/test_experiment_browser.py
```

## 4. 验证记录更新

更新：

```text
evaluation/manifests/current-capabilities-v1.json
```

写入：

- 全量框架 637 passed / 1 skipped
- R5 非浏览器 54 passed / 1 skipped
- R5 浏览器 2 passed
- R4 workbench 浏览器 13 passed
- 移除“R5 browser 未跑”
- 移除“EnvironmentService 缺直接测试”
- 更新 checkpoint source tree hash 和文件数

当前记录：

```text
checkpoint_source_tree_sha256:
6d552b28e852c37a37a12d7366064d6f60c37a6ffaa303d6b3680c3961620fe9

source_file_count:
273
```

R5 状态仍为：

```text
partial_implementation_not_finally_accepted
```

没有改成 accepted。

## 5. 交接文档追加

在：

```text
docs/handoffs/r1-r5-2026-10-22.md
```

追加第 11 节“2026-10-22 补验（post-checkpoint）”，记录：

- EnvironmentService 初始化修复
- 3 个环境集成测试
- 同 Plan 换键负例
- 54 passed / 1 skipped
- R5 浏览器 2 passed
- R4 workbench 13 passed
- 全量框架 637 passed / 1 skipped
- 仍未完成项

## 6. 未完成

```text
模型 schedule 伪造负例
事实类型/hash 末尾负例
真实 Docker daemon/镜像
live 模型评估
真实课题启用
X48 最终收口
最终冻结 commit
```

## 7. 交付边界

本次没有：

```text
commit
push
live 模型调用
真实课题库启用
Docker 启动/安装
P3/P4b 真实执行
```

R5 相关代码和测试仍在工作树中未提交。

## 8. 给后续审核者的提示

审核时请区分：

```text
1. EnvironmentService 的 schema 初始化修复是否真实必要
2. 新增测试是否覆盖真实缺陷，而不是只走 fake fixture
3. 637 passed 是否只是当前工作树的全量证据，而不能替代 R5 最终验收
4. Runtime Docker / live / 真实课题仍未成立
5. R5 仍然只是 partial
```

一句话结论：

> 本次补验修复了 EnvironmentService 的真实 schema 初始化缺陷，
> 补充了环境准备和同 Plan 换键的负例；
> 全量框架与两个浏览器套件通过，
> 但 R5 仍未最终收口，真实 Docker、live 和真实课题仍未启用。

## 9. 2026-10-25 只读预检：Proposal 后的最小接入范围

本节是当前工作树的入口核查，不是 R5 验收或启动回执。上文测试数量只证明当时源码；本轮没有重跑 R5 测试、调用科研模型、生成 ExperimentPlan、启用真实课题实验、启动 Docker、下载资源或运行实验。当前 Topic→Proposal 的版本、余额与完成回执见同日 `topic-to-proposal-live-plan-2026-10-22.md` 最终导出及勘误记录；`proposal_reviewed` 不扩展实验权限。

### 已有能力与复用边界

| 环节 | 当前入口与事实 | 后续复用方式 |
|---|---|---|
| Proposal → ExperimentPlan | `policy/experiment_actions.py:44` 的 `author_materials` 已从确切 Proposal 构造资源、实验历史、mandate 与目标 RQ 材料；`experiments/models.py:47` 已有 Plan payload | 保留这些服务，不另建 Designer 框架；作者输入必须冻结确切 Proposal 和允许材料 |
| Plan 版本与独立 Review | `research/service.py:299,385,477` 支持保存 Plan、实验语义校验和 ReviewPacket；`research/policy.py:32–42` 当前对 Plan 仍采用历史三评与自动仲裁策略 | 复用 R1 精确绑定、独立角色、原槽位与原 raw 恢复；本轮不改变 Plan 的评审人数或策略 |
| 资源与环境 | `experiments/resources.py:99`、`experiments/environment.py:14` 已有资源身份/hash/可见性和环境准备服务 | 后续按实际资源授权使用，不把预检当作导入、下载或安装授权 |
| 实现 → 验证 → 执行 | `experiments/service.py:288,411,480` 已有三个独立操作；`policy/experiment_actions.py:101–107` 与 `ui/experiment_api.py` 有对应委派 | 保留独立 job、操作、费用和回执；验证通过与科学资格分开 |
| 执行后处理 | `experiment_actions.py:108–115` 已有分析与写作交接，R1 有 ResultAssessment / StudySynthesis | 等真实结果存在后再使用，不能用 Proposal 产生经验结论 |

另已查看 Git 归档 `archive/pre-legacy-retirement-20261020`：旧 `experiments/service.py` 的 JobService 使用旧 repository/task/ResourceLedger 和独立 backend 身份。当前服务已依赖 R1/R2；后续延用当前服务，旧实现只作恢复和行为参考，不把旧账本或控制循环迁回，避免两套运行机制。

### 当前接口缺口与下一轮最小修改

1. **当前 Policy 菜单不能写 Plan。** `policy/action_contract.py:25,429` 的 `DESIGN` 只包含 Idea/Method/Proposal；`policy/offers.py:285–324` 不枚举 Plan 作者动作。下一轮应把 Plan 的 typed task/schema、引用投影、消费者预检与 Offer 同时接通，不能只增加一个菜单项。
2. **作者完成后不能自动进入 Plan Review。** `policy/author_review.py:40` 的路由也只包含前三阶段。Plan 接入时须沿用该回执路由与完整 Review 绑定，保存稿后安排原槽位，不另买“是否评审”的 Policy 决策。人工保存仍不自动购买评审。
3. **现有正式授权不支持 Plan-only。** `policy/science.py:143–170` 的 `authorize_experiments` 将目标直接改为 `writing_ready` 并加入全部实验动作与制品。下一轮应在现有正式命令中支持只授权 Plan 作者/Review 的阶段范围；生成和审核 Plan 不应顺带授权实现或实验执行。
4. **共享检查耦合执行权限。** `experiments/service.py:125–137` 的 `_check_plan` 要求 `execute_experiment`，且被实现、验证等路径共用。后续只将权限判断按实际操作分开，继续共享版本、依赖、资源和 R1 资格检查；不能为通过检查而扩大 mandate。
5. **评审策略尚待下一轮确认。** 当前 Plan 的三评与仲裁是实际代码行为，不是本轮对新的评审策略作出的选择。Plan-only 开发前应明确沿用或正式调整，并同步报价、路由和消费者；本轮不私自减员或启用仲裁调用。

最小后续实现范围是“确切 Proposal → Plan 作者 → 独立 Review → 保存待下一阶段状态”，用真实 SQLite、固定外部响应证明完整绑定、预算/控制和恢复有效。先不扩展结果分析或写作流程；不因本次预检恢复已经完成的 Topic→Proposal run。真实续接身份和预算绑定应在后续正式预览中明确，保留原终态与累计费用。

### 环境与资源待办

- 2026-10-25 只读执行 `docker version`：客户端 `29.8.0` 可用；读取实际 context 后，`dockerDesktopLinuxEngine` 命名管道不存在，server 不可连接。这里只能证明当前不可达，不能断言 Docker 未安装；没有启动服务、容器或拉取镜像。
- 镜像、数据集、资源 hash、模型 profile、运行配额及完整动作报价尚未验证可用于该课题。只安装客户端或历史 fake 测试通过均不能替代这些检查。Plan 的草拟/评审本身不需要先运行实验容器。
- 当前原库只读核对：尚无 `experiment_*` 表，原 execution 冻结配置的 `resource_grants` 为 0；mandate 目标仍为 `proposal`，允许制品仅 Idea/Method/Proposal。未初始化 R5 schema，也没有可沿用为实验执行许可的资源授权。这是当前课题的记录状态，不代表底层服务不存在。
- 后续 Designer 应明确：先验证哪些 RQ、最小条件和比较、操纵检查、独立分析单位、样本与停止规则、真实调用成本。不能将设计评审通过解释为经验验证。
- 第 8 组论文的摘要、4.2 节和 5.1 节已有提取材料，可作为后续按 RQ 选择的候选材料，不能伪称全文已读。其单 agent 路由/反思比较可能有参考价值；主要指标是 F1，Brier 是事后校准后的辅助描述指标，且有样本量/功效限制。Designer 需要决定适用范围，不自动加入 Proposal，也不补造此前未引用的理由。

### 需要后续授权的实际动作

本轮只完成阅读状态小修复与预检。以后生成/评审 Plan 的科研调用和原库写入，需要明确的 Plan-only 授权及既有余额检查；实现、下载/导入资源、环境准备、验证运行和真实实验执行各按所需权限另行安排。这里没有新 grant、mandate、执行窗口或实验操作，也没有提交或 push。


## 10. 2026-10-25 P333-X73：Plan-only通用接线与启动前预览

本节取代§9对Plan接线和评审人数“尚未实现/待确认”的判断，§9的原预检保留。用户明确选择Plan单人独立Review、保存后直接评审、无自动仲裁；本轮只离线实施，不恢复原已完成run、不实际调用科研模型、不启用Docker或实验。

现有动作目录、R1/R2及author-review/v1已接通Proposal→ExperimentPlan→单人Review→plan_reviewed。新selector `research-stage/light-plan-v1` 在Idea/Method/Proposal上仍使用原light-v1有效绑定，旧Proposal与意见/费用不变。旧Plan bundle不暗改评审人数；已有旧Plan需另行明确迁移。Plan取原Proposal覆盖RQ的非空子集，确切父版本、原始材料、控制与预算均复验；Reviewer只接收系统ReviewPacket。核心experimental_design、grounding/alignment/constraints及RQ问题阻断，一般建议保留。

正式授权沿用experiment_authorize本地human命令，明确scope=plan和expected_proposal_version，缩小为inspect/author_artifact/review_version/conclude/request_user_input，仅允许experiment_plan。单次命令同时保存mandate和Review策略，不拨款、也不执行Plan。自身本地授权命令不被误判成其他在途执行；其他active/inflight仍阻止切换。原检索通过command回执、原mandate、原Proposal/contract关系复用，并继续验证原40条查询与Policy处置，不要求重写理由，也不把伪human元数据当完成证明。

正常Plan作者、Review及收尾无行动审计；提前科研停止仍沿用审核。作者保存后用独立step/job安排Review，无额外“是否评审”的Policy调用。unknown Review槽位直接等待原事实核对，不再反复创建本地Review步骤；unknown预留保留。预算不足保留待审稿；已保存Review、作者保存后暂停及提交后步骤回执中断均从原版本/回执继续。人工保存不会自动购买Review。

plan_reviewed必须绑定当前Plan、单人有效独立Review且R1 eligible；报告明确implementation_requires_separate_authorization、execution_authorized=false、empirically_validated=false。工作台的实现/验证入口在Plan-only下禁用。当前完整R5实施/执行通路不在本轮交付；Plan通过不是运行许可。

### 真实调用预览（未应用）

原Proposal仍为 `rv-c8c642bec9ea7390462c163a29e6328755db7379af4749857a681d9566c9de58`，原run `policy-8814c78aa6bd4519` / `exec-9dcc07f01b3444d291d74f35b9bf793d` 保持completed/proposal_reviewed。原真实库未新增Plan、mandate、job或授权，40/40处置仍验证完成。

预览保存于 `${EDARA_LEGACY_DATA_ROOT}/tmp/user/x73-plan-only-preview/authorization-preview.json` 与 `live-call-preview.json`；CLI `policy plan-authorization-preview` 和HTTP `experiment-authorizations/preview` 复用同一只读服务。applicable=true，原库写入0，授权预览无阻塞；真实调用尚未授权启动，它不是已经应用的live配置或资金预留。

后续真实工作需要新execution，不resume原completed run。建议子上限9,083,918 microUSD，取原执行剩余额作预览参考，不迁移/刷新原账本，不增加课题额度；课题当前可用16,081,070，累计结算3,675,508 microUSD。原execution结算2,916,082，两层不相加；hold/unknown为0。

建议沿用原Policy、原Proposal作者配置作为新的Plan作者角色，以及原第一Reviewer配置；只复用配置，不复用不同任务的答案。都保留既有max_available/v2、思考参数和冻结计价。正常路径4次调用：Policy委派、Plan作者、独立Reviewer、Policy计划报告；无中间audit或arbiter。按现有profile每次输入计费上界与输出上限估算，正常路径保守包络3,087,440 microUSD；不是精确输入token计数、不是花费或hold。未来每次实际请求仍在R2冻结/重新报价；纠正、正常科学修订和提前科研停止可能另有费用，受实际可用额度约束。

### 验证范围与保留问题

使用真实SQLite/PolicyLoop/Dispatcher/R1/R2和mock transport，没有实际科研网络调用。定向测试覆盖正常收尾、作者保存后pause、Review提交后中断、unknown不重发、预算不足不重写、旧completed run/原calls不变、正式授权/幂等/版本边界、来源要求复用和伪回执拒绝。原父评审也使用固定mock响应验证live账本，不能把fixture称为真实科研效果。最后验收数量与源码指纹见 `current-capabilities-v1.json#plan_only_validation`。

开发中保留的问题记录：首次授权fixture用了research_response而非正式experiment_authorize；其后修正mock父Review模式与async transport签名；集成暴露Plan误要求行动审计及unknown槽位重复本地调度，均已定向修复并复验。没有把这些过程写成一次无失败全量回归。未运行无关浏览器、Docker、完整R5执行或打包测试。全局Feature Registry仍有此前X42/X72的格式问题，本轮只检查新X73条目，不修改旧登记。

当前修复source SHA-256：`d96dd62ee19d5cee9c296c09bb02ed9c8fbe354e6beb6eee5c729ff5aa546867`（237个源码文件）；真实数据库SHA-256仍为`ba277290c2a2a3718d154c3ba268d1128216f72bebeda9c8305ee82869c8f1bf`。原live与新修复指纹分别保存，不重写原run绑定。

最终定向组合82 passed / 225.06s；此组覆盖早前通过组，不累加为更多独立测试。UI三份脚本node --check、CLI只读预览、X73 Registry schema/测试节点/证据绑定及相关diff --check均通过；全局Registry旧错误保留。真实启动预览仍未应用，本轮结束在用户要求的live之前。


## 11. 2026-10-25 X73真实Plan-only启动（用户明确授权）

用户已明确授权本次在同一工作区调用科研模型并写原库，新execution子上限9,083,918 microUSD，不恢复旧run、不增加课题预算、无仲裁/Docker/实验/提交或push。已按正式experiment_authorize命令零费用应用§10预览，原Proposal评审绑定及旧policy_run整行验证不变。

- 新policy_run_id：`policy-b8485f72d48b4bd9`
- 新execution_id：`exec-ffe6069dae6c41b690d67c948838ca60`
- 本地授权execution：`exec-eadc1788ff2f46b1b36b5834d46da065`
- 新mandate：`mandate-78abc6d75de8449f6af8cad0606b0ee399b6240d8087f65090e66a960cb2cc8f`
- 启动器：原运行根目录 `execute_plan_only_x73.py`，PID35576，2026-10-25 15:17:03 Asia/Shanghai启动
- 原始启动与授权证据：`prepared-x73-plan-only.json`、`x73-applied-authorization.json`、`x73-launch.json`；run-manifest保留原记录，新增plan_only及x73-plan-only-live条目
- 首次运行核对：running/control revision0，owner epoch34、lease有效；首轮观察准备中，尚无新step/模型调用，不把这一状态称为Plan草稿或评审完成

启动基线113 calls；topic limit19,756,578/settled3,675,508/available16,081,070，新execution limit9,083,918/settled0/available9,083,918；hold/unknown为0。原execution仍completed，其9,083,918剩余额只作为新子上限参考，不迁移旧费用或刷新课题资金。原Topic→Proposal终态与最终导出保留。

只读heartbeat `plan-only-x73-5` 已ACTIVE，每5分钟检查本次新ID、原回执、费用和真实阻塞；有变化/待办才通知。结束、暂停/停止、失败、整体阻塞或启动器返回且owner释放时删除/暂停监测，不自动修复、重试、resume或另起run。启动后的科学进展与实际费用以R2及精确Plan/Review回执为准。


## 12. 2026-10-25 P333-X74：Plan设计/执行绑定分离与原响应恢复预览

X73实际于15:37:49进入output_blocked/waiting，owner释放，监测plan-only-x73-5已删除。原作者操作 `call-6afe4a7e41edb5ae1b066994` 的JSON完整且通过冻结schema，但5个model节点缺少profile_version、max_calls缺失或0；这些字段在原schema允许，却被本地执行级跨字段校验拒绝。原作者材料没有实验被试模型配置目录，不能拿Plan作者的DeepSeek配置补作被试。Plan role仅登记了schema，没有author_draft权限，且旧跨字段错误correctable=false，因此纠正调用0，未进入独立Review。

### 通用修改

新作者请求使用experiment-plan-design/v2，同源生成Proposal/mandate绑定与原RQ集合schema。model节点的非空user提示词同时在wire schema和本地要求；分析单位/依赖错误保留精确可纠正诊断。计划可记录待绑定的运行配置，但仍要提供可评审设计；旧profile_version/max_calls字段保留，不猜值，0仅表示未绑定。

后续执行通过experiment_node_bindings绑定确切Plan及节点，引用experiment_model_profiles中的真实配置并明确正调用上限。解析与Bridge校验在commitment/发送前执行；缺项、冲突、外来配置、上限不足或零预算阻断副作用。配置内容进入已有预览指纹和commitment，旧绑定路径保留。UI profile与执行预览读取同一冻结配置，改变配置需重新预览；本轮没有应用任何真实执行绑定。

Plan加入统一作者纠正登记，新v2 author_draft最多两次且计数跨重启/consumer保留；纠正是新草稿，仍需独立Review。原v1没有追加付费权。唯一允许的历史处理是通过共同output-recovery入口追加plan-design-interpretation/v2：精确核对原operation/job/Plan-only决定/mandate/Proposal、raw与原失败，复验相同科学内容，不改原响应、失败或费用。显式应用前旧消费者继续blocked；应用后原消费者才可提交，不自动晋升或执行。

### 当前真实恢复预览（尚未应用）

- policy run：`policy-b8485f72d48b4bd9`；execution：`exec-ffe6069dae6c41b690d67c948838ca60`，仍waiting、owner释放
- 原决策 `call-3a2483938ef725ad045f5470`、原作者 `call-6afe4a7e41edb5ae1b066994` 均保留，不重买
- raw：`raw-736cbde15e786475ce8397e104a8d9ec`；request hash：`24e416502598957570f5e10633b95208f43305dbc9ad8bd43e818510c2daf0d0`
- 预览：`${EDARA_LEGACY_DATA_ROOT}/tmp/user/x74-plan-recovery/original-recovery-preview.json`；简明接入：`prepared-original-recovery.json`
- recovery_kind=plan_design、ready、existing_processing=false、scientific_content_equal=true，原JSON科学对象严格相等；模型调用/费用需求均0，不新增付费纠正权限
- 尚无Plan版本或独立Review；恢复本身不赋予科学资格。原响应中模型集合、每格场景数等待定内容仍保留，Reviewer需要真实判断，不由程序自动补全

若后续用户授权：先按确切operation/request/raw走正式output-recover，再复验版本、控制、余额，按原任务在同一waiting执行消费原作者响应；之后独立单评仍是单独调用。不能直接重跑原决策/作者，也不能把本预览当已应用或已恢复。

课题累计结算3,721,797、可用16,034,781；本次Plan执行结算46,289、可用9,037,629 microUSD，hold/unknown均0，两层不相加。115个operation/116个attempt，原作者processing仍3条。此任务没有真实模型调用或原库写入。

### 定向验证与未扩展范围

35项新增定向用例全部通过，含真实SQLite/PolicyLoop/Dispatcher/R1/R2的3条model节点闭环：未绑定设计单评收尾、缺提示词后有界纠正再Review、历史v1已付raw在显式恢复前阻塞/恢复后原消费者续接，均保留旧calls/raw/失败/费用。纠正计数跨数据库重开，pause、预算、unknown与程序契约错误均有边界用例。

组合检查在实验Bridge测试前已有77 passed，随后1项失败（152.99s）；剩余原回执/旧作者/元数据等回归43 passed（13.65s）。各组可能重叠，不汇总成一次无失败全量回归。初次纠正测试揭示Pydantic派生too_short连带错误，现仅对足以解释容器失败的明确子字段错误传播纠正性；负例保留。新HTTP测试曾缺fixture import，补齐后2项通过。

独立执行缺口保留：未修改的APIBridge直接生成确定性operation_id、只建child job，未先operations.prepare便传给LiveModelClient；client将显式ID当续接而返回operation_missing。失败测试直接调用Bridge，未经过本次设计/绑定解析，属于既有完整R5首次操作登记接线问题。本轮不删除R2守卫，也不扩展为实验执行修复，不能宣称完整R5通过。混合compute→model依赖的执行支持也仍未实现；设计允许描述它，执行预览继续阻断。

权威记录：current-capabilities-v1.json#plan_design_recovery_validation，Feature P333-X74；新登记自身schema和证据校验通过，全局既有X42/X72登记问题未改。未启动真实恢复/续跑、Docker或实验，未提交/push。

新源码SHA-256：`b6a12ebe9929b7018354202472648b9a6643266e91b8902ba70c1ea0012345cd`（238文件）。本次原库前后SHA-256：`ab569928dd626eceba8016db6bebea0bc12ee25aa460b640b1edb18f1ff25fa0`；原live源码与失败证据不改写。


## 13. 2026-10-25 X74同一Plan-only执行恢复（用户明确授权）

用户已明确授权按§12预览零费用恢复原Plan响应并在同一run进行真实模型调用/原库写入，沿用剩余9,037,629 microUSD；不重买原决策或作者，Bridge后续另处理，无仲裁/Docker/实验/commit/push。

已正式应用output-recover，operation `call-6afe4a7e41edb5ae1b066994` 的processing `process-3f55edeae0797e428ac343bc3d77a2d3` 保存为独立解释；原raw/科学JSON/费用不变，新增调用0、费用0，不新增旧v1纠正权或科学资格。正式回执 `x74-applied-recovery.json` 与logs原结果保留。

同一 `policy-b8485f72d48b4bd9` / `exec-ffe6069dae6c41b690d67c948838ca60` 已于16:32:56 Asia/Shanghai恢复运行，启动器execute_resume_x74.py/PID37276，control revision1、owner epoch36、lease有效。启动前115 calls、116 attempts；topic settled3,721,797/available16,034,781，原execution limit9,083,918/settled46,289/available9,037,629，hold/unknown0。没有新建研究run或拨款；原Topic→Proposal run仍completed。

第一次启动器PID36740只在resume/模型发送前的owner空值检查报TypeError；released owner为null。原脚本、stderr及before/after hash已保存在logs和run-manifest.technical_preparation_records，修正启动检查后才执行已授权resume。没有修改框架源码、科学契约或任何模型结果，不能把这次准备失败当作当前run终态。

以prepared-x74-plan-resume.json、x74-applied-recovery.json、x74-launch.json及run-manifest最新x74-same-plan-resume条目为准。首个检查仍是旧step0的原消费者处理，历史action_blocked/error可留存，应结合恢复processing与当前owner判断；尚不能将恢复解释称为Plan已发表或Review通过。

只读heartbeat `plan-only-x74-5` 已ACTIVE，每5分钟核对本执行状态、回执、单评和费用。有实质变化/待办才通知；终态或整体阻塞报告后删除监测，不自动修复、技术重试、resume或另起run。Bridge缺口不在当前授权范围。


## 14. 2026-10-25 P333-X75：显式暂停与通用读取性能优化

用户要求先暂停，再优化本地读取，完成后停在续跑之前。已通过原Policy/R2控制pause，revision1→2，当前paused/desired_control=pause、owner释放，inflight/unknown均0，启动器返回paused，plan-only-x74-5监测已删除。没有杀进程、丢弃回执或释放未知费用。

暂停请求前已在途的Plan修订call-d077953715a3ddab16a34c50正常保存、结算15,749 microUSD；这份调用由此前已授权的run发送，不是优化任务新发。当前共118 operations/119 attempts，Plan仍仅v1；恢复时应先处理原修订响应，不能重买。课题累计3,795,064/可用15,961,514，本execution累计119,556/可用8,964,362 microUSD，两层不相加。

### 修改与边界

1. reference_catalog只遍历一次证据集合，保留原字段路径、别名排序、hash和校验结果，不删除科学材料。
2. 新的小型read_scope工具只在一个连接/一次拥有的SQLite读取快照内复用纯读取；最多128项，返回副本，结束即销毁。已有调用者事务不缓存，写入后禁用本范围复用，数据库/模式/事务变化失效。没有全局长期资格缓存或新持久账本。
3. R1版本/资格/ReviewPacket、原review bundle和immutable saved-result证明在同一快照内共享；旧review_output恢复证明按原operation绑定复用。R2的控制、租约、预算、发送与发布方法不缓存，仍在原边界实时检查。
4. R3策略窗口共享一次原始记录集，保持原进展计算语义；run_requirements保留所有祖先元数据，但仅加载本证明涉及的查询/报告/决策正文，继续核验原请求、回执和40/40处置。没有改旧观察格式或模型输出契约。

### 同库只读性能证据

| 读取 | 优化前 | 优化后 | SQL前→后 | 输出 |
|---|---:|---:|---:|---|
| 完整科学观察 | 255.60秒 | 42.04秒 | 33,912→4,406 | 逐字节相同 |
| 单个Plan资格 | 15.97秒 | 4.79秒 | 1,890→1,112 | 逐字节相同 |

完整观察约6.08倍提速、SQL减少87%。其中R1 snapshot执行次数4→1，eligibility67→8，旧恢复_verified126→1，saved_result497→17；证据ID递归访问72,831,078→59,617，R3记录_values630→26。函数累计时间存在嵌套，不相加解释总耗时。

基线与优化代码在独立Python进程使用同一暂停mode=ro/query_only数据库，双方cProfile开启，PYTHONHASHSEED固定为0。初次随机种子不同只导致原有evidence列表顺序差异：按ID内容相同，其他全部字段相同；固定环境复验后输出逐字节相同，没有借排序修改掩盖科学差异。完整观察仍约42秒，剩余主要有历史Offer重建和大历史结果读出，本轮未实测在线总耗时，不能把单次观察加速比例当成live整体加速保证。

性能目录：${EDARA_LEGACY_DATA_ROOT}/tmp/user/x75-read-performance，保留performance-summary.json、前后profile指标、measure.py和baseline-src/原输入hash，供复验；重复的大观察临时副本在逐字节核对后清理。

### 验收与交付

第一组52 passed/20.89s：新read-scope/引用对照、检索证明、分组处置和R1版本；第二组101 passed/46.55s：R2操作/控制/预算、原输出恢复、含model节点Plan闭环、轻评审与自动路由。覆盖返回值隔离、同连接写入/回滚、外部连接变更、schema变化、读取结束后的暂停/预算fence和版本失效。不是全量回归；没有Docker/实验或无关浏览器/打包检查。

原库从暂停落稳后的hash在基线、优化后及最终检查中一致；原响应、评审、旧错误和费用不改写。现有实验Bridge首次登记缺口不在本任务内，未修复或启用。当前必须保持paused，未来仅在用户明确授权后重新核对原回执、source版本、控制与余额再续跑。未提交/push。

原库hash：`47a2d0f59095fbbd129b1f06663ed4dc4ae70f7a97ba150a0a802724dc9196c0`；优化源码：`364a53737277ae1a0aaac7cff256d5495d21c3636a0c7227add17b8632d4b289`（239文件），基线源码：`b6a12ebe9929b7018354202472648b9a6643266e91b8902ba70c1ea0012345cd`。


## 15. 2026-10-25 X75同库续跑：先消费暂停时原修订响应

用户明确授权在同一Plan-only run真实调用模型及原库写入，沿用剩余8,964,362 microUSD，不重买已有响应，单个独立Reviewer、无仲裁；不处理Bridge、Docker或实验，不提交/push。启动前只读复验暂停响应call-d077953715a3ddab16a34c50的原schema、metadata、原消费者、Proposal/mandate/RQ和target绑定全部通过；已有model-json及structured-output处理回执，无需另买整理或重新调用作者。该响应尚未提交版本，结构通过不等于科学Review通过。

- 同一policy：`policy-b8485f72d48b4bd9`，execution：`exec-ffe6069dae6c41b690d67c948838ca60`
- 原修订author job：`job-388104f4e46b4e748cfb01b27929e016`，raw：`raw-2cbe5e38a0eefe5853ad9a02d3a99d23`
- 原structured processing：`process-b466f7943eb63c7f9c81a1727baafe5f`；request hash：`808b7b4e93926b6b230ef4d4f6bc7b5749e072e964b942a5015dedaa5f0dedc1`
- 原step2：`pstep-5b1aec63949d4428`，原修订决定call-2458a78d1f4dc77d7974a134保留，不重买
- 启动器execute_resume_x75.py，PID40288，2026-10-25 18:37:03 Asia/Shanghai；control revision3、owner epoch37，首次核对running/lease有效
- 证据：prepared-x75-plan-resume.json、x75-launch.json和run-manifest最新x75-same-plan-resume及对应日志，原记录不覆盖

启动基线118 operations/119 attempts；topic limit19,756,578/settled3,795,064/available15,961,514；run limit9,083,918/settled119,556/available8,964,362，hold/unknown0。新余额不是重置后的新子上限，原暂停前修订费15,749已含在账本中，不重复相加。旧Topic→Proposal run仍completed，不恢复它。

原Plan v1的experimental_design partial及四项要求保留。修订原响应的目标是补辩论最终记录、失败输出处理、异质面板定义和主要指标族；是否充分由保存后的单人Review独立判断。不能把恢复调用/版本增加当作科学接受。

heartbeat plan-only-x75-5已ACTIVE，每5分钟只读核对精确版本、操作、费用和阻塞；有实质变化/待办才通知，结束或整体阻塞即删除，不自动修复、技术重试、resume或另起run。X75性能对比仅是只读基准，不宣称此次live总耗时按同倍率下降。

启动后核对：18:40:29已消费原修订响应保存Plan v2 `rv-b007bd1b59deec81fea2af1855e7bb2d3836b8a98c9f68fadc6fa9ccdf19171d`，尚待单人独立Review；原四份受保护调用各仍1次，累计费用119,556和可用8,964,362 microUSD未变，不把版本保存当科学接受。


## 16. 2026-10-25 Plan v3最终核对与导出

本Plan-only run已于19:07:37（Asia/Shanghai）正式完成plan_reviewed，execution completed、owner释放，启动器returned/exit0；plan-only-x75-5监测已删除。用户随后仅授权最终只读核对、导出和更新交接，未授权推进实现或实验。

精确目标：`rv-1d748d5d6f6b8459909cf19e61297992a37c21609be6684a1aa445cbf6ae0b50`，数据库revision3；review bundle `rrb-92dd6698f1a1d1a29fb6c0ece90ca883`；结论 `conclusion-22e680561c606bc53c794ffde9a93cff99e3713225169f86dbb7f9b993a5b515`。当前链为Idea v2→Method v4→Proposal v1→Plan v3，父链和最终Plan资格均eligible。原Policy报告的“experiment_plan v1”是冻结catalog短键v1，目标id确为revision3，不是旧版本误绑定，原文未改。

### 完成内容与评审含义

本阶段产出3个Plan版本，各一次独立模型Review；无仲裁，不是最终版本三评。三次同为research-stage/light-plan-v1、同一16项标准、research-reviewer-1单槽，模型均DeepSeek系列。v1 experimental_design partial，要求明确辩论后记录单位、失败输出处理、异质面板定义和主要指标族。v2增加四项结构澄清，但Reviewer仍将具体参数和dry-run缺失判为设计partial。v3进一步明确pre_registration_parameter_freeze、逐项UNRESOLVED及dry-run未完成，并使missing_rule=exclude_unit与complete-case规则一致。

最终Review 15项pass、1项partial；experimental_design pass，R1 eligible。仍partial/open的 `requirement:rql-2a435d1f130e6313668fe7bc` 在当前设计阶段nonblocking，要求下阶段补模型集合/样本数/参数、情景与预期成本基准可行性及真实合成dry-run。v3通过包含Reviewer对阶段边界的书面解释变化，不是程序降Gate，也不是这些缺项已补齐。v1/v2原否定意见、所有失败及费用保留。

最终Plan共有11个协议设计节点（5 model/6 compute），不是执行记录。purpose=confirmatory仅为拟议定位；seeds=[]、data=[]，units仍为四个维度标签，不是实际样本清单。不存在当前课题的环境、资源、实现、验证或实验结果记录；execution_authorized=false、empirically_validated=false、handoff=implementation_requires_separate_authorization。Bridge首次操作登记及混合依赖执行缺口也未在本轮解决。报告open_questions/r5_todos为空不表示没有执行前待办。

### 导出与核对

原运行根目录新增以下9份文件，原Proposal8份导出及其hash保持不变：

- plan-v3.md / plan-v3.json：精确Plan原文、所有字段、依赖与继承要求
- plan-validation-report.md：实际完成、三版评审、执行前缺项、费用与核对边界
- plan-reviews-original.md / plan-reviews-original.json：三份原意见、提供方content、归一化结构及调用引用，不导出隐藏推理
- plan-review-materials.json：系统生成的三份冻结Review输入与hash
- plan-conclusion.json：原正式结论与检索验收记录
- plan-final-state.json：终态、完整性检查、原回执证明及保留问题
- plan-export-manifest.json：导出hash与数据库不变证明

SQLite quick_check=ok；三个保存Plan payload均与对应已验证原作者内容一致，未人工补配置/次数/样本或dry-run。新Plan run的10/10原wire/raw/profile绑定逐份验证通过，全部10 attempts为单次response_captured/settled。4份protected已有调用仍各1次，旧作者raw/request hash与恢复准备记录匹配。当前40/40检索处置按原请求证明复验通过；第8组旧阅读措辞勘误继续保留。资格检查使用必要父链回执，未重复完整重扫旧113调用及全部PDF；原Proposal8导出hash复核通过。

规范化Plan、三份Review结果/原content、原输入hash、正式结论与导出JSON逐项核对一致，Markdown科学字符串完整、代码围栏配对。导出前后research.db hash相同，本连接修改0；只写导出文件、run-manifest.plan_final_export索引与本交接/权威状态。没有模型调用、实验或代码改动。

### 费用

| 范围 | limit microUSD | settled | available | hold/unknown |
|---|---:|---:|---:|---|
| 课题累计 | 19,756,578 | 3,933,233 | 15,823,345 | 0/0 |
| Plan execution | 9,083,918 | 257,725 | 8,826,193 | 0/0 |

Plan费用：Policy4次125,417，作者3次48,816，Reviewer3次83,492 microUSD，总257,725。启动Plan前课题累计3,675,508，与新阶段相加为3,933,233；两行scope总额不能相加。全库123 operations/124 attempts，Plan阶段10/10。X75最后续跑增量138,169；暂停前在途修订15,749早已计入，不重复相加。完成execution的剩余额不自动授权恢复或下一阶段。

后续须另行明确实施/资源/环境/执行授权、具体模型和样本等预注册参数、真实节点绑定及调用上限，完成技术验证与dry-run后才能产生实验结果。当前只交付已评审计划，未推进下一阶段、未提交/push。最终机器证据见current-capabilities-v1.json#plan_only_final；旧离线验证和旧失败记录保留其原适用范围。

数据库SHA-256：`3d7506f9b04a0d33886370e4a6f0674370f21d96de73dd2b6293757a77c54bd9`。最终框架源码SHA-256：`364a53737277ae1a0aaac7cff256d5495d21c3636a0c7227add17b8632d4b289`，239文件，与X75启动匹配；分支codex/framework-migration，HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536，工作树未提交。


## 17. 2026-10-25 X76执行准备、Bridge修复与离线预览

用户“ok做”授权执行规格草案、Bridge通用修复、离线dry-run和真实试运行报价预览，完成后停下；无真实调用、原库写入、Docker/实验、commit/push授权。原Topic→Proposal和Plan-only继续completed，Plan v3、评审和费用不变。

Bridge首次槽位现在先通过共享输出契约、prepare_json和OperationService.prepare冻结原请求/报价，再按原operation_id进入R2。maximum快照绑定相同ID；已有槽位不重新报价或重买。subject只要求JSON object，不臆造科学字段，无付费格式修正。原raw消费后，child提交事务重查控制/依赖，blocked可在有效回执后收口done，旧error不清除；done冲突拒绝覆盖。客户端显式operation guard保持不变。归档SubjectService只复用稳定槽位原则，不恢复旧账本。

定向38 passed / 6.95s，文件为test_experiment_bridge.py、test_bridge_registration.py、test_bridge_schedule_dryrun.py、test_plan_design_binding.py；临时SQLite和固定mock transport。初次两处测试断言错误已修正；综合命令另有不存在路径而0 tests，纠正后通过，不写成一次无失败全量回归。15槽位fixture验证三种假模型、三轮、各自final及重放零新增发送；它是手工冻结fixture，不是完整真实Plan编译。独立只读代码审查未发现本次修复缺陷。

当前原运行根下execution-preparation-x76保存execution-preparation.md、execution-spec-draft.json、model-inventory.json、synthetic-dryrun.json、trial-cost-preview.json、preservation-check.json及复现脚本/配置参考。两个合成成本表验证四类评分和非退化期望成本基准，同outcome regret允许负值；统计样本量、评分标签和聚合约定仍为待确认，不是科学验收或模型输出。

实际冻结角色配置为max_available/v2，旧磁盘4096配置不作已应用报价。仅DS/GLM两种模型身份，无实验subject注册，第三模型未知。最小1情景×3模型×1重复的baseline+debate草案15次，已知两种模型包络4,726,975 + 5×U3 microUSD；全8条件33次为10,399,345 + 11×U3，未含实现/评审/计算费用。U3未知，不伪造完整报价，不减输出上限。累计topic settled3,933,233/available15,823,345；已完成Plan execution settled257,725/available8,826,193；hold/unknown均0，两层不相加，无新run/action授权。

剩余接线：compute预检EffectService回执按Plan/implementation/input/result绑定；subject可见资源投影；条件/多模型多轮slot编译；实际ImplementationBundle输入输出schema消费。现有backend始终运行实现，但protocol_mapping仅检查键覆盖，不能证明计算完成。当前resources合并存在executor材料泄漏风险，因此保留mixed dependency阻断，不以删依赖或pass=true绕过。参考归档StudyJobService的固定subjects/rounds/history，可沿用现有Backend/EffectService/Bridge，不引入DAG框架。发送前授权不能按Plan列表被推迟到模型调用后。

执行前还须明确三种subject身份、参数与token匹配、评分ground truth、聚合panel对照、场景/精度、实现/环境与独立授权。新草案不修改Plan purpose、旧开放要求或第8组事实勘误，不自动重评。下一步应先补最小执行接线，再形成确切请求和完整报价；当前禁止启动真实试运行。

源码指纹：`c54e8b657e1c72929be115d9a02912a70a404561960d944cb383a6c05ffccf91`（239文件）。数据库hash仍为`3d7506f9b04a0d33886370e4a6f0674370f21d96de73dd2b6293757a77c54bd9`，与最终导出时一致；原16份内容文件及2份索引hash复验通过。代码修复与草案证据见current-capabilities-v1.json#execution_preparation_validation；Registry X76的offline_validation accepted，完整R5及live未验收。branch codex/framework-migration，未提交/push。


## 18. 2026-10-25 X77自主实验准备闭环与资源界面

用户明确要求开发通用的资源→实验Agent→缺口→补充并继续→准备完成闭环，并追加独立资源登记和缺口交互前端。本轮授权止于代码、必要定向测试和离线闭环。公开来源按额度自主；远程GPU支持用户SSH主机；运行时/驱动由用户提供；资源不足先由用户选择补充或改方案；准备完成等待新的实验授权。未修改原研究库、Plan/Review/失败/费用，未启动真实准备、Docker/SSH/GPU或实验，未commit/push。

### 实际交付

- 统一目录是ProfileStore/ResourceService/环境事实的读模型。API、计算、材料来源与实际可用/授权/验证分开；不暴露秘密值，同模型别名不充当不同模型。新增全局“资源”页，未建课题即可登记；来源登记不下载。
- needs_resources具有精确task/Plan与结构化能力缺口。补充并继续追加R2资源revision，不改旧execution config/预算；部分满足不答复。需要GPU探测时在原run预算下先验证，全部满足才继续。用户普通答复不能伪造资源满足，pause/stop/unknown不被越过。选择修订仅记录用户方向，由Designer写新Plan并独立Review。
- 新preparation范围与execution分开。复用现有Implementation委派，持久task及每一步冻结packet/原response，工具结果分页可读，自己的下载/构建改变目录不重买已付决定。新preparation_task字段纠正最多2次；保留旧响应和费用，不给旧v1/Reviewer/subject追补权限。
- typed工具可搜索公开来源、读README/依赖、获取数据、冻结Git commit及submodule/LFS、解析目标Python依赖、构建源码框架和环境。首次未知hash在实际取得后计算；公开GET确认失败才有界恢复，压缩响应和公网目标固定通过原字节及连接级检查。
- Docker/SSH共用原Effect/Backend，显式host key/凭据引用/SFTP远端目录和GPU选择。构建网络关闭，只消费已冻结材料；实际image/build/probe回执证明安装与输入。计算报价按整个allocation-hour，SSH价格缺失不假定免费，计费未知保留hold。
- ImplementationBundle可声明有限slots和节点I/O，真实消费者核验映射/输入/输出；compute前置绑定原effect、Plan、implementation及input hash。subject按显式资源角色投影，二进制保留明确编码。实现验证绑定实际环境/计算配置/材料，后来的blocked不能用先前ready掩盖。preparation_ready保存确切绑定和完整模型/计算包络，仍execution_authorized=false。

### 验证与失败记录

核心组合239 passed /1 skipped /108.43s；skip是未配置真实Docker的既有测试。源码收口后的绑定回归7 passed /7.20s，包含旧验证不能用于新host、latest blocked、二进制executor材料隔离（与组合有重叠，不加总）。Edge本地界面回归18 passed /68.23s，含新增3资源页/overview缺口case；仅原websockets弃用警告。准备及原Policy/作者纠正另有82 passed回归，与主组重叠。

原SQLite/Dispatcher/PolicyLoop闭环验证：获取固定数据→实际fixture构建回执→作者实现→compute原回执→独立验证→prepare ready；阶段内无subject发送或实验commitment。另覆盖等待原委派不重买Policy/audit、GPU资源补充先实测再继续、工具完成后暂停且丢步骤回执时复用原响应/下载、预算与旧绑定不刷新。

过程失败均保留：tar探测流位置、环境fixture回执字段、嵌套job父关系、资源验证状态断言已修；独立审查发现的正文丢失、无真实task job、目录变化导致重复请求、原consumer不足、extras/目标Python兼容与网络字节边界均补验。浏览器曾因分开Python环境缺playwright/jsonschema而收集失败，最终复用本机已安装包和Edge，没有安装或下载。不是一次无失败全量回归。

wheel采用临时source副本、--no-isolation，不改仓库原build/egg-info；250份源码/静态资源与包内字节一致，11模块及CLI隔离导入并禁止socket通过。experiments extras固定现有docker7.2.0、paramiko5.0.0、httpx0.28.1、httpcore1.0.9及Python<3.11的tomli2.0.1。wheel hash `2382ce8d74381cc75b5ceafecbcf282f295181cd947cf555bd620bcdf98d9432`；源码 `1c8763aebbac999302427790ffeadde1119490ed64b20ff36eb14bc4ef3bf0c6`。外部证据为tmp/user/x77-final-evidence、x77-wheel、x77-resource-ui-evidence，源码绑定汇总见current-capabilities-v1.json#autonomous_preparation_validation。

### 当前研究与后续边界

原database hash仍`3d7506f9b04a0d33886370e4a6f0674370f21d96de73dd2b6293757a77c54bd9`；16份原内容导出及2份索引核对通过，受保护用户文档hash不变。课题累计3,933,233/可用15,823,345 microUSD；已完成Plan execution累计257,725/可用8,826,193，hold/unknown均0，不重复相加。旧run保持completed，无新真实执行或拨款。

当前课题仍需用户实际登记可用模型/主机/额度。第三模型是现行Plan条件，系统应提出缺口，由用户选补资源或允许修订，开发者不填模型和科学参数。X76人工执行草案仅是开发参考，本轮未将其写成科学正式规格。

真实SSH/GPU、公开下载及科研模型未验收；仅接口/恢复/边界由fixture证明。首版Git仓库适配GitHub/GitLab，其他主机用适配器或固定归档；Python为依赖主路径，不冒充所有语言包管理器。用户提供远端运行时和驱动，系统不购云实例或改主机。后续如授权真实准备，应使用新preparation execution和实际资源预算，完成后停在实验授权之前。Registry X77仅offline_validation accepted；分支codex/framework-migration未提交。
## 19. 2026-10-25 X78工作台重启与准备启动预览（未启动）

用户仅授权重启工作台、登记已有资源、核对配置并出准备预览；另明确选择草案子上限$5、累计下载1GiB、存储4GiB、单项512MiB。没有应用preparation mandate，没有创建新run/action额度，没有模型请求、下载或计算探测，不恢复已完成run。

核对8781监听PID22228及完整命令行、创建时间后停止旧start_workbench_x69.py；新PID50652运行tmp/user/x78-preparation-preview/start_workbench.py，挂载原workspace并明确data_root以启用资源登记。启动脚本只读原Plan execution配置，去掉旧budget/execute开关；启动器不派发研究。health正常，资源页真实加载、页面脚本错误0。data_root另发现一个既有课题，仅展示，没有创建或运行它。首次/api/runs的10秒读取超时，后续正常浏览器等待成功，不将其当作研究退出或启动失败。

通过正式import-model接口将原冻结DeepSeek与GLM配置登记到ProfileStore，研究库连接mode=ro/query_only。版本分别为`mp-4937c7d1dec1dac846304f1eb3b2d3bb1d6893cdd675a8a99e9b2d3888841adf`及`mp-b22b80265af05c8de9627218351d10d3496b2d698cd5275d10ccc85167553172`。只登记资源，不授实验被试权限；凭据引用存在，网络连接未探测。

准备配置草案`preparation-preview-x78`：`ep-b16ee1d567678ce003da7bb7e531ff1eb1f80820358f5acb3bf43478f9a143ad`。沿用Policy/Designer/单个Plan Reviewer=DeepSeek；新阶段建议Implementation=DeepSeek，独立参考和独立实现验证=GLM，均独立job，不启用仲裁。experiment_model_profiles仍为空，不替系统挑选实验被试。纯配置校验valid/ready=true；精确Plan v3的preparation-authorization-preview applicable=true，但未应用。

原Plan v3要求三种不同模型身份，目前仅两种；也没有登记local/SSH计算环境。二者作为后续准备任务应处理的资源缺口，系统可先观察和检索再请求；不预设必须GPU、不编造第三模型，不先由开发者写科学参数。$5是草案执行停止上限，不是预计费用或完成保证，未写R2账本。

原库hash仍`3d7506f9b04a0d33886370e4a6f0674370f21d96de73dd2b6293757a77c54bd9`，原Plan execution completed，owner未持有，未新增preparation execution。课题settled3,933,233/available15,823,345 microUSD；旧Plan execution settled257,725/available8,826,193；hold/unknown均0，两层不相加。

预览证据在原运行根目录`preparation-start-preview-x78/`：preview.md、start-preview.json、只读授权预览、执行配置及校验、资源目录、UI截图和最终不变核对；manifest记录hash。实际启动仍须用户明确批准本预览中的新preparation授权和$5新执行。此操作任务未改框架代码、未提交/push。


### X78补充：用户指定AutoDL MiniMax候选

用户截图指定MiniMax-M3.1-Flash作为第三模型。只读核对原GLM确用AutoDL及AUTODL_API_KEY；同Key GET /api/v1/models返回200并列出确切型号，未发送生成请求。公开市场model96为enabled、1000K上下文，输入/缓存/输出为¥1/¥0.1/¥4每百万tokens，与截图相符。

已登记`mp-8dfb205c2d339bf06456cfc6c7636b4050e87f2f7d2ced86d2185ff01e29bc91`，model_family=minimax，共用原AutoDL凭据引用及账户组；目录现有三种模型身份。valid=true/ready=false：输出上限及推理计费边界仍未知，平台文档链接仍指向M2.5，未照搬GLM或把1M上下文当输出上限。美元折算沿用原AutoDL账本6.7249 CNY/USD（2026-10-14），不是新汇率报价。未绑定被试槽位、未更改原Plan/角色草案/$5上限，原库hash未变。证据追加在preparation-start-preview-x78/minimax-addendum.md等文件，初版预览两模型记录作为历史截面保留。

## 20. X79 MiniMax官方参数核对与准备预览更新（未试调）

用户授权优先查文档、补确认字段并更新预览；未授权付费试调或启动run。MiniMax官方OpenAPI给出M3.1-Flash上下文1,000,000、生成上限524,288、推荐131,072；思考始终开启，effort五档默认max，思考token计入输出上限。OpenAI兼容推荐max_completion_tokens，max_tokens仍有旧参数定义；reasoning_content独立返回。未将官方调试样例4096/16384当上限。

AutoDL公开model96详情仍链接M2.5文档，仅确认型号/1M上下文/价格，未证明上游上限及参数被AutoDL原样转发。已追加模型配置版本`mp-fc725be30cb02ab8689fd85d0ac21cc2c395ca02b1a48eb410f0bbcdb684be4a`，max_output_tokens=524288、reasoning_in_output=true，来源upstream_documented；capability_verified=false，valid=true/ready=false。没有使用未经明确采纳的upstream_documented_authorized标记，也未改变实验推理档位或被试绑定。

$5准备草案不变。按现有AutoDL价格及原汇率基准，若以后采用官方上限，保守单次包络460,552 microUSD；这不是已发送报价/预留。另给未执行的单次通用JSON兼容检查草案：max_tokens1024、reasoning_effort低档、重试0，建议独立诊断子上限200,000，保守包络149,312 microUSD。该小请求只能验证参数/JSON/usage，不证明512K或1M极限；未来发送须单独明确授权及R2记账，不能直接绕过当前未验证配置。

原库hash仍3d7506f9b04a0d33886370e4a6f0674370f21d96de73dd2b6293757a77c54bd9，费用/hold及completed状态不变。证据在原运行根minimax-metadata-preview-x79，原文快照保留于tmp/user/x79-minimax-metadata；公开索引含URL/hash。仅更新资源配置和预览/交接，没有框架代码修改、模型生成、准备run、commit或push。

## 21. 2026-10-26 X80单次MiniMax兼容检查完成

用户明确批准按预览发一个通用JSON请求，输出上限1024、诊断子上限200,000 microUSD、自动重试0；不启动准备或实验。通过原R2新诊断execution `exec-112d1d42e78b4846a9a3a7cf31fc66fb`，operation `call-minimax-probe-ede05166fdc9e40286969b31`，仅1attempt。实际body与批准预览一致；独立固定诊断profile不改变研究max_available策略或科学参数。冻结wire报价802 microUSD低于此前宽松包络149,312，费用上限不变。

响应HTTP200、MiniMax-M3.1-Flash、stop、严格JSON {"ok":true}；usage输入217（含缓存128）/输出7。第一次脚本capture_raw后遗漏process_saved，短暂billing_unknown；只读核对证实原计费器正常。随后同诊断执行补齐标准本地处理，socket审计禁止网络，原raw hash保留，没有重发、手动释放hold或重写费用。原初状态与脚本均保存。最后结算20 microUSD，execution completed、owner释放、hold/unknown0。

课题累计3,933,253、可用15,823,325；诊断limit200,000/settled20/available199,980；两层不相加。旧Plan execution仍completed且费用257,725，原版本/Review数量不变，原16份内容导出hash复核通过。没有新的preparation执行或实验。

资源版本追加为`mp-12e9506e62150427a68684f9027ada6b65bf4bbccfd71075c4d49e395d8236ac`，记录小请求prompt JSON证据。512K/1M仍未实测，完整capability继续标upstream_documented且未验证，不把该请求成功当作极限或多轮协议验收。报告与原回执在原运行根minimax-compatibility-x80，run-manifest追加model_compatibility_checks索引，原研究阶段结果不覆盖。未修改框架代码、未commit/push。

## 22. 2026-10-26 X81真实preparation启动

用户明确授权新建准备执行、科研角色模型调用、原库写入及额度内公开材料获取；子上限5,000,000 microUSD、累计下载1GiB、材料存储4GiB、单项512MiB。缺资源应提出申请，准备完成停止，不授权正式实验，不恢复旧run，不自动修复或另起run，不提交/push。系统既有冻结有界处理不被监测扩展；监测只读。

启动前通过mode=ro/query_only核对旧Topic→Proposal和Plan-only均completed，124 operations/125 attempts，10个科研版本/10份Review bundle。课题limit19,756,578/settled3,933,253/available15,823,325，hold/unknown0。工作台8781无监听、旧PID50652不存在；复用原不自动运行的启动脚本恢复为PID54572。未误杀或重启研究线程。

MiniMax追加版本`mp-246cca64ef0184a81fc240ec9b8b3813be7e38fbf32126bd1d4609949b73d8a5`，用户明确采用官方1,000,000上下文/524,288输出，capability_basis=upstream_documented_authorized。capability_authorization记录AutoDL极限未实测和X80仅1024上限通用请求的证据边界，未新增探测。新执行配置`ep-363dd1f1715db1b92e2646366eaf0d476d791905512161c04425da3c88a9b976`保留X78科研角色，加入DeepSeek/GLM/MiniMax可选池；没有experiment_node_bindings、计算主机或正式实验配置，不由开发者填写科学参数。

正式零费用授权execution `exec-c26c867d2f3f4a63b8c65dcd89f7433b` completed，追加mandate `mandate-c90c9c54383151ffee6de23258c4b959c25c3edb6a366dbb25278aeba481f3b2`，绑定原Plan v3，execution_authorized=false、budget_granted=false。随后由现有policy-runs/start创建新`policy-b8cea5624bc01749` / `exec-b77417f7ec32400ea41a287b2b7df907`，2026-10-26 08:12:01 Asia/Shanghai实际running，control revision0、owner epoch40且lease有效。通过工作台Policy线程运行，无单独resume启动器。

08:14:11只读截面：step0 `pstep-22078d1b143f4d22` validated/implement_experiment，原Policy job `job-d64cc4aacfc04d34b9b8e39ca08b5eb7`已完成，无行动审计；Implementation委派尚未建立，不把选择视为实现完成。Policy意图是准备可复现实现和合成检查，保留未定预注册参数待明确；原理由保存，不由监测改写。新execution已结算26,217/可用4,973,783；topic已结算3,959,470/可用15,797,108；两层hold/unknown0，不相加，不把子上限当新增资金。

五分钟只读监测`preparation-x81-5`已启用：有进展/费用/失败/用户待办才报告；完成、失败或整体阻塞后核对终态并停止，不自动继续。当前未登记计算环境，若系统提出资源申请按实际需求报告，不预设必须GPU。preparation_ready须实际Plan/实现/资源/环境/验证回执匹配，不能仅凭文字或新版本宣称准备成功。

原运行根`preparation-live-x81/`保存preflight、原授权preview/回执、模型和执行profile、start请求、launch、精简当前状态与源码绑定；run-manifest仅追加preparation_live，旧阶段终态和导出不覆盖。源码250文件hash仍`1c8763aebbac999302427790ffeadde1119490ed64b20ff36eb14bc4ef3bf0c6`，未改框架代码或重跑离线回归。工作树仍codex/framework-migration、HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536，未提交/push。

## 23. 2026-10-26 X82客户端连接与冻结菜单回放修复

X81最终于08:15:38（Asia/Shanghai）failed/dispatch_failed，owner释放，监测preparation-x81-5已删除。首次Policy已选择implement_experiment并结算26,217 microUSD；Implementation尚未登记operation或发送，未发生获取/构建/实验。用户本轮仅授权两项通用修复、离线验证与同一run恢复预览，未授权真实续跑。

### 修复范围与保留边界

Policy runtime使用memory连接创建LiveModelClient，Dispatcher另开动作连接；ExperimentService要求客户端和消费者同连接，原接线必然失败。现在experiment_actions在当前动作db上创建局部live客户端，沿用原profile、phase、budget；原客户端不变，跨数据库拒绝。没有删除service的类型/连接/profile/回执检查，也未改发送或提交时的控制/科学/预算校验；Implementation、reference_analyst和implementation_verifier均走相同绑定。

旧检索完成证明的失败来自未选QuestionTask新增requirements字段造成菜单schema hash变化。增加显式LegacyQuestionTask形状，回放只按原wire匹配这一确切旧schema，仍完整比较菜单、引用、观察、repair及内容hash；任意重哈希篡改、未知字段或科学输入变化继续拒绝。新QuestionTask保留结构化需求，旧选项不得通过恢复获取新字段权限。Policy恢复使用原冻结输入和原响应，不重算科研理由，不重买决策或检索。

### 实际验证

- 19项Policy packet回归通过（5.32s），覆盖inline/v1/v2旧schema、完整输入变化、自洽重哈希篡改拒绝和原付费响应复用。
- 实际runtime.build→Dispatcher→ExperimentService→LiveModelClient配固定HTTP transport、临时SQLite的3项接线测试通过（26.24s）；包含独立连接、暂停前保存决策后重建runtime恢复、只产生一份Policy响应和一次作者响应、缺资源进入原待办。其他角色的连接/profile保持一致，跨库拒绝。
- 错误profile、连接和客户端类型3项拒绝测试通过（1.71s），均未创建operation表或触达发送。
- 准备闭环、Policy实验动作、输出纠正、检索要求、分组处置和选择契约组合74 passed/1 failed（57.52s）。失败是历史note恢复fixture套用了当前自动注释投影，未复现其要验证的旧失败；明确冻结该测试的旧处理器行为后5 passed（2.07s，4项与前组重叠）。最终100个不同定向case分批通过，不是一次无失败的全量回归。

前期fixture错误（版本查询方法、HTTP流响应、未创建表的断言）已修正，失败测试session保留于仓库外x82-tests。未做无关UI、Docker、wheel或全历史模型重放；未调用真实模型。

原库mode=ro/query_only复验原Policy operation `call-0b835a26d44540fdfed02d57`及其原selection/编译决定一致，仍1attempt；原40条真实查询、8组处置覆盖40/40且completed=true。Plan v3内容hash仍5ca6f602122b1a45554838f783fb83e923dccc8f9f8c9eb3d5cb46ed8d1e82cd，R1 eligible。原库125 operations/126 attempts、10版本/10Review bundle，读取total_changes=0，前后数据库SHA-256均`20759764ea29897b3dc3e40b7782e60f2dc4b797000cf78d3e68a26d7302bf74`。

### 恢复预览仍有明确阻塞

原run `policy-b8cea5624bc01749` / `exec-b77417f7ec32400ea41a287b2b7df907`保持failed，control revision0、owner epoch40已释放。原Policy决定可复用，作者无raw/unknown待处理；但RuntimeService.control和execution_scope将failed视为终态，拒绝普通resume。现有工程continuation是新执行，不能冒充用户要求的同一run恢复。因此预览applicable=false/blocked_terminal_execution，不提供会偷偷改状态或另建执行的启动脚本。

后续若继续此目标，应先补明确的同run技术恢复命令，追加保留原失败/回执的处置记录，验证原Plan/mandate、冻结准备packet、原决策及累计预算，并区分修正读模型与科研内容变化；不能因40/40读模型修正而重新购买原Policy决定。该控制机制未在本轮两项修复中实现或应用。已完成的两个历史run继续completed，工作台未重启加载新代码。

余额不变：topic limit19,756,578/settled3,959,470/available15,797,108；本preparation limit5,000,000/settled26,217/available4,973,783 microUSD；两层在途/unknown均0，不相加。预览与验证在原运行根`preparation-repair-x82/`，新源码250文件hash `b81358c9986f557c88f90b270fc92ded32321c28aa50fbdee49377af8a5400aa`；Feature Registry X77追加维护记录、current-capabilities新增preparation_wiring_repair。branch codex/framework-migration，未提交/push。

## 24. 2026-10-26 X83正式同run技术恢复入口与可应用预览

用户明确授权补正式同run恢复入口、定向测试和离线恢复闭环，准备可应用预览后停下；没有授权真实apply/resume、模型调用或原库写入。P333-X83登记后实现policy.technical_recovery，复用原R2命令和控制事件，不新建恢复账本。

新CLI为technical-recovery-preview、technical-recover；HTTP为execution下GET technical-recovery-preview、POST technical-recovery。支持范围是preparation执行、原Policy决定已完成/结算、客户端绑定失败、动作子树尚无operation或业务提交。当前字段和新旧原请求都须按原回执证明；只识别通用客户端绑定错误，不把科学拒绝、JSON错误、unknown、用户stop或完成状态改成可重试。

preview是mode=ro/query_only，检查同一Policy/run/step、原wire/raw/selection与编译决定、完整科学绑定、当前Gate、scope预算、owner释放。apply事务内重算preview_id并对control revision做CAS；追加不可变execution_commands回执，保存原root/Policy/step/子job错误、结果及时间，保留原operation/raw/费用/scopes/grants/config。应用结果只是同一root paused、原step technical_recovery_ready，原失败子job blocked，以便start_job复用；应用不启动worker。之后另行普通resume。重复apply只读取原回执，不能覆盖后来的用户stop。恢复时原packet/决定/科学绑定变化或回执缺失直接阻断，不回到模型重买决定。

### 验证

实际runtime.build、Dispatcher、LiveModelClient、固定HTTP transport和临时SQLite复现原连接失败，再通过正式CLI预览/HTTP应用恢复同一执行。原Policy只发送一次；恢复后仅新增首次Implementation响应，进入原资源待办。原step/action job/冻结准备packet身份保持一致，scope/grant和原config不变，原失败进入不可变回执。测试还覆盖预算漂移CAS、已完成/用户stop、活动owner、科学变化、unknown、原决定或packet篡改、丢回执与重复apply不唤醒worker。尝试删除恢复回执被既有immutable trigger拒绝，生产保护未放宽。

组合63 passed /52.47s；随后丢回执及输入篡改补验1 passed /20.33s（与组合重叠）。首次组合因误写不存在的测试文件而0 tests；补验曾错误地直接删除不可变回执，改为只读故障注入后通过。失败session保留，不称一次无失败全量回归。未跑无关UI浏览器、Docker、wheel或真实模型。

### 原库预览与停点

原`policy-b8cea5624bc01749` / `exec-b77417f7ec32400ea41a287b2b7df907`仍failed，control revision0、owner epoch40已释放。正式预览applicable=true，preview_id=`75b30c67eae68f2b26a0f5a5c11c15d8a6646b31841432fe3db2c62f8e8e8712`。当前科学绑定与原决策时相同；old_run_requirements=false到current=true是X82原40/40证明的读模型修正，scientific_content_changed=false，不修改Policy原理由。原Policy operation仍call-0b835a26d44540fdfed02d57、单attempt、原响应和费用已验证；作者没有已有operation可重买。

可审查文件位于原运行根`technical-recovery-x83/`：recovery-preview.json、apply-request-not-executed.json、verification.json、source-binding.json和基线patch。申请幂等键为x83-same-run-technical-recovery-20261026；本轮未应用，未执行resume。应用时须重新检查preview/control；应用后依实际返回的revision单独resume，不假设静态预览永远有效。工作台仍旧进程，后续真实使用前须加载经验证新源码；本轮未重启服务或恢复监测。

原库前后hash均`20759764ea29897b3dc3e40b7782e60f2dc4b797000cf78d3e68a26d7302bf74`，125 operations/126 attempts、10版本/10Review，total_changes=0。余额继续topic settled3,959,470/available15,797,108；preparation limit5,000,000/settled26,217/available4,973,783 microUSD；hold/unknown均0。修复源码251文件hash `9bfd015eb483d339d2cc1db05d26b94b4c26d10e9b733814095b5e08c1893fe5`。Registry新条目单项校验通过，当前能力索引same_run_technical_recovery；未声称全库历史Registry无问题。branch codex/framework-migration、HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536，未提交/push。

## 25. 2026-10-26 X84零费用应用与同一preparation续跑

用户明确授权重启工作台、按X83预览应用恢复、真实模型调用和原库写入；沿用剩余4,973,783 microUSD及原材料额度，不重买原决定、不新建run、不跑实验。先只读核对原execution failed/owner释放、原Policy唯一operation和余额；251源码hash与X83验证相同。核实8781由PID54572及原start_workbench.py完整命令行监听后停止空闲服务，复用原不自动运行的工作台启动脚本，PID47648加载新源码。

通过新服务GET正式预览，preview_id仍75b30c67eae68f2b26a0f5a5c11c15d8a6646b31841432fe3db2c62f8e8e8712且applicable；POST technical-recovery使用原批准幂等键x83-same-run-technical-recovery-20261026。该事务返回recovered_paused/revision1、worker_started=false，原失败在不可变回执内，topic/run预算与冻结config逐项未变。正式预览及事务复验耗时较长，期间只等待原请求，没有重复提交、跳过校验或修改代码。

09:13:19（Asia/Shanghai）通过controls提交单独resume，幂等键x84-original-preparation-resume-20261026；仍是`policy-b8cea5624bc01749` / `exec-b77417f7ec32400ea41a287b2b7df907`。首次实核running、control revision2、owner epoch41、lease有效。step0 pstep-22078d1b143f4d22为technical_recovery_ready，保留原error是预期历史记录；原Policy operation call-0b835a26d44540fdfed02d57仍1attempt，原action job和准备packet复用。当时尚未新建作者operation，不能把恢复视为实现或准备完成。

续跑基线topic limit19,756,578/settled3,959,470/available15,797,108；本execution limit5,000,000/settled26,217/available4,973,783 microUSD；两层hold/unknown均0，不相加。材料额度仍下载1GiB、存储4GiB、单项512MiB；configuration hash f3311c9551f2213c9bc8fec423078ea0ac9a11e2d6d434734d8dba51d6685646保持原值。旧Topic→Proposal与Plan-only仍completed，未恢复它们。没有追加资金或实验权限。

监测preparation-x84-5已启用，每5分钟只读；有实质变化/费用/资源待办才报告，完成或整体阻塞后删除/暂停，不自动修复/重试/resume或另起run。缺资源报告系统原请求，不代选科学参数、购GPU或补理由。MiniMax保留采用官方上限但AutoDL极限未实测说明。

原运行根preparation-resume-x84保存preflight、当前正式preview、恢复回执、after-apply、resume请求/launch、current-state和resume-summary；run-manifest和current-capabilities仅追加preparation_resume_x84，旧证据不覆盖。未改框架代码、未重跑无关测试，未提交/push。当前状态以实时数据库和最新监测为准，不把上述启动截面当作终态。

## 26. 2026-10-26 X85系统负责准备、Designer细化与同run接入预览

### 原运行事实与责任边界

X84在09:15:45（Asia/Shanghai）保存Implementation call-752323884a6622b77ee6fc94，HTTP响应及消费者均valid、单attempt、结算6,295 microUSD。作者提出5项needs_resources，包含预注册参数、场景/基准、合成结果、数值阈值批准和正式执行批准。随后root waiting/needs_resources，owner释放，监测preparation-x84-5删除；没有材料获取、环境构建或实验。原Policy仍仅1次调用。

只读核查发现：Plan v3把待定参数描述为后续授权提供；原Policy也称其为用户决定，但该完整委派正文没有进入Implementation packet，不能把原Policy段落说成作者直接看见的输入。实际packet有3个authorized/available模型、无计算环境/材料；通用提示限制科学修改，未提供内部Designer动作。程序直接发布作者资源申请且preparation中的Plan细化被user_design_choice_required拦住。用户现明确：仅提供API、算力和访问权限，其余准备系统自己完成。本轮只授权通用修复、测试与接入预览。

### 通用修改

- 新system-preparation/v1标记启用PreparationStepV2；旧packet/输出schema和MODEL_SYSTEM原样回放。新系统提示明确允许已授权获取、构建和合成检查，正式实验授权留到release阶段。完整原科学委派（reason/change/expected information/problem/evidence/strategy/parameters及精确目标）进入packet；原旧责任措辞保留，用户采用的新职责策略优先，不重写原模型理由。
- needs_design存入现有preparation_steps并交回Policy。Designer在已授权Proposal/Plan谱系内自行提出并说明参数选择，仍生成新Plan并走原单人Review；同execution、同目标Plan的内部任务才进入作者材料。未解决设计任务阻止重复实施原版，实际Review不被作者自述代替。没有新增Agent或审计层。
- ExternalRequest限制为模型API、计算主机和已登记资源的访问凭据能力，必须关联阻塞动作并通过真实目录匹配。material/environment/合成输出/审批回执不能作为外部资源类型；已有足量模型不再可被请求为缺失。Policy自由文本提问不能绕过该路径；额度仍由R2控制。当前访问权限分支核验实际缺少的已登记凭据引用，不隐式新增私有网站认证下载能力。
- 旧缓存的needs_resources不再被新策略当作委派完成。复用原inner/action job与历史步骤；旧问答保留，新逻辑步骤生成新版packet。新UI准备配置和新的workbench Policy start启用新策略；旧启动幂等重放保留原冻结标记，普通resume不静默升级。

### 同一run接入

新增CLI preparation-policy-preview/preparation-policy-adopt，以及execution下GET preparation-policy-preview和POST preparation-policy。显式接入经事务CAS验证原未回答request、作者raw/消费回执、Plan/mandate、control revision及余额。仅追加execution_commands策略回执及原responses记录：resolution=system_preparation、resources_provided=false，含明确用户责任变更原因。它没有声称旧要求满足、没有补写科研理由，不改原config/scopes/grants/operation/raw/版本/Review。接入后同execution paused，另行resume才消费原历史并发起新的系统重新分类任务；不是重购原Policy或原作者响应。

### 验证与停点

组合68 passed /83.72s；新启动幂等1 passed /2.25s；最终职责闭环和执行边界15 passed /10.79s（含前组3项及新启动用例）；同run接入补验1 passed /17.77s，单Reviewer断言补验1 passed /9.30s，均为重叠补验。共80个不同case分批通过。初始fixture选错Plan谱系、实现字段及Policy问题/RQ引用曾失败，修正fixture后通过，未降低生产Gate，不称一次无失败全量回归。

完整固定响应SQLite闭环：Implementation报告设计缺口→Designer出新Plan→程序单人独立Review→系统获取固定材料/构建环境→实现/合成preflight/独立实现验证→preparation_ready；无用户撰写材料、无正式实验授权、无subject发送。实际LiveModelClient+固定HTTP的接入闭环验证旧Policy/作者operations和raw/packet不变，接入零费用，新增的是下一逻辑作者步骤；重复观察新资源等待不再购买调用。没有真实模型、Docker、环境或实验验证。

原run policy-b8cea5624bc01749 / exec-b77417f7ec32400ea41a287b2b7df907仍waiting，control revision2、owner epoch41已释放。原request question-28f36278f3e3badde54b482632e0997f992815a12f6a39e409a617ff818a4372仍未回答。只读预览applicable=true，preview_id dc041c1cd38fa62610aca9305da61a5caf54732c96753556e5c511ad9287a828；原库前后hash均0942ed432a1ab1d551a687fb9d1bba3bde43c46de6b92ac0c70411b223a93875，修改数0，126 operations/127 attempts、10版本/10Review，原40/40处置继续验证通过。

topic limit19,756,578/settled3,965,765/available15,790,813；同preparation limit5,000,000/settled32,512/available4,967,488 microUSD；hold/unknown0，两层不相加。原材料额度未变。证据在原运行根preparation-responsibility-x85，含adoption-preview.json、apply-request-not-executed.json、verification.json和source-binding.json。原始基线副本与失败测试session在仓库外x85目录保留。

源码252文件hash 3ee60050c5d76a52aeddc76653e99accfebccea57355f26b9f118cf271ffabee；Registry P333-X85单项校验通过，能力索引preparation_responsibility_validation。已同步权威文档和资源配置页说明。当前服务未重启加载本次代码，预览未应用、监测未恢复、没有续跑。branch codex/framework-migration，HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536，未提交/push。

## 27. 2026-10-26 X86职责策略零费用接入与同一run续跑

用户明确授权重启工作台、原库写入、真实模型调用和原材料额度内准备；沿用4,967,488 microUSD余款，系统负责Designer细化及其余准备，仅向用户申请API/算力/访问权限。启动前只读核对waiting/revision2、owner释放、原Policy及作者各1attempt，原两个历史run均completed；源码252文件hash与X85验证一致。

核对8781监听PID47648及完整命令行后重启空闲工作台，PID50112运行原start_workbench.py并加载X85源码。正式GET preparation-policy-preview返回原dc041c1cd38fa62610aca9305da61a5caf54732c96753556e5c511ad9287a828指纹；POST preparation-policy采用批准请求和幂等键x85-system-preparation-adoption-20261026，返回adopted_paused/revision3、worker_started=false、resource_fulfillment_claimed=false。原request及raw不改写，新增系统重新分类答复和策略回执；原config、scopes、费用和两个已结算operation逐项相同，没有模型发送。

11:16:13（Asia/Shanghai）单独通过controls resume原policy-b8cea5624bc01749 / exec-b77417f7ec32400ea41a287b2b7df907，幂等键x86-system-preparation-resume-20261026。11:16:23首次核对running/control revision4、owner epoch42/lease有效。step0还显示resource_waiting、旧连接error及root.result旧needs_resources，均为历史边界；以当前运行状态和新接入回执判断，不误当新停止。后续允许新逻辑准备/Designer/Review及基于新事实的Policy步骤，禁止重买原槽位。

基线topic limit19,756,578/settled3,965,765/available15,790,813；本execution limit5,000,000/settled32,512/available4,967,488 microUSD；两层hold/unknown0。原Policy call-0b835a26d44540fdfed02d57费用26,217、原作者call-752323884a6622b77ee6fc94费用6,295，均单attempt；未增加预算。下载1GiB、存储4GiB、单项512MiB继续累计，config hash f3311c9551f2213c9bc8fec423078ea0ac9a11e2d6d434734d8dba51d6685646不变；新职责来自追加回执，不是改写旧配置。未恢复已完成Topic→Proposal或Plan-only。

已建立preparation-x86-5每5分钟只读监测：阶段实质进展、费用、失败或外部资源待办才报告；内部needs_design不是整体阻塞。完成/失败/暂停/整体阻塞后核对并停止监测，不自动修复、重试、另起run、补资源或放行实验。当前仍只到preparation，正式实验未授权。

原运行根preparation-resume-x86保存preflight、current-preview、adoption-receipt、after-adopt、resume-request、launch、current-state和resume-summary；原manifest与current-capabilities追加preparation_resume_x86。X85验证记录保留当时未应用的历史边界；实际最新状态由实时数据库和监测确认。未改框架代码、未重跑无关测试、未提交/push。

## 28. 2026-10-26 X87准备减法重构、离线验收与未应用接入预览

X86后续因`An existing job parent cannot be reassigned`停在同一execution的paused/revision4，owner epoch42已释放，preparation-x86-5监测已删除。此前合法JSON实现因analysis_unbound未提交，下一份输出多一个尾闭合符；菜单又允许重新实施同一Plan，造成额外Policy决定并尝试改挂原任务。旧step/root错误保留，不能把§27启动截面当作当前状态。

本轮按任务生命周期、阶段契约、文件制品三个增量实现，登记P333-X87。稳定键仍用execution+确切Plan，复用现有task身份；新任务归execution，历史父链和费用scope不动。新准备step直接拥有operation，Policy只留来源引用；输出阻塞先处理原任务，不再开放同一实现重派。业务状态及等待原因和R2控制共同投影到工作台。

PreparationStepV3普通实现不再开放analysis_definition，权威定义来自Plan。原分析变更完整转给Designer，可明确keep_plan并修代码，也可修订Plan后单人独立Review。keep_plan通过新程序继续step引用原决定，不覆盖旧scientific outcome，不多买Policy决定。输出层零费用解释唯一单缺失或单多余闭合符，保留raw与追加回执；格式、科学问题、框架故障、unknown分别处理。技术纠错最多两次额外尝试，错误文本、job和草稿写入不刷新计数，原科学提议不误计为技术纠错。

新增任务内put/read/list草稿文件及manifest提交，沿用ResourceService、不可变facts、R2与原ImplementationBundle消费者。逐文件全量替换带预期版本；程序计算hash/版本，隔离候选、路径与跨任务访问。代码仍经过环境、合成检查和独立实现验证，草稿不算验收。没有新账本、工作流引擎、审计Agent或宿主shell入口；用户仍只提供API、算力与访问权限。

定向组合188 passed /216.94s；另增真实客户端“已捕获无效输出→技术等待→resume不重买”的案例1 passed /22.27s，任务状态UI案例1 passed /15.99s，共190个不同案例分批通过。末尾边界补验与组合有重叠：状态投影1 passed /3.20s，计数1 passed /1.60s、最后分类修正后1 passed /1.57s，资源等待/完成退出1 passed /27.78s。固定响应闭环分别验证Designer保留原Plan不重审，以及新Plan单评→文件实现→合成检查→独立实现验证→preparation_ready。没有真实subject请求，也不要求用户提供准备报告。UI有既存websockets弃用警告。

早期定向失败保留：恢复guard最初漏查root-owned task子调用；keep_plan最初试图覆盖原scientific outcome。两者已修正并复测后进入通过组合，不描述为一次无失败回归。验证使用固定HTTP/Backend及真实临时SQLite；未运行真实模型、Docker、GPU或实验。旧环境/过期Plan、路径与版本冲突、控制和预算边界沿用相应定向测试。

原库只读预览applicable=true，preview_id=`bb3ccb4653de921e2dbc3b21efa7bca669df7d47a32ac155ba273828a46218aa`。同一task为preparation-559deb4fac602bd5c2211b91dad392946571e82cb4cc64270af63f4dac7845b6。第一份call-b2a82a39fbbc5747242b71de的代码与分析提议保留；第二份call-823fde97c3f7d7b95f98998e可解释一个额外尾`}`，但仍存在parameters.preparation_protocol契约诊断及不同于Plan的分析。两份均只导入独立未验收候选，原完整信封和诊断保留，不删除字段来声称提交通过。已付费第二次Policy决定call-be002f4c1c0fe6dfbc05364b保留为历史，费用32,010 microUSD，不成为重挂任务父链的依据。

当前topic limit19,756,578/settled4,032,521/available15,724,057；本execution limit5,000,000/settled99,268/available4,900,732 microUSD；两层在途与unknown均0，层级不相加。原材料额度未刷新。全库129 operations/130 attempts、10版本/10Review bundles保持不变。原库前后SHA256均为a904c9d6d08e339370537325ed34034513bbf5c72ec6cff193e06f0dbb3bdb42，最终只读复核仍paused且owner无有效lease。

本地只读完整接入预览56.2337634秒；历史X86从resume到首次新operation登记126.79755秒。两者范围不同、主机负载未控制，不能计算加速倍数，也不承诺线上耗时。离线恢复重复模型调用0、阻塞任务新增Policy调用0；业务状态和R2暂停投影一致。后续性能工作应以同范围测量为准，不能仅凭测试通过数宣称稳定或快速。

交付在原运行根preparation-simplification-x87：recovery-preview.json、apply-request-not-executed.json、verification.json、source-binding.json；原索引和current-capabilities的preparation_simplification_validation已更新。沿用既有technical-recovery-preview/apply与controls，不新增按报错命名的恢复API。请求草案expected revision4；未来apply会保持paused，resume仍须另行授权，本轮两者均未执行。

最终254源码文件摘要d275bd8236381e1865bf995949ea06a1cf2cbc1cbf6ffbc3e4cbfe7baf7c3937；前序证据快照保留。权威文档ARCHITECTURE、OPERATIONS、CONTEXT与Feature Registry同步，Registry单项校验通过，未提交状态不冒充live验收。工作台未重启，旧已完成run、Plan、Review、处置、raw与费用不变。branch codex/framework-migration，HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536；未提交或push。

## 29. 2026-10-26 X88零费用接入与同一preparation run续跑

用户明确授权工作台重启、原库写入和真实准备模型调用，沿用$4.900732余款及原材料额度，不新建execution、不跑正式实验。启动前只读确认原库与X87交付哈希相同、254源码文件一致、当前paused/revision4、owner释放；五个原操作均1attempt。首个前置检查误把Policy的proposal_reviewed/plan_reviewed与execution的completed标签比较，断言在写库前停止；改为核对各自execution_status后通过，原状态未修改。

核对8781监听PID50112和完整start_workbench.py命令后重启为空闲工作台PID41820。正式HTTP technical-recovery-preview耗时193.8669903秒，返回applicable=true，指纹仍为bb3ccb4653de921e2dbc3b21efa7bca669df7d47a32ac155ba273828a46218aa，两个候选均未验收。通过原technical-recovery应用批准请求，命令x87-original-preparation-task-recovery-20261026返回recovered_paused/revision5、worker_started=false。原五个operation/attempt、费用和两层预算逐项相同；原失败和响应不清除。

14:32:19（Asia/Shanghai）单独controls resume，命令x88-preparation-task-resume-20261026；同policy-b8cea5624bc01749 / exec-b77417f7ec32400ea41a287b2b7df907进入running/revision6。首次及14:35只读核对owner epoch43、heartbeat更新、lease有效。旧root.error父关系错误和step.error客户端错误保留为历史；当前step0 technical_recovery_ready，旧task仍blocked且尚无recover_saved_drafts新事实，表明仍在本地恢复，不当作新终态，也不宣称Designer已接收或候选已导入。

续跑基线topic limit19,756,578/settled4,032,521/available15,724,057；本execution limit5,000,000/settled99,268/available4,900,732 microUSD；两层在途/unknown0，不相加。五个原操作及两份候选保持各1attempt，未购买新决定或响应。原下载1GiB、存储4GiB、单项512MiB累计额度不刷新。历史Topic→Proposal与Plan-only execution仍completed。

preparation-x88-5每5分钟只读监测已建立：观察同一task、原raw/处理/文件候选回执、Designer设计处置、Review、真实资源缺口和预算。无变化安静；确认完成、失败、暂停/停止、整体阻塞或等待用户且无合法下一步后报告一次并停止。needs_design或局部科学拒绝不是整体终止。监测不修复、不重试、不另起run、不补科学理由、不启动实验；用户仅提供API、算力和访问权限。

证据保存在原运行根preparation-resume-x88：preflight、current-preview、apply-request、recovery-receipt、after-apply、resume-request、launch、current-state、task-progress、resume-summary及workbench日志；operate.py保留明确阶段入口，监测只允许status。run-manifest和current-capabilities追加preparation_resume_x88，X87离线交付记录未改写为live成功。未修改框架代码、未重跑无关测试、未提交/push。准备运行正在继续，后续阶段成果以实时回执为准。

## 30. 2026-10-26 X89 Plan修订闭环与原作者文本纠错

X88后续已依次保存Plan v4/v5/v6并各自单评，核心科学意见均未被程序改写为通过。最新作者call-84c1a5e1275f9e5827ba687b、job-066fbcf89b574e13b546118050cc54eb、raw-0f10c1ffd7b1ed4063515fbc07a48c7c已捕获并结算34,882 microUSD，但未保存新Plan。原处理process-080aee27292c09fdffdc99499ed57e43为model_json_shape，step pstep-c81cb1db7aef43f5为action_blocked，execution waiting/output_blocked、revision6、owner epoch43释放；preparation-x88-5已在终态核对后删除。

只读诊断确认原HTTP body完整、finish_reason=stop，原正文57,721字符。前轮4/3/4条核心Review意见原文进入下一作者请求，四次target均与对应上一Plan全等，没有本地接线裁剪证据。少一个闭合符产生33种语法补法，按原契约允许的精确metadata回显归一化后仍有4个不同对象通过旧schema与消费者，差别是seeds/alternative_explanations/limitations的归属；不能据经验免费选一个。本轮保持所有原字节、失败和费用，只增加通用纠错能力及可审查预览。

P333-X89复用原R2作者纠错两槽位。完整且已结算的stop原文可作为captured_text进入output-correction/v3；第一纠正仍坏JSON时复用原来源进入第二槽，跨重启/换job不刷新。独立Reviewer/Policy、unknown、截断、无授权旧契约、框架故障不获额外权限。原文本纠正是新的作者输出，不宣称科学等价。当前已发送Plan v2仍按完整原schema纠正，新v3局部协议仅用于未来未发送请求。

新Plan作者修订使用base_version_id/replacements/reason，顶层完整替换，未声明字段保留；程序持有Proposal/mandate/RQ及身份绑定。真实变更的新稿采用本次已授权委派，原样/keep_plan不重绑旧稿。needs_policy是合法非制品出口，不生成版本或触发格式纠正。科学定义按analysis/protocol/sampling_plan/seeds/stop_conditions单一归属，resource_requirements闭合为model_api/compute/access；旧自由字典不自动迁移，Designer在新稿显式整理。新稿标记design_contract=plan-design/v1，旧Plan与旧Review绑定不变。

新ReviewPacket审核目的为plan_design/v1，仍严格审查评分、对照、估计量、统计和科学约束。Requirement新增可选verification_stage；旧混合要求由Designer在requirement_interpretations中明确引用原ID、理由及阶段parts，原文/来源/期限保留，同一次constraints Review检查不删弱化义务。准备阶段的requirement_results由既有独立Implementation Verifier填写，引用真实check/resource/environment/preflight目录；程序复验Effect的Plan、实现、输入、文件、原raw、成功状态和结算。未分类到期义务转内部needs_design，不让用户补准备报告；execution/future义务继续延期，不能为了完成preparation先跑subject。

普通有效partial Review通过review-designer/v1直接委派Designer，沿用原任务科学策略并保存触发Review来源，没有新的Policy或audit调用。无变化、拒绝、科学分支、改范围、补证或原独立停滞交回Policy；不新增两轮或全局步数上限。作者packet在原science_commands冻结一次，报价/发送/重启复用；旧operation先读原消息。Plan当前head、父资格、mandate、引用、控制与预算在实际边界重查，不为原调用身份重复构造全历史菜单。Policy selection v3精简当前反馈，旧v1/v2投影回放不变。

最终受影响组合260 passed /295.73s；最后32 passed /22.24s复核真实Effect义务、完整闭环和局部作者契约，其中6项义务+1条闭环是组合外新增，25项与组合重叠，另补Designer显式交回Policy 1 passed /12.35s，验收共268个不同案例。组件另有旧Plan/JSON回放26 passed /8.77s，不叠加到该总数。固定响应单条完整闭环实际为：坏raw捕获结算→受限纠正→新Plan→单评partial→程序局部修订→单评通过→文件实现→环境/合成前置→独立实现验证→preparation_ready。Policy3次（初始委派/实施/收尾）、Designer2、纠正1、Plan Review2、Implementation工具步骤9、Reference1、Verifier1、subject0；原raw/attempt/结算不改、不重买。

保留前序失败：新Review测试槽位与早期并行导出装配问题；跨授权修订最初保留旧mandate而被原消费者拒绝，修正为程序绑定新委派且原样不重绑；Effect检查最初读request顶层，正式包装位于request.program，已修正并由真实临时Effect测试验证，未放宽绑定。性能比较最初被时间戳不同的相同消息断言拒绝，随后在fixture初始化前固定时间；导出时Registry基线摘要算法和pytest节点格式校验先拒绝，已按标准函数与实际node ID更正。这些是分批修复后通过，不声称一次无失败全回归。

同范围性能证据packet-performance.json：5轮/策略、交错顺序、每轮新临时SQLite，计时均覆盖完整报价到作者发布。实际messages SHA及科学payload SHA相同，每轮5,333字节/1次固定HTTP。packet构造2→1，中位数0.12763→0.11702秒；范围分别0.12666–0.16969与0.11347–0.12408秒。这是小Method fixture，无真实provider及重历史Plan负载，不能据此保证线上速度。完整闭环也记录角色次数与耗时，不只报告测试数量。

原库定向预览status=needs_author_correction，available_to_original_consumer，剩余2纠正槽位，下一次完整报价上界771,860 microUSD；material_hash=e6392334d2e7fd84f464be25a426c0e1e0c835a12f01be3ad76ef16e334899be。topic limit19,756,578/settled4,380,263/available15,376,315；execution limit5,000,000/settled447,010/available4,552,990；原action scope limit15,445,509/settled34,882/available15,410,627。三层hold/unknown均0，不相加、不刷新。后续新Plan不存在，不能伪报其精确Review报价；报告只列同冻结profile历史保守包络771,860，实际Review发送前按确切新版本重报。

原库前后SHA256均16d613dde32bdd2797d6ec6f37ce902719c30af8e1463c3a5ed3ea6500103193，140 operations/142 attempts、13版本/13Review bundles不变。最终257源码文件摘要4bb4d8942076919bb1083488540397160c5ef6318e7157168ed3b5a2ed8306a1，22个源码文件相对本轮基线变化。报告位于原运行根plan-revision-x89，含recovery-preview.json、resume-request-not-executed.json、verification.json、source-binding.json；当前能力索引plan_revision_validation、原run-manifest的plan_revision_preview及Feature Registry已更新。

当前没有零费用apply步骤：只有未来显式授权后，通过原controls resume让原消费者在原槽位做收费纠正。草案列出源码、原请求/raw及纠正material指纹和revision6，发送前重新核对。未重启工作台、未apply/resume、未调用真实模型、未增加预算、未运行Docker/实验。原两份实现候选、Plan、评审、处置、响应与费用保留；branch codex/framework-migration，HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536，未提交/push。


## 31. 2026-10-26 X90原作者有界纠正同run续跑

用户在X89交付后明确同意重启工作台并启动真实准备续跑。先检查中断前是否已提交原幂等resume命令，未发现已发送命令；只读确认原waiting/revision6、owner释放、原raw与request hash及纠正material hash一致，257文件源码与验收绑定完全一致。首个只读检查把execution_commands的键误写为command_id，未写库即停止；改为实际idempotency_key后通过，未改框架。

核对8781监听PID41820及准确start_workbench.py命令后重启工作台为PID66880，加载X89源码。无零费用括号apply：当前原响应仍有四种结构解释，纠正必须由原消费者按原v2完整schema执行。原call-84c1a5e1275f9e5827ba687b/raw-0f10c1ffd7b1ed4063515fbc07a48c7c已结算34,882 microUSD保留；预览剩余两个额外纠正槽位，下一调用报价上界771,860、material_hash e6392334d2e7fd84f464be25a426c0e1e0c835a12f01be3ad76ef16e334899be，无预算缺口。

18:19:08（Asia/Shanghai）通过原controls发出x89-original-plan-author-correction-resume-20261026，返回accepted/queued、control revision7；随后只读核对同policy-b8cea5624bc01749 / exec-b77417f7ec32400ea41a287b2b7df907为running、owner epoch44、heartbeat及lease有效。18:21截面尚无新增纠正operation，原pstep-c81cb1db7aef43f5保留action_blocked旧错误，须结合当前execution和后续回执判断，不误当新终态。后续纠正和Reviewer调用按真实费用结算，不宣称启动即已恢复合格稿。

启动基线全库140 operations/142 attempts、13版本/13Review bundles。topic limit19,756,578/settled4,380,263/available15,376,315；本execution limit5,000,000/settled447,010/available4,552,990 microUSD；两层hold/unknown0，不相加、不刷新。原action scope limit15,445,509/settled34,882/available15,410,627。原下载1GiB、存储4GiB、单项512MiB沿用累计额度。旧Topic→Proposal及Plan-only execution仍completed，原两份实现草稿候选、Plan、评审、处置和费用保留。

已建立preparation-x90-5每5分钟严格只读监测：原作者纠正槽位/版本提交/独立Review/准备回执、预算及真实外部资源缺口是观察对象。无变化安静；确认完成、失败、暂停/停止、整体阻塞或等待用户且无合法下一步后报告一次并删除。旧not_sent Review首尝试和后续已结算第二尝试不算新重试；程序Designer/Review没有Policy/audit job是正常。监测不自动修复、重试、resume或另起run，不释放unknown、不增加预算、不跑实验。

preparation-resume-x90保存preflight、resume-request、launch、current-state、resume-summary与workbench日志，operate.py监测只允许status。run-manifest和current-capabilities追加preparation_resume_x90，X89的离线验证未改写为live成功。branch codex/framework-migration，HEAD d63d41cef37fcfdaf23bcf136b0531dc07d54536；未改框架代码、未重跑无关测试、未提交/push。


## 32. 2026-10-26 X91当前状态统一与合格后交接（离线交付）

### 原状态与本次范围

X90真实续跑后来已生成Plan v7/v8/v9，用户要求暂停后原preparation execution保持paused/control revision8，owner释放，preparation-x90-5已删除。当前头仍是v9 rv-690936be1e5a774cd0271e090c48f0925556613e1eaf98728d07b20b1ee4aace，rq:rq-3核心意见不合格；不回滚v8或修改v9Review。原库148 operations/150 attempts、16版本/16Review bundles，原两份实现候选和所有原始响应、失败、费用保留。

v7/v8当时的真实Policy输入明确含eligible、有效Review和可用implement Offer；旧focus.reason、已替代needs_design正文、长期RQ及原要求拆分后的ID映射却仍使已解决事项看起来待处理。v8→v9只改变analysis.estimand和interpretation_rules，hypothesis、conditions、protocol等未变；v9原Review没有新协议要求的artifact_refs，因此自动归因必须是unclassified，不能替Reviewer补写字段引用。程序差异与人工检查支持“原有内容上的新发现”的诊断，不支持笼统断言传输丢失或本轮改坏。

### 已实现的通用变更

P333-X91在原读模型、路由、资源/版本和ReviewPacket上增量修改。current-task/v1由Policy selection/v4、程序路由和工作台共用；原focus只作定位，旧理由/任务/outcome/策略移为可展开历史引用，原snapshot身份使用独立binding_focus保持不变。原要求按original_requirement_id聚合设计、准备和执行阶段；设计满足不能等同准备完成。

合格Plan在已有准备授权下直接由程序进入implement_experiment，既有同Plan任务继续原身份/scope，不再购买一次Policy决定或audit。当前任务/精确依赖原响应优先，旧Idea v1审核失败退出当前Plan的技术阻塞投影；原记录及R2财务责任、unknown、控制仍保留。合格设计的reopen_basis要求真实保存的后评审新来源，校验版本、时序、hash及重复消费；旧担忧改名或换step不能充当新事实。

新Plan作者v4仍用顶层替换。requirement_classifications只引用原文ID/阶段，拆分使用完整覆盖的精确片段；distinct measures不能通过分类变成distinct prompts。definition_moves仅精确搬移至五类权威位置，并保存计划内引用；消费者统一解析，拒绝覆盖/循环/越界及被试读取评分。内容改变仍属科学修改，不以长段“搬家”冒充去重。新Review收到完整当前材料、真实字段差异及必要来源，非通过意见引用字段，程序区分修改相关/未改内容新发现/引用不足；旧投票不成为通过提示。

本轮复用原author-review、任务恢复及controls，不新增工作流框架、账本、审核Agent或一种报错一个恢复接口。原frozen schema/消息和旧评审可回放，旧Plan不批量迁移。

### 验收与接入边界

验收结果与实际源码绑定保存在current-capabilities-v1.json#current_state_handoff_validation和运行根current-state-x91/validation.json；该记录区分最终组合、组件补验、浏览器验收及此前失败。最终接入预览为current-state-x91/adoption-preview.json，只读列出当前v9、相关阻塞、原记录和余额，不执行apply/resume。

最终受影响组合236 passed、1个测试fixture失败 /304.10s；该fixture在组合收集之后才统一了其保存观察与新鲜观察，生产源码未变，定向补验1 passed /5.17s，共237个不同案例完成验收。另有只读工作台状态卡浏览器案例1 passed /13.65s。此前发现的真实分类oneOf闭合、keep_plan程序回执接线、旧strategy回流及CAS焦点差异均已修复并有定向回归；旧6项“必须先付费Policy”断言拆成历史原记录生成与新程序路由，不能把补验描述成一次无失败全量回归。

完整新准备闭环包含实际固定准备发现→有来源重开→Designer→单Review→继续准备→preparation_ready：Policy2次（真实科学分支及收尾），Designer1次，Plan Review1次，Implementation步骤10次，subject0；keep_plan分支继续原task，Plan Review不新增。原文本纠正完整链另外覆盖纠正1、Designer2、Review2、Implementation9、独立Reference/Verifier各1、Policy2、subject0。新真实客户端接线通过build/runtime/LiveModelClient与固定HTTP验证同连接、零准备Policy/audit及原响应跨resume复用；未调用真实提供方。

真实v7/v8旧消息与新投影使用同一序列化：user正文UTF-8字节分别386,443→339,159、402,926→352,566；旧focus和已替代任务正文不再出现，科学绑定仍相同。五次新投影中位本地耗时1.829s、1.953s，仅包含保存观察上的enrich/Offer/packet，不能与原193.87s完整HTTP预览作倍数比较。同范围固定Method报价至提交样本中packet构造2→1，消息均5,333字节、HTTP均1次，中位本地总耗时0.0682s与0.0624s；这是读取复用证据，不是线上总耗时保证。

最终261个源码文件指纹8e9ab25aa2723f0c14c2d6529d232fc5424677a83b8c6811d347d2632f4d6d96。原库开发前后SHA256均7bbfed84d6e0a79a0d2a185bbfbc15e185cb9c9d8fe9a076185df8f32582d5b2；保护的组会文档也与开发前hash一致。Feature Registry保持未提交的in_progress，maintenance记录本次offline_validation accepted，不伪造实现commit。

当前topic limit$19.756578、settled$4.650726、available$15.105852；本execution limit$5、settled$0.717473、available$4.282527，两层hold/unknown均0且两层不相加。原下载1 GiB、存储4 GiB、单项512 MiB累计额度不刷新。下一新作者及Review的精确报价要等实际packet冻结，不能拿历史报价当本轮可支付承诺。

真实接入需另行授权后重启空闲工作台、复核当前头与revision/余额，再继续同一run。Designer应处理v9当前RQ3问题并在新版本明确纠正历史要求加码；合格后直接交接准备。本轮未重启工作台、未应用恢复/续跑、未调用真实科研模型、未增加预算、未运行Docker或实验，未commit/push；branch codex/framework-migration，HEAD保持d63d41cef37fcfdaf23bcf136b0531dc07d54536。§31是X90启动截面，不再作为当前状态。
