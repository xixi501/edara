# P0 交接：文档对账与基线冻结

> 阶段：P0。状态：**待用户验收**。上一阶段：无。下一阶段：P1a（单篇 Evidence Map）。
>
> 本快照记录 P0 的身份、改动、验证、验收、未决问题和回滚；详细路线见 [plan](../plan.md)，上下文/决策见 [CONTEXT](../CONTEXT.md)，任务清单见 [TASKS](../TASKS.md)。

## 1. 身份

| 项 | 值 |
|---|---|
| branch | `codex/framework-migration` |
| P0 起始 HEAD | `460d4cd475fd00c89081cdd110f1b236ec55261d` |
| P0 文档提交 | `ddac4f7` |
| 真实 run | `4ee7e52b4ead42db8059459cb82c0a3c` |
| run 源码 | M3 `a5340ca78acbfd0df77ea35ee3dd86ba57b1661cb4ad400f81d249558c48d6b7` |
| 工作树用户修改 | `docs/GROUP-MEETING-2026-10-19.md`（未触碰/未提交） |
| push/merge | 无 |

## 2. 范围

**做：** 归档当前 run；只读核对账本/计数；清理误导性文档；建立三份主文档；建立历史索引；写 P0 基线 manifest；写本交接。

**不做：** 不改运行代码；不 resume/维护当前 run；不部署 M4；不发起付费调用；不迁移旧 DB；不改写旧响应/费用/失败；不 push/merge。

## 3. 改动

| 文件 | 变动 |
|---|---|
| `docs/plan.md` | 重写为当前分阶段计划（P0/P1a/P1b/P2/P3/P4） |
| `docs/CONTEXT.md` | 新建：关键文件、架构、不变量、ADR-001..015、术语 |
| `docs/TASKS.md` | 新建：可勾选任务/验收/证据 |
| `docs/ARCHITECTURE.md` | 重写：当前骨架 vs P1 目标；不把目标写成已实现 |
| `docs/OPERATIONS.md` | 重写：P0 归档、安全边界、P1 计划接口 |
| `README.md` | 重写：当前状态、目标、禁止事项 |
| `evaluation/README.md` | 重写：证据分层、历史 test catalog/registry 状态 |
| `docs/history/README.md` | 新建：历史文档/证据索引 |
| `docs/HANDOFF-2026-10-20.md` | 加 historical banner；正文不改写 |
| `docs/docset.json` | 注册 plan/CONTEXT/TASKS/history/HANDOFF；target=15 |
| `evaluation/manifests/p0-baseline-20261020.json` | 新建：P0 基线 |

未提交：`docs/GROUP-MEETING-2026-10-19.md`（用户修改）。

## 4. 验证

### 4.1 运行/账本只读核对

- decisions 8；science_artifacts 0；science_reviews 0；proposal_artifacts 1（`problem_anchor`）；
- science_reads 1,304；
- model operations 284（attempts 292）；summary operations 202（attempts 209）；fetch 6；search 3；
- spent 3,555,788 微美元；held 477,771 微美元；
- run `paused=1`、`stopped=0`、source `a5340ca…`。

### 4.2 文档检查

- Markdown 相对链接/JSON 解析：0 errors（本轮脚本检查）。
- `git diff --check`：仅用户文件 `docs/GROUP-MEETING-2026-10-19.md` 的既有 EOF 空行提示；未改用户文件。
- test catalog：271 个 current path 全部不在当前树；feature registry：278/397 fixed test 文件缺失。已标历史/待重建，不当当前验收。

### 4.3 未运行项

- 未运行 pytest；P0 只做文档/JSON/链接检查。
- 未重新打开当前 run；未验证 M4 激活。
- 未做完整历史 manifest 审计；旧证据只读保留。

## 5. 验收清单

- [x] 当前 run 归档，未 resume/维护/付费；
- [x] 账本/计数/source 与 pilot/交接一致；
- [x] 三份主文档存在且互链；
- [x] 旧文档清理/标历史，历史证据未删；
- [x] P0 基线 manifest；
- [x] 用户修改未覆盖/未提交；
- [x] 用户以“继续”授权进入 P1a（2026-10-20）；P0 验收通过。

## 6. 未决问题/风险

- M4 仍安装在 maintenance-04，未激活；不要把它当当前能力。
- 旧 `test-catalog`/`feature-registry` 仍含历史字段；P2 重建/分层，不能直接当当前验收。
- P0 未做代码测试；P1a 开始后才引入新 runner/schema 测试。
- 当前 run 的 task7 仍保留原 checkpoint；P1 不使用它，不 resume。
- 旧 `HANDOFF-2026-10-20.md` 保持原路径以兼容引用，只加 historical banner；不物理移动。

## 7. 回滚

- 文档回滚：`git revert ddac4f7`（或回到 `460d4cd` 的 docs）；不回滚真实 run/账本。
- 运行状态：P0 未写 run/DB/checkpoint，无需运行回滚。
- 用户文件：保持工作树原样；不要 `git checkout -- docs/GROUP-MEETING-2026-10-19.md`。

## 8. 下一阶段入口（P1a）

- P0 已验收（用户以“继续”授权）；
- 预算授权 P1a ≤$0.4；
- 确认当前 run 继续归档；
- 开始 P1a：薄 runner + 最小 `research.db` + Scout/Atomizer/Linker + Evidence Map + Review Gate。
