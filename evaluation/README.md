# E-DARA 评测协议与验证体系（Evaluation & Verification）

本目录维护 E-DARA 的离线工程验收模块、学术基准评测规范与外部来源许可清单。所有评测严格遵循一条基本原则：**工程测试通过 ≠ 科研设计优胜；提案审查合格 ≠ 实验结果已获经验验证。**

---

## 1. 离线工程回归测试

所有离线单元、契约回放与浏览器 UI 自动化测试均通过受控入口在隔离临时目录内运行（零真实外网请求、零 API 费用）：

```bash
python tools/test_runner.py run -- tests/framework/ -q
```

核心覆盖面包括：
- **开题、证据与语义蕴含边界**：`startup-contract/v2`、`minimal-scope-audit/v2`、`unified-evidence/v1`（`src/edara/framework/policy/unified_evidence.py`，阶段 0–2 广度检索 + RCS 混合重排 + 并发入库 + 内容寻址 `evidence_bundle_sha256` 复用）、发布截止时间与目标论文防泄漏过滤，以及跨家族 `EntailmentVerifier`（`src/edara/framework/p1a/entailment.py`）对逐字引文的语义蕴含核验；
- **构思演化、预检与认识论门禁**：
  - `research/ideation.py` 中的 **`ContraCrow`** 矛盾抽取、并发发散式构思、**`Proximity`** 语义去重（`DEFAULT_PROXIMITY_THRESHOLD = 0.82`）、随机位置翻转 **Pairwise Elo** 锦标赛与 **`Evolution`** 精炼；
  - `research/preflight.py` 的确定性 **`preflight-audit/v2`** 阻断门禁、`research/design_oversight.py` 的三态 `novelty_grounding_status`（`VERIFIED_NOVEL` / `UNVERIFIED_EXHAUSTION` / `DUPLICATE_FOUND`）与 `design-repair-routing/v4`；
  - `domain/epistemic.py` 三段式认识论标签硬隔离（`[OBSERVED_DATA]` / `[CITED_LITERATURE]` / `[INTERPRETATION]`，在 `idea..experiment_plan` 及重开草案中硬禁 `[OBSERVED_DATA]`）、`research/policy.py` 全阶段强制 `require_cross_family=True` 独立盲审与 `research/reviews.py` Substance-before-Style Gate；
  - 一等阴性/失败结果通道 `outcome_disposition`（`experiments/models.py` / `experiments/science.py`）与家族级 `experiment_inventory` + `dataset_split_id` 确认性防泄漏校验；
- **执行引擎、账本、Stage 0 VCR 与只读兼容**：`TreePipelineEngine`（`policy/tree_engine.py`，`tree-pipeline/v2`，锁定 `LEGACY_POLICY` 全阶段 3 席跨家族盲审 + `arbiter`、`linear_fast` 典型 `28–36` 次调用与 `64 + 6 = 70` 硬顶 / `tree_research` / `rsi_closed_loop` 三档配置与四维硬熔断）、微美元写时收据核验、`panel-resilience/v1` 确定性失败 vs `status="unknown"` 二分隔离、`BadScientist` 关切-结论一致性硬闸门、32 表 `novelty_search_count` 与 `novelty_verified` 核验、SQLite 指纹缓存一致性、4 层模型能力路由与工作台端到端契约、Level 1 `httpx.MockTransport` 离线 VCR 回放套件（`tests/framework/test_stage0_vcr_replay.py`，覆盖未打补丁 `build_tree_engine(mode="live")` 全流程及 ①–⑤ 故障载荷场景）、`edara.downstream-experiment-handoff/v2` & `edara.downstream-result-feedback/v2`（Tier A 宿主签章 `metrics_manifest.json` + `Decimal` 数值锁 vs. Tier B 隔离通道），以及 `LegacyReadOnlyAdapter`（`storage/legacy_ro_adapter.py` + `storage/readonly.py` `?mode=ro` + `PRAGMA query_only=ON`，对 `core_v2` / `r1_policy_v1` / `legacy_p3` 历史库零写入兼容）。

---

