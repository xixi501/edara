# E-DARA-autoresearch

当前开发包括 P24-X13 Jev 原生段落选择和 P24-X14 采集前分析准入。Jev 使用显式 `JEV` 变量和 Decisions 协议，只辅助固定来源的相关性评分；科学 Gate 仍由原研究流程负责。新增配置使用一个 campaign 累计研究与 Subject 费用。验收状态见 Feature Registry；离线通过、真实对照和研究闭环分别报告，长期路线见 [后续演进计划](docs/plan.md)。

E-DARA 是可回溯的科研 Agent。当前 P24-X10 优先稳定原始 topic、检索、技术原子、证据关系、Proposal、实验设计与联合评审。实验和论文不作为第一阶段工程验收的必要条件。工程验收后再评价 Skill 方法，并开展小规模 API 课题或无需实验的调研课题。

Policy 选择科研动作和材料；Kernel 统一校验、执行和记录；Coordinator 绑定参数并处理结果。检索、解析、原子提取、证据关系、假设、方法和实验设计仍是细粒度 Skill。假设、方法、实验设计与分析计划接受一次联合评审，问题返回 Policy 选择局部修订、补证、收窄或停止。

来源和证据关系通过有效性检查后，可以带明确的开放问题进入 Proposal。联合评审判断这些证据是否足以支撑拟议实验。缺少数据、复算失败或程序执行成功不能直接成为科学完成；有效的正面、负面和不确定结果均可进入论文。

新 run 的论文发现支持 arXiv、OpenAlex、Crossref 和 Semantic Scholar。来源各自限速、缓存和记录失败；补充检索可以从任何证据缺口触发。标题、摘要或 DOI 只能作为 triage/identity 线索，只有经过全文、技术原子和证据关系复核的补充论文才能支撑设计结论。限流或全文失败会保留为可审计缺口，不会被解释成没有相关论文。

新 runtime 不支持旧实验导入、训练实验或跨源码续跑；历史 run 使用原冻结 runtime 审计。唯一权威 StateStore 保留内容存储、追加事件、历史版本和检查点；独立科学与上下文镜像已移除。记忆使用可重建增量索引，请求冻结上下文并按角色窗口计算输入预算。超限时 Policy 可选择受审摘要、任务拆分、续批或完整紧凑重生成；保留原始研究目标，设计仍须整体联合评审。验收状态以 [Feature Registry](evaluation/manifests/feature-registry-v1.json) 的 P24-X10、P24-X11 及实际运行证据为准，离线工程通过不代表真实科研完成。

## 安装

需要 Python 3.10 或以上，分发名为 `e-dara-autoresearch`，Python 包名为 `edara`。

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e . -r requirements-dev.txt
.venv/Scripts/python tools/test_runner.py run -- tests -q
```

基础安装不包含模型和 PDF 解析资源；可选依赖为 `agent-memory` 和 `pdf`。Windows 的运行、环境、模型和缓存放在 D 盘仓库外。分析使用预先准备并按 digest 冻结的 Docker 镜像，运行时断网且不安装依赖。论文 PDF 使用配置中明确指定的 Tectonic。

## 运行

将 [API 研究配置模板](configs/exploratory-experiment.json) 放到仓库外，填写资源位置、研究模型与被测模型端口、已核实费率、预算、分析镜像和论文编译器。模板缺少本机资源与计费授权，不能直接用于付费运行。

```powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run>
edara-agent research status --run-dir <run>
edara-agent research resume --run-dir <run>
edara-agent research export --run-dir <run> --output <export.json> --paper-output <paper-dir>
```

topic 中的 URL 和 `--reference URL` 是未核验线索，经过来源获取和独立核查后才可成为证据。恢复只能使用创建 run 时的源码、配置、模型和 Skill 契约；已完成的调用复用保存响应，发送结果不明的被测请求不自动重发。

## 文档

- [架构与制品契约](docs/ARCHITECTURE.md)
- [配置、操作、恢复与审计](docs/OPERATIONS.md)
- [实施范围与后续路线](docs/plan.md)
- [评价与验收边界](evaluation/README.md)
- [贡献流程](CONTRIBUTING.md)

迁移来源与历史验收保存在 `evaluation/manifests`，不作为当前源码已经完成科研流程的证明。许可证为 MIT，第三方来源见 `THIRD_PARTY_NOTICES`。
