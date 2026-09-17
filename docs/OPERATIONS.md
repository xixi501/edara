# 安装、运行接口与恢复

## 提供 topic 参考资料

用户可以在 topic 中附上论文、博客、数据集或项目链接，也可以使用重复的 `--reference` 参数。它们只作为待核验线索进入研究上下文；来源正文、版本和独立评审完成前不会成为 Evidence。被测模型 API 另有 `experiment.subject_api.run` 能力：Harness 以注入的 `SubjectModelPort` 提供模型调用，凭据、预算和原始响应不进入 Policy 或 Codex。自定义 ports builder 可以返回传统四元组后再附第五项受控端口，Runtime 才注册该能力；没有注入受控端口时，运行不会把研究角色模型误当成被测模型。线上适配可使用 `LLMSubjectModelPort`，并传入独立 ledger；它只通过原始响应观察器取得字节，不复用研究角色的账本或凭据。产品运行也可以在冻结配置中显式提供 `subject_api`：单个端口保留 `edara.subject-api-runtime/v1` 兼容格式；命名 catalog 使用 `edara.subject-api-catalog/v1`，每个端口分别绑定模型身份、HTTPS endpoint、API key 环境变量、独立 D 盘 ledger、费率和 token 上限。没有该配置时不会创建被测模型端口。

OpenAlex 只提供元数据和 OA locator，不等于可自动下载的全文平台。自动全文获取只允许 `arxiv.org`、`openreview.net`、`proceedings.mlr.press`、`aclanthology.org`、`openaccess.thecvf.com`、`europepmc.org`、`ncbi.nlm.nih.gov`、`zenodo.org` 和 `figshare.com` 及其子域；其他出版社 URL 在联网前记录为 `route_host_not_allowed`。策略不会因为 403、Cloudflare challenge 或反爬页面无限换词重试，用户仍可通过已挂载的 `local-pdf` 显式补充合法材料。

新研究使用 `edara-agent research run --topic <topic.md> --config <config.json> --run-dir <D:/...>`，可直接重复 `--reference <URL>`。运行时创建三份物理 Store：`control/agent/v2/state.sqlite3` 保存完整审计，`control/science/v1/science.sqlite3` 保存当前科学投影，`control/context/v1/context.sqlite3` 保存实际上下文与压缩记录。`research status/audit/export` 在读取派生材料前核对审计 head；三份 manifest 不一致时返回 `projection_pending`，不会把陈旧投影当作当前事实。使用 `edara-agent projection-status --run-dir <run>` 查看状态，使用 `edara-agent rebuild-projections --run-dir <run>` 从审计 Store 删除并重建两份派生 Store。旧 `run/resume/status/audit/export` 和 `edara-agent legacy ...` 保持历史单 Store 语义，不迁移旧运行。

需要复用旧 run 中已经独立接受的研究前缀时，先用 `python tools/export_research_checkpoint.py --run <source-run> --output <checkpoint.json> --resume-capability evidence.relation.review` 导出带来源身份的 checkpoint。v2 会同时打包 JSON 制品和 relation 所需的原始 PDF/text 二进制；新 run 使用 `research run --checkpoint <checkpoint.json>`，可直接从 ready 的 relation review 继续。旧 PolicyView、pending turn、失败尝试、额度、run control 和完成状态均不导入，源 run 保持不变。

未捕获的工程异常不会让 run 丢失控制状态：CLI 会把同一 run 暂停为 `engineering_failure` 并保留最后提交点。修复代码后，操作员必须在原 run 上显式执行 `edara-agent research resume --run-dir <run> --allow-source-update`；Runtime 会把更新后的 `package_sources` 和 SkillSpec hash 写入 `edara.agent-source-update/v1` 审计记录，随后将 control 恢复为 `running`，从该失败点重新执行。没有该显式参数的恢复仍会拒绝源码漂移；该流程不迁移、覆盖或复用旧 run 的完成状态。

若进程在模型请求已经进入 `dispatched`、但没有任何已保存响应或可核验中断字节时退出，run 会以 `model_response_uncertain` 暂停，普通恢复不会自动重发。操作员核对唯一调用身份后，可执行 `edara-agent recover-unknown-model-call --run-dir <run> --call-id <call> --expected-state-sha256 <sha256> --reason <reason>`。该操作保留原调用为 `dispatched`，提交绑定明确原因的 `unknown` 恢复记录，并只创建一个同输入、独立计费的 bounded replacement；它不把旧调用标记为成功、失败或科学结论。

新探索的完整执行卡可声明 `execution_target=subject_api`。`subject_api` 区冻结 system prompt、材料、condition、temperature/max_tokens/json_mode/request_options、重复次数、指标和停止条件；`proposal.experiment.minimum.design` 只能从冻结 catalog 选择端口。协议为 `independent` 时按 condition × replicate 保存每个原始 request、原始响应、解析响应、usage 和 receipt；协议为 `round_robin` 时冻结 agent 顺序和 rounds，每一轮调用都单独保存 agent、round、request、response 和 receipt，并将前序响应作为后续调用的已持久化 transcript。两种协议都生成 coverage 和 `edara.experiment-result/v1`，交给原有独立 `experiment.result.review`；模型响应中的数字只有经过冻结 `analysis_plan` 的确定性聚合才能成为 measurement，不能直接成为论文 claim。Codex 和实验代码不接触该端口凭据；研究侧模型、被测模型和各自账本保持分离。

topic Markdown 中的 `http://` 或 `https://` 链接会被保存为待核验研究线索；也可以在新 run 中重复使用 `--reference <URL>`。例如：`edara-agent run --target exploratory-experiment --topic D:/topic.md --config D:/config.json --reference https://arxiv.org/abs/...`。线索会显示在 Policy 和查询规划上下文中，但不会自动提升为 Evidence。新 `research` run 必须先完成独立复核的技术原子、当前唯一 EvidenceGraph 和图中至少一条独立复核的 accepted relation。EvidenceCoverage 完整且当前 active Evidence 满足图关系时使用 v2 view；存在未闭合 gap 时，只有 Policy 在补证路线耗尽或停滞保护下主动 finish，才能生成带开放问题和限制的 v4 inconclusive view。v4 的 Evidence 可以为空，但不能把未闭合 gap、invalidated coverage 或 invalidated Evidence 提升为支持性 claim。设计材料只接受 accepted technical atom 和 accepted Evidence。检索或筛选停滞时，自最近一次 screen 起最多新增 3 次 query plan 修订；已达到上限后仍可执行当前计划中的未执行查询、合并候选、重新筛选、主动 finish 或暂停，不使用固定阶段顺序。旧 legacy/basis 路径保留按材料状态进入探索设计的历史语义。用户提供的私有、付费或无法访问材料会形成具体资源缺项，run 从保存的暂停状态继续。

