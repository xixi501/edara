# E-DARA-autoresearch

E-DARA 是可回溯的科研 Agent，从原始 topic 进入文献、技术原子、证据关系、Proposal、实验设计、API 采集、分析和独立结果评审。Policy 选择动作与材料，Kernel 检查权限、预算及契约，Coordinator 绑定输入并处理结果。

系统保留三个研究角色。Jev 通过 OpenRouter Decisions 辅助固定来源的段落相关性评分；科学接受、完成状态和预算仍由原研究流程及代码控制。原始材料、未选段落、响应和失败记录继续保留，StateStore 是唯一权威，检索索引可以重建。

来源不足时可以带着明确的开放问题进入设计评审；支持、反证、条件和限制都须保留。采集前检查分析参考实现的支持能力；主分析与独立复算隔离，结果接受独立 Review。正面、阴性和不确定结果均可推进研究，论文不是强制终点。代码存在、离线通过、真实流程完成和科学有效性分别报告。

P24-X26/X27 正在补齐通用研究反馈、版本化 Proposal 草稿、共享预算依据与 Jev 检查点旁路评价。系统规则不绑定某个 topic；实验内容由研究流程提出并审查。当前实施边界与尚待真实验证的工作见 [总计划](docs/plan.md#p24-x26通用研究反馈闭环)。

## 恢复

普通 resume 要求原冻结源码。稳定检查点包括解析、原子评审、陈述提取完成、关系图构建完成、证据就绪、设计就绪和数据采集完成。证据中间点只表示处理结果已保存。修复后先检查影响范围，再从最近兼容点建立独立执行分支；阶段内部允许重做，原运行不改写，费用继续累计，检查点 restore 本身不自动发起模型调用。

P24-X18/P24-X19 支持网络恢复及设计讨论暂停：可恢复的发送前连接故障自动等待最多 600 秒；恢复策略 v2 在授权内最多两次同输入研究调用替代，延迟 5、30 秒，v1 保留显式恢复。旧 run 在独立 continuation 追加授权，原配置与累计费用不改写；Subject 未知调用不自动重采样。

resume --until design_ready 将运行停在当前受审执行卡就绪处，继续采集须有绑定该卡和 StateRef 的 stage release。检查点只为同一仍有效且当前 oracle 支持的设计继承放行，否则保留停止条件、清除旧放行；新分支始终 paused。当前已授权从稳定点推进真实研究至设计复核，仍不开始 Subject 采集。工程验证及真实停点分别记录在 [评价说明](evaluation/README.md)。配置、存储和 Skill 契约仍须兼容。不支持任意旧实验导入、训练实验或存储 Schema 迁移；具体状态、命令与拒绝条件见 [操作说明](docs/OPERATIONS.md#暂停与恢复)。

## 安装与运行

需要 Python 3.10 或以上，分发名为 `e-dara-autoresearch`，Python 包名为 `edara`。

~~~powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e . -r requirements-dev.txt
~~~

基础安装不含模型和 PDF 解析资源；可选依赖为 `agent-memory` 和 `pdf`。分析需要预先准备、按 digest 冻结的 Docker 镜像；论文 PDF 使用显式配置的 Tectonic。Windows 的运行与资源放在 D 盘仓库外，运行目录使用 ASCII 路径。

将 [研究配置模板](configs/exploratory-experiment.json) 复制到仓库外，填写模型与被测端口、环境变量名、资源、已核实费率、预算和分析镜像。模板不能直接用于付费运行。

~~~powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run>
edara-agent research status --run-dir <run>
edara-agent research pause --run-dir <run> --reason <reason>
edara-agent research resume --run-dir <run>
~~~

topic 中的 URL 和 `--reference URL` 只是未核验线索。发现支持 arXiv、OpenAlex、Crossref 和 Semantic Scholar；限流、全文失败和没有相关候选分别记录。已保存响应按日志复用，未知调用按其有效恢复授权处理，原响应、预留和替代费用保留。

## 文档与验证

| 文档 | 职责 |
|---|---|
| [架构](docs/ARCHITECTURE.md) | 模块职责、科学 Gate、制品和恢复契约 |
| [操作](docs/OPERATIONS.md) | 配置、启动、暂停、恢复、审计与排障 |
| [长期计划](docs/plan.md) | 当前顺序、研究目标与后续路线 |
| [评价与验收](evaluation/README.md) | 验证方法、证据与历史结果 |
| [贡献流程](CONTRIBUTING.md)、[代理规则](AGENTS.md) | 开发、文档和交付要求 |

所有 pytest 通过 `python tools/test_runner.py run -- ...` 执行。功能状态以 [Feature Registry](evaluation/manifests/feature-registry-v1.json) 及其绑定证据为准。历史验收不替代当前验证；许可证为 MIT，第三方来源见 `THIRD_PARTY_NOTICES`。
