# 变更记录（CHANGELOG）

本文记录 E-DARA 面向使用者的稳定版本发布说明与核心公开能力。详细的提交级记录可通过 `git log` 查看。

## v2.3.0（2026-11-30 · 当前稳定闭环与封闭内测版）

- **检索相关性过滤与巨型 PDF 守卫（B1）**：新增词法重叠底线（`scout/rerank.py:filter_by_lexical_floor`）、入库前单次批量 `fast_extract` 摘要相关性评分（`policy/unified_evidence.py:arun_batch_abstract_relevance_screen`）以及检索 PDF `25MB / 55 页` 预解析守卫（`p1a/pdf_guard.py`，用户上传种子 PDF 豁免，零改动 `docling_child.py`）。
- **核心验证精简与预实验触发校准（B2 / B3）**：`audit_tiered_budget` 新增 `core_too_many_conditions`（`Core Decisive Test` 收敛至 `2–4` 个决定性对照臂），并对称校准 Stage 5b 与 `feasibility_pilot_auditor` 对可选有界 `pilot_probe` 的触发灵敏度。
- **内测多用户隔离、加密 BYOK 与部署包（B4, `--beta-auth`）**：新增线程/协程安全 `ContextVar` 凭据隔离层（`providers/credentials.py`，内测模式禁用宿主机 `os.environ` 回退）、独立 `platform_auth.db` 邀请码登录与 `Fernet` 加密密钥金库（`ui/beta_auth.py`）、`UserScopedProfileStore` 与每用户独立工作区、`PolicyWorkerManager` 并发 FIFO 排队（默认全站 `8` / 单用户 `2`）、流式 30MB + `%PDF-` 上传校验、静态资产 `Cache-Control: no-cache` 修复，以及 `deploy/` 非 `root` 容器化部署模板。
- **全站唯一 7 角色模型/密钥入口与多厂商原生兼容**：内测工作台收敛为唯一配置抽屉（`GET /api/role-config`、`POST /api/role-config/apply`），逐一显式配置全部 7 个系统角色（主笔、快速抽取与翻译、盲审 1–3、仲裁、替补席）与独立 Fernet 加密密钥，并保留单 Key 服务商快捷一键填充；新增单角色与全角色并行实时连通性测试（`POST /api/role-config/test`）；在 `providers/live.py`、`capacity.py`、`probe.py` 与 `ui/human_dossier.py` 统一支持 OpenAI `gpt-5`/`o1`/`o3`/`o4` 的 `max_completion_tokens` 协议与常见官方模型（GLM / DeepSeek / GPT-4o / Qwen / Kimi / Gemini / Claude）安全输出上限自适配。

---

## v2.2（2026-11-28 · 当前稳定闭环版）

面向稳定端到端闭环科研设计（`Idea → Method → Proposal → Experiment Plan`）与下游实验执行器对接的完整交付版：

- **有界树引擎与 32 表不可变账本（`tree-pipeline/v2`）**：`TreePipelineEngine` 提供 `linear_fast` / `tree_research` / `rsi_closed_loop` 三档配置、`fork`-only 检查点 DAG、4 维硬熔断、`RuntimeService` 长程租约恢复与 `verify-ledger --full` 只读离线核验；新建 `research.db` 收敛至 **32 张物理核心表 + 36 个不可变触发器**，`storage/readonly.py` 与 `LegacyReadOnlyAdapter` 提供零写入只读保护。
- **统一多源证据准入与常驻多槽 Docling 解析池（`unified-evidence/v1`, `P400-X9`）**：异步四源学术检索（`arxiv` / `openalex` / `crossref` / `semantic_scholar`）叠加时间截止与防泄漏边界、RCS 混合重排、`docling_child.py --worker` + `_WarmDoclingPool` 常驻 3 槽温热 PDF 解析池（`EDARA_PARSER_SLOTS` 可配）以及跨家族 `EntailmentVerifier`。
- **三席角色平衡跨家族盲审（`review-panel-roles/v1` + `stage-rubrics/v11`, `P400-X8`）**：全阶段锁定 3 席真实独立模型家族共享相同 `ReviewPacket`，绑定 SHA-256 冻结的 `novelty_advocate`、`rigor_falsifiability`、`feasibility_pilot_auditor` 角色透镜、对称 `Arbiter`、`BadScientist` 关切一致性硬闸门、`ROLE_PANEL_SCHEMA_GUARD` 枚举护栏与 `panel-resilience/v1` 确定性失败/真超时二分隔离。
- **内嵌可选预实验门控与分层确认性实验计划（`preflight-audit/v3`, `P400-X7`）**：新增 `PilotProbeSpec`（非替代性锁、`pilot_split_id` 划分隔离、`<=20%` 预算占比与定量 Go/Pivot/Kill 判据）与 `ExperimentTiersSpec`（`Core Decisive Test` + 条件触发 `Optional Extended Ablations` + 3 段 GPU-hour 账本）；`_authoring_grounding_context()` 联表注入 `paper_directory`/`citation_label` 实现第三人称内联引用溯源与幻觉 `ev-...` 硬拦截。
- **下游实验双轨可信闭环（`downstream-handoff/v2` & `feedback/v2`）**：支持宿主签章 Tier A（`metrics_manifest.json` + `Decimal` 数值锁自动 8 步唤醒）与隔离 Tier B 人工确认，新增 `execution_phase="pilot_probe"` 的 `go` / `pivot` / `kill` 分流唤醒。
- **收敛式研究工作台与开箱部署工具**：4 主路由（`reader` / `process` / `batches` / `resources`）+ 4 层模型路由 + `Human Dossier`（Pilot 卡片、Core/Extended 徽章、3 段算力账本、Epistemic Breakdown Bar 与 1:1 中译切换）；配套 `tools/prepare_parser_resources.py`、`tools/quickstart_live.py`、`tools/live_config_template.json` 与 `tests/framework/test_handover_tools.py`。

---

## 早期基础版本摘要

- **v2.1（2026-11-26 – 2026-11-27）**：完成 `TreePipelineEngine`、32 表存储收敛、只读 SQLite 防线、HTTP/2 异步传输与 `panel-resilience/v1`、3 标签认识论隔离、`/v2` 下游实验契约、4 路由工作台以及离线 VCR 故障回放门禁。
- **v1.x（2026-10 – 2026-11-22）**：完成五层模块化框架构建、`startup-contract/v2`、`stage-rubrics` 体系、KDD IdeaBench / AI Idea Bench 评测适配器与初版研究工作台。
