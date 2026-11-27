# E-DARA 演进路线图（Roadmap, v2.1）

本文档说明 E-DARA v2.1（Phases 0–4 重构完成后）的已落地工程边界，以及正在推进的 §7.3 实证验证与长期演进重点。

---

## 1. 当前已就绪能力（v2.1 Foundation, Phases 0–4）

1. **只读防线与异步高性能底座（Phase 0–1）**：
   - `storage/readonly.py` 强制 `?mode=ro` + `PRAGMA query_only=ON` 零写入防线，并重定向人类译文侧车缓存；
   - `OperationService` 写时收据校验（`verified_receipt_sha256`）根除 $O(N^2)$ 历史回放，`StateProjectionCache` 取代全局失效 `deepcopy`，`DoclingParser` 实现 Cache-First 解析，`ProviderRegistry` 启用 HTTP/2 连接池，`AsyncMultiSearchClient` 实现四源异步并发与自适应 arXiv 短查询，`reviews.py` 落地 3 席 WAL 三段式异步并发，`SharedCapacity` 接入 `AsyncAccountLimiter`。
2. **有界树引擎与科学/认识论门禁（Phase 2）**：
   - 永久删除 `PolicyLoop` / `Offers` / `policy_audit` 与 7 个冗余恢复模块，压平核心 Pydantic Schema；
   - 落地 `TreePipelineEngine`（`tree-pipeline/v2`）与三档执行配置（`linear_fast` / `tree_research` / `rsi_closed_loop`）、`fork`-only 检查点 DAG、4 维硬熔断、DGM/LATS 选择、ShinkaEvolve 2-Stage 新颖性拒绝采样（带 `plan_protocol` 数值/资源豁免）、`<=16KB` `WorldStateSummary`、Stage 0–2 内容寻址复用，以及完整 `RuntimeService` 长程生命周期（30s 心跳、`draining_backtrack`、`waiting_*` 租约释放、`reconcile()`、`superseded_by_upstream`）；
   - 落地 Stage 0–6 科学门禁：`unified-evidence/v1`、RCS 重排、跨家族 `EntailmentVerifier`、`ContraCrow` + 并发发散构思 + `Proximity` + 随机翻转 Pairwise Elo + `Evolution`、`preflight-audit/v2`、`domain/epistemic.py` 三标签硬隔离、`outcome_disposition` 一等阴性通道、`degraded_after_exhaustion` 显式三态、全阶段 `require_cross_family=True` 与 `dataset_split_id` 家族防泄漏。
3. **32 表存储收敛、RSI `/v2` 契约与历史只读兼容（Phase 3）**：
   - 新建 `research.db` 收敛至 **32 张物理核心表** 并受 **36 个不可变触发器** 保护，彻底迁移直查旧表 SQL；
   - 上线 `edara.downstream-experiment-handoff/v2` 与 `edara.downstream-result-feedback/v2`（Tier A 宿主签章 `metrics_manifest.json` + `Decimal` 数值锁 vs Tier B 隔离确认 + 8 步自动唤醒）；
   - 上线 `LegacyReadOnlyAdapter` 零写入兼容 `core_v2`、`r1_policy_v1`（含 `v21..v25`）与 `legacy_p3` 历史库。
4. **工作台收敛与 4 层路由（Phase 4）**：
   - `ui/profiles.py` 收敛为 4 层能力路由（`fast_extract` / `author_reasoning` / `review_panel` / `arbiter` + `resolve_legacy_roles()`），工作台收敛为 `reader` / `process` / `batches` / `resources` 四大主路由，落地 **Branch Lineage Graph**、**Epistemic Breakdown Bar** 与 `/v2` 触发器人工确认闭环，并对齐 `docs/docset.json` 闭集 13 篇文档与 Feature Registry。
5. **横向开源生态**：
   - [`edara-external-eval`](https://github.com/xixi501/edara-external-eval) 提供零侵入 `govern_proposal()` / `edara-mvp govern` 外部治理中间件。

---

## 2. 当前活跃推进主线

### 阶段一：§7.3 全量回归、Stage 0 实弹稳定性 VCR 门禁与收口验证（进行中）
- 完成全部非浏览器与 Playwright 浏览器测试套件、Stage 0 `D0.1`–`D0.6` Level 1 `httpx.MockTransport` VCR 故障载荷回放门禁（`tests/framework/test_stage0_vcr_replay.py`），以及 6 项 §7.3 红队可证伪探针实证（并发投影耗时、锁定 `LEGACY_POLICY` + Stage 3 定向查新下的 `linear_fast` `28–36` 典型调用区间与 `64 + 6 = 70` 硬顶（历史 `24–29` / `44–48` 为早期 `PLAN_POLICY` 极简基线）、跨阶段回溯 0 重复检索、Ping-Pong 熔断与 `superseded_by_upstream` 解死锁、Tier A/B 防作弊与防泄漏、崩盘租约恢复及 `v21..v25` 历史库只读零字节变更）。

### 阶段二：跨领域多宿主 `Benchmark-50` 与真实 RSI 全栈闭环实证
- 在跨 10 大学科 **Benchmark-50**（`Lit2Test` + `AlphaIdeaBench`）与 `KDD IdeaBench` 上对比 `Direct`、`AI-Scientist-v2`、`EvoScientist` 与原生 `E-DARA` (`tree-pipeline/v2`)，执行三独立裁判双向去偏盲评；
- 将 `edara.downstream-experiment-handoff/v2` & `feedback/v2` 对接真实自动化代码实验沙箱容器，量化评估 Tier A 实证反馈驱动 `TreePipelineEngine` 定向分叉修正相比盲目重跑的收敛效率增益。

---

## 3. 长期演进门禁

- **架构瘦身与表预算守恒**：严禁重新引入每步 LLM `PolicyLoop`/`Offers`/`policy_audit` 控制税，新建 `research.db` 保持 `<= 32` 物理核心表与全覆盖不可变触发器。
- **不变量守恒**：始终严守历史 SQLite 记录只读兼容、全阶段跨家族独立评审隔离、微美元账本精确可核查、三标签认识论严格分层，以及 Tier A/B 双轨信任边界。
