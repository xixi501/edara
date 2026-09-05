# 架构与实现边界

主代码位于 `src/edara`。本项目保留当前 v2 组件与必要共享能力，不包含旧 Stage 编排、v1 Store、历史读取或旧运行工厂。

## 状态与执行

`AgentStateStoreV2` 使用 SQLite DELETE journal、FULL 同步与内容寻址对象。StateRef 绑定提交，ObjectRef 绑定类型、schema 与内容；固定 StateReadView 限制读取范围。对象、事件和提交链为权威数据，查询投影可在完整审计后重建。

任务、计划、执行、调用和领域转移使用显式注册的 codec 与 validator。模型 journal 区分准备、发送、结果保存及科学提交；结果不明时不自动重发。保存的原始响应、模型额度和费用预留可在恢复时复用。

原生 Kernel 根据固定计划生成动作并准备输入；协调器只推导动作、归约与失效范围。NativeResearchLoop 初始化最小计划、选择及执行单次 Skill。TaskRoot 与权限绑定保持不变，运行入口仍须提供累计非模型额度及完整暂停、完成控制。

ResearchWorkspaceV2 保存研究制品与原始字节。研究 Skill 依赖结构化 workspace 协议，不依赖旧文件 Workspace。TechnicalAtom 校验与 PDF 解析是必要共享能力，文件中的 Stage 命名不代表存在旧控制器。

原生回溯记录绑定触发尝试、源状态、失效后代和保留前缀；恢复路线已提供不等于科学问题已解决。正式 Evidence 生命周期和独立完成控制仍待后续任务。

## 记忆与 Proposal

记忆检索包含 FTS/CJK、可选本地 dense embedding、关系扩展和上下文胶囊。来源必须明确可见且允许当前角色读取，失效材料只在显式历史查询中读取。研究制品的生产 ACL 适配与上下文装配尚未接通。

Proposal 模型端口及纯制品变换保留输入、评审与调用 receipt 语义。旧 snapshot 到 Evidence 的绑定入口不迁移；原生 Stage 3 仍须在后续任务中接通。摘要、相似度和 fixture 不生成科学权威结论。

## 迁移身份

公共包只提供显式组件导入，无旧包导出或命令入口。提取保持已有 canonical 编码与领域规则；模块来源 hash 变化只适用于新运行注册身份，不改写旧 run。来源映射与功能登记分别记录提取依据和验收范围。
