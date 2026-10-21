# Experiment Agent v1 — Plan and Status

> 状态：Phase 0 骨架已开始；cache/contracts 已落地；Docker backend、Resource Broker、Experiment Designer 尚未实现。
> 本文件只记录当前确认的方案；完整讨论见会话记录与 [experiment-cache](experiment-cache.md)。

## 目标

```text
Proposal vN
→ ExperimentPlan
→ ResourceRequest / human grant
→ sandboxed pilot
→ ExperimentResult + audit
→ Proposal vN+1
→ confirmatory
```

## 已确认决策

- 资源接口：UI Resource Inbox + Windows Credential Manager；
- 框架复用：审批后复用，固定 commit，缓存不复用不同版本；
- 执行范围：CPU + GPU/API 同步支持；
- CPU 小实验自动执行；GPU/API/新框架/超预算需人类批准；
- GPU：本地或用户提供 SSH/HTTP 端点，不自动开云账号；
- 数据：公开且 license 允许的自动下载；gated/付费/登录数据人工提供；
- 所有实验本地资产在 D 盘统一 cache；
- 需要人工提供的资源必须阻塞等待，不允许 agent 伪造。

## 本地缓存

```text
D:\E-DARA-framework-data\experiment-cache
```

目录、规则见 [experiment-cache](experiment-cache.md)。

实现：`src/edara/framework/experiments/cache.py`。

## 核心契约

实现：`src/edara/framework/domain/experiment.py`

- `ExperimentPlan`
- `ResourceRequest`
- `ExperimentResult`
- `ProposalRevision`

## 复用旧系统

从 `archive/pre-legacy-retirement-20261020` 选择性复用：

- `experiments/runner.py`
- `experiments/docker_backend.py`
- `resources/checks.py`
- `resources/docker_environment.py`
- `resources/files.py`
- `domain/execution.py`
- `experiments/service.py` / `study_service.py`

不复活旧 `ScienceRepository`，不新增第二套预算账本。

## 阶段

1. Phase 0：Docker CPU smoke + 契约 + cache；
2. Phase 1：Resource Broker + UI Resource Inbox + Credential Manager；
3. Phase 2：Experiment Designer + plan validator；
4. Phase 3：Framework discovery/approval/pinned cache；
5. Phase 4：CPU/GPU/API executor + Result Auditor；
6. Phase 5：Proposal revision loop；
7. Phase 6：用户提供 topic 后的真实 pilot。

## 当前进度

- [x] D 盘 cache 目录与 `ExperimentCache`；
- [x] `ExperimentPlan` / `ResourceRequest` / `ExperimentResult` / `ProposalRevision` 契约；
- [x] cache/contracts 测试；
- [ ] 旧 Docker backend 适配；
- [ ] resource broker/UI；
- [ ] experiment designer；
- [ ] framework reuse；
- [ ] executor/auditor；
- [ ] proposal revision；
- [ ] first live pilot（等待用户 topic）。

## 禁止

- 任意 host shell；
- 自动开云 GPU；
- 自动接受 gated license；
- 把 secret 写入 DB/日志/模型上下文；
- agent 自批实验；
- 用 P4b 代替真实实验。
