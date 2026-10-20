# Legacy ScienceRepository 归档记录

> 状态：**deleted from current tree after archive；Git tag 保留快照。**
> 归档 tag：`archive/pre-legacy-retirement-20261020`
> 归档点：`104ed40`
> 归档日期：2026-10-20

## 1. 已移出的范围

旧架构路径：

```text
src/edara/framework/storage/science_repository.py（已删除，tag 可恢复）
src/edara/framework/storage/science_schema.py
src/edara/framework/storage/science_sources.py
src/edara/framework/storage/workspace.py
src/edara/framework/storage/proposal_repository.py
src/edara/framework/storage/execution_maintenance.py
src/edara/framework/cli.py
```

这些文件属于旧 `edara-framework` 研究执行路径，不是当前 P1a/P1b/P2/P3/P4a/P4b/bench/UI 的入口。

## 2. 当前消费者

旧代码内部仍有引用：

- `workspace.py` -> `science_repository`
- `proposal_repository.py` -> `science_repository`
- `execution_maintenance.py` 提到旧路径字符串
- 旧 `context/builder.py` 等会使用旧 storage

旧 `edara-framework` 入口已从 `pyproject.toml` 移除；旧代码与旧测试已从当前树删除，tag 可恢复；当前 P1–P4b/UI 不 import 旧 storage。

## 3. 测试债

`tests/framework/test_adopted_source_spans.py`：

- 5 failed / 1 passed；
- 错误：`illegal_action: Scientific task is not currently legal`；
- 位置：旧 `science_repository.py:455`；
- 25 个测试文件引用旧 `storage.science`，36 个引用旧 `format_repair`（有重叠）。

结论：旧测试是历史工程债，不纳入当前定向 gate。

## 4. 归档方式

本次使用 **Git tag**：

```bash
git tag archive/pre-legacy-retirement-20261020 104ed40
```

恢复任一旧文件：

```bash
git show archive/pre-legacy-retirement-20261020:src/edara/framework/storage/science_repository.py
```

归档不是删除：

- 当前工作树仍保留；
- 历史快照可恢复；
- 没有改写旧 run / 旧响应 / 旧费用。

## 5. 当前状态

- 旧代码/测试已从当前树删除；
- tag `archive/pre-legacy-retirement-20261020` 可恢复；
- `edara-framework` 已从入口移除；
- 当前定向 175 passed；
- tag `archive/pre-legacy-retirement-20261020` 保留删除前快照；
- 当前树不再包含旧 storage/CLI。
