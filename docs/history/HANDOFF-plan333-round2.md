# E-DARA 开发交接：总目标、当前目标、目录地图与第 35 次停点

更新时间：2026-10-18（Asia/Shanghai）。面向第一次接触本项目的新对话或 DeepSeek 开发 harness。

**先读第 0—2 节，理解项目和目录；第 3 节以后再看具体实现、运行证据和故障。** 不要从一个错误码开始猜整个项目，也不要把旧文档中的“当前状态”直接当作今天的状态。本文使用的 `D:/...`、`C:/...` 均为 Windows 绝对路径。

## 0. 我们在做什么

### 0.1 你的身份和被开发的软件

你接手的是 **E-DARA 的软件开发工作**。用户准备改用另一套由 DeepSeek 驱动的开发助手/harness，让你接续开发、验证和维护代码。

E-DARA 自己也会调用研究模型和工具、运行 Policy 与独立 Reviewer。请区分两个层次：

| 层次 | 作用 | 本次换开发 harness 的影响 |
|---|---|---|
| 开发助手（你） | 读代码、修改实现、执行离线测试、维护文档和诊断 | 可换成 DeepSeek；需重新提供上下文、目录权限和工具 |
| E-DARA 研究运行 | 根据研究问题读论文、形成证据、设计候选、独立审查并记录结果 | 继续使用已冻结配置；当前生成/Policy/摘要是 DeepSeek，内部 Reviewer 是 GLM |

换开发助手不等于给研究运行换模型，也不等于重新开始一个项目。无需重新迁移全部代码、重建账本或重装所有环境。

### 0.2 总目标：可执行长程科研任务的多 Agent 系统

总目标是把 E-DARA 建设为能够完成长程科研任务的多 Agent 系统：

- 主 Policy 根据已有科研状态、证据和缺口选择合法行动。
- 文献与证据、研究设计、实验与分析等专业 Agent，在明确的任务、材料、工具和资源范围内自主完成工作。
- 独立 Reviewer 审查来源、方案和结果；保留不同意见、限制、不确定性和必要的验证义务。
- Kernel/存储边界核对权限、来源、版本、预算、实际调用和科学提交资格。
- 支持中断恢复、问题驱动补证、科学修订、实验接续及有证据支撑的研究交付。

整体图景是：**问题与文献 → 原子/陈述/证据关系 → 独立审查 → 候选与比较 → Method/验证 Plan → 独立终审 → 后续受控实验、分析与报告**。这是能力与依赖关系；Policy 应动态选择动作，不能把开发阶段顺序硬编码成研究流水线。科学理由由模型和 Reviewer 提供，程序不得替它们决定“通过”。

### 0.3 迁移目标：把通用执行交给成熟框架

本轮长期开发主线叫 **plan333：E-DARA 向开源 Agent 框架迁移**。

- LangGraph 管理任务 thread、checkpoint、中断/恢复和图执行。
- LangChain `create_agent` 管理专业 Agent 内部的模型/工具循环。
- E-DARA 保留科研制品、证据与条件、独立审查、版本依赖、预算和外部副作用等自身职责。
- 减少自研的通用执行、消息、恢复、格式处理和模型接入代码；不要在框架外再维护一套通用调度器，也不要把整个旧执行循环藏进新 Agent。

**迁移原始总计划：`D:/E-DARA-autoresearch/plan333.md`。实际新实现：`D:/E-DARA-framework-migration/src/edara/framework`。**

原始总计划虽然放在旧仓库里，但应当只读参考其目标、职责和设计决策。它关于 2026-10-14 进度、阶段 6 尚未开始和“下一步”的文字已经过期，不能覆盖新仓当前记录。

### 0.4 当前阶段目标：真实 Proposal 主线完整走通

当前优先目标是：**迁移后的系统用真实文献和真实模型形成完整的受审 Proposal，并满足已有交付与评价资格。**

使用 AI Idea Bench 固定开发案例 `ai-idea-bench-development-row-0000`，主题涉及 3D language field modeling，提供五篇原始启发论文，允许按明确缺口补证。主链包括：来源筛选/回读、证据及独立审查、两个独立候选、候选条件与有向组合评估、比较与选择、Method/Plan、完整适用的十四项 Rubrics 终审及必要独立挑战。

