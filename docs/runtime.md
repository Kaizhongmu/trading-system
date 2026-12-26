# 本机投资研究工作台

已有虚拟环境的 Mac 双击[启动分析工作台](../desktop/start-analysis.command)即可启动计算进程并打开浏览器。重复打开复用同一进程，保留它原有的权限与设置。终端也可从仓库顶层执行下面两行。

```sh
./trade start --reader --fetch-daily
./trade status
```

启动或查询状态会实际读取一次同一实例的首页。`desk_read_at` 是读取时刻，不代表行情有更新。若显示 `DESK_UNAVAILABLE`，请检查本机日志，避开签发时段，用 `./trade restart` 加上原来已启用的参数重启。无需删除数据。

打开[工作台](http://127.0.0.1:8769/)。首次使用点「选股与设置」，输入一只关注股票、不同的市场与板块基准、可选同业与方向。保存后先显示研究预览。首次完整先验从有合格输入的夜间准备开始。报价缺失或停报时不会沿用过期预测。

| 页面 | 操作和判断 |
| --- | --- |
| [方向与公司](http://127.0.0.1:8769/#research) | 看两路采集、趋势依据、公司和缺项。改六项权重看排名变化，保存前可还原。原始评分留在原版本。 |
| [每日跟踪](http://127.0.0.1:8769/#day) | 查事件、失效条件、两日行情、可用时间、日卡版本与缺项。预览、正式冻结的研究卡和独立标签分开。 |
| [盘中预测](http://127.0.0.1:8769/#live) | 查已结束交易格预测的未来六分钟涨跌、概率、风险和分项。未过期才显示实时值。回放可按日期和时格核对历史。 |
| [回放评估](http://127.0.0.1:8769/#report) | 切换运行名和目标，逐日看实测与缺失、冻结和更新版配对差异。点击日期查看当时的工作台。 |
| [运行记录](http://127.0.0.1:8769/#log) | 看下一任务、收件、复核、拒绝原因、用量、实钟影子日和恢复条件。选择「本机研究」返回实际时钟。 |

启动时带 `--fetch-daily`，保存选股或点「更新行情」会后台读取明确选择的证券日线。连续换股只保留最后一组待取代码。「日线已到」表示最近已收盘的交易日有合格记录，最新请求是否成功单列。图上留空表示缺日或口径不一致。原价包含公司行动的影响。未开启时仅重读本机已有资料。回放页面和评估页的「重新读取」不会触发实钟取数。

休市时，方向页展示最近收盘、最多 21 个交易日的日线和成交量。每日页列出同业及两路基准。夜间准备、非定时试算和当日启用的先验分别标明。已锁定的当日设置保留至当日结束。盘中页可查看旧版匿名历史研究，打开时复核发布清单、审查摘要、应用文件、投影、截止日、样本和有效期。无原件或核验失败只影响该区。每六分钟取一次的历史样本属于每两分钟取一次的子集，不能合并计数。跨研究也不应相加。此区不写预测、学习或影子记录。

在「每日跟踪」的「历史日卡与实际值」中按日期核对同一运行的估计、实际价格、误差及下一次使用。切入单次回放的当日视角后，点「查看事后结果与后续模型」另读事后记录。预测页面的时钟仍保持原位。当前选股与默认回放不一致时，请在环境菜单选取对应回放。

在「盘中预测」的「按股票和时格复盘」中选择已审的历史研究股票、开发日和格末时刻，核对已闭行情、四项贡献、当时使用的模型、六分钟目标和更新生效日期。详见[原个股样本](runtime-history-point.md)。本机另有获准的三路原始导出与独立核验端时，可使用[分钟采集](runtime-minute-producer.md)对应的 `--minute-producer`。原四对象停报观察保持独立。

「方向与公司」的历史方向能展开原始报道依据、观点归属和失效条件。试阅公司可逐项核对权重、分项理由和来源。「每日跟踪」按原登记日显示历史公司更新。两者均独立于本期复核和回放输入。

本机历史按当日锁定的标的筛选，日卡和盘中时格可以跨日查询。受核影子使用[独立接入说明](runtime-approved-shadow.md)与[盘前原件](runtime-approved-daily.md)，沿用同一页签，保留研究和旧观察各自的边界。

## 安装与服务

全新目录用 Python 3.11 创建虚拟环境。已有环境不要重建。安装需要能读取指定依赖的来源。测试中的浏览器检查另需本机 Playwright 和 Chrome。前台原文核验另需 macOS、Swift 编译器和既有权限。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-runtime.txt
./trade --help
```

```sh
./trade stop
./trade start --reader --fetch-daily
./trade restart --reader --fetch-daily
./trade verify
./trade streak
```

启动只监听本机 127.0.0.1。已运行时 `start` 不改变开关。换来源用 `restart` 或先停再启动，重启需再写所需开关。`./trade serve` 可在前台运行。服务随进程运行，不设开机项。关网页不影响服务，电脑休眠或进程关闭期间无法按时采集。重新启动后，从持久化记录恢复选股、模型、拒绝、待结算预测和已完成任务。错过的格只记缺口，不能追发或抵扣影子日。重复任务的消息、标签和完成标识在同一事务提交。

- 仓外默认目录为 `../本机上线/分析工作台`。`local/journal.sqlite3` 是本机研究账，`replays/运行名` 为独立历史账，`service.log` 留进程错误。旧资料在 `../本机上线`，只读访问。可分别用 `--root`、`--archive` 指定新工作目录和既有资料根目录。并行服务另选 `--port`，操作同一服务须沿用相同目录与端口。
- 私有目录归当前用户且权限 `0700`，配置和证据用 `0600`。使用本机实路径。不要把真实材料放进公开仓库、共享盘或日志。程序没有券商、下单、付费 API 或正式发布接口。
- 命令行选股也可用 `./trade select --config "$HOME/private-research/settings.json"`。字段见 [selection](../src/trading_system/runtime/book.py)。命令行等价入口为 `./trade select --symbol "$STOCK" --market "$MARKET" --sector "$SECTOR" --peers "$PEER" --minutes 2 --weeks 3 --cohort 21 --weights 25 15 15 15 20 10`。可省略同业。六权按壁垒、增速、盈利、成熟度、需求契合、Rule of 40 排列，须精确合计 100%。每格支持 1、2、3 或 6 分钟，预测期限均为六分钟。

### 命令未完成时

`./trade status` 只在本机端口明确拒绝连接时返回 `stopped`。当前环境限制回环访问、连接中断或超时时，状态未知。请在允许访问本机的终端核实状态，再决定是否重启。`DIFFERENT_WORKSPACE` 表示端口上的工作台使用了另一个目录。停机前会再次核实工作目录。`PORT_OCCUPIED` 时检查端口或改用同一组 `--port` 参数操作新实例。

命令失败时，从标准错误读取错误码和中文提示，退出码为 2。`CODE_CHANGED_NEW_RUN_REQUIRED` 时保留原目录，在原版本恢复，或对新版本另起回放。`RESTORE_NEW_ROOT_ONLY` 时指定没有现有账本的新工作目录。`NO_OVERWRITE` 时原有目标保留。服务端详情只查私有工作目录内的 `service.log`。

## 输入和时钟

[同一套控制器](../src/trading_system/runtime/engine.py)处理本机与历史任务。按交易所日历和美东时区，07:10、23:50 收件。周五和周日各自 23:59 保存版本，周一先验 v1 取周日截止。盘前 08:30 若符合条件另存 v2，09:00 锁定当天版本。盘中在格末后 8 秒核对，10 秒内交付，收盘前无法覆盖六分钟的格仅结算。收盘后一分钟复核，夜间运行学习、候选检验与训练，23:59:45 日结。休市日保留日历、收件与适用的夜间任务。

| 开关或命令 | 能力和限制 |
| --- | --- |
| `--reader` | [双路研究](runtime-research.md)中只读已存七刊题卡，不能证明全文覆盖。前台单篇另见[原文核验](runtime-apple.md)，批量制单、逐件批准、前台核验和断点见[七刊计划](runtime-apple-batch.md)。 |
| `--fetch-daily` | 对选定代码发起匿名 HTTPS 日线请求，保存原始响应和接收时间。免费源的未复权历史只用于价格诊断。不会补分钟，也不会把旧行情的交易日当成本机收件日。 |
| `--collect-originals` | [研究交接](runtime-briefs.md)处理当日草稿的获准公开原件，每件尝试一次。`./trade briefs` 查看待核与交付状态。 |
| `./trade financials` | 从本机已授权的一对原件或获准公开地址生成 [SEC 财季待核材料](runtime-sec.md)。 |
| `--public-filings` | 仅读本人私有 `sources.json` 核准的 SEC 或发行人索引。一次收件用 `./trade filings`。 |
| `--subscription` | 明确开启才使用已登录的 ChatGPT 订阅低频检索，可能把关注股票代码发往公共资料检索。检查用 `./trade subscription-status`。额度未知或剩余不超过 5% 时拒绝新批。盘中和回放均不调用。 |
| `--prior-producer` | 用[独立原件](runtime-prior-producer.md)在盘前生成待复核日卡。不会代替审核。 |
| `--minute-stream` | 自动读取[三路逐行原件](runtime-minute-stream.md)。已分文件的源用 [`--minute-producer`](runtime-minute-producer.md)。 |
| `--approved-shadow` | 按[核准影子说明](runtime-approved-shadow.md)读入盘前原件及逐格独立回执，显示预测和同窗误差。 |
| `--feature-producer` | 含 `--approved-shadow`，从当天获准分钟和冻结历史生成待核特征，仍需独立回执。 |
| `--minute-bridge` | 仅收[独立核准的同步分钟源](runtime-minute.md)，还需每日许可和 `minutes.json`。无源、缺路、迟到均不能发出相应预测。 |
| `./trade library --file "$BOOK"` | 按[学习登记规则](runtime-signals.md)在本机提取授权 EPUB 的文字，逐章定位并登记可检验假设。没有分析插图时明确保留限制。 |
| `./trade daily-evidence --last "$DAY"` | 查指定日频发卡的候选证据要求。`./trade streak` 独立核对[实钟登记、原始账和共同有效日](runtime-streak.md)。 |

### 私有文件交接

`./trade import --file "$INPUT"` 或在运行目录 `inbox` 中原子交付 `.jsonl`，每行一个 UTF-8 JSON 对象，整件核对成功才入账。保留时区的 ISO 日期时间，外层 `available_at` 为真实可知时刻。本机新导入另保留来源时间，最早从实际接收开始用。相同文件按内容去重。仅测试环境可有 `fixture=true`。回放只接收有当时证据的真实历史文件，不得把今日整理时间回填到历史。

- 价格行顶层有 `kind,symbol,source,day,available_at`。`daily`、`minute` 另需 `open,high,low,close,volume` 和适用的复权元数据。分钟还需 `start,end`，只接已闭的完整一分钟。指数无量必须明确按指数契约登记。`pre` 单列 `observed_at,pre_bps`，不混入开盘后值。
- 研究件用 `kind=news`，分析、复核和修订在 `record` 内分型。详见[研究收件](runtime-research.md)。`event_trade` 的 `record` 包含 `event_id,at,available_at,verified_ref,adjustment,adjustment_version,first_executable,interruptions,symbols,adjusted`，须三个不同对象、首个可成交点、同一调整口径、无中断。未提供独立可追溯的依据，禁止用收盘价代填。
- 日频规则见[三阶段估计](runtime-daily.md)及[前向比较与日频影子](runtime-daily-shadow.md)。盘中 `flow_evidence,cost_evidence,execution,review_receipt` 分开交付，见[因子、训练和复核](runtime-signals.md)。`record.verified_ref` 是外部依据引用，无法单靠一个字符串证明来源真实。可执行行情的授权与独立复核仍由供数方负责。

## 隔离历史运行

在工作台顶部点「按日回放」，选择本机已保存的关注股或同业，再选已收盘的美股交易日。日期以美东为准，默认取最近收盘日。回放含结束日在内的 14 个自然日，按早收、休市、周末任务和实际收件时刻推进。换到同业只在该次隔离运行中与原关注股互换，不改变本机选股、基准或权限。仅使用已有输入，不发起行情下载或订阅检索。当前页面选股和主视图若不一致，窗口会明确列出本机组别。

- 本机若有核验链完整且仍在有效期内的原研究名单，会在下拉框追加「名单日线」。仅使用原名单中的分组、市场和板块映射。从原收件核验后开始制卡，早期日线可预热，核验前不发卡。保留停牌、失效与退市限制，不用试阅评分或新闻增加收益，不使用分钟价格。保留实收的停牌、复牌时间，并在日标签核对时排除有中断的窗口。名单中的同业停牌、退市或资格失效会阻止制卡。同业资格恢复后按可用时点重新评估。新运行不改变主视图和本机配置。历史筛查不能证明当前交易资格。名单失效后不能新建该组研究，已封存的回放仍可按日期查阅。
- 点击「运行两周回放」后可关闭窗口。再次打开可查看进度。重启时若原输入已保存，原标签页重新载入后可「继续上次回放」。程序或运行环境改变要使用原版本恢复，或重新运行。附带股票和日期的运行名也可用下文终端命令恢复。
- 完成后可打开当日日卡、时格和评估。原预测与事后标签分开读取。当天无卡可打开「查看当日缺项」。日期和时格中「标签未通过」表示原登记时间无法核对，未计误差。单条事件标签未通过不影响独立可核实的价格结果。
- 未设置默认回放时，评估页按运行名打开唯一一份可用报告。若有多份会提示选择。首页优先保留关注股最近收盘日的原回放。已有默认报告时，查看同业或更早的日期不会将其替换。到「回放评估」按运行名切换。一次只运行一份页面回放。相同在途提交返回同一进度。
- 测试入口为 `tests/runtime/test_replay_request.py`。在独立的本机副本，可用 `tests/runtime/browser_replay.py --port "$PORT"` 跑已收齐实际结果的关注股及同业，检查两种屏宽的选择、刷新、回传、独立复算和返回。本命令在该副本中写入新回放。

也可从终端运行。先保存选择。运行以下命令会建立新的唯一运行名，并打印日期、核验结果及 Markdown 报告路径。记录输出的运行名供后续使用。

```sh
./trade replay --reader
./trade report
```

```sh
./trade verify --run "$RUN"
./trade evaluate --run "$RUN"
./trade resume --run "$RUN"
```

默认以最近一个已收盘的美股交易日为终点，取连续 14 个自然日。自选区间需同时给 `--first YYYY-MM-DD --last YYYY-MM-DD`，可重复给 `--file`。除了首日冻结的本次研究设置，历史环境不继承本机的候选、实时评分或影子结论。[初始化期](runtime-warmup.md)按**首次可知时间**回溯，所需窗口、实际可得和缺项写入 `plan.json`。历史运行无需联网，禁止用今天的榜单、行情修订或后知标签反推旧版决策。

`resume` 按原输入、代码和依赖版本从已提交任务继续。重新执行已完成的运行会重核一致性。版本或证据改变时保留旧目录，另起新运行名。`verify` 检查账和原始报告，`evaluate` 从已存预测、行情和独立标签复算并核对 `evaluation.md`。`report.json` 记录逐日缺口、各目标分数、同样本差异与净额资料。只在证据齐全时计算费用后结果。历史样本、停报和夹具全部计零实钟影子日。

## 备份和恢复

```sh
./trade backup --location "$NEW_COPY"
./trade restore --location "$NEW_COPY" --root "$NEW_ROOT"
./trade verify --root "$NEW_ROOT"
```

路径均须在公开仓外。备份生成本机研究账一致快照和 `receipt.json`，检查摘要及记录链，只能恢复至新的工作目录。配置、外部源原件、学习书籍、核准材料、回放目录和程序版本需另行保全。核验通过后可用 `./trade start --root "$NEW_ROOT" --port 8770` 在恢复目录继续运行，勿与原服务同时收同一批上游资料。

日结备份先在本机核验。可在 `backups.json` 的 `directories` 中配置两个 `/Volumes` 下的专用目录。程序要求两块与本机和彼此均不同的外接加密 APFS 物理介质，复制后各自回读。未成功则明确记录缺口。同盘副本只证明恢复路径可用。30 日后列入复查，不自动销毁原件或删账。未挂载介质时不能声称独立双副本已完成。

## 工程复验

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m unittest discover -s tests/runtime
node --check web/console.js
python3 tests/runtime/browser_check.py --replay
```

另可用 `PYTHONPATH=src:tests/runtime .venv/bin/python -B tests/runtime/browser_scope.py --driver "$PLAYWRIGHT_PYTHON"` 在独立临时测试账上检查公司出处、方向和未上市标杆。指定的 Python 环境须可运行 Playwright 与本机 Chrome。

上方代码块最后一条须本机已有完整回放和运行中的服务，使用隔离浏览器，在桌面及窄屏检查。测试的行情、回执和模拟调用均不计入实测表现。详见[缺陷和回归](runtime-defects.md)。
