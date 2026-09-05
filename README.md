# E-DARA-autoresearch

用于可回溯科研 Agent 的独立 v2 组件。Python 包名为 `edara`，安装分发名为 `e-dara-autoresearch`。

提供增量状态存储、固定读取、持久化模型调用与响应复用、原生单次研究执行和回溯记录、研究记忆检索及 Proposal 模型端口。当前没有完整 Stage 0–3 运行命令；工程测试不证明科学结论成立。

## 安装与开发

需要 Python 3.10 或以上。验证环境与 wheel 身份以结构化验收记录为准，未测试的平台不宣称已通过。

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e . -r requirements-dev.txt
.venv/Scripts/python tools/test_runner.py run -- tests -q
```

Windows 下将项目、环境、模型与缓存放在 D 盘。普通 pip 安装需要网络；离线安装先准备匹配平台的 wheelhouse，然后使用 `--no-index --find-links <wheelhouse>`，构建时使用 `--no-build-isolation` 并预装声明的构建依赖。

基础安装不包含模型和解析资源。可选依赖为 `agent-memory` 与 `pdf`；资源准备必须显式授权，运行时不自动下载。当前不提供旧 `edara` 或 `edara-web` 命令。

## 文档与来源

- [架构](docs/ARCHITECTURE.md)：组件和实现限制。
- [操作与恢复](docs/OPERATIONS.md)：安装、持久化接口及资源约束。
- [后续计划](docs/plan.md)：T1–T13 的任务边界。
- [贡献流程](CONTRIBUTING.md)与[评价边界](evaluation/README.md)。
- [迁移来源](evaluation/manifests/migration-origin-v1.json)：原仓库、源文件 hash 与提取范围。

旧 Stage 编排、v1 执行器与历史读取留在原仓库。旧 run 不原地迁移；本项目不会通过兼容回退调用它们。许可证为 MIT，第三方来源见 THIRD_PARTY_NOTICES。