合格 Proposal 之后还有既有六请求、跨家族外评协议；私有参考与评分不得回流生成端。**当前没有完整合格 Proposal，外评 0/6，实验 not_run。**

代码已有不少工程能力，以及 fake provider、真实解析、Docker/本机 HTTP 夹具、报告编译等验证，但不能据此宣布通用真实实验或真实科研质量已完成。真实实验/报告入口、通用讨论裁决、在线 Rubrics 演化和跨 topic 扩展评测仍需后续独立开发与验收，不应抢在当前真实 Proposal 主线之前扩大范围。

### 0.5 眼前开发目标：处理 Policy 格式边界

第 35 次在候选创建前遇到 Policy 输出格式问题，已按用户要求暂停。眼前任务是：理解项目与证据 → 离线复现“只删除重复的 target_ids，却被当作实质内容变化拒绝” → 最小修复和相邻边界检查 → 必要离线验证与交付 → 说明后续冻结版本衔接方案。

**现在不恢复第 35 次、不启动第 36 次、不调用付费科研模型、不启自动连续运行。** 当前错误只是推进总目标途中的一个工程卡点，不能把整个项目目标缩成“消除这一条错误”。本交接不授予新的真实运行权限。

## 1. 机器和磁盘地图：先确定自己在哪儿

### 1.1 三个最重要的 D 盘目录

| 绝对路径 | 身份 | 新对话应该怎么用 |
|---|---|---|
| **`D:/E-DARA-framework-migration`** | 当前新实现的独立 Git clone，主开发目录 | 在这里读/改代码、跑离线测试、改权威文档、本地提交 |
| **`D:/E-DARA-framework-data`** | 当前新框架的运行数据、材料、冻结环境、缓存和临时目录 | 按用途读取；原 run/来源/响应不可改写，新输出需符合授权 |
| **`D:/E-DARA-autoresearch`** | 旧实现仓库，包含迁移原始总计划 | 只读参考 plan333.md 和必要旧设计；不要在这里实施本轮修复 |

另外，`D:/E-DARA-local` 是此前旧实现使用的运行数据区域；`D:/E-DARA测试` 出现在旧环境路径登记中。它们不是本轮开发目录或第 35 次账本位置，不能从旧交接复制命令后直接运行。

容易混淆的地方：

- 新仓 README 标题仍写 `E-DARA-autoresearch`，不能据标题判断处于旧仓；看实际 cwd、Git branch 和代码路径。
- 新仓仍有旧 `src/edara/agent`、`plan222.md` 和历史文档。当前入口是 `src/edara/framework` / `edara-framework`，不是旧 `edara-agent` / `NativeLoop`。
- 原始 plan333.md 位于旧仓，是只读设计参考的例外；去旧仓读计划不等于去旧仓开发。
- 第 35 次冻结包与开发工作树是两个副本。改开发工作树不会更新冻结包；也不能手工覆盖冻结包来制造可恢复性。

### 1.2 新仓内部：代码、规则、计划和证据在哪里

以下路径均以 **`D:/E-DARA-framework-migration`** 为根：

| 路径 | 主要职责 |
|---|---|
| `AGENTS.md` | 新开发助手必须读取的工作规则 |
| `HANDOFF-plan333-round2.md` | 本交接，先建立整体认识再跳转权威文件 |
| `docs/plan.md` | 顶部是当前目标、停点和下一步；下方有历史，不要混用 |
| `docs/ARCHITECTURE.md` | 框架/科研/存储职责、数据流和制品契约 |
| `docs/OPERATIONS.md` | 配置、运行、冻结、暂停/恢复和审计操作 |
| `docs/docset.json` | 文档职责划分，决定应更新哪个文件 |
| `src/edara/framework` | 当前新框架实现，本轮主要代码位置 |
| `tests/framework` | 新框架测试，按实际影响选取 |
| `tools/test_runner.py` | pytest 的统一入口 |
| `tools/framework_live_attempt.py` | 单轮准备/启动/观察/分类；当前只允许只读观察 |
| `tools/framework_live_snapshot.py` | 使用 run 冻结环境的只读当前状态收集器 |
| `evaluation/manifests/feature-registry-v1.json` | 功能登记、状态及版本绑定的验收引用 |
| `evaluation/manifests/p333-stage6-live-pilot-v1.json` | 真实尝试历史、第 35 次结果、费用和停止边界 |
| `evaluation/manifests/p333-review-feedback-routing-v1.json` | 最近 X19 修复的源码与分批测试证据 |
| `evaluation/README.md` | 工程验收、真实结果与评价边界 |
| `requirements/framework-stage0.lock`、`requirements/framework-experiments.lock` | 依赖锁，不随手升级 |
| `.venv/Scripts/python.exe` | 当前开发/测试 Python，不要误用旧项目 venv |

