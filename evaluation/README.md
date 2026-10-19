# 评价与验收

当前验证对象是 `edara.framework`。本文规定如何解释检查结果、组织回归和查找证据；架构见 [ARCHITECTURE](../docs/ARCHITECTURE.md)，运行边界见 [OPERATIONS](../docs/OPERATIONS.md)，执行顺序见 [路线图](../docs/plan.md)。

当前真实 run 与监测暂停，尚未证明完整真实 Proposal 通过。新的模型传输恢复适配已完成本轮固定源码离线检查，尚未部署。当前独立 campaign 的外评额度为零，不自动调用评委。

## 证据分层

| 层次 | 能证明什么 | 不能据此宣称什么 |
| --- | --- | --- |
| 静态代码与消费者核对 | 入口、导入、配置、职责及真实调用路径存在 | 运行已触发或科研判断正确 |
| fake provider 与固定 fixture | 契约、Gate、预算、幂等、故障及恢复按输入工作 | 真实模型质量或通用科研效果 |
| 真实组件检查 | 固定解析器、Docker、本机 HTTP 或编译器实际执行 | 任意实验、完整研究闭环或科学有效性 |
| 真实科研过程 | 某冻结源码、配置、材料和预算下实际发生的检索、调用与提交 | 来源／调用数量代表充分性，或不完整 Proposal 已通过 |
| 独立科学 Review／外评 | 对明确材料、版本及评价协议给出的正式判断 | 自动免除来源、预算、授权和确定性 Gate |

代码存在、检查通过、流程完成和科学有效性分别报告。阴性结果、科学拒绝和材料不足可以是有效的研究结论；不以获得 accepted 作为唯一成功结果。

## 测试入口与范围

pytest 统一经 `tools/test_runner.py`，使用仓库外隔离测试根和固定 fixture，默认 fake provider。示例在已安装锁定依赖的环境运行：

```powershell
python tools/test_runner.py run -- tests/framework/test_boundaries.py tests/framework/test_version.py -q
python tools/test_runner.py run -- tests/framework/test_model_recovery_adapter.py tests/framework/test_confirmed_unsent_recovery.py tests/framework/test_execution_maintenance.py -q
```

第一组用于入口、依赖和源码身份边界，第二组用于恢复相关改动；它们不是全量验收。按具体修改选择受影响测试，必要时运行 `python tools/test_runner.py run -- tests/framework -q`。检查通过且没有新改动、失败或未决疑点后，不重复扩大范围。

网络、真实模型、Docker、GPU 和实际解析资源分别显式启用，不混入普通离线回归。HTTP 夹具只开放其精确 loopback 地址，实验容器禁网；测试不隐式拉取镜像。未准备 `EDARA_DOCKER_ENVIRONMENT` 或解析资源导致的 skip 必须单列，不能算作组件通过。

只有入口、依赖或打包内容变化时增加干净 wheel 安装检查，核对公开入口、包导入、资源和受支持命令。`tools/framework_proposal_verify.py` 提供固定 Proposal profiles 的安装验证；实验验证工具保留其明确环境要求，不能为了补覆盖启动真实科研。

## 必须覆盖的边界

| 影响范围 | 核对重点 |
| --- | --- |
| 文献与来源 | 原始字节、解析身份、位置质量、授权读取、正文实际投递、来源 Review 与覆盖／贡献分别验证 |
| 科学修订 | 精确对象版本、原负评、未解 finding、补证闭包、独立复审；结构纠正不能生成科学结论 |
| 调用与预算 | 保存请求和原始响应、发送事实、整数费用、全部 attempts、祖先 scope、unknown hold 与账户槽 |
| 中断与恢复 | 发送前后、响应保存、结算、科学提交及 checkpoint 交接断点；不重发已保存响应、不重复消费或计费 |
| 兼容接续 | 完整源码与配置差异、依赖闭包、解析器、读集、科学机会及原费用；真正变更只影响对应成果 |
| 独立科研新建 | 空工作区与账本、无前驱、原材料重新解析和阅读、零旧记忆／候选／读集继承 |
| 诊断与采集 | 普通只读事务、并发变化检测、有效来源和当前失败分类，不改真实工作区 |

有实际后续消费者的回归优先于复述字段的单元测试。历史策略被当前方案取代时，更新或删除失效断言并保留历史版本，不能以旧文案锁住当前入口。

## 当前证据与历史证据

| 记录 | 用途 |
| --- | --- |
| [Feature Registry](manifests/feature-registry-v1.json) | 功能状态、实现与固定测试、原版结果绑定 |
| [阶段 8 工程记录](manifests/p333-stage8-engineering-v1.json) | 框架职责核对及 `maintenance.framework_convergence` 收敛证据 |
| [真实 pilot](manifests/p333-stage6-live-pilot-v1.json) | `latest_observed` 及各真实运行的原始停点、费用和科学结果 |
| [X43 验证](manifests/p333-materials-validation-v1.json) | 独立科研边界与 `maintenance.p24_x18_framework_adapter` 的未部署适配证据 |
| [科研覆盖验收](manifests/p333-scientific-coverage-v1.json) | 覆盖／贡献契约的源码绑定和分批检查 |
| [测试目录](manifests/test-catalog-v1.json) | 当前测试身份及可追溯的历史源码身份 |

结构化历史结果只证明其绑定版本。修复后的补跑保留首次失败、实际源码、命令、环境、样本和 skip，不累计为一次无失败全量回归；不同源码的通过项不合称最终源码验收。真实日志、原文、模型响应、账本、PDF 和本机路径保存在仓库外。

仓库维护检查：

```powershell
python tools/feature_registry.py validate --repo .
python tools/test_catalog.py verify --repo . --catalog evaluation/manifests/test-catalog-v1.json --previous evaluation/manifests/test-catalog-v1.json
```

修改测试后同步生成目录，保留历史身份与变更依据；退役功能从当前可执行集合移除，但其原源码、固定测试和结果仍可从绑定 Git 版本核验。文档本地链接、公开入口与包装边界由仓库相应验证测试检查。

## 科研评价与交付

比较实验固定题目、可见材料、模型、额度、输出协议和评价版本；隐藏参考不得进入生成或内部 Review。请求／响应缓存、向量索引、判断复用及 provider 缓存分别记录，不可观察时保留 unknown。重放不作为真实延迟，多次输出不能挑最好一次冒充预定结果。

外评只接受合格冻结 Proposal，独立按获准模型家族和指标执行；内部来源 Review、候选评估与外评各有分母。缺失判断保留原因，不用同家族重复调用冒充跨家族证据。本轮外评为零，实验与报告自动化留待后续；固定 profile 工程通过不扩大真实运行授权。

最终交付或证据异常时做一次完整一致性核对。相同冻结源码与终态的完整审计和保存证据重放合并执行；普通修复、恢复和暂停用定向检查。报告当前 branch、源码绑定、实际检查、未运行项及剩余问题。

旧逐次验收流水、P24／P222 手册和各阶段历史命令保存在 [固定 Git 版本](https://github.com/xixi501/E-DARA-autoresearch/blob/a025370d9b3869695df9fa363912bba8705ed516/evaluation/README.md)。离线查看：`git show a025370d9b3869695df9fa363912bba8705ed516:evaluation/README.md`。原 manifests 和运行证据保持，不通过整理文档改写历史结论。
