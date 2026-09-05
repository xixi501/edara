# E-DARA 编码代理规则

本文件适用于仓库根目录及其子目录。更深层的 `AGENTS.md` 可以增加局部约束，但不得削弱
这里的安全、证据和科研诚信边界。

## 开始工作前

1. 阅读 [项目入口](README.md)、[架构与数据流](docs/ARCHITECTURE.md)、
   [运行与恢复](docs/OPERATIONS.md) 和 [贡献流程](CONTRIBUTING.md)。
2. 核对当前仓库、branch、HEAD、worktree、tracked/untracked/ignored 状态和任务授权范围。
3. 定位真实代码入口、配置入口、消费者、对应测试和结构化制品；历史 handoff、状态页和
   会话记录只能作为线索。
4. 先选择不调用模型、不访问网络、不下载资源的最低成本验证；昂贵或有外部影响的动作
   需要单独授权。

## 事实与状态

- 代码、typed validator、配置模板、hash-bound artifact 和对应运行证据优先于解释性 Markdown。
- 必须区分代码存在、测试通过、capability 匹配、Gate 放行、pipeline 完成、实验结果、
  科学有效性、具备发布条件和已经发布；不得用前一层证明后一层。
- `passed`、`failed`、`rejected`、`unavailable`、`inconclusive` 和损坏状态必须保持原语义。
- 不在人工维护的 Markdown 中写当前测试数量、evaluation 汇总、逐项完成度或未经证据支持的
  capability 声明。
- schema、CLI 参数和默认值由代码、配置模板与契约测试负责，不把文档副本当成唯一规范。

## 不可破坏边界

- 不修改历史 run、checkpoint、reviewer verdict、negative result、failed attempt、原始来源、
  provenance 或 audit evidence。
- 不通过编辑 summary、Markdown 或状态字段把失败、拒绝或不完整运行提升为成功。
- 不降低 Gate、reviewer independence、证据覆盖、seed、数值复验、预算、网络策略或 sandbox
  约束来让变更通过。
- 不添加静默宿主机回退、隐式镜像拉取、隐藏网络访问、任意 shell 或凭据读取路径。
- 结构修复只能修复结构问题；科学拒绝必须由新的材料、能力或设计变化解决。

## Git 与外部动作

- 保留用户已有修改、untracked 文件、worktree、branch、bundle 和内部证据；不得擅自清理或覆盖。
- 未获明确授权，不得 push、merge、force-push、改写历史、切换或删除 branch/worktree。
- 模型调用、live network、下载、外部消息、产生费用、Docker/GPU acceptance 和真实 pipeline run
  必须在授权范围内执行。
- 不提交密钥、本机配置、绝对机器路径、原始日志、研究数据、PDF、缓存、run 目录、模型原始响应、
  内部 archive 或许可不明资产。
- 新依赖、数据集或外部 capability 必须有明确用途、来源、许可、版本约束、资源预算、离线行为和
  fail-closed 契约。

## 文档与设计治理

- `docs/docset.json` 是公共人工文档职责和变更类型映射的机器可读权威来源。开始设计或计划前，
  先选择其中一个 `change_kind`，确认稳定结论应由哪份现有文档负责。
- 每次更新设计或计划后，必须在同一个 PR/commit 更新对应的权威文档；如果变更不影响长期行为、
  契约、操作或协作流程，必须在 PR 中明确写出“无长期文档影响”及判断依据。
- 不为同一主题新增带日期、版本、`draft`、`final`、`copy`、`backup`、`plan`、`design`、`status`
  或 `roadmap` 的 Markdown 副本。临时讨论放在 GitHub Issue/PR；稳定结论回写现有权威文档。
- exact schema、字段、默认值和验收条件进入代码、配置、versioned JSON manifest 与测试；测试数字、
  evaluation 汇总和当前状态进入生成的结构化证据，不复制到人工 Markdown。
- 新增长期人工 Markdown 是维护者例外：必须先说明 `docs/docset.json` 中现有文档为何都不能承担该职责，更新
  `docs/docset.json`，完成重复内容审查，并在 PR 中指定 owner。不得先创建文件再补治理说明。
- `docs/plan.md` 是已经批准的维护者命名例外，只负责未来演进路线、依赖顺序和决策门；它不负责
  当前实现状态、schema、测试数量或评价汇总。
- 文档或设计变更后至少运行 documentation truthfulness、链接和 repository hygiene 测试；CI 通过
  不能替代维护者对“是否更新了正确权威文档”的审查。

## 变更与交付

- 新功能开始前必须分配稳定功能 ID，并在唯一清单
  `evaluation/manifests/feature-registry-v1.json` 中记录问题、预期行为、非目标、消费者、依赖、验收
  指标、固定测试、适用历史回测、证据位置和回滚点；使用 `tools/feature_registry.py` 校验，不要用
  滚动 Markdown checklist 代替该清单。
- 保持单一目的和最小影响面；不要把依赖升级、目录整理、Git 清理或无关重构混入功能变更。
- 对结构化数据使用正式 parser/serializer；控制面写入应保持原子性、路径约束和内容 hash 校验。
- 测试范围随风险扩大。共享契约、安全边界、跨 Stage 制品和恢复行为需要覆盖成功、拒绝、损坏和
  中断恢复路径。
- 自动测试默认使用 fake provider 和固定 fixture；未获授权不得依赖付费模型、live API、Docker、
  GPU 或公网。
- pytest 必须通过 `python tools/test_runner.py run -- ...` 执行；不得直接运行 pytest、不得把
  `--basetemp`、`TEMP`、`TMP`、test runtime 或 cache 指向仓库根。Windows 默认使用同盘的短路径
  `E-DARA-local/test-sessions/`，长路径文件访问必须经过共享扩展路径工具且不得把 `\\?\` 写入制品身份。
- 正常运行应在预批准目标、资源和权限内自动推进，不要求人批准每个低层步骤；只有歧义会改变研究
  方向、证据冲突、高风险、预算耗尽或越出权限时才升级给人。减少人工步骤不能降低 Gate 或隐藏
  evaluator independence。
- 功能只有在实现、相关测试、适用回测、结构化 verdict、权威文档和回滚说明全部完成后，才能标为
  完成。单元测试通过、一次演示改善或模型自评不能单独构成功能验收。
- 交付时报告实际修改、实际命令和结果、未运行项、残余风险、回滚方式以及变更所在 branch/worktree；
  不得声称未执行的验证已经通过。