### 1.3 D 盘数据区：账本不在代码仓库里

以下路径均以 **`D:/E-DARA-framework-data`** 为根：

| 路径 | 内容与边界 |
|---|---|
| `config/project-paths.json`、`config/project-paths.ps1` | 本机路径、缓存、临时目录路由及 PowerShell 初始化 |
| `config/edara-dev.ps1` | 使用新仓开发 Python 的入口包装 |
| `config/workspace.json` | 阶段 0 的历史 bootstrap 元数据，不是当前运行配置 |
| `materials/stage7-provided-20261015/papers-manifest.json` | 五篇输入论文清单入口，按清单查实际原始文件 |
| **`runs/stage6-live-20261014/workspace/application.sqlite`** | **当前 campaign 的共享应用数据库/账本** |
| **`runs/stage7-provided-20261018-attempt35`** | **第 35 次的配置、冻结环境、输出和诊断目录** |
| 上述 attempt35 下 `environment/Scripts/python.exe` | 第 35 次冻结解释器，不能换成开发 Python 恢复旧运行 |
| 上述 attempt35 下 `config/config.json`、`config/parser.json` | 该轮冻结模型/运行配置和解析配置 |
| 上述 attempt35 下 `run-identity.json` | 精确 run、源码、模型家族和前驱身份 |
| 上述 attempt35 下 `generation-result.json`、`observation-paused.json` | 原生返回和已核对的暂停状态 |
| 上述 attempt35 下 `policy-format-stop-diagnosis.json` | 当前失败的定向证据及原响应哈希 |
| `tmp/user` | 最近的 JUnit 和临时工作区；本轮测试子目录为 `tmp/user/test-sessions` |
| `test-sessions` | 本机配置的默认仓库外测试根 |
| `cache/pip`、`cache/uv`、`cache/pycache` | 项目缓存，应继续放 D 盘 |
| `downloads`、`build`、`builds`、`outputs` | 下载、构建和导出数据；按既有配置使用 |
| `python` | 配置的新托管 Python 安装位置 |
| `docker/DockerDesktopWSL` | 已迁移的 Docker 数据位置，不重新搬动 |
| `evaluation-private` | 私有评价材料，不得送入生成/Policy 上下文 |

**第 35 次有自己的 run 目录，但使用 stage6-live-20261014/workspace/application.sqlite 这份共享账本。** 不要误以为每个 attempt 都有独立余额，也不要因为存在 data/ledger 目录就猜当前账本在那里。

`config/workspace.json` 的 `live_authorized=false`、阶段 0 等字段属于初始化历史，不是今天的状态或当前授权开关。实际配置看对应 run 的 config；实际状态/费用看共享账本和绑定原 run 的证据；执行授权看用户当前指令。

### 1.4 C 盘：开发工具和解释器，不是当前项目数据根

| 绝对路径 | 用途和边界 |
|---|---|
| `C:/Users/35099/.codex` | 原 Codex 开发助手的配置、会话、技能、插件和任务元数据；不等于 E-DARA 源码/科研账本 |
| `C:/Users/35099/.codex/automations/35/automation.toml` | 本聊天第 35 次监测，现为 PAUSED |
| `C:/Users/35099/.codex/automations/6-proposal/automation.toml` | 旧自动接续，现为 PAUSED；不能因换 harness 就启用 |
| `C:/Users/35099/.codex/skills`、`C:/Users/35099/.agents/skills` | 开发助手技能，另一 harness 未必加载；与研究运行的能力契约分开 |
| `C:/Users/35099/.codex/worktrees` | 开发助手管理的其他 checkout；本次不切换进去，当前工作树在 D 盘新仓 |
| `C:/Users/35099/anaconda3/python.exe` | 此前用于构建/准备工具的本机 Python，不替代 run 冻结解释器 |
| `C:/Users/35099/AppData/Roaming/uv/python` | 部分既有 venv 的基础解释器仍可能依赖这里，不能为清空间直接删除 |

