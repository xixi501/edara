# 操作、恢复与安全边界

> 状态：P4b。当前真实 run 已归档暂停，不再 resume、不再开维护包。`edara-p1a`、`edara-p1b`、`edara-p2`、`edara-p3`、`edara-p4a`、`edara-p4b` 已实现并通过 live 切片；P4c/P5 仍是可选计划。路线见 [plan](plan.md)，架构见 [ARCHITECTURE](ARCHITECTURE.md)，P1b 交接见 [phase1b](handoffs/phase1b.md)。

## 1. 当前状态

- 真实 run `4ee7e52b4ead42db8059459cb82c0a3c` 为 `paused=true`、`stopped=false`，P0 归档；无在途请求、owner 锁释放（以 pilot/交接为准）。
- 运行源码 M3 `a5340ca…`；M4 `bed62bdc…` 在 maintenance-04 安装/离线验证，**未激活**。
- 旧 run、旧响应、旧失败、旧费用、旧 unknown 只读；不迁移、不改写。
- 当前开发树用于 P1a fake/测试/已验收的 live 单篇；不要用开发树直接 resume 旧 run。新的 live 仍在独立 workspace、固定 profile、显式凭证和 ≤$0.4 预算下执行。
- 用户修改 `docs/GROUP-MEETING-2026-10-19.md` 不覆盖、不提交。

## 2. 安全边界

| 边界 | 规则 |
|---|---|
| 真实调用 | 只有显式授权才发起；P0 不发付费请求 |
| 预算 | 整数微美元；reserve/settle/unknown；不刷新、不重设 |
| unknown | 不盲重发；保留 hold；人工核销或新授权 |
| not_sent | 只有账本证明 HTTP 前失败时，同 operation 有界重试 |
| 科学接受 | 只能由独立 Review 产生；数量/作者自评不能提升 |
| 来源 | exact quote/span/hash；不伪造/不猜来源 |
| 旧 run | 只读；不改写响应/失败/费用/checkpoint |
| 冻结包 | 不热改；旧 run 用自身冻结包 |
| 凭据 | 只从环境变量读取；不写入仓库/日志 |
| 网络 | 无隐藏网络；搜索/获取显式记录 |
| 文件 | 不覆盖用户文件/未跟踪改动；不提交真实 run/PDF/密钥 |

## 3. P0 操作

### 3.1 只读核对当前 run

使用冻结解释器/observer，或 `mode=ro` + `PRAGMA query_only=ON` 的 SQLite 只读查询。不要复制真实 DB 绕过权限，不要用开发树 resume。

核对项：

- `decisions` 8；
- `science_artifacts` 0；`science_reviews` 0；
- `proposal_artifacts` 1（`problem_anchor`）；
- `science_reads` 1,304；
- model operations 284 / summary operations 202；
- spent 3,555,788 / held 477,771 微美元；
- run `source_version=a5340ca…`。

### 3.2 文档维护

- 三份主文档：[plan](plan.md)、[CONTEXT](CONTEXT.md)、[TASKS](TASKS.md)。
- 每阶段开始/结束更新；每个决策追加 ADR；每个任务勾选并写证据。
- 历史文档/ manifest 只追加索引，见 [history/README.md](history/README.md)。
- test-catalog / feature-registry 不再作为当前验收；需要时重建，不覆盖原文件。

### 3.3 提交

- 小步本地提交；不 push/merge，除非用户明确授权。
- 只 `git add` 本次文档/代码；不把用户修改、真实 run、PDF、密钥、缓存加入。
- 提交前 `git diff --check`、JSON/链接检查；提交后记录 hash 到 handoff。

## 4. P1a 已实现接口