新 topic 不需要 `--basis`。该参数和 `--experiment-input` 仅用于明确的历史设计续接；续接仍重新绑定当前状态、资源和代码身份。

资源准备后的导出包含 `resource_handoffs` 和可读的 Proposal 资源交接区，按每次准备记录保留缺项及其卡片绑定。未知下载来源、未明确的步骤关系和未核实的版本不会补写成已知。已配置但尚不存在的文件可以由用户放到原路径，再由资源 Skill 重检；内容不匹配仍报告缺项。连续研究配置允许 Policy 在重检同一卡片、设计修订和暂停之间选择，不能把资源暂缺理解为必须改换实验。Proposal 新提出但冻结配置未登记的本地资源，在 run 暂停且没有未完成 turn 时可用 `edara-agent supply-resource --run-dir <run> --execution-card-sha256 <sha256> --asset-id <id> --file <path> --source-note <source>` 登记。该命令只保存绑定当前执行卡和文件字节的审计输入，不宣告资源就绪；恢复后仍由资源 Skill 重检。

v11 连续研究在 Policy stop 后自动执行论文 compose、独立 review 和 PDF export。运行时配置的 `paper` 区绑定 `tectonic_executable`；`preflight --config` 会同时检查 Docker 实验镜像、campaign 和该编译器。`export --paper-output` 只复制已经独立接受并成功编译的论文文件，缺少 accepted paper review 或 PDF 时拒绝导出。v10 运行保持原有停止语义。

结果解释分段后，每段响应及最终判断分别留存；恢复复用已到达的段，累计费用不重置。数据到达时先导出原始结果，独立复核和解释完成后另存绑定新固定状态的报告。历史审计只核对内容、引用和比较结果，不执行生成代码。

分批实现评审仍是一次 Skill 执行，逐批保存真实调用与响应。失败后的新尝试沿用既有响应复用机制；缺少任一必要接受结果，不能进入正式实验。请求上限保持冻结配置，分批将完整公共科学内容与当前案例一起发送。查看具体诊断时，区别已记录的试跑观察、正式数据与独立解释。

研究和 Judge 可在同一 campaign 的独立账本内并行；同一账本仍只有一个写者。调整尚未调用的 Judge 型号使用 `amend_unused_judge_model` 并保存原因、已核实价格和原 receipt hash，不直接编辑账本。已使用或存在活动调用的 Judge 不能通过该接口更换。

续接来源包支持 `.json.gz`。导入后，完整原字节以压缩文件保存在现有内容存储，`experiment_inputs` 只保存科学材料、来源和草稿的读取记录。首次捕获与完整审计校验原请求、响应及引用；普通读取不重复解压响应流。不能只导入读取记录代替完整证明，也不改变旧运行目录。

## 分组实验与已有设计采用

`--experiment-input` 也接受 `edara.reviewed-experiment-input/v2` 或 `/v3` 续接包。使用旧 run 的冻结运行库执行 `python tools/export_reviewed_experiment_input.py --run <source-run> --coding-directory <preserved-implementation-directory> --output <outside-repo-input.json>`，只读审计并导出完整已接受计量、分段评审原响应及未评审代码草稿。导出工具使用当前只读导出代码，源 Store 的 codec 与审计仍来自原冻结库。v2 保留初次完整接受评审；v3 另带已重审分组的原评审、失败来源和实际调用证明，并支持已采用来源包的完整证明。核对同一计量计划下的保留分组和独立新结论，不导入旧 pending/control 状态，也不把草稿或试跑当作正式资格。

接收 run 核对课题、原设计、计量和资源摘要，资源准备仍实际检查当前材料。范围不变时，计量生成与评审节点只保存原对象的来源复用，新增模型调用为零；新实验仍需独立实现检查、正式执行及复核。资源身份变化时暂停这条复用路径，取得当前评审后再继续。

编码容器的已确认登录失败以 `coding_authentication_required` 暂停。更新显式配置的实验订阅缓存后，在相同冻结代码下 `resume`；系统复用已保存回合，为失败回合建立关联的新容器操作，不重发成功请求或重复试跑。没有更新登录时继续暂停；容器仍活动时只查询、收集原操作。历史失败及用量保留，缺失用量不记为零。此功能不授权用新源码恢复旧 run。

分组编码快照提供 `edara_contract.py/json`，冻结标签、单位、样本数及卡片产物来源。原始数据表路径与卡片产物 ID 分开表达，没有卡片 ID 的辅助文件使用空 `artifact_ids`。试跑完成后立即核对结果组身份，失败会反馈到编码回合；这项检查不计算科学结果，也不代替独立 checker。仅修改交接元数据可以保留代码和试跑，已知输出格式错误则需修程序并取得新的试跑反馈。

使用显式 runtime-config v9 启用复核纠错与提前试跑。已有设计输入和观察命令不变；新配置仅用于新 run，不修改旧运行的代码或注册身份。观察工具仍止于首次正式实验及独立解释，真实输出到达后先导出固定状态，再完成复核与解释。

checker 失败时查看分类诊断和 Policy 选择：可以修脚本、返审案例、修订计量或暂停；有效计量资格允许先编码试跑。案例返审中保留的计算分组引用原 receipt，不计为新调用。正式运行需要与代码、当前计量和已检查 checker 匹配的独立实现评审，试跑结果不替代正式测量。计量定义改变后，旧实现仅作为历史或修订材料，不沿用旧正式资格。

计量规划 Skill v5 对原样返回前一计划的修订保存“无内容变化”反馈，保留原计划、评审和代码，不重新生成计量资格。重复采用记录若绑定相同材料映射和原评审，也不因新 run 的来源身份而重新建立资格。由 Policy 选择返审案例、修复脚本或实际修改定义；不能只换对象 ID 重启整套评审。旧 v4 运行继续使用其冻结版本。

数值不一致应先区分浮点尾差、参考值精度、样本计数、原始案例错误及实现错误。计量计划和独立评审分别核对比较容差与科学判断阈值，不能用零容差比较近似计算，也不能在失败后直接修改旧计划的容差。脚本修订会收到失败合成案例的原始文件、查询和实际输出，期望答案保持隔离；案例错误应形成新的评审与来源记录，不能让脚本迎合错误答案。若无进展而暂停，先核对这些证据，不原样重跑。

使用 `runtime_config.template('exploratory-experiment', joint_review=True, coding_container=True, grouped_measurements=True)` 生成 v8 模板，显式填入已核验环境及现有 campaign。`--experiment-input` 与 `--basis` 互斥；前者使用完整的已审设计来源包，后者仍从材料形成新设计。旧 run 必须由原冻结运行库执行只读导出：`python tools/export_reviewed_experiment_input.py --run <source-run> --card <card-sha256> --output <outside-repo-input.json>`。包包含实际科学内容、原请求、响应、上下文及来源身份，不能用局部 `agent-export.json` 代替。