项目此前专门做过 C 盘空间迁移：缓存、下载、构建、测试、临时文件和新增环境应沿用 D 盘配置。**C 盘仍有程序和解释器是正常现状，不代表需要再次搬家或清空 C 盘。** 不移动旧解释器、不重装 Docker、不删除未核实的缓存/会话/凭据，不把项目大文件默认写回 C 盘。

路径路由见 `D:/E-DARA-framework-data/config/project-paths.json`。默认测试根是 `D:/E-DARA-framework-data/test-sessions`；最近验收命令显式使用 `D:/E-DARA-framework-data/tmp/user/test-sessions`。两者都是仓库外 D 盘路径，一批测试内应明确选择并保持一致，不默默退回 C 盘临时目录。

## 2. 新对话的接手顺序与信息优先级

1. 读本交接第 0—2 节及新仓 AGENTS.md；确认自己是开发助手，cwd 为 `D:/E-DARA-framework-migration`。
2. 只读 `D:/E-DARA-autoresearch/plan333.md` 的迁移目标/设计决策/职责划分，理解总方向；旧进度不覆盖新仓记录。
3. 读新仓 docs/plan.md 顶部、docs/ARCHITECTURE.md 和 docs/OPERATIONS.md，理解当前目标和实际能力边界。
4. 核对 Git branch、HEAD、工作树；读取第 35 次诊断和暂停快照，明确眼前工程问题。
5. 再进入代码与相关测试，做离线复现和最小修复。当前不执行 prepare/start/resume。

信息冲突时：用户最新指令优先；运行事实以相应冻结版本、实际账本、原响应和制品为准；当前计划看新仓 docs/plan.md 顶部；旧计划/README 历史段落解释当时发生过什么。旧文档中的“已允许启动”“阶段 6 未开始”“当前预算 $40”等不能覆盖今天的边界。

Feature Registry：X17、X18、X19 的相应工程边界已接受；X14／X15／X16 仍有结果证据缺口，不能直接改完成。全局排序存在历史 `features must be sorted by feature ID` 问题；不顺带清理全部历史，新条目与引用可定向核验，但不能声称全局通过。

下面是接续工作需要的精确基线和证据。

## 3. 代码基线和当前授权边界

- 当前开发仓库：`D:\E-DARA-framework-migration`。不要在旧实现仓库 `D:\E-DARA-autoresearch` 中顺带修改。
- 分支：`codex/framework-migration`。
- 制作本交接时 HEAD：`9de3721`，提交说明 `Record attempt35 Policy format-repair blockage and pause`；工作树干净。
- 本文件由 `.git/info/exclude` 排除，是本机交接入口，不在 Git 提交中。换机器或 checkout 时需要单独携带。
- 最近完成的是 P333-X19：补齐未提交评审的同范围反馈重提及错误分类，190 个不同测试节点最终通过。不是一次从头无失败的全绿回归。
- **第 35 次已因 Policy 格式修复工程阻断而暂停：`paused=true`、`stopped=false`。** 原生进程已返回，无待办、无在途操作、无资源等待。不是正常 Policy stop，更不是完整 Proposal 成功。
- 当前没有候选、正式候选评估或完整 Proposal。不得把来源审查通过当成方案完成。
- 监测自动化 `35` 和旧自动接续 `6-proposal` 均已暂停。**不自动恢复第 35 次、不启动第 36 次、不启自动连续运行，不重开第 33／34 次。**

本文件中的运行状态与金额来自已保存的暂停证据；本次整理未调用科研模型、恢复运行或重放旧运行。未来执行前仍须核对当时的真实状态。

## 4. 开发与执行约定

先读仓库根目录 `AGENTS.md`；新 harness 不一定会自动加载它。默认使用简体中文沟通，代码和技术标识保留英文。

