# 历史文档与证据索引

> 本目录/索引只用于解释历史版本，**不构成当前能力或当前验收**。当前权威文档见 [plan](../plan.md)、[CONTEXT](../CONTEXT.md)、[TASKS](../TASKS.md)、[ARCHITECTURE](../ARCHITECTURE.md)、[OPERATIONS](../OPERATIONS.md)。

## 1. 历史文档

| 文档 | 时间/版本 | 状态 | 说明 |
|---|---|---|---|
| [HANDOFF-2026-10-20](../HANDOFF-2026-10-20.md) | 2026-10-20 | historical | P0 前交接快照；仍保留原路径以兼容引用，内容不改写 |
| [HANDOFF-2026-10-18](HANDOFF-2026-10-18.md) | 2026-10-18 | historical | 更早交接；其中“未启动真实运行”等已过时 |
| [HANDOFF-plan333](HANDOFF-plan333.md) | P333 迁移期 | historical | 迁移初期本机交接；已被 phase0+ 取代 |
| [HANDOFF-plan333-round2](HANDOFF-plan333-round2.md) | P333 迁移期 | historical | 第二轮迁移交接；已被 phase0+ 取代 |
| 旧 `plan.md` / `ARCHITECTURE.md` / `OPERATIONS.md` | Git `460d4cd` 及更早 | historical | 当前文件已重写；旧版本用 `git show <commit>:docs/...` 查看 |
| `plan222.md` | P222 冻结规范 | frozen | Rubrics v1 历史来源，不承担当前路线 |
| [legacy-science-repository](legacy-science-repository.md) | 旧 ScienceRepository | soft_archived | Git tag `archive/pre-legacy-retirement-20261020`；文件仍在，未删除 |

## 2. 历史证据

| 证据 | 状态 | 能证明什么 |
|---|---|---|
| `evaluation/manifests/p333-stage6-live-pilot-v1.json` | historical | 真实 pilot 的停点、费用、失败、计数；绑定原源码 |
| `evaluation/manifests/p333-materials-validation-v1.json` | historical | M3/M4 维护与同 operation 恢复证据 |
| `evaluation/manifests/p333-completed-review-feedback-v1.json` | historical | M4 漏 mapping/当前失败反馈证据 |
| `evaluation/manifests/p333-stage8-engineering-v1.json` | historical | 阶段 8 收敛工程证据 |
| 其他 `p24-*`、`p222-*`、`p333-*` | historical | 各阶段历史验收；不累计成当前源码验收 |
| `evaluation/manifests/test-catalog-v1.json` | historical/stale | 271 个 current path 已不在当前树；只作历史索引 |
| `evaluation/manifests/feature-registry-v1.json` | historical/stale | 168 个旧 feature；当前能力改由 `evaluation/manifests/current-capabilities-v1.json` 记录 |

## 3. 使用规则

- 历史结果只证明其绑定源码/配置/材料；不能证明当前开发树或新架构。
- 不修改历史 manifest、真实 run、响应、费用、失败、Review；需要新结论就写新 manifest。
- 旧 run 仍用自身冻结包/解释器只读查看；不要用当前开发树 resume。
- 旧测试通过数、旧 feature accepted 数不能当当前验收。
- 需要引用旧文档时，优先给 Git commit + 路径，不复制大段内容到当前文档。

## 4. 当前文档与历史分层

```text
当前权威：plan / CONTEXT / TASKS / ARCHITECTURE / OPERATIONS / README / evaluation/README
阶段交接：docs/handoffs/phaseN.md（每阶段快照）
历史：本索引 + 旧 handoff + 旧 Git 版本 + 旧 manifest
```

历史目录不追求"最新"，只保证可追溯、可解释、不被误当当前能力。
