# E-DARA 评测协议与验证体系（Evaluation & Verification）

本目录维护 E-DARA 的离线工程验收模块、学术基准评测规范与外部来源许可清单。所有评测严格遵循一条基本原则：**工程测试通过 ≠ 科研设计优胜；提案审查合格 ≠ 实验结果已获经验验证。**

---

## 1. 离线工程回归测试

所有离线单元、契约回放与浏览器 UI 自动化测试均通过受控入口在隔离临时目录内运行（零真实外网请求、零 API 费用）：

```bash
python tools/test_runner.py run -- tests/framework/ -q
```

核心覆盖面包括：
- **开题与证据边界**：`startup-contract/v2`、`minimal-scope-audit/v2`、发布截止时间与目标论文防泄漏过滤；
- **构思对比与评审门禁**：`candidate-comparison/v2`（含 `corpus_evidence`）、`stage-rubrics/v9` & `v10`、`preflight_audit`、`design-preservation/v1` 与 `design-repair-routing/v4`；
- **账本、恢复与工作台**：微美元预占核算、`outcome_unknown` 隔离、SQLite 指纹缓存失效一致性、一键启动向导、Reader View 原文溯源与下游实验联调契约。

---

## 2. 学术 Benchmark 与去偏成对盲评协议

系统通过 `edara-bench` CLI 与 `src/edara/framework/bench/` 提供标准化的跨系统对照评测支持，严格对齐题目输入、时间截止边界与成本计量：

### 2.1 分解式位置去偏成对盲评（`decomposed-pairwise-eval/v1`）
- 模块：`src/edara/framework/bench/decomposed_eval.py`
- 机制：对同一课题下的两份匿名候选方案执行 **Forward (`A vs B`) + Reverse (`B vs A`)** 双向位置翻转盲评，围绕 `grounding`、`hypothesis_specificity`、`minimality_feasibility`、`decisive_metric`、`falsifiability` 五个正交维度打分折叠，消除评委模型的位置偏好与长度偏见，并自动检测未背书的虚假流程包装词（如无据宣称 `pre-registered` / `already validated`）。

### 2.2 KDD IdeaBench (`ideabench-*`)
- **防泄漏准备**：`ideabench-prepare` 基于官方发布数据的校验哈希提取公开题目与种子文献摘要，严格剔除目标论文；
- **多臂对照**：支持完整闭环 `system`、同模型单轮直出 `direct` 及外部科研 Agent（`evoscientist`、`ai-scientist-v2` 等，`ideabench-import-external`）同场评测；
- **多维指标**：记录闭环合格交付率、微美元成本、`OfficialSemanticScorer`（`microsoft/deberta-xlarge-mnli` BERTScore / ROUGE / BLEU 参考指标）以及结构化人工盲审表（[human-review/review-sheet.csv](human-review/review-sheet.csv)）。

### 2.3 AI Idea Bench (`aiib-*`)
- 通过 `aiib-prepare`、`aiib-run-batch` 与 `aiib-export` 执行种子文献 SHA-256 核验、总预算帽受控并发批跑与脱敏台账导出。

---

## 3. 目录资产与保留清单说明

- `evaluation/feature_registry.py`、`evaluation/registry_baseline_snapshots.py`、`evaluation/test_catalog.py`：功能契约注册表、基线快照核验与测试目录生成工具（对应测试见 `tests/framework/test_feature_registry.py` 等）。
- `evaluation/manifests/p24-external-skill-sources-v1.json`：**打包必需许可清单**，记录外部方法参考来源与许可证边界（被 `pyproject.toml` 与 `MANIFEST.in` 直接引用，请勿删除）。
- `evaluation/manifests/migration-origin-v1.json`：供功能注册表核验历史基线来源的元数据清单。