- 先读实际代码、配置、消费者、制品与测试；历史叙述只是线索。
- 保持原科学 Gate、来源权限、实际交付检查、精确版本绑定和累计费用；不得靠删异议、替模型补科学判断、改状态制造通过。
- 原始来源、模型回复、失败、Reviewer 结论和历史账本保持不变。
- 不修改真实 run 的冻结源码或依赖。新开发版本不能直接塞入第 35 次环境恢复；任何后续版本衔接必须走现有兼容/恢复协议并另获启动授权。
- 普通模型输出不合格是正常反馈场景。有合法纠正机会时应由模型在原范围重提；不要见一个 schema 错误就暂停，也不要对未知错误一律无限重试。
- 区分未提交草稿错误、有效科学负评、权限/程序完整性故障、预算/容量限制和未知发送。合法科学负评不能重新抽样来变成通过。
- 不恢复任意模型调用/工具次数硬上限；新 live 任务使用 `max_model_calls=null`、`max_tool_calls=null`，资金、速率、容量、权限和重复缺陷规则仍生效。不要重新加回 64 次或“剩余 54 次”等限制。
- pytest 统一经 `python tools/test_runner.py run -- ...` 执行，使用仓库外临时目录、fake provider 和固定 fixture。
- 只做必要验证；源码未变不要反复整套回归、重装环境或全历史审计。
- 涉及跨阶段契约、科学 Gate、恢复或公开行为变化时先登记 Feature Registry；普通内部修复按 `AGENTS.md` 判断，不为登记而扩大改动。
- 文档职责由 `docs/docset.json` 定义。更新现有计划、架构、操作和验收记录，不再堆叠重复计划文件。
- 可按独立可验证步骤本地提交；未经明确授权不 push、merge、改写历史，或切换/删除 branch/worktree。
- 原开发任务在有授权范围内自主完成；真正需要额外权限时使用新 harness 的正规审批接口，不绕过权限，也不要把用户已经批准的普通步骤反复拿来确认。

更换开发助手与研究运行的模型配置是两回事。当前研究生成侧是 DeepSeek，内部独立 Reviewer 是 GLM，独立任务与上下文保持。不要因为开发助手换成 DeepSeek 就修改研究配置、Reviewer、账号限额、端点或预算。不要把本机凭据、配置、绝对机器路径或真实 run 数据提交到 Git。

## 5. 第 35 次的精确身份和暂停证据

| 项目 | 值 |
|---|---|
| run ID | `775fdaef53a648b38e0cea70d3a96361` |
| run 目录 | `D:\E-DARA-framework-data\runs\stage7-provided-20261018-attempt35` |
| workspace | `D:\E-DARA-framework-data\runs\stage6-live-20261014\workspace` |
| SQLite | 上述 workspace 下的 `application.sqlite` |
| campaign | `stage6-proposal-development-20261014` |
| 前驱 run | `07e3b1a9b5ea47e4a435dce70ed8af75`（第 34 次，已 stopped） |
| 冻结 Git 提交 | `f725d23031db4de060cb739b44719fbb4755a437` |
| source_version | `1de6cd1ba9e88549ce1d6fa2b516a5b5e25ea621448124251c26e721a0f8e220` |
| wheel SHA-256 | `b6bc5dba4d2a79294f39d22456457ace6efcb960251d095fbdeb2452876430ed` |
| config SHA-256 | `a8c1fc714362ab36f708c433ea0ab1066fa2a88f52ab91fbe06a606199aca956` |
| 原冻结 Python | run 目录下 `environment\Scripts\python.exe` |

启动安装、材料绑定、原前驱终态、预算、完整请求零发送预览及一致性备份全部通过；五篇材料原样沿用。`release-ready.json` 已被用于启动，不得再次 start 同一目录。

暂停时事实：

- `paused=true`，`stopped=false`，`generation-result.json` 已生成；启动器退出码为 0，但其中有一个未解决工程失败，不能把退出码 0 当科学成功。
- 5 个来源、5 份文档、191 条科学读取记录、29 个科学制品、8 条来源审查。
- 来源审查：7 accepted、1 insufficient。Proposal 制品仅 1 个 problem_anchor，候选/正式候选评估均为 0。
- 15 次 model 操作与 4 次 summary 操作均 received；本轮 hold 为 0，无待办、无资源等待，原启动进程已退出。
- 当前分类：`engineering_protocol`。
- 已按用户指示通过原冻结 `edara-framework pause` 协作暂停。未重发、未自动修复、未恢复。
- 只做本轮定向检查与保存回复比较，没有重复全历史审计或旧运行重放。

