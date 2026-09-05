# 安装、运行接口与恢复

基础环境仅安装 NumPy、PyYAML 与开发工具；BGE 和 Docling 为可选依赖，缺失时明确报错。模型、缓存、wheelhouse、构建和测试临时目录放在 D 盘，运行不隐式下载资源。

## 测试与独立安装

```powershell
python tools/test_runner.py run -- tests -q
python tools/feature_registry.py validate --repo .
python tools/test_catalog.py verify --repo . --catalog evaluation/manifests/test-catalog-v1.json --previous evaluation/manifests/test-catalog-v1.json
```

pytest 必须通过 runner，成功 session 自动清理。任务已结束且不再需要的失败测试诊断按既有持续授权清理，保留删除记录；真实 run 与用户材料不按临时文件处理。

发布检查构建 wheel/sdist，从 wheel 安装到没有系统包继承的独立环境，在源码目录之外验证导入位置和行为。不得以 editable 安装或宿主机 smoke 代替安装包验收。

## 状态恢复接口

创建 Store 时显式提供 codec、validator 和来源清单。打开默认只读并执行完整审计；写入需获取单写者锁。恢复时沿用原 run 注册身份、TaskRoot、调用记录与预算，不修改历史或重新计量。

received 调用可复用原始响应；dispatched 且无持久化响应表示结果不明，不允许无条件重试。科学状态及调用消费标记原子提交，领域拒绝不能删除已经收到的模型结果。

NativeResearchLoop 目前提供初始化、选择和单次执行，尚无完整 run/resume CLI。恢复先读取 pending decision、Skill 准备与 journal，保留原请求身份。准备记录不能单独证明外部动作尚未发生。

旧目录与 v1 运行继续由旧仓库读取。本项目只为新运行使用 v2；迁移不是已有 run 的格式转换。

本地 PDF 解析要求精确 Docling 版本及显式的 EDARA_DOCLING_ARTIFACTS_PATH（已准备的绝对资源目录）。未配置资源时返回 unavailable/resources_missing，不使用 Docling 的默认自动准备路径。解析语义沿用原有段落选择与来源 hash；本轮只验收 fake parser、缺失依赖及资源失败路径，不声明大型解析环境已验收。
