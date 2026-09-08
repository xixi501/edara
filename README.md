# E-DARA-autoresearch

用于可回溯科研 Agent 的独立 v2 组件。Python 包名为 `edara`，安装分发名为 `e-dara-autoresearch`。

提供增量状态存储、固定读取、持久化模型调用与响应复用、原生 W11 持续控制、来源 Evidence 版本及回溯记录、研究制品记忆与实际上下文，以及原生 Proposal 的生成、评审与补证接口。Proposal 可以生成步骤完整的 v2 实验执行卡，明确本次实验的问题、材料、条件、操作、测量、解释和资源要求；独立的资源 Skill 可复用本地文件或取得已冻结的公开 HTTPS、GitHub 与 Hugging Face 单文件。`edara-agent` 提供 Stage 0–3 的运行、恢复、状态、审计、索引重建和导出入口；工程测试不证明实验已经执行或科学结论成立。

Stage 0–1 使用能力列表和固定材料目录：Policy 选择 Skill、材料子集与研究意图，Kernel 绑定合法引用。单篇通过或辅助来源可以在整体覆盖仍有缺口时阅读；技术原子按相关性、迁移价值与新信息分配提取上限，允许跳过没有合适内容的来源。研究意图和失败反馈随状态保存。Stage 1 的来源、章节或阅读问题、抽取修订与原子焦点由同一 Policy 选择；下载后的解析与已选抽取计划的执行自动推进。Stage 2 的关系评审、图构建和覆盖检查按确定性规则推进；出现 EvidenceGap 后，Policy 选择补充搜索、重读已有解析材料或更换已评审焦点。Stage 3 的研究决策仍待后续改造；范围见[演进计划](docs/plan.md)。

## 安装与开发

需要 Python 3.10 或以上。验证环境与 wheel 身份以结构化验收记录为准，未测试的平台不宣称已通过。

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e . -r requirements-dev.txt
.venv/Scripts/python tools/test_runner.py run -- tests -q
```

Windows 下将项目、环境、模型与缓存放在 D 盘。普通 pip 安装需要网络；离线安装先准备匹配平台的 wheelhouse，然后使用 `--no-index --find-links <wheelhouse>`，构建时使用 `--no-build-isolation` 并预装声明的构建依赖。

基础安装不包含模型和解析资源。可选依赖为 `agent-memory` 与 `pdf`。实验资源准备只处理执行卡明确声明、调用方已授权且配置了 D 盘资源根的材料；它不安装依赖、不下载整个仓库，也不执行实验。当前不提供旧 `edara` 或 `edara-web` 命令。

## 文档与来源

- [架构](docs/ARCHITECTURE.md)：组件和实现限制。
- [操作与恢复](docs/OPERATIONS.md)：安装、持久化接口及资源约束。
- [后续计划](docs/plan.md)：T1–T13 的任务边界。
- [贡献流程](CONTRIBUTING.md)与[评价边界](evaluation/README.md)。
- [迁移来源](evaluation/manifests/migration-origin-v1.json)：原仓库、源文件 hash 与提取范围。
- [成果完整性清单](evaluation/manifests/agent-migration-completeness-v1.json)与[Skills 清单](evaluation/manifests/agent-skill-inventory-v1.json)：已有实现、对应测试、接线位置及排除理由。

组件包含 arXiv/OpenAlex 检索与全文适配器、固定视图协调器、原生 W11 与 Proposal 完成事务，以及 ARAC 纯评价规则。运行前将 [Evidence 模板](configs/evidence-prefix.json) 或 [Proposal 模板](configs/proposal-prefix.json) 复制到仓库外，填写已核实的费率、资源位置和请求参数；原模板缺少这些本机信息，会拒绝真实调用。操作方式见 [运行文档](docs/OPERATIONS.md)。后续开发所需的职责、研究与回溯规则及真实验收要求分别保存在上述权威文档中。

旧 Stage 编排、v1 执行器与历史读取留在原仓库。旧 run 不原地迁移；本项目不会通过兼容回退调用它们。许可证为 MIT，第三方来源见 THIRD_PARTY_NOTICES。
