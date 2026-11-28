# E-DARA 演进路线图与决策门禁（Evolution Plan, v2.2）

本文档界定 E-DARA v2.2 的当前产品边界，以及后续演进的**阶段依赖顺序、验收门禁与不可破坏的系统不变量**。具体任务项与源码坐标请参见 [`docs/TASKS.md`](TASKS.md)。

---

## 1. 当前产品边界（v2.2 稳定闭环）

- **框架已完整覆盖**：开题契约（Stage 0）→ 异步多源文献检索、常驻 3 槽 Docling 解析与跨家族蕴含准入（Stage 1–2）→ 对抗构思与成对锦标赛（Stage 3）→ 方法、提案与分层实验计划生成（Stage 4–5b，含可选 `PilotProbeSpec`、`ExperimentTiersSpec`、`preflight-audit/v3` 与内联引文溯源）→ 三席角色平衡跨家族盲审与 4 级归因返修 → 32 表不可变账本校验与 `downstream-handoff/v2` 契约导出。
- **下游解耦边界**：本框架默认止步于经过独立评审的 `ExperimentPlan` 交付物与 `/v2` 交接协议，不内置任意用户代码的 GPU 训练执行环境；外部实验执行器通过 `edara-policy downstream-export` / `downstream-feedback` 以双轨信任机制闭环接入。

---

## 2. 演进依赖顺序与验收门禁（Decision Gates）

```mermaid
flowchart LR
    P0["当前稳定基线<br/>E-DARA v2.2 闭环"] --> P1["阶段 1：检索聚焦与实验计划精炼<br/>(相关性过滤 · 巨型 PDF 保护 · 2-4 臂 Core · Pilot 灵敏度)"]
    P1 --> P2["阶段 2：下游沙箱执行器接入<br/>(消费 handoff/v2 · 宿主签章 Tier A · Pilot Go/Pivot/Kill)"]
    P2 --> P3["阶段 3：多轮实证 RSI 与扩量验证<br/>(跨领域基准 · 多轮实证迭代收益量化)"]
```

| 阶段 | 前置依赖 | 核心验收门禁（Decision Gates） |
| :--- | :--- | :--- |
| **阶段 1：检索与实验计划精炼** | v2.2 稳定闭环 | 1) 离线全量测试全绿且零 `anyOf`/schema 回归；<br/>2) 实弹闭环维持高交付率与 `0 outcome_unknown`；<br/>3) 常规课题解析无巨型 PDF 阻塞、Core 对照臂聚焦且 `pilot_probe` 在存在明显算力/数据悬崖时达到合理触发率且零滥用。 |
| **阶段 2：下游沙箱执行器接入** | 阶段 1（或与阶段 1 并行联调契约） | 1) 外部容器在禁外网、无 API Key、只读输入挂载条件下执行 `handoff/v2`；<br/>2) 宿主只读边界产出合法 `metrics_manifest.json` 并通过 `domain/numeric_lock.py` Tier A 校验；<br/>3) 实跑验证 `pilot_probe` 的 `go`（不提前置主假设为已验证）/ `pivot` / `kill` 8 步自动分叉唤醒与 `pilot_split_id` 防泄漏继承。 |
| **阶段 3：多轮实证 RSI 与扩量验证** | 阶段 2 实跑闭环通畅 | 1) 完成跨领域公开课题扩量盲评；<br/>2) 所有历史对照库经由只读防线零写入读取；<br/>3) 产出可复现的多轮实证迭代成本、收敛率与科学质量对照证据。 |

---

## 3. 长期系统不变量（演进不可破坏）

任何后续演进必须持续满足以下约束（详见 [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) 与 [`AGENTS.md`](../AGENTS.md)）：

- **确定性编排与表预算守恒**：保持确定性树引擎（`TreePipelineEngine`）编排，不引入高开销的每步 LLM 菜单控制循环；新建 `research.db` 保持 `<= 32` 张物理核心表及全覆盖不可变触发器。
- **独立评审与认识论守恒**：全阶段维持 `require_cross_family=True` 与完全一致的盲审 `ReviewPacket`；严守三标签认识论分层、`outcome_disposition` 一等阴性通道与 `dataset_split_id` 防泄漏。
- **财务、只读与双轨信任守恒**：微美元预占账本精确可核验，`outcome_unknown` 冻结绝不盲重发；历史与只读工作区保持零写入保护；下游反馈严守 Tier A 宿主签章与 Tier B 隔离确认边界。
