# E-DARA 里程碑与任务清单（Tasks & Milestones）

## 已完成核心里程碑

- [x] **五层闭环协议初建（2026-11-12 – 2026-11-22）**：完成 `startup-contract/v2`、`minimal-scope-audit/v2`、`candidate-comparison/v2`、`stage-rubrics/v9..v10`、`design-preservation/v1`、`decomposed-pairwise-eval/v1` 与初期工作台/下游 `/v1` 契约原型。
- [x] **v2.1 Phase 0 — 只读防线与基线夹具**：落地 `storage/readonly.py`（`open_readonly_sqlite` `?mode=ro` + `PRAGMA query_only=ON` + `Database` 只读守卫）、自包含合成 Golden 测试夹具，以及 `ui/human_dossier.py` 只读安全译文缓存重定向。
- [x] **v2.1 Phase 1 — 热路径 CPU 止血与异步并发底座**：落地写时一次性收据校验（`verified_receipt_sha256`）根除 $O(N^2)$ 全历史回放、`StateProjectionCache` 取代全局 `deepcopy`、`DoclingParser.parse` Cache-First、`ProviderRegistry` HTTP/2 连接池、`AsyncMultiSearchClient` + 自适应 arXiv 查询、`reviews.py` WAL 三段式 3 席异步并发与 `SharedCapacity`（`AsyncAccountLimiter`）。
- [x] **v2.1 Phase 2 — Schema 压平、`TreePipelineEngine`、控制税清理与科学门禁**：
  - 压平核心 Pydantic Schema，精简 `execution/correction.py`（至多 1 次有界修复）与 `providers/resilience.py`（`EndpointCircuitBreaker`），整块删除 `PolicyLoop` / `Offers` / `policy_audit` 与 7 个冗余恢复模块；
  - 落地 **`TreePipelineEngine`**（`tree-pipeline/v2`，支持 `linear_fast` / `tree_research` / `rsi_closed_loop` 三档配置、`fork`-only SQLite 检查点 DAG、4 维硬熔断、DGM/LATS、ShinkaEvolve 2-Stage 新颖性拒绝采样、`<=16KB` `WorldStateSummary`、Stage 0–2 内容寻址复用），完整集成 `reopening.py` / `repair_routing.py` / `RuntimeService` 长程租约（30s 心跳、`draining_backtrack`、`waiting_*` 租约释放、`reconcile()`、`superseded_by_upstream`）；
  - 落地 Stage 0–6 硬门禁：`unified-evidence/v1`、RCS 混合重排、跨家族 `EntailmentVerifier`、`ContraCrow` + 并发发散 Ideation + `Proximity` + 随机翻转 Pairwise Elo + `Evolution`、`preflight-audit/v2`、`domain/epistemic.py` 三标签硬隔离、`degraded_after_exhaustion` 三态修复、`outcome_disposition` 一等阴性通道、全阶段 `require_cross_family=True` 与 `dataset_split_id` 家族防泄漏。
- [x] **v2.1 Phase 3 — 32 表存储收敛、RSI `/v2` 契约与 `LegacyReadOnlyAdapter`**：
  - 新建 `research.db` 严格收敛至 **32 张物理核心表**（含 **36 个不可变触发器**），彻底迁移直查旧表 SQL 并退役 `p1b..p4b/flow/`；
  - 上线 `edara.downstream-experiment-handoff/v2` 与 `edara.downstream-result-feedback/v2`（Tier A 宿主签章 `metrics_manifest.json` + `Decimal` 数值锁 vs Tier B 隔离确认 + 8 步唤醒）；
  - 上线 `LegacyReadOnlyAdapter` 零写入兼容 `core_v2`、`r1_policy_v1`（含 `v21..v25`）与 `legacy_p3` 历史库。
- [x] **v2.1 Phase 4 — 工作台收敛、4 层能力路由与闭集治理**：
  - `ui/profiles.py` 收敛为 `fast_extract` / `author_reasoning` / `review_panel` / `arbiter` 4 层路由（保留 `resolve_legacy_roles()`），`reader_and_quickstart.py` 对接 `TreePipelineEngine`（支持 `execution_profile`）；
  - 工作台收敛为 `reader` / `process` / `batches` / `resources` 4 主路由，落地 **Branch Lineage Graph**、**Epistemic Breakdown Bar**、`POST /api/runs/{run_id}/reopen-triggers/{trigger_id}/confirm`、闭集 13 篇文档与 Feature Registry 对齐，以及 `pyproject.toml`/`tools/` 卫生清理。

- [x] **v2.1 Stage 0 — 实弹稳定性接线、预算重标定与 Level 1 VCR 回放（`D0.1`–`D0.6`）**：
  - `build_tree_engine(mode="live")` 全链路注入 `model_config` / `parser_config` / `AdmissionRunner` / 独立跨家族 `verifier_client`，贯通 Stage 2 广度准入与 Stage 3 `arun_targeted_novelty_search`（含 `len(selected) >= 1` 线程安全修复与 `score_metrics["novelty_verified"]` 落库）、`unified_evidence.py` 致命预检直抛与 `design_oversight.py:novelty_search_count` 32 表迁移；
  - 统一 `DEFAULT_SEARCH_SOURCES`（含 `semantic_scholar`）、`MultiSearchClient.clone()` 共享 arXiv `>= 3.0s` 单连接锁、Polite Pool `mailto`、单条解析隔离、`arXiv:` 级联与 `gzip`/OA 落地页下载；
  - 上线 `acomplete_validated` + `ExperimentPlan.coherent()` 全量聚合 + `sanitize_wire_schema` GCD 消毒 + `finish_reason == "length"` 有界单次重试，锁定全阶段 `LEGACY_POLICY`（3 席 + `arbiter`）、`panel-resilience/v1` 确定性失败 vs `unknown` 二分隔离与 `BadScientist` 一致性硬闸门；
  - 重标定 `linear_fast` 硬顶至 `64 + 6 = 70`（典型 `28–36` 次），新增 `tests/framework/test_stage0_vcr_replay.py` 覆盖全 ①–⑤ 场景并通过闭集文档与 Feature Registry 校验。

---

## 当前推进待办

- [ ] **§7.3 全量验收门禁与 6 项红队可证伪探针**：完成端到端性能、跨阶段 0 重复检索回溯、Ping-Pong 熔断与 `superseded_by_upstream` 解死锁、Tier A/B 防作弊与防泄漏、长程崩溃租约恢复及 `v21..v25` 只读零变更实证并收口提交。
- [ ] **跨 10 领域 `Benchmark-50` 多宿主评测**：在 `Direct`、`AI-Scientist-v2`、`EvoScientist` 与原生 `E-DARA` (`tree-pipeline/v2`) 上完成分波次对照与三评委交叉盲评。
- [ ] **上下游自动化代码实验沙箱实跑验证**：将 `downstream-handoff/v2` & `feedback/v2` 对接真实隔离实验执行器，开展多轮实证迭代评测。