新运行取得采用记录、资源准备、计量计划和独立补充确认，再进入编码及复核。计量补充不允许改变原公式或判断条件；科学歧义仍需设计修订。复核脚本执行错误会保留正式数据，修复并复审后产生新的 verification 操作；数值不一致不能直接归咎于脚本，也不能记为科学负结果。数据、源码及历史审计均保留原版本。

`tools/run_grouped_experiment_observation.py` 使用同一运行入口，观察到首次独立结果解释即按用户授权暂停，导出固定状态报告，不执行 X4-B。该工具接受显式 config、topic、experiment-input、run-dir 和 output。正式输出与复核后结果分别导出，`verification_pending` 表示已保存输出但关键数值尚未核实。

计量计划 v2 的分组支持显式参数列表，Harness 确定性展开其笛卡尔积。每个展开单元对应一个标量结果；`expected_count` 是该结果的样本数，不能填写参数组合数量。原始表的 `where` 使用相同展开规则，但数量指每组原始行数。已知答案样例可以减少样本，仍须使用计划声明的结果维度；v1 计划继续保留原格式含义。格式错误的完整可见响应作为未校验材料交回模型修订，包含额外说明，不直接裁剪为通过对象。

计量计划可以补充理论参考等必要中间计算，原执行卡的指标必须全部保留；关键计算的依赖同样进入独立复核。资源、耗时等非数值执行条件可以没有 `required_metrics`，其成立仍依赖实际运行记录，空列表不是通过证明。计算依赖错误会同时报告具体指标、规则和字段位置，避免模型逐次猜测错误项。

案例重审的设计总检读取完整设计与全部差异诊断；原始 CSV、原推导和 checker 输出只进入对应计算分组的重审请求，不在总检中重复装入。分组收到的原始字节不裁剪，未变化分组仍保留原评审来源。
计量定义修订读取完整方法、实验、原计量计划、原评审判断和全部差异诊断，并绑定原评审引用；不重复携带整套已知答案。原始案例继续由独立分组评审核查，定义修订不能直接修改参考值或取得接受资格。
checker 请求保留完整方法、实验设计和计量计划，以计划中的引用绑定编译卡片，避免重复携带其内容。修复材料中的有效输出 JSON 只移除字符串外的格式空白，保留数值字面量、原始输入、代码及原输出 hash；无法解析的输出保持原文。

同一计算分组重复发生纯输出格式错误时，修复请求只携带一份完整案例，其余以 `same_format_as` 和 `diagnostic_sha256` 绑定。完全相同的 stderr 和退出状态、且没有输出的执行失败以 `same_execution_as` 绑定。全部原始案例和输出仍保存在 Store；不同异常、部分输出和数值差异不采用这种合并，新 checker 仍需重新检查全部案例。维度标签必须按冻结查询中的字符串原样返回，不能转成数值。检查上下文耗时时，区分必要材料读取与向量计算；当前动作没有允许检索的来源时，不建立无用向量。

## P24-X4 新探索配置

探索材料视图下的可选假设评审可以返回整份候选修订。评审定位字段用于说明问题，不作为修改白名单；为回应问题而同步调整主张、机制、范围或未知项后，系统生成新候选并重新进行必要评审。无实际修改或结构无效的输出进入模型反馈，不直接终止研究。正式旧材料视图仍沿用原修订约束，旧 run 不换代码恢复。

关联设计格式修复会保留完整失败候选，避免同时重复发送已被完整替换的旧设计正文。原始版本和评审问题仍绑定在请求中；格式校验通过后仍需科学复审。请求占用诊断使用保守字节估算，应与服务返回的实际 token 用量分别读取，不能将二者混为一谈。

`runtime_config.template('exploratory-experiment', joint_review=True)` 生成显式 v6 配置；已提交的 v5 模板及其 `workspace-write` 编码说明保留旧行为。v6 的 `exploration.resource_summary`、`exploration.container` 和 `exploration.coding` 必须填写已核验信息；不将宿主 GPU 自动当作容器能力。容器配置绑定 Docker 可执行文件、context、镜像 digest、CPU、内存及进程数，编码配置绑定任务专用 home、工具探测记录和回合上限。资源和 Docker 数据必须位于仓库外 D 盘。

新编码入口只接受通过实际工具检查的 CLI，模型固定为 `gpt-5.6-luna`、`medium`、普通速度。`tools/check_codex_coding_tools.py` 使用本地模拟服务检查真实工具声明和执行请求拒绝行为，不调用付费模型。关闭 shell 开关不等于工具隔离；若仍暴露其他执行或文件工具，入口拒绝启动。现有登录不代表已通过隔离检查，也不能用提示词代替工具限制。

每个编码回合交付代码与试跑请求，Harness 在独立目录保存快照和试跑诊断；正式实验使用通过独立实现评审的快照。`operation.json` 保存唯一容器名称、操作绑定和 ID，恢复查询原容器，不重复启动。超时先停止并核验容器，保存日志和输出后才删除该容器，不执行全局 prune。编码超时保留输出；缺少 CLI session 或 usage 时记录未知，不编造用量。

编码候选在写入快照或启动试跑前检查入口代码、步骤对应、必要产物及关键指标复算声明。缺项进入已有编码输出反馈，由下一回合补齐；不能仅凭 `ready_for_review` 接受交接。依赖请求先与绑定同一镜像和环境摘要的已核验版本核对，已安装的同版本依赖不作为缺项；真实缺项和传输、来源损坏仍保留各自错误含义。

指标声明错误按 `metric_checks` 条目位置、指标名、计算方式和参考列分别反馈，一次返回已发现的各项错误。编码 schema 明示完整步骤与产物绑定、指标标识及结果文件格式。`rmse`、`mae` 和 `mean_difference` 使用原始 CSV 中明确的参考列；已声明的零参考也应写成原始列，不由校验器猜测。当前结果契约仍只支持每个指标一个标量，尚不能直接承载同名指标按多个实验条件分组的结果；不能为通过该接口而擅自跨条件求平均或只保留有利条件。

首次正式结果提交后自动保存 `reports/x4-a-<result hash>`，实际源码与原始文件可直接读取。执行有效性、独立科学解释和反馈动作分别表达；指标不一致会输出无效诊断，不能算方法失败。研究账本按冻结调用上界保护后续实现检查、结果解释和 Policy 决策费用，保护额度不是已发生费用。

新路径仍处于实施验收阶段：真实工具隔离、容器运行环境以及剩余反馈接线没有通过时，应保留明确阻塞；不能采用旧宿主机执行器完成新契约验收。旧冻结 run 继续使用原代码和注册身份。

