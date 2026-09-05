# 评价与验证

Feature Registry 记录能力与验收范围，Test Catalog 绑定实际测试源码；本地生成的结果记录实际命令、源码 hash、执行环境和限制。组件测试、选定流程 fixture、完整 Agent 验收及真实科研结果分开报告。

迁移只证明现有能力在独立包中保持且无旧执行依赖。正式 Evidence、完整控制、生产记忆及 Stage 3/CLI 的未完成状态不因迁移提升。现有合成检索 fixture 不代表生产研究召回表现，局部回溯 fixture 不代表真实 A–E 观察。

迁移来源清单可进入 Git；原始研究材料、模型响应、真实 run 和本机维护日志保存在仓库外。独立 evaluator 的材料不得进入 Agent 上下文。后续 Stage 0–3 不证明 Stage 4 实验效果。

迁移清单中的 external_baselines 只声明旧仓库的来源基线；Registry 对其执行精确对应校验，不把旧 Git 对象当作本仓库验收。来源字节由迁移本地核查记录验证。未列入该清单的新功能仍须通过本仓库 Git 对象校验。当前目标文件由 migration-origin-v1.json 的目标 hash 绑定。