运行资料仍留在 run 目录：`run-identity.json`、`release-ready.json`、`setup-verification.json`、`generation-result.json`、`observation-start.json`、`observation-paused.json`、`attempt-journal.json`、`policy-format-stop-diagnosis.json`。

## 6. 当前工程问题：已知事实与尚未确定的方案

失败任务：`775fdaef53a648b38e0cea70d3a96361:policy`。

原操作：`775fdaef53a648b38e0cea70d3a96361:policy/policy/3/0`。

格式纠正操作：在原操作后追加 `/format-repair`。

原回复的关键结构如下（`reason` 此处仅作省略展示，完整原文必须从保存响应读取，不能拿这个示意稿替换原稿）：

```json
{
  "action": "dispatch",
  "role": "evidence",
  "targets": ["method"],
  "work_kind": "resolve_gap",
  "reason": "<原回复的完整 reason，示意中省略>",
  "target_ids": ["method"]
}
```

1. 原输出被拒绝：`target_ids: Extra inputs are not permitted; $.target_ids: not allowed in this action shape`。
2. 系统发起了已有的一次内容保持格式纠正。
3. 纠正回复**仅删除 `target_ids`**；原 `target_ids` 与 `targets` 完全相同，其余所有共享字段及完整 reason 均未改变，且没有新增字段。
4. 现有 `semantic_form()` 保留非空键，因此纠正结果被拒绝为 `scientific_change_in_format_repair`，消息为 `Format correction changed substantive scientific content`。
5. 这是 Policy 提交/格式边界，不是候选 Reviewer 的反馈入口，也不是正式科学拒绝。

证据哈希：

- 原响应：`d783adc876b7f04c825746a69d93d4b8b6e76474d6198694c934d1bc5c6fdcaf`
- 纠正响应：`e722d04f73a8c45e91ceff3a6313824f96572ea624220c129c490f07b03accd0`
- 定向诊断文件：`75783954f8322a20fd08aaaeb361978d81b673cb59f980f9ecdfc7824b3b28f6`
- 这两次调用费用分别为 62,845 和 1,633 微美元，已计入本轮总费，不删除或重复收费。

当前没有实施修复。接手者应从原回复离线复现，再决定最小方案。需要区分：可证明完全冗余的格式字段删除，还是应进入绑定原观察的完整 Policy 反馈重提。**尚未选定方案，不能把“全局忽略未知键”或“放宽内容比较”当成已获认可的修复。**

关键代码入口：

- `src/edara/framework/storage/format_repair.py`：`scientific_object()`、`semantic_form()`、`repair()`，原始内容指纹、纠正机会及内容保持检查。
- `src/edara/framework/domain/policy_output.py`：Policy wire schema 与动作结构校验。
- `src/edara/framework/storage/policy_feedback.py`：已有不准入选择的原观察绑定反馈，不是任意 schema 错误的通用后门。
- `src/edara/framework/runtime/policy.py`、`runtime/host.py`、`context/recorded.py`：实际调用、错误传播与原生运行状态。
- `src/edara/framework/storage/review_corrections.py` 仅对指定 Reviewer 工种开放；不能只把这个错误码加入 Reviewer 清单来解决 Policy 问题。

## 7. 已完成的开发，避免重复做

| 功能 | 已完成内容 | 证据/提交 |
|---|---|---|
| P333-X17 | 精确材料数量/合法有向组合、真实字段路径、只读聚合诊断；单轮分类区分历史失败与当前阻断，完整成功复用 Proposal 资格检查 | `p333-candidate-review-classification-v1.json`；实现 `4969b54` |
| P333-X18 | 新 live 不设任意模型/工具调用次数上限；金额、容量、速率、未知发送与无进展约束保留 | `p333-budget-only-live-v1.json`；实现 `27ecd22`，223 个不同节点最终通过 |
| P333-X19 | `invalid_source_screening`、`unbound_condition` 及同类未提交评审错误进入原范围重提；统一错误分类与覆盖测试；程序实际交付故障独立阻断 | `p333-review-feedback-routing-v1.json`；实现 `855da6a`，验收 `1283637` |

X19 关键实现：