独立编码容器使用 `runtime_config.template('exploratory-experiment', joint_review=True, coding_container=True)` 生成 v7 配置。`exploration.coding` 明确指定编码镜像 digest、`subscription_directory` 和 `max_rounds`；其余容器资源沿用显式配置。登录目录位于 D 盘仓库外，只含通过现有订阅登录准备的 `auth.json`，不复制用户配置、插件或整个 home。固定入口在容器内使用临时 Codex home，并将刷新后的登录写回专用认证目录，认证文件不进入镜像、源码或导出。编码容器可在 `exploration.coding.https_proxy` 显式配置不含凭据的 HTTP(S) 代理 URL（含端口）；该值随配置、编码请求及操作身份冻结，仅传入 Codex 客户端，不继承宿主代理。省略时直接连接。编码容器使用 bridge 网络，正式执行容器仍使用 none；两者没有主项目、用户目录、研究 API 凭据或 Docker socket 挂载。编码操作恢复先检查原容器及已收集响应，不创建替代实例。收到但不符合交接契约的输出会保留原文和诊断，交给下一编码回合修订；同一错误连续三次停止原样重试。路径和指标来源错误不通过修改原响应修复。v6 的宿主工具探测保持原结果，不能被解释为这一新后端。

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

状态查询或审计可以与单写者并存。只读完整审计先用 SQLite backup 获取一致的内存数据库副本，再校验提交链、对象和领域规则，避免整个历史重放持续占用运行库读锁；副本检查完立即释放，原始内容文件仍按 hash 校验。审计结论绑定副本的固定提交，不代表审计结束时最新提交。SQLite 对短暂读锁仍使用有界等待，超过等待上限报告失败。单写者锁、事务原子性和固定视图校验保持不变。

模型响应因输出上限截断时，原始响应和实际用量照常保存。新原生运行提交输出反馈并交回 Policy；即使片段恰好是合法 JSON，也不能作为完整科研结果提交或猜测拆出合格条目。Policy 可选择缩小批量、换材料或修订，恢复不重发原请求。`parameters.max_tokens` 是默认输出额度，`limits.request_output_token_bound` 是冻结且已核实服务支持的上限。对明确 `finish_reason=length` 的新修订调用，系统尝试将原请求额度加倍，受到该上限、累计 token、实际金额和后续必要调用预留约束；普通字段错误不增额。调整原因沿原反馈和请求读取，实际参数保存在新请求中。既有请求及恢复使用原参数，不重复预留；改变允许的最高额度仍须冻结新配置。

Reviewer 的推理与最终 JSON 共用单次输出额度。资源准备应为两者留出空间，避免在最终答案生成前截断；原生装配给予 Reviewer 更长的有界响应等待，不增加自动重试。智谱 Reviewer 的新运行可在冻结请求中启用官方 SSE 流式响应，原始事件流与聚合后的标准响应同时保留；未收到完整结束事件的流仍按结果不明处理。输出参数变更先在官方端口探测，新尝试继续使用原有累计预算，既有运行沿用原代码和配置。

原生模型等待时间随允许的输出容量增长，每 65,536 token 上限保留 900 秒，至少 900 秒。费用仍按本次请求的实际输出上限预留；较高授权上限本身不生成调用或费用。该时间预算不解除结果不明的暂停，也不自动重发已发送请求。

received 调用可复用原始响应；dispatched 且无持久化响应表示结果不明，不允许无条件重试。科学状态及调用消费标记原子提交，领域拒绝不能删除已经收到的模型结果。

排查模型连接时，查看运行目录 `control/model_transfers/` 中按调用身份保存的诊断。记录包含请求绑定、安全响应头、连接与读取阶段、耗时、异常类型和接收字节 hash。正文中断时，已收到的部分字节作为诊断保留；它们不进入 received 状态、不结算未知用量、不参与模型输出修订或科学提交。HTTP 200 仅表示响应已经开始，不能证明正文完整。完整响应仍由原调用 journal 保存，诊断不另复制其正文；没有诊断的历史调用不补造记录。

新 HTTPS 诊断额外记录每次连接经过的阶段，以及模型请求是否已经开始写入。注册连接恢复契约的新运行使用持久化等待窗口，恢复时沿用首次失败时间、截止时间、累计次数和原预留；等待及连接均消耗窗口，每次连接计入网络额度，不增加研究决策步数。时间及间隔的精确默认值由 `connection_recovery.py` 定义。status 的 connections 字段展示未发送调用及等待状态；耗尽窗口后以 connection_unavailable 暂停。显式 resume 允许再连接一次，不重新获得自动等待窗口；证书等非瞬时错误也需处理原因后显式恢复。已发送但未收到完整响应的调用仍为结果不明，不能用诊断中的零字节或旧 TLS 错误手工解除其暂停。

连接暂停保留原费用预留。新原生请求的预留复用同时核对 run、请求 hash、冻结账本与未发送状态；预留分配过程中断而无法确认账本绑定时报告绑定错误，不能另扣一份费用继续发送。此接口不授权重发历史不确定调用。

未发送等待中的进程中断后，显式 resume 也记录本次恢复，即使退出前尚未来得及写入 paused。若停机期间窗口已耗尽，本次恢复只允许一次连接；若窗口尚未耗尽，继续使用原窗口，这次恢复不能在之后到期时再赠送一次尝试。

正文为空或只有空白时，响应与实际用量先保存和结算，再形成具体输出反馈；不将推理字段当成最终答案。新尝试需要新的调用身份与费用预留，相同语义输入的连续同类错误不能通过重启清零。DeepSeek 的 [JSON Output 文档](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)说明了偶发空正文的情况；提示词包含输出样例不能保证服务始终返回有效决策。

对于用户明确接受但官方尚未确认的 DeepSeek 返回名差异，新 v7 run 可显式冻结 `response_model_exception`（`edara.response-model-exception/v1`）。它只允许官方端点的请求 `deepseek-v4-flash` 返回 `deepseek-flash`；不改请求模型，不放行其他名称。请求、实际响应、研究 receipt 与审计使用相同绑定。旧 run 的配置及调用不补加授权。

该例外沿用原跨 run 账本和费率，新记录使用预算 receipt v5，并把别名调用记为 `estimated`、`authorized_model_identity_unconfirmed`。实际 usage 按冻结请求费率估算，计入累计消耗；报告单列估算金额，不能称为已核实的价格上界或供应商账单。旧已结算项、旧不确定预留、campaign manifest 和 Judge 额度不变。只有响应完整且用量有效时才能按用量估算；结果不明仍保留整份预留。未来取消例外只影响新请求，不能抹除旧记录。

NativeResearchLoop 提供单步与持续研究执行、暂停、状态读取和恢复，按冻结目标使用 W11 或 Proposal 规则，由 `edara-agent run/resume` 装配。恢复先读取 pending decision、Skill 准备与 journal，保留原请求身份。准备记录不能单独证明外部动作尚未发生。

