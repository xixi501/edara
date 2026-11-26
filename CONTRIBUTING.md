# 贡献与维护指南（Contributing Guide）

欢迎为 E-DARA 贡献代码、测试或文档改进！开始开发前，请先阅读 [README.md](README.md) 与 [系统架构规范 (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)。

---

## 1. 本地开发环境搭建

```bash
# 安装核心框架、开发测试工具与本地工作台依赖
pip install -e ".[dev,framework,ui]"

# 如需运行真实浏览器 UI 自动化测试（Playwright）
pip install -e ".[ui-test]"
```

---

## 2. 受控测试与注册表规范（必读）

本仓库通过根目录 `conftest.py`（`tools/pytest_workspace_guard.py`）实施工作区隔离保护，直接运行裸 `pytest` 会被拒绝。**所有测试必须通过 `tools/test_runner.py` 执行**：

```bash
# 运行全量非浏览器离线回归测试
python tools/test_runner.py run -- tests/ --ignore-glob="*browser*.py" --ignore=tests/framework/test_workbench_loading.py --ignore=tests/framework/test_workbench_quickstart_and_reader.py -q

# 运行定向模块或 Playwright 浏览器测试
python tools/test_runner.py run -- tests/framework/test_workbench_browser.py tests/framework/test_experiment_browser.py tests/framework/test_downstream_handoff.py -q

# 校验闭集文档与 Feature Registry 不变量
python tools/feature_registry.py validate --repo .
python tools/test_runner.py run -- tests/framework/test_feature_registry.py -q
```

测试编写准则：
- 默认使用确定性 `fake` 模型客户端、离线 HTTP 夹具与临时目录 SQLite，**严禁在单元测试中发起真实外网请求或消耗付费 API**。
- 涉及 `execution/`、`policy/`、`storage/` 账本或恢复逻辑的改动，须同时覆盖拒绝路径、幂等重放、`outcome_unknown` 分支级预占保留、只读 `409 Conflict` 防护及微美元计费一致性。
- 若修改了 `pyproject.toml`、`MANIFEST.in` 或包资源路径，需验证干净安装、全部 `[project.scripts]` 可导入以及许可清单引用完整性（注意 `evaluation/manifests/feature-registry-v1.json`、`evaluation/manifests/p24-external-skill-sources-v1.json` 与 `evaluation/manifests/migration-origin-v1.json` 被打包及注册表直接引用，不得擅自删除）。

---

## 3. 核心架构与代码纪律

1. **通用性原则**：修复与新特性必须保持领域无关，禁止将特定课题词、具体学科假设或单次报错硬编码进代码、验证器或系统提示词。
2. **不改写历史事实与 32 表预算**：新建 `research.db` 须保持 `<= 32` 张物理核心表及全部 `BEFORE UPDATE/DELETE` 不可变触发器；已保存版本、评审选票、原始模型响应（`raw`）、费用记录与树检查点不可就地篡改，科学修订与跨阶段回溯须通过 `TreePipelineEngine` `fork` 创建新分支/版本完成。
3. **复用与只读兼容优先**：新增能力前先检查 `research/`、`policy/`（`TreePipelineEngine` / `reopening.py`）、`execution/`（`RuntimeService`）、`storage/`（`readonly.py` / `LegacyReadOnlyAdapter`）与 `experiments/` 既有契约，避免引入平行状态表、绕过 `RuntimeService` 的旁路执行，或破坏历史只读工作区的零写入保证。
4. **行尾与哈希稳定**：`.gitattributes` 为 `*.py` 与 `evaluation/**` 固定了字节级行尾策略，请勿对无关文件做全量格式化或批量转换换行符。

---

## 4. 文档治理与 Pull Request 流程

- **权威文档闭集**：`docs/docset.json` 严格锁定了 13 篇权威文档集合（`manual_markdown_set = "closed"`），不得在 `docs/` 或仓库根目录新增第 14 篇 Markdown 文档。架构、CLI 参数、安全边界或公开行为更新时，应在同一次提交中同步更新对应的权威文档（如 `README.md`、`docs/ARCHITECTURE.md`、`docs/OPERATIONS.md`、`CHANGELOG.md`）。
- **严禁入库内容**：真实 API 密钥、绝对服务器路径、SQLite 数据库、运行日志、PDF 原文及模型缓存。
- **分支与历史保护**：以清晰的小步提交演进，禁止在共享分支执行 `git push --force` 或改写已发布提交历史。提交 PR 时请按模板填写变更说明、实际运行的测试命令及回退方式。