- `domain/review_failures.py` 定义可纠正错误与不可重提的程序完整性/权限边界；校验器错误清单测试要求新增错误码明确归类。
- `design/review_structure.py` 与 `domain/screening_output.py` 一次反馈多个可独立判定的声明或条件引用错误，不替模型填 span、条件或判断。
- 补充 `structural_diagnostics` 不进入原 `_grant_key`，诊断增删和排序不刷新机会或剩余额度。
- `unbound_condition` 也可能来自已存候选的来源绑定损坏；这种情况不能授予 Reviewer 改稿机会。
- `artifact_delivery`／`source_delivery` 表示程序实际输入未完整交付，继续工程阻断；与模型引用未读材料的 `unread_artifact`／`unread_source` 分开。
- `review_resolution_conflict` 与存储/盲挑战完整性的 `review_conflict` 分开。
- 冻结只读收集器导出相同错误分类供单轮分类使用。

X19 验证记录，位于 `D:\E-DARA-framework-data\tmp\user`：

- `p333-x19-final.xml`：56 passed / 1 新夹具失败（单材料夹具错误索引交互）。
- `p333-x19-routes.xml`：修正为双材料场景后，66 passed。
- `p333-x19-delivery.xml`：实际压缩上下文交付检查，1 passed。
- `p333-x19-regression.xml`：113 passed，14 deselected（由其他批次覆盖）。
- 合计 190 个不同节点最终通过。更早一批因执行中改源码触发冻结指纹不一致而中断，不作为验收证据。
- 失败和补验分别保留；一次性测试目录已经清理，JUnit 证据保留。
- 第 35 次在候选创建前退出，**没有实际验证到 X19 的候选评审纠错效果**。

最近提交顺序：`855da6a` 实现 → `1283637` 验收并暂不启动 → `f725d23` 新启动授权/冻结 → `9cf0061` 启动证据 → `9de3721` 当前暂停与诊断。

## 8. 下一步开发与离线验收建议

不要先恢复真实 run 来碰运气。建议新对话先完成这个可审查工作：

1. 读第 35 次绑定的两份原响应、原错误和当前 Policy schema，离线重现“删除完全重复的 target_ids 仍被拒绝”。
2. 检查实际调用链，提出并实施最小修复，保持动作、role、work_kind、目标、assignment 绑定和原观察的授权标准。
3. 同时检查相邻错误边界，避免只对一条错误字符串打补丁。不要忽略任意未知字段、删除有争议的非空字段或替模型选择下一步。
4. 至少覆盖：精确重复字段的处理；target_ids 与 targets 不一致；只有额外字段但缺合法目标；字段删除伴随 reason/目标/角色/工种/assignment 变化；原响应及两次费用保留；预算/未知发送/重复缺陷机会不刷新；原生 Policy 反馈和恢复重放不重复发送。
5. 运行与修改相称的相关测试，通过后更新现有文档与证据，报告真实修改、失败补验、剩余问题和版本。不要无条件重跑全部历史套件。
6. 再向用户交付冻结旧版本与新修复的衔接方案。第 35 次仍受原源码身份约束；本交接不批准直接恢复或启动新 attempt。

优先测试入口：

- `tests/framework/test_live_format_repair.py`
- `tests/framework/test_live_policy_contract.py`
- `tests/framework/test_live_policy_runtime.py`
- `tests/framework/test_review_loop.py`（仅在影响 Policy feedback/Reviewer 共享路径时补验相关节点）
- `tests/framework/test_budget_only_calls.py`（仅在影响资源/纠正额度继承时补验）

PowerShell 示例（选择实际受影响文件；不是要求全部重复运行）：

```powershell
Set-Location D:\E-DARA-framework-migration
$env:EDARA_TEST_ROOT = 'D:\E-DARA-framework-data\tmp\user\test-sessions'
& .venv\Scripts\python.exe -X utf8 -B tools/test_runner.py run -- tests/framework/test_live_format_repair.py tests/framework/test_live_policy_contract.py tests/framework/test_live_policy_runtime.py -q
```

不要直接运行 pytest，不另传 `--basetemp`。测试期间不要继续修改生产源码：恢复验证会核对真实源码指纹，混用版本会产生无效验收。

## 9. 预算、环境和工具交接

暂停快照（后续任何真实发送前重新核对，不当作永久余额）：