## Stage 0 决策与检索诊断

来源配置由运行模板中的 `literature_sources` 显式冻结。只选 arXiv 时，查询规划仅得到 arXiv 选项，实际检索不调用 OpenAlex 或其补充查询。修改来源只作用于新 run；旧配置保持原义。Policy 优先通过已有有用材料形成具体阅读问题，但可以说明研究需要后继续搜索，没有固定阅读顺序。

查看失败修订时，沿输出反馈读取原调用、错误位置、保留候选和后续研究意图。合成记录连接原回答与替换项，复用记录连接当前尝试与已完成子调用。它们不会覆盖原失败，导出的诊断和审计引用也与阶段制品分开。没有完整候选的修订请求明确要求从原输入生成紧凑、完整的 JSON，不从截断正文补造缺失内容。新计量评审 Skill v3 先独立审设计，接受后按关键计算分段生成小型验算样例，每次返回完整 JSON。某段失败后由既有反馈修订路径处理，已核对的前段复用原请求与 receipt；发现科学问题则返回设计修订。最终 review v2 保存全部有序 receipt，只有关键计算及必要依赖覆盖齐全才接受。该拆分属于 Skill 内部能力执行，不替 Policy 决定研究路线。旧 review v1 保持原义。其他 Skill 未实现分段协议时仍通过已有缩小批量、换材料或暂停路径处理，不声称任意任务已经支持自动拆分。

重复失败比较实际输入，排除新请求身份、剩余额度和修订措辞。普通规划与修订在执行前共用检查；达到限制后保存零模型调用的失败尝试，原因提示 Policy 换材料或策略。完整反馈仍绑定原调用，不能清除历史诊断后继续原样调用。观察工具因工程问题终止进程时，应另记 intervention；若没有提交 Agent 暂停事件，持久化运行状态仍可能是 running，不能把外部停止写成 Agent 自主暂停。

诊断参数化选择时同时读取 Policy view 的材料目录、决策中的材料标识和 Kernel 派生节点。目录绑定原固定状态，恢复使用原请求；新代码或新注册身份须创建新 run。论文未被选择、可作辅助阅读、评审拒绝和仍有检索缺口分别查看，不能仅凭整体评审状态判断是否有可读来源。

Stage 2 覆盖检查产生 EvidenceGap 后，`status` 中不应留下 Coordinator 预先创建的搜索或重读节点。下一次 Policy 请求列出缺口和可用材料；选择搜索时生成绑定该缺口的查询计划，选择重读时绑定一份已解析材料及当前证据查询，选择换焦点时只能使用已独立评审通过的原子。一次决策只加入所选路线。覆盖检查继续决定缺口是否关闭，Policy 的选择或理由本身不构成完成证据。

按价值提取的计划保存每项角色、数量上限和理由。原子为零可以是合法研究结果，后续由 Policy 决定换章节、修改问题或换来源；运行不自动重复同一抽取。正式验收同时记录计划数量、实际数量和独立评审，不能用提取数量证明研究质量。

段落选择材料若已经成功处理，会显示历史完成次数。Policy 可以用新的研究问题再次读取同一来源；如果来源绑定和完整研究意图都没有变化，运行在再次执行 Skill 前保存 `selection` 修订反馈，并让 Policy 改选材料、能力或问题。排查时应比较 `atomization_requests` 中的材料、依赖和 `research_intent`，理由文字变化本身不构成新输入。

原生 Stage 0 将模型选择和实际 Skill 执行分别持久化，二者均计入步数。研究请求绑定决策和固定状态；恢复不会用新的意图替换已选择的动作。后续查询读取当前研究意图，支持在真实空结果、服务故障或筛选反馈后重新规划。

查询计划修订后，Policy 的动作目录只列当前最新计划里尚未执行的查询；旧查询、搜索结果和评审仍保留在状态、记忆和审计中。排查 `required_context_exceeds_budget` 时分别统计动作目录、材料目录、最近观察和检索来源；不要通过提高上下文上限或删除历史记录掩盖已经失效的可执行查询仍被重复列入材料目录。

