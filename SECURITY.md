# 安全策略（Security Policy）

本文档说明 E-DARA（`e-dara-autoresearch`）的安全支持范围、威胁模型边界以及漏洞报告流程。

---

## 1. 支持版本与维护范围

- 安全修复面向本仓库默认分支 **`main`** 发布的最新源码（当前为 E-DARA v2.2）。
- 历史归档标签与旧实验快照仅用于审计复现，不作为活跃运行环境提供安全更新。

---

## 2. 系统安全、只读防线与可信隔离边界

1. **本地工作台与内测多用户隔离边界（`edara-ui` / `--beta-auth`）**：
   - 默认单机模式（未启用 `--beta-auth`）定位为**单机/受信任内网研究工作台**，仅绑定 `127.0.0.1:8765`，持久化模型配置（`.workbench/model-profiles/*.json`）仅记录环境变量名，临时会话 API Key 仅驻留内存不落盘。
   - **内测多用户模式（`--beta-auth` / `EDARA_BETA_AUTH=1`）**：
     - 开启邀请码自助注册 + `bcrypt` 密码哈希 + `HttpOnly; SameSite=Lax` 随机高熵会话 Cookie（仅落 SHA-256 哈希）；
     - 用户自带模型 API Key（BYOK）经环境变量 `EDARA_SECRET_MASTER_KEY` 派生的 **`cryptography.fernet.Fernet`** 密钥对称加密后独立存放在 `<data_root>/.workbench/platform_auth.db`（权限 `0600`），**严禁写入任何 32 表 `research.db` 或模型配置 JSON**，前端仅返回脱敏尾号（如 `sk-****a1b2`），永不回传明文；
     - 所有 LLM 推理、文献抽取、独立盲审与中英翻译均经线程/协程级 `ContextVar`（`providers/credentials.py`）显式隔离当前登录用户的解密密钥并强制 `allow_env_fallback=False`，**绝不读写全局 `os.environ`，也绝不回退消耗宿主机付费额度**；
     - 每个用户的课题与模型配置独立存储于 `<data_root>/users/<user_id>/`，跨用户访问 `run_id` 返回 `403 Forbidden`，公共 `--workspace` 强制只读展示；配合全局/单用户并发排队与流式 PDF 体积/魔数校验（默认 `<= 30MB` + `%PDF-`）。
   - 公开/内网部署务必使用独立非 `root` 容器（参考 `deploy/docker-compose.beta.yml`）并前置 HTTPS 反向代理（参考 `deploy/nginx.beta.conf.example`），切勿直接将开发工作区容器暴露至公网。
2. **只读 SQLite 防线与历史工作区写保护（`storage/readonly.py`, `LegacyReadOnlyAdapter`）**：
   - 读取只读或历史研究工作区时，统一通过 `open_readonly_sqlite` 强制使用 `?mode=ro` URI 与 `PRAGMA query_only=ON`（带 `-wal`/`-shm` 的只读静态库自动经由隔离临时快照读取，源目录零字节、零时间戳修改）；
   - `LegacyReadOnlyAdapter` 为纯 `SELECT` 只读投影，任何针对 `.readonly` 标记工作区、未授权外部工作区或存在 `rubric_policy_changed` 漂移的历史库的写请求均由服务端统一拦截并返回 **`409 Conflict`**；
   - 人类阅读器译文缓存重定向至可写 `translation_cache/` 目录，严禁向只读 `<workspace>/deliveries/` 写入侧车文件。
3. **RSI 下游实验双轨信任边界（`downstream-handoff/v2` & `feedback/v2`）**：
   - **Tier A（宿主可信边界）**：仅当反馈绑定只读宿主 `artifact_store_root` 下的 `metrics_manifest.json`、通过 `raw_stdout_sha256` 与 HMAC/RSA-2048/Ed25519 签章校验、且经 `domain/numeric_lock.py` `Decimal` 精确数值锁校验全部观测锚点后，方置 `empirically_validated=True` 并允许自动触发 `TreePipelineEngine` 8 步上游唤醒。
   - **Tier B（未签章外部反馈隔离）**：任何缺少宿主签章、数值锁不匹配或来自自由字典 `observed_metrics` 的反馈一律强制降级隔离为 `empirically_validated=False`（标注 `[UNVERIFIED_EXTERNAL_FEEDBACK]`），写入不可变 `reopen_triggers`，禁止自动篡改上游 `Idea`/`Method`，必须经由工作台或 CLI 落库人工确认收据（`execution_commands(kind='reopen_trigger_confirmed')`）后方可触发受控重开。
4. **认识论防注入、确认性防泄漏与不可变账本（32 表 + 36 触发器）**：
   - 外部文献、PDF 原文、模型响应与下游指标均被视为**不可信待核验输入**；前端 DOM 渲染全程使用纯文本节点与受控转义，防止论文摘要、引文或认识论徽章注入执行脚本；
   - `domain/epistemic.py` 在 `idea..experiment_plan` 及重开草案硬禁 `[OBSERVED_DATA]`；`experiments/science.py` 通过谱系级 `experiment_inventory`、`external_exposure_receipts` 与 `dataset_split_id` 防止确认性数据泄漏；全阶段强制 `require_cross_family=True` 独立评审；
   - 新建 `research.db` 的核心版本、账本、树分支/检查点与重开触发器受 **36 个 `BEFORE UPDATE/DELETE` `RAISE(ABORT, ...)`** 触发器保护；网络未知状态 `outcome_unknown` 冻结所属分支与预占额度，严禁静默盲目重发。
5. **实验执行容器隔离（`experiments/`）**：
   - 默认研究闭环止步于经独立评审的 `Proposal` 或 `Experiment Plan` 设计交付，不会自动执行任意生成代码。
   - 仅当显式授予实验执行权限时，代码验证与分析才会在固定镜像、禁外网、只读挂载输入与受限资源的隔离环境中运行，且容器内不注入任何模型 API 凭据（模型节点调用由宿主机 `APIBridge` 按冻结槽位受控代理）。
6. **Git 仓库卫生**：
   - API 密钥、本机凭据（`credentials*.json` / `.env*`）、研究数据库（`*.db` / `*.sqlite*`）、缓存、PDF 原文及真实运行目录均在 `.gitignore` 中排除，严禁提交入库。

---

## 3. 报告安全漏洞

如发现潜在安全问题（如工作区路径穿越、凭据泄漏、只读旁路写入、数值锁绕过、前端 XSS 或容器逃逸风险）：

- **请勿在公开 GitHub Issue 或 Pull Request 中直接披露漏洞细节或真实凭据**。
- 请通过仓库维护者的私下渠道（GitHub Security Advisories 私密报告或维护者联系邮箱）提交复现步骤、受影响模块路径与最小离线验证样例，维护者将在核实后尽快修复并同步至 `main` 与 [CHANGELOG.md](CHANGELOG.md)。
