# Experiment Cache Layout

> 所有实验相关本地资产统一放在 D 盘，不散落在 C 盘、仓库根目录或用户目录。
> 默认 root：

```text
D:\E-DARA-framework-data\experiment-cache
```

可用：

```text
EDARA_EXPERIMENT_CACHE
```

覆盖。

## 目录

```text
experiment-cache/
  frameworks/<owner>/<repo>/<commit>/
  datasets/<dataset>/<version>/
  models/<model>/<version>/
  images/<image>/<tag>.tar
  runs/<experiment_id>/
  artifacts/<experiment_id>/
  tmp/<build-or-download>/
  locks/
```

## 规则

- `frameworks`：按 owner/repo/commit 固化；同一 commit 复用，不覆盖。
- `datasets`：公开数据自动缓存；gated/登录/付费数据只接受人类提供。
- `models`：权重/模型缓存；不把大文件写进 git。
- `images`：Docker image 的归档 tar；构建上下文在 `tmp`。
- `runs`：实验配置、日志、结构化结果。
- `artifacts`：最终交付物、图表、表格。
- `tmp`：可清理；不得作为唯一副本。
- `locks`：下载/构建/运行锁。

## 不放在 cache

- API keys、GPU 凭据：Windows Credential Manager；
- 数据库：实验 workspace 的 `research.db`；
- Git 源码：仓库本身；
- 用户原始数据：由用户指定路径，或复制到 `datasets` 后只读挂载。

## 清理

- `tmp` 可定期清理；
- `runs`/`artifacts` 不可静默删除；
- `frameworks` 按 commit 保留；
- 删除必须有人类确认。