搜索文本使用空格分隔的词或双引号短语，不混入提供方字段或 Boolean 操作符。arXiv 查询按其[官方 API 语法](https://info.arxiv.org/help/api/user-manual.html)编译；适配器不静默删词或截断查询。研究问题、限制和查询用途分别传入模型，不要求把全部条件写进搜索文本。

诊断同时检查搜索 receipt、ActionAttempt、Policy 决策和节点版本。失败节点被后续计划替代不代表原搜索成功。小范围 Stage 0 验收在短名单形成或明确暂停时结束；运行目标的 W11/Proposal 完成条件保持原义。

## 原生命令

安装后使用 `edara-agent --help`。`run` 必须显式指定 `--target evidence-prefix` 或 `--target proposal-prefix`，以及 `--topic`、`--config`、`--run-dir`。运行目录使用仓库外 D 盘的绝对路径，已有非空目录通过 `resume --run-dir` 恢复；恢复不接受替换配置。

`status --run-dir` 返回状态、暂停原因及累计消耗。`audit --run-dir` 完整校验，附加 `--state-ref` 可读取完整 StateRef JSON 指定的历史状态。`export --run-dir --output` 向空目录生成原生 JSON 和 HTML，包含阶段制品、Proposal 或不完整诊断及审计引用。上述三个命令不读取模型密钥或加载模型。

`rebuild-index --run-dir --role` 从当前权威记忆和来源重建指定角色的派生索引；混合模式需要原配置绑定的本地 BGE。初始运行配置从 `configs/` 的模板复制到仓库外，模板没有密钥值，也未填写本机资源和费率。真实装配要求已冻结的计费策略、Docling 资源和匹配的模型角色，不能以未计价模式发送真实调用。模型只使用显式环境变量名称读取密钥，不查找旧项目配置。

CLI 返回 0 表示命令成功或目标已完成，2 表示研究已暂停，1 表示执行失败；科学拒绝及预算不足不会因此被提升为成功。Ctrl+C 保存暂停及现有调用事实；进程意外终止后使用原包版本恢复。完整包源码身份与 SkillSpec 均需匹配，不原地迁移旧运行。

旧目录与 v1 运行继续由旧仓库读取。本项目只为新运行使用 v2；迁移不是已有 run 的格式转换。

本地 PDF 解析使用冻结版本的 Docling、RapidOCR 与 ONNX Runtime，在 CPU 上读取预先准备的布局、表格和 OCR 资源。运行配置绑定资源目录及清单 hash，启动时逐项验证内容；缺失或内容不符时拒绝启动。解析固定使用 ONNX 后端，不自动选择其他 OCR 引擎或下载权重。独立解析接口仍要求显式的 EDARA_DOCLING_ARTIFACTS_PATH；未配置资源时返回 unavailable/resources_missing。段落选择与来源 hash 保持原义，环境验证与真实科研运行分别出具证据。

解析阶段限制页面批量和阶段队列，减少与本地记忆模型同时运行时的内存占用。只有 Docling 的完整成功结果才能形成来源文本；页面失败、部分成功或状态缺失均记录 `conversion_incomplete`，原始 PDF 保留供诊断或新的合法解析尝试使用。

原生解析逐篇使用当前 Python 的 `edara.pdf_worker` 私有入口，超时由 `pdf_process.py` 限定。该入口不接受任意命令或下载资源。运行目录 `control/parser_processes/` 保留逐篇耗时、退出状态和父子进程内存峰值；这些是资源观察，不是科学通过证据。每篇临时输出在父进程完成处理后清理，原始 PDF 与解析制品保留。主进程异常终止时子进程随之退出，未完成的临时输出不作为成功制品；维护收尾清理该运行所属的遗留临时目录。

## 组件使用与装配

调用方显式创建 Store、注册所需 codec 与领域 validator、保存输入并初始化 TaskRoot，再装配 Capability Pack 和 SkillRegistry。持续执行还要求注册 CONTROL_CODECS、NETWORK_CODEC 及对应领域验证器，并在冻结配置中提供 control 配置。调用 initialize_control 后初始化最小计划；run 复用 step，resume 沿用原额度。`NativeResearchLoop` 的接口以 [源码](../src/edara/agent/native_loop.py) 为准。每个 Skill 的实际契约及装配缺口见 [清单](../evaluation/manifests/agent-skill-inventory-v1.json)。

原生联网装配显式注入同一个 NetworkTransport 到 Loop 和 SearchAdapter。实际 HTTP 请求、内部重试与重定向计入累计额度；未知网络结果保留预留，恢复不会无条件重发。仅准备模型请求便超过冻结额度时，控制层记录预算暂停；收到但尚未科学提交的响应继续保留供复用。

新运行的非金额资源模板按完整 W11／Proposal 长链预留宽裕空间，单次模型输出和正常大型 PDF 也保留余量。它不能替代跨 run 人民币费用账本；既有 run 继续使用创建时冻结的上限，不在原状态上追加额度。

检索请求按单次上限与剩余下载额度中的较小值预留，并据此限制响应读取；不要求每次都剩余一个完整的单次上限。累计额度用尽时由控制层暂停。检索适配器原样传递本地预算和状态校验错误，不重试、不生成提供商故障记录；只有实际外部请求才计入网络次数。

```python
from edara.agent.native_routing import native_routing_context
from edara.agent.proposal_capability_routing import ProposalDesignCoordinator

# store 必须是已初始化计划的本 run v2 Store。
context = native_routing_context(store.view())
coordinator = ProposalDesignCoordinator(context)
drafts = coordinator.prepare_actions(context)
# 草案仍须由 Kernel/Loop 校验和执行；此处没有状态提交。
```

检索和全文端口接受显式构造的 `SearchAdapter`，其网络策略、缓存与额度由调用方提供。`LiveFullTextAcquisition` 的本地 PDF 入口只读取约定目录中的受限文件。正式网络请求和本地原始材料需预先授权；离线测试注入模拟响应。端口不会隐式构建旧运行环境或读取旧配置凭据。

OpenAlex 候选保留论文元数据，只采用符合既有 HTTPS 约束的直接 PDF 地址。首选地址不合格时检查同一记录的其他已声明地址；全部不可用时保留无下载路径的候选，由全文获取报告资源缺失，不改写 HTTP 地址或让一条地址中断整批检索。

最初检索阶段发生已识别的提供商故障时，恢复路线复用原有查询及已验证课题前缀，不要求提前存在 TechnicalAtom。全文获取失败会在新 receipt 中分别记录 HTTP 状态、`Retry-After` 和失败阶段；`429` 表示服务明确限流，`provider_server_error` 表示服务端响应错误，`timeout` 仍按发生阶段解释。只有服务实际返回这些信号时才能据此判断原因，旧的宽泛诊断不能反推为限流。

检索失败按原因分路由。`zero_results` 表示已完成请求但没有候选，才进入查询方向反馈，允许 Policy 改写查询。`rate_limited`、超时、服务端错误和其他提供方不可用表示基础设施问题：先按 `Retry-After` 或现有有界退避等待并重试同一查询，保留原查询、请求身份和失败 receipt；仍不可用时再使用查询中已启用的其他提供方。只存在故障时不以此推断查询不合适；若另一提供方已完成请求且零结果，Policy 可据此修订查询，同时保留故障方的原查询重试。失败提交不自动生成待执行的重试节点。混合结果保留每个提供方的状态，不能因为其中一个限流就把整次检索判为零结果。全部提供方都不可用时，状态是资源阻塞，不是科学上的零结果。

下一轮选择中的每个全文材料显示该来源已有的状态和尝试次数。历史分支的失败用于解释此前发生了什么，历史分支的成功不会让当前分支跳过必要获取。Policy 仍可再次选择同一来源；若真实输入没有变化并重复同类失败，既有停滞检查会要求改变材料或研究策略。

科学 Reviewer、Proposer、Policy 与独立 Evaluator 身份必须与冻结配置一致。已有端口名称包含供应商名称不代表能力探测已通过。未来真实运行的角色配置和最小无研究材料 probe 必须先验证精确模型返回身份、JSON 请求方式及资源限制；不能用历史探测结果证明新请求兼容。

## 调用中断与回溯

原生 Proposal 任务在已有注册集合中增加 `PROPOSAL_CODECS` 和 `validate_native_proposal_transition`，注册 `NativeEvidenceBindSkill` 与 Proposal Capability Pack。EvidenceGraph Pack 显式启用 `native_gaps`，让来源抽取接收具体补证缺口；旧 Skill 契约保留原义。任务目标冻结为 `proposal-prefix` 后，W11 gate 成功会产生绑定节点，最终 Proposal 通过独立检查才结束。

`ProposalModelReviewer` 的 `review_history` 读取接口使用 `proposal_review_history` 和本次准备调用身份。初审没有前次研究自评；复审带上绑定的原问题、修改操作或补证缺口。模型请求验证器重新核对这些内容，恢复复用原请求。缺少该来源绑定不能靠略去问题继续复审。

准备记录保存输入与调用身份；发送后没有确认结果的调用保持不确定。已保存响应的调用在恢复时复用原始字节和 usage，科学拒绝也保留调用事实。收费账本重启后保留不确定预留；仅在 journal 核对保存的响应、原请求身份和 usage 后结算原预留。未知结果不能取消以释放额度，也不能重用原调用身份发送。未启用通信恢复的旧运行保持暂停；新运行可以显式配置 model_call_recovery（edara.agent-model-recovery-policy/v1），默认 retry_delays_seconds 为 [5, 30]。有已落盘的连接中断诊断时，按退避建立最多两次关联的新调用，各自单独预留费用；它不保证服务端仅执行一次。新进程沿用原重试次数和时间，旧不确定费用保留。认证、证书、HTTP 拒绝、科学拒绝和没有中断诊断的进程丢失不进入此路径；实验执行不使用模型通信重试。status 的 model_recoveries 展示关联调用、阶段和退避信息。 对 HTTP 200 流末尾明确返回的 500、502、503、504 服务错误，新代码先保存完整原始流及生成中断记录，再使用同一有界替代调用机制；普通 JSON 错误、HTTP 拒绝和科学输出不进入该路径。错误流不形成 received 科研响应，未知用量继续占用原预留；审计根据原始错误字节重新核查可重试原因。

Policy、Proposer 和科学 Reviewer 的真实响应按前述输出容量等待上限执行。超过该时间且请求已经发送时，保存中断；显式启用通信恢复的新 run 可按关联新调用规则继续，未启用或重试耗尽则暂停为 `model_response_uncertain`。旧 run 不因后来放宽等待时间或增加恢复规则而重发。

恢复使用原 run、TaskRoot、配置与模型身份，复核提交链和读取的内容。固定视图绑定某一 StateRef，不会随 Store.head 更新；继续新一轮应创建新的视图和相应 Coordinator。较旧视图只能解释当时状态，不能被当成当前执行依据。

回溯先定位触发尝试、问题来源和受影响后代，再验证保留前缀，追加 PivotCase 与局部替换。补证挑战、Reviewer verdict 和系统失效决定分别记录。缺少可执行路径、资源不足和科学拒绝分别报告，不删除旧失败来制造进展。

## 资源和维护工具

有统一费用上限的验收使用 `campaign_budget.py`，复用现有收费账本。仓库外 campaign 冻结官方费率、日期、换算来源与研究/独立评价额度；运行配置绑定其路径、manifest hash 和研究额度。调用绑定 run、请求及原预留，跨 run 和重启都不重新分配预算。一个进程持有 campaign 写锁；装配失败或正常关闭释放锁。账本缺失或身份改变时报错，不能按新运行重建额度。

调用数、token 和金额是不同限制：原生暂停分别使用 `campaign_call_limit_reached`、`campaign_token_limit_reached` 和 `monetary_budget_exhausted`。上限调整由维护接口 `extend_campaign_limits` 执行，要求用户授权、原 receipt hash、调整理由和已释放的运行写锁。非金额调整保留原 v1 语义；显式传入 `additional_budget_fen` 追加研究金额时，v2 调整记录保存追加数额、调整前后人民币总额和原始 receipt 字节快照。费率、Judge 账本及所有历史尝试不变，结果不明的预留继续占用额度。新运行的 `billing_policy` 必须绑定调整后的策略；旧 run 的冻结代码与配置不修改，不能用新策略恢复旧运行。`current_campaign_budget` 报告当前授权金额、可用余额、生效的非金额上限和累计 token。

Subject API 使用独立 ledger；追加额度由维护接口 `extend_subject_api_ledger` 执行，要求原 receipt SHA-256、目标上限和原因。接口只允许增加 `max_calls`、`max_cost_microusd` 或 `max_total_tokens`，保存旧 receipt 快照和 amendment，并拒绝覆盖已记录的调整。没有历史调用时直接替换 policy；已有调用时通过新的定价 epoch 保留历史。

`status` 中 `remaining` 的费用是该 run 固定状态下的余额；`current_campaign_budget` 是整个验收批次当前的共享余额，可能包含其他 run 和探测。二者分别呈现，不将当前共享账本写进历史状态。共享费用仍由每次发送前的预留强制约束。费用报告采用冻结的未命中缓存费率上界，区分已确认用量与不确定预留，不声称等于供应商账单。

无研究材料的按价探测由仓库工具 `tools/acceptance_probe.py --config <仓库外配置>` 执行。配置须显式提供精确模型、官方入口、已授权的环境变量名称、请求参数和 campaign 绑定。原请求、响应及费用保存在指定目录；再次执行同一配置只复用已保存结果，不重发结果不明的请求。旧 unpriced probe 保持原版本语义。

原生研究记忆装配向 NativeResearchLoop 及模型端口提供同一个 `NativeResearchContext`，注册 `MEMORY_CODEC`、`CAPSULE_V2_CODEC`、`CAPSULE_V3_CODEC` 和来源/上下文验证器。新决策前同步已提交制品；已有响应恢复直接复用其胶囊。编码器及切分器由运行配置显式注入，本地 BGE 使用自身的冻结段落切分；全文基线须明确选择 `lexical_baseline`，不能作为混合检索通过的证据。

完整模型请求使用明确标注的 UTF-8 字节加消息封装上界计量，不冒充供应商的精确 tokenizer。请求过大时，系统先对完整规范 JSON 输入尝试无损的结构化表示；不额外调用模型，也不增加费用预留或修改科学内容。v3 胶囊记录实际精简后的请求，`context_query` 可以精确还原端口输入供校验与恢复使用。整理后仍超出完整请求或必需来源预算时，记录 `required_context_exceeds_budget` 暂停。此时应分别检查唯一必要内容、可选材料和请求封装，不能把有损摘要冒充完整评审输入。索引、向量缓存和内存连接均为可重建投影，结束运行时关闭上下文对象。

`literature.query.plan` 的 scope、research intent、EvidenceGap、parent plan 和 revision source 已完整进入直接 prompt；其检索上下文只保留捕获 topic 等必要材料，不沿间接 hash 展开整套证据图。这样避免把与查询规划无关的 Evidence statements 和 TechnicalAtomSet 重复装入请求，同时不改变缺口、父计划或修订依据。

原子 Reviewer 请求中的必需科学字段与固定 Skill 输入绑定，完整请求预算和补充检索预算分别计量，原子集合不重复进入检索部分。Evidence 查询计划把焦点和对应原子集完整绑定到 proposer 请求，记忆检索不再重复索引这些直接输入；焦点制品没有可检索文本时也不能因此伪造为当前依据。排查上下文暂停时分别检查二者，不通过增大检索预算掩盖重复装配。初审不加入研究侧自评；复审只增加该评审的已保存问题、合格项及修订要求。恢复复用原请求和胶囊，修改装配代码后的真实验收使用新 run，旧 run 仍由其冻结代码读取。

模型、缓存、wheelhouse 和维护记录保留在仓库外 D 盘；模板使用相对路径或调用方显式参数，不提交本机配置。BGE 资源准备工具见 `tools/prepare_agent_embedding.py`，冻结检索配置见 [可靠性配置](../evaluation/manifests/p24-agent-reliability-profile-v1.json)。基础导入不加载 BGE/Docling，正式运行只使用校验后的本地资源。

实验资源准备使用 `ExperimentResourceCapabilityPack` 显式注入 `resource_root`、本地材料目录及现有网络 transport。资源根必须是 D 盘绝对路径。Skill 只处理 v2 执行卡列出的本地文件和公开单文件：GitHub 与 Hugging Face 地址必须绑定卡片声明的 revision；下载完成后核对实际字节、hash 与版本，并保存内容寻址副本。已存在且身份一致的文件直接复用。缺少本地私有材料时返回 `needs_user`，传输不可用时返回 `unavailable`，实验过程生成的文件记录为 `generated_during_experiment`。只有必需外部材料均就绪时状态才是 `ready_for_coding`。 新隔离运行还注入冻结环境绑定；精确匹配已探测 CPython 或 NumPy 版本的本地依赖可记录为 `environment_available`，无需下载或挂载文件。声明了文件 hash 的材料仍按文件核验。版本不同、未知依赖或数据文件不会因宿主机装有 Python 而被放行。资源未就绪时，Policy 可使用具体缺项修订本次实验设计，或保存需要哪些材料才能继续的暂停说明。

资源准备不会安装 Python 包、克隆整个仓库或获取付费或私有内容。探索实验配置还须显式提供 D 盘 `experiment.resource_root` 和 `experiment.python_executable`；`codex_executable` 必须解析为已登录的本机 Codex CLI。编码固定使用 `gpt-5.6-luna`、`medium`、`workspace-write`，不读取研究 API 密钥，也没有付费 API 回退。Codex 只能修改为该次 run 创建的空实验目录。

用 `tools/build_exploration_basis.py` 从一个只读 v2 run 和课题文件生成本次材料 basis，再执行 `edara-agent run --target exploratory-experiment --topic <topic> --basis <basis.json> --config <config.json> --run-dir <new-run>`。basis 保存源 run、固定 StateRef、代码身份、对象 hash 和原评审状态；新 run 不继承旧完成结论。正式实验前必须存在已接受的实现评审。调试和正式运行分开，正式运行保存 stdout、stderr、退出状态、输出 manifest 和 `metrics.json` 中的原始测量。结果 Reviewer 的结论与 Policy 的后续动作另行保存。

实现评审只要求工程修改时，可以用同一执行卡和资源记录创建新的 Codex 尝试；涉及算法、数据划分、对照、指标或科学预算的修改会生成新的实验设计并重新评审。探索设计评审同时包含设计问题和证据缺口时，Policy 可以先修订属于该策略的设计字段，证据缺口继续保留并在下一次独立评审中重新判断；没有 W11 EvidenceGraph 时不会调用正式 W11 补证路径。实验结果评审后，Policy 选择工程修复、实验修订、补证、扩大实验或停止；前四类会生成对应后续节点，停止则保存实际理由。工程修复输入包含前次结果和日志。补证目前先形成绑定具体问题的开放请求，不能将请求状态解释为已取得来源。恢复读取同一对象和运行记录，不根据新目录内容重写旧尝试，也不自动重启结果不明的正式进程。

`tools/agent_memory_benchmark.py` 使用冻结合成查询集比较检索，不调用生成模型。`tools/state_store_v2_benchmark.py --output-dir <外部新目录>` 仅运行 v2 控制节点增长场景，分别报告热读、提交、审计和控制空间；合成 Store 用后清理，保留 report。该工具不运行 v1，也不证明科研状态或性能目标已经验收。

清理与归档继续使用现有 `tools/artifact_cleanup.py` 和 `tools/artifact_archive.py` 的实际接口。临时测试或基准目录成功后清理；已修复并复验的失败测试诊断用后清理并留 receipt。原始来源、真实 run、失败科研尝试、verdict、模型响应和用户材料属于证据，不按缓存删除。归档只有验证原始内容及恢复闭包后才可替代工作副本。

## Evidence 读取与验收

新原生研究运行在已有 codec/validator 集合中注册 `EVIDENCE_CODEC` 和 `validate_evidence_transition`。`prepare_research_execution_batch` 准备证据变化，Loop 或调用方继续通过既有 journal 事务消费本次模型响应，不单独提交 Evidence 更新。

```python
from edara.agent.evidence_state import read_evidence

current = read_evidence(store.view())
previous = read_evidence(store.view(saved_state_ref))
audit_records = read_evidence(store.view(), include_invalidated=True)
```

固定视图中的来源内容仍经过读取校验；失败应检查对应来源、请求和执行，不删除损坏记录或改写旧 verdict。恢复必须保留原 codec/validator 注册，旧运行不原地增加新注册或补生成 Evidence。原生模型响应已经保存时，沿用相同准备记录和模型请求恢复，预算不重置。

T3 的完整离线示例由统一测试 runner 执行，使用合成来源和固定分支计划。设置 `EDARA_T3_REPORT_DIR` 为仓库外 D 盘目录，可保存 JSON 与 HTML 报告；未设置时只在测试 session 中生成并验证，成功后随 session 清理。该示例不调用真实服务，也不是产品运行入口。

## Stage 1 有界验证

`tools/validate_stage0.py` 复用同一原生运行入口，默认停在短名单；显式 `--boundary stage1` 停在已独立评审的原子焦点。工具只观察边界，不选择研究动作，也不提交 W11 完成结论。首次安装与接口变更进行相应安装检查；普通修复按本轮授权完成必要的语法、导入与契约检查后，在新 run 冻结代码、配置、输入及预算执行真实观察。没有覆盖的离线和恢复分支明确列为未验证。

全文运行应使用获准的 PDF 单请求与累计下载额度，不能照搬仅为检索设置的小额度。原子化选择请求随提交保存，恢复读取原节点和材料；更改代码或模型请求参数后使用新尝试，原 run 继续绑定原安装包。无用测试和构建产物及时清理，原文、解析内容、模型响应及失败科研尝试作为运行证据保留。

Stage 2 启动时，Evidence 查询的原子集合必须与已提交焦点制品一致；不能从全局最近提取结果推断。运行仍绑定创建时的包源码，修复不能通过 `resume` 注入旧 run。工程修复使用新源码身份建立新 attempt，旧 run 的前序检索、全文、原子和评审作为失败证据保留。
## 采集、复核与格式修复

新 v10 探索运行可以在定义和实现资格通过后先采集原始数据。结果导出明确标记采集、复核和科学解释状态；checker 或案例问题只触发对应分支，不重新执行已经成功的采集。格式修复是 Skill 内部的一次短调用，沿用原请求的角色和响应，失败时回到正常研究反馈。所有原始响应、说明和诊断保存在 D 盘运行目录，临时测试目录由统一 runner 清理。
