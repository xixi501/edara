# E-DARA 评测协议与验证说明

本目录定义 E-DARA 的离线回归测试规范、学术 Benchmark 评测协议及保留依赖清单。评测遵循一条基本边界：**工程单元测试通过 ≠ 真实科研有效；单题闭环交付 ≠ 多题统计优胜。**

---

## 1. 离线回归与工程验收

所有离线测试必须经由受控工作区运行：

```bash
python tools/test_runner.py run -- tests/framework/ -q
```

离线套件覆盖以下核心契约：
- **开题与范围审计**：`startup-contract/v2`、`minimal-scope-audit/v2` 与 `TopicContract` 边界；
- **证据与检索义务**：时间/泄漏边界筛选、文献准入、来源引用闭合与补充搜索限制；
- **多候选与设计监督**：`candidate-comparison/v2`（含 `corpus_evidence` 注入）、`idea-portfolio/v1`、`research-design/v3`、`design-repair-routing/v4`、`stage-rubrics/v9`；
- **执行账本与恢复**：`policy-selection-packet/v7`（KV 前缀排序与 `bounded-decision/v2`）、`control-cost/v1`、`outcome_unknown` 隔离、JSON 语法/字段纠错与微美元预算会计。

---

## 2. Benchmark 实证评测体系

系统通过 `edara-bench` CLI 支持两组受控评测集，所有对比均要求同一课题、同一时间与文献边界、同一成本记账方式：

### 2.1 KDD IdeaBench (`ideabench-*`)
- **输入与防泄漏隔离**：通过 `ideabench-prepare` 基于 SHA-1 校验的官方发布文件提取题目与三篇基础文献摘要，绝不将 `target_papers` 原文放入公开输入；对搜索客户端强制实施目标排查与发布时间边界。
- **对比臂**：
  - `system`：完整 E-DARA 五层闭环产出通过独立评审的 Plan/Hypothesis；
  - `direct`：同一生成模型与相同摘要输入下无闭环直接生成；
  - 外部系统导入（`ideabench-import-external`）：`evoscientist`、`ai-scientist-v2` 等。
- **量化与定性指标**：
  - 闭环交付率（`plan_delivered` / `qualified_plan`）、独立评审分项合格率与单位成本（`microusd`）；
  - `OfficialSemanticScorer`（`src/edara/framework/bench/ideabench_metrics.py`）：在隔离 CPU 环境下用 `microsoft/deberta-xlarge-mnli` 计算 BERTScore (`precision` / `recall` / `f1`)，辅以 ROUGE 与 BLEU（仅作表面文本参考，不单独证明科研新颖性）；
  - 人工盲审表模板：见 [human-review/review-sheet.csv](human-review/review-sheet.csv)，涵盖 `problem_clarity`、`gap_grounding`、`idea_novelty`、`method_feasibility`、`validation_control`、`falsifiability`、`claim_evidence`、`unknowns_honesty`、`execution_value` 维度。

### 2.2 AI Idea Bench (`aiib-*`)
- **输入准备**：`aiib-prepare` 校验每个种子 PDF 与 `case_sha256`，仅在本地隔离环境用 PDFium 核验文本一致性；
- **批次调度**：`aiib-run-batch` 按受控并发与总预算帽执行批量科研流程，并通过 `aiib-export` 生成脱敏统计导出。

---

## 3. 目录与保留清单说明

- `evaluation/feature_registry.py`、`evaluation/registry_baseline_snapshots.py`：核心契约校验与基线快照模块（对应单元测试见 `tests/framework/test_feature_registry.py` 与 `test_registry_baseline_snapshots.py`）；`evaluation/test_catalog.py` 为确定性测试清单生成模块（CLI 见 `tools/test_catalog.py`）。
- `evaluation/manifests/p24-external-skill-sources-v1.json`：**必需许可清单**，声明所借鉴外部研究方法的来源、排除范围与许可证（被 `pyproject.toml` `license-files` 与 `MANIFEST.in` 直接打包引用）。
- `evaluation/manifests/migration-origin-v1.json`：被 `evaluation/feature_registry.py` 引用的历史来源基线描述文件。
- 早期 P0–P4b 及 P333 单步验收快照 manifest 与 `evaluation/baselines/` 已于 2026-11-15 从 HEAD 清理，需要回溯时可查阅 Git 历史或 `archive/registry-*` 标签。
