# E-DARA-autoresearch

E-DARA 是可追溯的科研 Agent 框架。当前开发和新科研运行的唯一公开入口是 `edara-framework`：围绕研究问题进行检索、阅读提取、证据审查、综合、候选比较与 Proposal 修订。LangGraph 保存执行位置，LangChain 执行模型与工具循环，应用层负责科学 Gate、来源、预算和副作用。

当前正在收敛代码、文档和历史入口。真实 run 与自动监测保持暂停，新的传输恢复适配仅在开发仓库完成部分离线验证，尚未部署或应用。当前独立 campaign 的授权为生成 30 美元、外评 0 美元；后续真实执行前重新核账。工作顺序和验收边界见 [路线图](docs/plan.md)。

## 当前能力

| 环节 | 当前实现与边界 |
| --- | --- |
| 材料获取 | 显式配置检索、全文获取或用户 PDF 导入；Docling 在独立环境解析，保留原文、位置和质量标记 |
| 阅读与证据 | 任务按权限读取材料，记录实际读集与投递；提取机制、条件、实验、限制及反证，进入独立来源审查 |
| 研究推进 | Policy 根据当前证据和缺口安排补证、综合、候选评估与修订；只有独立 Review 与科学 Gate 能授予接受 |
| Proposal | 两个候选的精确版本经过评估、比较和选择，选中版本展开 Method、ValidationPlan 与终审；不足可以保持未完成 |
| 记忆与恢复 | 有来源的跨任务记忆、摘要、checkpoint、累计预算与可审计恢复；具体契约须由冻结配置启用 |
| 实验与报告 | 已有 Docker CPU、本机 HTTP、分析及报告固定 profiles；本轮冻结为后续能力，尚未开放通用真实实验和真实报告模型 |

真实模型路径已运行到材料与科研处理中间阶段，当前证据尚未证明完整真实 Proposal 通过。工程检查、真实流程完成、科学有效性分别报告。来源数量、读取次数或代码存在都不能替代这三类证据。

## 安装与首次离线运行

核心环境使用 Python 3.12 和仓库锁定依赖。虚拟环境、测试根及运行目录放在源码仓库外；以下命令在已激活的独立环境执行：

```powershell
python -m pip install --require-hashes -r requirements/framework-stage0.lock
python -m pip install --no-deps --no-build-isolation -e .
edara-framework --help
edara-framework workspace-init --workspace ../framework-data/demo-workspace --campaign demo --limit-microusd 10000
edara-framework demo --workspace ../framework-data/demo-workspace --campaign demo --profile proposal_supported
edara-framework status --workspace ../framework-data/demo-workspace --run-id <run-id>
```

`demo` 默认使用 fake provider，金额为合成账本，实际付费为零。工作区格式为 `edara.framework-workspace/v6`，已有目录不会被覆盖。PDF、Docker 与报告编译分别需要显式准备资源，步骤见 [操作说明](docs/OPERATIONS.md)。

真实运行使用冻结配置、精确材料、明确模型与费率，并先做零发送预览。技术预检通过不等于获得真实调用授权；本轮暂停状态不因文档或离线测试改变。

## 目录与维护

| 目录 | 职责 |
| --- | --- |
| `src/edara/framework/` | 当前运行代码、科学契约与持久化 |
| `tests/framework/` | 当前框架的契约、流程、恢复与工程验证 |
| `tools/` | 冻结、诊断、重放与仓库维护工具 |
| `requirements/` | 依赖锁；运行配置由各冻结目录保存，仓库不保留旧Agent专用示例 |
| `docs/` | 当前架构、操作和路线图 |
| `evaluation/` | 验收协议、Feature Registry 与绑定源码的结构化证据 |

原始论文、真实 run、响应、费用、模型、缓存与本机配置保存在仓库外。历史运行继续使用对应冻结包和依赖；当前发行入口不承担任意旧工作区迁移。

## 文档与验证

- [架构](docs/ARCHITECTURE.md)：模块职责、信息流、科学 Gate 和恢复契约。
- [操作](docs/OPERATIONS.md)：配置、查询、暂停、恢复和排障。
- [评价与验收](evaluation/README.md)：测试范围、证据解释与历史检索。
- [贡献流程](CONTRIBUTING.md)、[代理规则](AGENTS.md)：修改、文档和交付要求。

pytest 统一经 `python tools/test_runner.py run -- ...` 执行，使用仓库外隔离目录。功能状态以 [Feature Registry](evaluation/manifests/feature-registry-v1.json) 及其原版证据为准。许可证为 MIT，第三方来源见 `THIRD_PARTY_NOTICES`。

本页原有运行流水和旧入口说明保存在 [固定 Git 版本](https://github.com/xixi501/E-DARA-autoresearch/blob/a025370d9b3869695df9fa363912bba8705ed516/README.md)。离线可用 `git show a025370d9b3869695df9fa363912bba8705ed516:README.md` 查看；历史验收不追溯改写为当前能力。
