# UI-1 交接：只读流程控制台

> 状态：**UI-1 完成；只读；本地单用户；无 HITL 写操作；P4c/P5 未启动。**
> 日期：2026-10-20
> 服务：`http://127.0.0.1:8765`
> 代码提交：`0b1b292`（UI-1）、`08f2460`（papers/favicon 修复）
> 验证：2 个 UI tests；P1/P2/P3/P4a/P4b/bench/UI/CLI/version 定向 185 passed。

## 1. 运行

```bash
uv pip install -e ".[ui]"
edara-ui \
  --workspace D:\E-DARA-framework-data\p2-local-20261020-01 \
  --workspace D:\E-DARA-framework-data\bench-rows\workspaces\row-560 \
  --workspace D:\E-DARA-framework-data\bench-rows\workspaces\row-3067 \
  --host 127.0.0.1 --port 8765
```

打开：

```text
http://127.0.0.1:8765
```

## 2. 页面

- **Overview**：状态、claims、evidence、graph、cost、review、hash；
- **Pipeline**：Ingest → Evidence → Graph → Gaps/Ideas → Method → Proposal → Rubric → Baseline；
- **Evidence**：paper/evidence/quote/claim 追溯；
- **Proposal**：Markdown、Final Review、14-Rubric ratings；
- **Ledger**：calls/jobs/cost/errors；
- **Baseline**：P4b 单 workspace 报告与 pairwise。

## 3. 安全边界

- SQLite 以 `mode=ro` 打开；
- 没有任何写 API；
- 不读取 private answer；
- 不读取 API key；
- 不启动模型调用；
- 前端只做 GET。

## 4. 验证

```text
tests/framework/test_ui_server.py  2 passed
combined targeted                  185 passed
```

真实 smoke：

- `/api/health` -> 3 runs；
- 3 个 workspace 的 summary/pipeline/evidence/proposal/ledger/baseline 全部 200；
- `index.html` 200；
- SQLite hash 在 API 调用前后不变。

## 5. 下一步：UI-2 HITL

需要新增，而不是现在就有：

- approve/reject Proposal；
- approve/reject Rubric candidate；
- annotate；
- pause/resume；
- action audit：actor/time/reason/before/after；
- 不能绕过 Review；
- 不能直接改 evidence/quote；
- default rubric 变更必须显式审批。

## 6. 限制

- 没有认证/多用户；
- 没有实时推送；
- 没有 HITL 操作；
- 不是科学有效性证明；
- P4c/P5 未启动。