```text
edara-p1a run --workspace <dir> --paper <path> --title <title> --mode fake
edara-p1a run --workspace <dir> --paper <path> --mode live --model-config <fixed-profile.json> \
  --parser-config <parser.json> --budget-microusd 400000
edara-p1a status --workspace <dir>
edara-p1a export --workspace <dir>

edara-p1b run --workspace <p1a-workspace> --mode live --search arxiv   --gap-model-config <fixed.json> --idea-model-config <fixed.json> --critic-model-config <fixed.json>   --budget-microusd 600000
edara-p1b status --workspace <p1a-workspace>
edara-p1b export --workspace <p1a-workspace>
edara-p1b rollback --workspace <p1a-workspace> --statepoint <id>

edara-p2 run --workspace <p2-workspace> --manifest <papers.json> --mode live   --parser-config <parser.json> --parser-workspace <cache-workspace>   --atomize-model-config <fixed.json> ... --critic-model-config <fixed-glm.json>
edara-p2 status / export / rollback / stale

edara-p3 run --workspace <p2-workspace> --mode live   --editor-model-config <fixed-deepseek.json>   --reviewer-model-config <fixed-glm.json> --budget-microusd 1000000
edara-p3 status / export / show / review / tree / ledger / claims / sources

edara-p4a run --workspace <p3-workspace> --mode live \
  --judge-model-config <fixed-glm.json> --budget-microusd 1000000
edara-p4a status / recompute / report / rubrics

edara-p4b run --workspace <p3-workspace> --mode live \
  --generator-model-config <fixed-deepseek.json> \
  --judge-model-config <fixed-glm.json> --budget-microusd 1000000 --repeats 3
edara-p4b status / recompute / report

edara-bench inspect --case <ai-idea-bench-case.json>
edara-bench list --root <case-dir>
edara-bench materialize --case <case.json> --pdf-root <papers> --output <row-workspace>
edara-bench papers --row <row-workspace>/row.json
edara-bench run-row --row <row-workspace>/row.json --workspace <pipeline-workspace> --mode live \
  --parser-config <parser.json> --model-config <deepseek.json> --critic-config <glm.json>

edara-ui --workspace <workspace> [--workspace ...] --host 127.0.0.1 --port 8765
```

约束：

- `--mode fake` 使用 fixture，不得当科学结果；
- live 只接受固定容量 `ModelProfile`（`capacity_policy` 为空）；P1b/P2 仍应使用固定 profile；`max_available` 不进入当前单篇路径；
- workspace 的 `run_mode` 冻结；fake/live 不混用；
- 新 workspace 才能 live；不要写旧 run。

P1b 计划接口（未实现）：GapFinder/NearestWork/Ideator/Critic/compare/promote/prune。

P3 目标 CLI：

```text
edara init / ask / ingest / run / status / show / review / ledger / export
```

在实现前，不要把上述命令写进脚本或验收；以 P1a/P1b 的实际 handoff 为准。

## 5. 失败与恢复（目标规则）

| 情况 | 行为 | 禁止 |
|---|---|---|
| not_sent + 账本证明 | 同 operation 重试 3 次，5/30 秒 | 换 operation/task |
| unknown | 保留 hold，阻塞 job，其他继续；人工核销/新授权 | 普通 resume/换 run/改 task ID |
| 429/5xx 有响应但无模型输出 | 仅有“无完成”证据时重试 | 把 HTTP 响应当未发送 |
| 格式/字段错 | 同 job 一次 repair | 新开科学任务 |
| 引用未读/越界 | 拒绝该对象，保留其他；同 job 一次修订 | 回滚整单 |
| 科学不足 | revision/evidence job | 自动接受/重复提交刷机会 |
| 预算不足 | 暂停，保留 partial | 部分接受 |
| 崩溃/并发 | lease 过期 + 幂等提交；单 writer | 杀未知请求回收费用 |
| 旧 run | 只读 legacy 适配器 | 热改冻结包 |
| Reviewer 不可用/冲突 | artifact 停 submitted；报告原因 | 作者自评/数量提升 |

## 6. 测试与证据

- 测试统一走 `python tools/test_runner.py run -- ...`，使用仓库外隔离目录、fake provider。
- P1a/P1b 核心测试：`test_p1a_slice.py`、`test_p1a_live_ledger.py`、`test_p1b_slice.py`、`test_p1b_search.py`；当前定向 242 项通过（含 policy/flow-full/P2 incremental/impact/auto-supplement/Scout/admission/references/UI/HITL/comparison/rubrics/bench/P4b/version），未跑全量。
- 不要用测试数量、fake node 数、artifact 数代替科研价值；P3 只做可读性/可追溯性验收，不宣称科学有效性。
- 历史证据：`evaluation/manifests/p333-*.json` 原样保留；P0 基线见 `evaluation/manifests/p0-baseline-20261020.json`。

## 7. 历史与旧入口

旧 `maintenance-preview/apply`、逐案 guard、attempt/continuation、旧 19 命令在 P0 只作为历史参考；P2 归档/移出主线。旧 run 的读取使用其冻结包和只读 observer，不使用当前开发树。旧架构/操作说明见 [history/README.md](history/README.md)。
