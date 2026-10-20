# 系统收口交接（2026-10-20）

> 状态：**计划对账完成；P3 命令面正式调整；provider 兼容归一化集中；legacy test debt 完成 bounded audit；人工盲评 deferred；P4c/P5 未启动。**
> 代码提交：`41bcf11`（收口）、`5acde04`/`6543d35`（legacy 硬退休）、`8b7c71d`（删除旧树）
> 当前定向测试：182 passed

## 1. 计划对账

正式计划仍是 **P0 → P1 → P2 → P3 → P4（可选）**，没有正式 P5。

实际执行与原始计划的差异已写入 [plan](../plan.md) §2.1：

- P3 UX 补晚了；
- P3 CLI 命令面与原清单不同；
- P4a rubric evolution、P4b 自动 baseline、bench adapter、UI-1/2 是 **extension**；
- 人工盲评、JEV/memory、外部评委、真实实验、报告编译仍未做；
- P4c/P5 不启动。

## 2. P3 命令面调整

原计划：

```text
init/ask/ingest/run/status/show/review/ledger/export
status --tree
export Evidence Map/Decision Brief/Proposal
```

实际：

```text
edara-p3 run/status/export/show/review/tree/ledger/claims/sources/rubrics/rubric-learn
edara-ui（只读 + Proposal HITL）
```

决定：

- `init/ask/ingest` 不再作为当前未完成项；
- `status --tree` 由独立 `tree` 取代；
- Map/Brief 仍在 P1/P2 各自导出，不做统一 export；
- 这些调整已写入 plan，不再悬空。

## 3. Provider 兼容层

新增 `src/edara/framework/provider_compat.py`：

- `normalise_atomizer`
- `normalise_canonical`
- `normalise_cross`
- `text` / `_string_list`

P1a/P2 不再各自维护零散归一化；只处理 provider shape 差异，不改变 evidence 语义，不发明 ID。

测试：`tests/framework/test_provider_normalization.py`。

## 4. Legacy test debt

Bounded audit：

- `tests/framework/test_adopted_source_spans.py`：**5 failed, 1 passed**；
- 错误：`illegal_action: Scientific task is not currently legal`；
- 位置：旧 `storage/science_repository.py:455`；
- 25 个测试文件引用旧 `storage.science`，36 个引用旧 `format_repair`（有重叠）；
- 这些是旧架构测试，不在当前 P1–P4b/UI gate 内。

决定：

- 不静默删除、不跳过；
- 不宣称全量套件通过；
- 单独决定 archive-vs-repair；
- 当前 gate 只声明定向 181。

Manifest：[legacy-test-audit-20261020.json](../evaluation/manifests/legacy-test-audit-20261020.json)

## 5. 旧 ScienceRepository 归档

- tag：`archive/pre-legacy-retirement-20261020`
- 归档点：`104ed40`
- 状态：deleted from current tree after archive tag；入口已移除
- 记录：[legacy-science-repository](../history/legacy-science-repository.md)
- 完成：旧 CLI 入口移除、旧测试/代码删除、当前 182 passed

## 6. 当前停止条件

- 不新增 topic；
- UI 冻结在可用版；
- default rubric 保持 v1，v3 sandbox；
- 人工盲评 deferred；
- P4c/P5 不启动。

## 7. 下一步

1. 决定旧 `ScienceRepository` 路径 archive 还是 repair；
2. 若 repair，单独开 bounded batch，不动当前 P1–P4b/UI；
3. 人工盲评有人力后再做；
4. P4c 需要明确 benchmark/GPU/预算。
