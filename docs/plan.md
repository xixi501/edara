# E-DARA 演进路线图（Roadmap, v2.2）

本文档说明 E-DARA v2.2（`v2.2-closed-loop-verified`）的已落地工程边界，以及交接后推荐推进的 **v2.3 效果优化** 与 **真实下游实验闭环（RSI）** 演进主线。

---

## 1. 当前已就绪能力（v2.1 Foundation + v2.2 Novelty/Pilot/Pool）

1. **只读防线与异步高性能底座（v2.1 Phase 0–1 + v2.2 Warm Pool）**：
   - `storage/readonly.py` 强制 `?mode=ro` + `PRAGMA query_only=ON` 零写入防线，并重定向人类译文侧车缓存；
   - 写时收据校验（`verified_receipt_sha256`）、`StateProjectionCache`、`ProviderRegistry` HTTP/2 连接池、`AsyncMultiSearchClient`（四源异步并发 + arXiv 单连接锁）、`reviews.py` WAL 3 席异步并发与 `SharedCapacity`；
   - v2.2 落地 **常驻多槽温热 Docling 解析池**（`docling_child.py --worker` + `_WarmDoclingPool`，默认 3 槽并发），常规课题 Stage 2 文献解析提速 **2.5x–5.8x**。
2. **有界树引擎、角色平衡盲审与科学门禁（v2.1 Phase 2 + v2.2）**：
   - `TreePipelineEngine`（`tree-pipeline/v2`）提供 `linear_fast` / `tree_research` / `rsi_closed_loop` 三档配置、`fork`-only 检查点 DAG、4 维硬熔断、DGM/LATS 分支选择、ShinkaEvolve 2-Stage 新颖性拒绝采样与 `RuntimeService` 长程生命周期；
   - v2.2 上线 **三席角色平衡盲审（`review-panel-roles/v1` + `stage-rubrics/v11` + `ROLE_PANEL_SCHEMA_GUARD`）**，在 3 个独立模型家族间冻结分工 `novelty_advocate` / `rigor_falsifiability` / `feasibility_pilot_auditor` 与对称仲裁，将 `ClaimNov` 新颖度推升至五系统第 1（`0.6781`，`0/4` veto）；
   - v2.2 上线 **内嵌可选有界预实验门控（`PilotProbeSpec`）+ 分层确认性实验（`ExperimentTiersSpec`）+ `preflight-audit/v3` + 第三人称内联引文溯源**，将可行性与可核查引文推升至五系统第 1。
3. **32 表存储收敛、RSI `/v2` 契约与工作台（v2.1 Phase 3–4 + v2.2）**：
   - 新建 `research.db` 收敛至 **32 张物理核心表 + 36 个不可变触发器**，`LegacyReadOnlyAdapter` 零写入兼容历史库；
   - `edara.downstream-experiment-handoff/v2` & `feedback/v2` 已完整支持 Tier A/B 信任分级、8 步上游唤醒与 `execution_phase="pilot_probe"` Go/Pivot/Kill 分流；
   - 工作台收敛为 4 主路由与 4 层能力模型路由，提供 `tools/prepare_parser_resources.py` 与 `tools/quickstart_live.py` 开箱复现工具。

---

## 2. 接手后推荐演进主线

### 阶段一：v2.3 精度与时延精调（基于 v2.2 `T1–T4` 盲评实证）
1. **检索相关性守卫与巨型 PDF 保护**：在 Stage 2/3 入库链路加入主题相关性门槛（防止离题跨领域论文稀释 `context_grounding`）及单篇超长 PDF 页数/大小上限（消除 500–600s 尾延迟）；
2. **精简 `Core Decisive Test` 臂数**：将核心确认测试收紧至 **2–4 个关键对照臂**（多余变体沉入 `Optional Extended Ablations`），修复 `Lit2Test` 对庞大实验臂数的偏好惩罚；
3. **校准 `pilot_probe` 触发阈值**：在保持防偷懒红线的前提下，当方案存在算力吞吐或数据构造悬崖时更积极触发 `5–15%` 预算预实验探针（目标实测触发率 `25–50%`）。

### 阶段二：真实下游自动实验执行器全栈闭环（RSI）
- 将 `edara.downstream-experiment-handoff/v2` & `feedback/v2` 对接真实隔离代码执行沙箱容器，实现宿主只读边界签发 `metrics_manifest.json`（Tier A `Decimal` 数值锁）；
- 实测验证「有界预实验（`pilot_probe`）→ Go 解锁 Core / Pivot 修订 Method / Kill 重开 Idea → Core 触发 Extended Ablations」的完整多轮实证迭代收益；
- 在跨领域 **Benchmark-50** 上完成扩量盲评，形成可发表级系统评测结论。

---

## 3. 长期演进门禁（不可破坏）

- **架构瘦身与表预算守恒**：严禁重新引入每步 LLM `PolicyLoop`/`Offers`/`policy_audit` 控制税；新建 `research.db` 保持 `<= 32` 物理核心表与全覆盖不可变触发器。
- **不变量守恒**：始终严守历史 SQLite 记录只读兼容、全阶段跨家族独立评审与相同 `ReviewPacket` 盲审隔离、微美元账本精确可核查、三标签认识论严格分层、`outcome_unknown` 零盲重发，以及 Tier A/B 双轨信任边界。
