# E-DARA-autoresearch

v11 连续研究在 Policy stop 后增加英文论文撰写、独立 claim review、LaTeX/BibTeX、claim manifest 和真实 PDF 编译；`--paper-output` 只接受已通过复核的论文。P24-X5 的 v8 配置增加已审设计采用、分组计量、独立复核脚本和原始产物导出。`--experiment-input` 使用完整来源包：v1 设计输入须取得当前资源与计量确认；v2 续接输入在设计、计量和资源一致且原始独立评审证明完整时，可保留原接受记录和代码草稿，避免重复上游调用。编码登录中断可在更新登录后局部恢复，已保存响应和试跑继续复用。原评审不变成新评审，试跑不变成正式实验；数值复核、实现检查和科学解释仍分别验收，真实结论以固定状态报告为准。

P24-X4 的新探索入口使用显式 v6 配置：完整设计联合评审、关联制品修订、Codex 代码交接和 Harness 容器执行。它尚在实施验收中；默认 v5 模板仍保留既有行为。新路径要求实际编码工具隔离与容器环境核验，不自动退回宿主机执行。合成流程通过不代表已取得真实实验结果，完整限制见[操作说明](docs/OPERATIONS.md)。

用于可回溯科研 Agent 的独立 v2 组件。Python 包名为 `edara`，安装分发名为 `e-dara-autoresearch`。

提供增量状态存储、固定读取、持久化模型调用与响应复用、原生 W11 持续控制、来源 Evidence 版本及回溯记录、研究制品记忆与实际上下文，以及原生 Proposal 的生成、评审与补证接口。Proposal 可以生成步骤完整的 v2 实验执行卡；资源 Skill 可复用本地文件或取得已冻结的公开单文件。`exploratory-experiment` 目标允许准确标注的既有材料在 W11 尚未完成时支持探索：被拒绝的假设可在方法设计前缩小或换用竞争假设；Codex CLI 按卡片实现本机 Python 实验，独立 Reviewer 核对科学实现，E-DARA 保存正式进程、测量和结果解释。Policy 选择工程修复、实验修订、补证、扩大实验或停止后，系统建立对应后续任务。该路径不会把输入材料提升为 Evidence，也不会把程序成功或指标改善写成科学结论。

Stage 0–1 使用能力列表和固定材料目录：Policy 选择 Skill、材料子集与研究意图，Kernel 绑定合法引用。单篇通过或辅助来源可以在整体覆盖仍有缺口时阅读；技术原子按相关性、迁移价值与新信息分配提取上限，允许跳过没有合适内容的来源。研究意图和失败反馈随状态保存。Stage 1 的来源、章节或阅读问题、抽取修订与原子焦点由同一 Policy 选择；下载后的解析与已选抽取计划的执行自动推进。Stage 2 的关系评审、图构建和覆盖检查按确定性规则推进；出现 EvidenceGap 后，Policy 选择补充搜索、重读已有解析材料或更换已评审焦点。Stage 3 的研究决策仍待后续改造；范围见[演进计划](docs/plan.md)。

## 安装与开发

需要 Python 3.10 或以上。验证环境与 wheel 身份以结构化验收记录为准，未测试的平台不宣称已通过。

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e . -r requirements-dev.txt
.venv/Scripts/python tools/test_runner.py run -- tests -q
```

Windows 下将项目、环境、模型与缓存放在 D 盘。普通 pip 安装需要网络；离线安装先准备匹配平台的 wheelhouse，然后使用 `--no-index --find-links <wheelhouse>`，构建时使用 `--no-build-isolation` 并预装声明的构建依赖。

基础安装不包含模型和解析资源。可选依赖为 `agent-memory` 与 `pdf`。实验资源、Codex 工作目录、代码和运行输出必须放在 D 盘仓库外。Codex 使用当前 CLI 登录和冻结的 `gpt-5.6-luna`、`medium` 配置；没有付费 API 回退。当前不提供旧 `edara` 或 `edara-web` 命令。

## 文档与来源

- [架构](docs/ARCHITECTURE.md)：组件和实现限制。
- [操作与恢复](docs/OPERATIONS.md)：安装、持久化接口及资源约束。
- [后续计划](docs/plan.md)：T1–T13 的任务边界。
- [贡献流程](CONTRIBUTING.md)与[评价边界](evaluation/README.md)。
- [迁移来源](evaluation/manifests/migration-origin-v1.json)：原仓库、源文件 hash 与提取范围。
- [成果完整性清单](evaluation/manifests/agent-migration-completeness-v1.json)与[Skills 清单](evaluation/manifests/agent-skill-inventory-v1.json)：已有实现、对应测试、接线位置及排除理由。

组件包含 arXiv/OpenAlex 检索与全文适配器、固定视图协调器、原生 W11、Proposal 与探索实验事务，以及 ARAC 纯评价规则。运行前将对应的 [Evidence 模板](configs/evidence-prefix.json)、[Proposal 模板](configs/proposal-prefix.json)或[探索实验模板](configs/exploratory-experiment.json)复制到仓库外，填写已核实的费率、资源位置和请求参数；原模板缺少这些本机信息，会拒绝真实调用。探索实验还需要用 `tools/build_exploration_basis.py` 从一个只读旧 run 导出本次所需材料，并通过 `run --basis` 显式输入。操作方式见[运行文档](docs/OPERATIONS.md)。

旧 Stage 编排、v1 执行器与历史读取留在原仓库。旧 run 不原地迁移；本项目不会通过兼容回退调用它们。许可证为 MIT，第三方来源见 THIRD_PARTY_NOTICES。