## 2. 学术 Benchmark、科学质量门禁与去偏成对盲评协议

系统通过 `edara-bench` CLI 与 `src/edara/framework/bench/` 提供标准化的跨系统对照评测支持，严格对齐题目输入、时间截止边界、科学认识论护栏与成本计量：

### 2.1 分解式位置去偏成对盲评（`decomposed-pairwise-eval/v1`）
- 模块：`src/edara/framework/bench/decomposed_eval.py`
- 机制：对同一课题下的两份匿名候选方案执行 **Forward (`A vs B`) + Reverse (`B vs A`)** 双向位置翻转盲评，围绕 `grounding`、`hypothesis_specificity`、`minimality_feasibility`、`decisive_metric`、`falsifiability` 五个正交维度打分折叠，消除评委模型的位置偏好与长度偏见，并自动检测未背书的虚假流程包装词（如无据宣称 `pre-registered` / `already validated`）。

### 2.2 科学质量与认识论门禁对齐（v2.1）
- **跨家族与防泄漏**：学术评测臂与系统主链路共享 `require_cross_family=True`、`domain/epistemic.py` 三标签认识论分离、`novelty_grounding_status` 三态判定、`outcome_disposition` 阴性结果保留及 `dataset_split_id` 家族谱系防泄漏约束；
- **可回溯分支与基线可比性**：`TreePipelineEngine` 产出的分支谱系、被证伪分支的 `failed_branch_constraints` 与最终收敛候选均保留不可变账本轨迹；历史基线工作区必须通过 `LegacyReadOnlyAdapter` 只读读取，确保基线对照与评测过程中历史数据库字节零改动。

### 2.3 KDD IdeaBench (`ideabench-*`)
- **防泄漏准备**：`ideabench-prepare` 基于官方发布数据的校验哈希提取公开题目与种子文献摘要，严格剔除目标论文；
- **多臂对照**：支持完整闭环 `system`、同模型单轮直出 `direct` 及外部科研 Agent（`evoscientist`、`ai-scientist-v2` 等，`ideabench-import-external`）同场评测；
- **多维指标**：记录闭环合格交付率、微美元成本、`OfficialSemanticScorer`（`microsoft/deberta-xlarge-mnli` BERTScore / ROUGE / BLEU 参考指标）以及结构化人工盲审表（[human-review/review-sheet.csv](human-review/review-sheet.csv)）。

### 2.4 AI Idea Bench (`aiib-*`)
- 通过 `aiib-prepare`、`aiib-run-batch` 与 `aiib-export` 执行种子文献 SHA-256 核验、总预算帽受控并发批跑与脱敏台账导出。

---

## 3. 目录资产、Feature Registry 与安全卫生清单

- `evaluation/feature_registry.py`、`evaluation/registry_baseline_snapshots.py`、`evaluation/test_catalog.py`：功能契约注册表校验器、基线快照核验与测试目录生成工具（对应测试见 `tests/framework/test_feature_registry.py` 与 `tests/framework/test_registry_baseline_snapshots.py`）。
- `evaluation/manifests/feature-registry-v1.json`：v2.1 精简功能契约注册表（`edara.feature-registry/v1`，覆盖已退役契约 `P333-X901`..`P333-X903` 与 v2.1 主线特性 `P400-X1`..`P400-X6`）。校验命令（要求退出码为 `0`）：
  ```bash
  python tools/feature_registry.py validate --repo .
  ```
- `evaluation/manifests/p24-external-skill-sources-v1.json`：**打包必需许可清单**，记录外部方法参考来源与许可证边界（被 `pyproject.toml` 与 `MANIFEST.in` 直接引用，请勿删除）。
- `evaluation/manifests/migration-origin-v1.json`：供功能注册表核验历史基线来源的元数据清单。
- **仓内卫生约束**：`evaluation/` 及受检文档/源码严禁泄露真实 API 密钥、机器绝对路径或临时数据库/日志产物；`docs/docset.json` 闭集（13 篇受管文档）与 `feature-registry-v1.json` 均由 `tests/framework/test_feature_registry.py` 自动守卫。