| 项目 | 金额 |
|---|---:|
| 原生成上限 | $24 |
| 外评预留上限 | $6 |
| 总 campaign 上限 | $30 |
| 第 35 次已结算 | $0.427117 |
| campaign 累计已花费 | $13.073595 |
| 历史 unknown 预留 | $0.055155 |
| 生成侧可用 | $10.871250 |
| 第 35 次在途预留 | $0 |

外评仍为 0/6，分数 null，实验 not_run。没有完整符合资格的 Proposal，不运行外评。未知发送不得盲重发或擅自退账。

只读状态入口：

```powershell
& 'C:\Users\35099\anaconda3\python.exe' -X utf8 -B tools/framework_live_attempt.py observe --run-dir 'D:\E-DARA-framework-data\runs\stage7-provided-20261018-attempt35'
```

该工具会用第 35 次的冻结解释器收集当前状态；普通状态读取不重新安装环境。输出可能很大，优先提取 run、counts、当前失败、纠错状态、resource_waits 和费用等必要字段。SQLite 手动检查必须只读；不能对活 WAL 使用会漏读已提交内容的 immutable 快照。

其他本机事实：

- 开发 Python：仓库 `.venv\Scripts\python.exe`。此前构建冻结发行包使用 `C:\Users\35099\anaconda3\python.exe`（开发 venv 不一定有完整 build/pip）。没有新启动授权时不要执行 prepare/start/resume。
- 全部真实运行与材料在 `D:\E-DARA-framework-data`，不在代码仓库中。
- 原五篇材料清单：`D:\E-DARA-framework-data\materials\stage7-provided-20261015\papers-manifest.json`；配置与 parser 配置在各 run 的 `config` 子目录。不要打印凭据或顺带更换模型配置。
- 当前环境对 `.git` 写入、仓库外运行目录写入、网络等可能需要 harness 审批。此前自动审批两次超时、命令未执行；用户确认重试后已成功提交和启动。超时不证明代码/预算故障，也不允许绕过权限。
- 已知 `recursion_limit=inf` 的 Pydantic 序列化警告此前也出现过，不是本次暂停原因；保留警告，不凭它重新加任意次数上限。
- Codex 监测设置不是 Git 文件。新 harness 不会自动继承其任务；`C:\Users\35099\.codex\automations\35\automation.toml` 与 `6-proposal/automation.toml` 均已 PAUSED，不重新启用。
- 新对话应按需核对进程身份及运行所有权，不凭旧 PID 或某条日志判断存活；不要关闭不属于本轮的进程。

## 10. 可直接发给新 DeepSeek 开发对话的起始消息

> 我们要继续开发 E-DARA：将旧自研 Agent 运行时迁移到 LangGraph + LangChain create_agent，形成由主 Policy 动态安排任务、专业 Agent 自主执行、独立 Reviewer 审查、Kernel 管理权限/来源/预算/提交的长程科研系统。当前阶段优先让真实文献到完整受审 Proposal 的主线跑通，后续再推进更通用的真实实验和报告能力。
>
> 请先完整阅读 `D:/E-DARA-framework-migration/HANDOFF-plan333-round2.md` 的第 0—2 节和该仓 AGENTS.md。当前开发仓库是 `D:/E-DARA-framework-migration`，真实数据根是 `D:/E-DARA-framework-data`，旧仓 `D:/E-DARA-autoresearch` 仅作必要只读参考；原始迁移总计划恰好在旧仓的 plan333.md，不要因此去旧仓开发。C 盘 .codex 等属于原开发工具，部分解释器仍在 C 盘；沿用已迁到 D 盘的项目缓存/临时目录，不搬迁或清理环境。
>
> 先用自己的话说明你理解的总目标、当前阶段目标、眼前任务、代码/数据/旧项目的位置及不能混用的边界，再查代码。当前第 35 次已暂停，眼前任务是离线复现并处理 Policy 删除重复 target_ids 后被格式内容保持校验拒绝的问题；当前代码、原响应、预算和测试证据都在交接中。
>
> 后续开发保持原校验标准、权限、预算、原始响应与纠错机会，优先最小修复和相关离线验证。不要修改冻结运行环境，不恢复第 35 次、不启动第 36 次、不调用付费科研模型、不启自动连续运行，不 push/merge。交付实际修改、测试证据、剩余问题及后续运行衔接方案。
