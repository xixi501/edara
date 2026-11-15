# 贡献与维护

修改本仓库前请阅读 [README](README.md)、[AGENTS](AGENTS.md) 与 [ARCHITECTURE](docs/ARCHITECTURE.md)。已确认的新方案应同步更新对应权威文档及测试断言；历史设计或已退休规范通过 Git 历史保留，不在活动文档目录长期堆叠重复交接记录。

## 验证与运行边界

- 所有 `pytest` 必须通过受控工作区入口执行：
  ```bash
  python tools/test_runner.py run -- ...
  ```
  直接调用系统 `pytest` 会被根目录 `conftest.py`（`tools/pytest_workspace_guard.py`）拦截。默认测试使用 fake provider、离线 HTTP 夹具与独立临时 SQLite，不触发真实付费 API 调用。
- 涉及恢复、控制流或费用账本的改动，需覆盖拒绝分支、格式纠错、中断恢复、`outcome_unknown` 隔离及微美元计费一致性。
- 若修改了安装入口（`pyproject.toml`、`MANIFEST.in`、`package-data` 或依赖声明），需同步验证包元数据与引用路径完整性；例如 `evaluation/manifests/p24-external-skill-sources-v1.json` 直接被 `pyproject.toml` 与 `MANIFEST.in` 作为许可清单引用，不得删除。

## 文档治理与发布约定

- `docs/docset.json` 定义仓库维护的权威文档集合与职责边界。稳定架构、运维规范或评测协议变化时应更新既有文档，避免新建零散的阶段性报告、会议稿或状态日记。
- 仓库只追踪经过审核的源码、测试、依赖锁与必要清单；数据库（`*.db` / `*.sqlite*`）、真实运行输出、凭证（`credentials*.json` / `.env.*`）、模型权重、缓存、PDF 原文及本地临时报告均留在仓库外（`output/`、`runs/` 等已在 `.gitignore` 中排除）。
- `.gitattributes` 为 Python 源码与 `evaluation/` 保留原始行尾字节，避免换行转换破坏内容摘要与基线校验；整理文档或代码时不得批量重格式化无关文件的换行符。
- 历史功能注册表与旧基线归档保存在 Git 历史及 `archive/registry-*`、`archive/pre-legacy-retirement-20261020` 标签中；`evaluation/manifests/migration-origin-v1.json` 保留供 `evaluation/feature_registry.py` 引用。
- `main` 作为稳定检查点，重大清理、远端分支删除或历史标签调整前需确认目标与回滚路径，禁止在共享分支使用 `git push --force` 或改写已发布历史。
