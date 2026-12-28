# trading-system

[交易研究工作台｜产品介绍与使用说明](docs/user-guide.md) · [Slack 安装审批与首次送达清单](docs/governance/slack-approval.md) · [盘中预测](http://127.0.0.1:8769/#live) · [每日跟踪](http://127.0.0.1:8769/#day)

**本地分析工作台**　已配置的 Mac 双击[启动分析工作台](desktop/start-analysis.command)，或在仓库目录运行 `./trade start --reader --fetch-daily --require-active`，打开[工作台](http://127.0.0.1:8769/)选股，在[方向与公司](http://127.0.0.1:8769/#research)查看调权结果。运行 `./trade replay --reader` 后在[回放评估](http://127.0.0.1:8769/#report)查看逐日覆盖与配对结果。用 `./trade stop` 停止，使用原启动命令继续。详见[安装、命令和恢复](docs/runtime.md)。只作本机研究，自动收件仅限已启用的来源，不连接交易账户。

## 既有只读研究台

打开[收盘对账](http://127.0.0.1:8765/#sessions)可查看已核区间的逐日时格、停报、未观察和来源修订。须使用本人 Mac 上配有[核验快照](milestones/M6/session-receipts.md)的版本。

**在已配置的 Mac 上使用**　双击 [启动研究台](desktop/start-research.command) 打开 [本机研究台](http://127.0.0.1:8765/)。浏览器里可看候选、每日核对、历史训练和实钟停报原因。运行包、有效期与重启说明见[使用指南](milestones/M4/browser.md)。

[存储与恢复](docs/governance/storage.md)说明如何区分代码交付、受控研究制品和本机运行集。公开仓不提供真实数据包。

[幅度校准](milestones/M6/amplitude.md)在原回放时钟上逐日收缩均值，固定原波动尺度。同一包可查看已有十五项研究和幅度、误差、零倍率日、区间覆盖与同格基准。

[六分钟误差分解](milestones/M6/score-attribution.md)逐日对比预测中心与波动尺度各自对概率评分的影响，保留原始时间和缺报位置。

[分时风险](milestones/M6/phase-risk.md)给已有研究台追加一条可选轨道，按月查看预测区间、实测覆盖、对照误差和逐日参数。历史开发检验不产生交易信号。

[盘中前台核验](milestones/M6/foreground-audit.md)减少同一格内重复检查，同时保留消息时钟和独立核账。[夜间记录](milestones/M6/close-log.md)按同一次登记区分停报和未观察。

[开盘至收盘检验](milestones/M6/preopen-study.md)沿用日频训练与复盘，在同一风险下核验前一交易日的日内信息。可查看两个训练截止的逐月结果，另可在开盘前封存一次本机研究问题。只做诊断，无正式预测或交易。

[个股波动](milestones/M6/stock-volatility.md)在现有研究台增加六分钟预测的风险校准对照。可逐日切换全部时格、非重叠时格、零收益及市场基准。仅限本机开发研究。

[前台影子日志核对](milestones/M6/foreground-audit.md)支持同一交易日批次内复用内容未变的消息校验。无定时任务，不回填错过的格。半日市按交易所日历切换。

[六分钟均值校准](milestones/M6/center-calibration.md)可在现有研究台逐日查看同格预测、命中、误差、区间与两种基准分差。只使用封存研究前缀，未改变真实预测或开启交易。

[政策窗口](milestones/M6/policy-intervals.md)在历史回放页增加预定事件与全日切换。可逐日检查学习倍率、区间启用、两档覆盖、宽度及遗漏代价。校准研究不改变方向预测，不计前瞻日。

[日频组合与状态恢复](milestones/M6/daily-pool.md)在历史回放研究台加入等风险比较。选择「日频组合」后拖动日期，可检查权重、当日与年内误差、方向、区间覆盖和对基准分差。研究输出仅存本机。

[连续风险研究](milestones/M6/risk-bands.md)复用原有回放循环，在三个可用历史区段间连续继承模型和校准状态。只调整六分钟分布宽度，输出逐月结果、分年统计与本机「风险校准」轨。未经前瞻验证，不进正式评分。

[本机配对研究台](milestones/M6/paired-desk.md)在历史回放增加成交方向和尾盘增量。可切换全日底模、相同可核时段的候选对照与固定六分钟抽样，查看当日和截至当日的年内分差、命中、误差、覆盖和训练版本。仅供离线研究。

[成交方向的历史对照](milestones/M6/flow-study.md)按交易日推进。冻结底模和扩展模型的同格预测后才核对标签，输出月报、校准、缺口和独立重载凭据。无真实影子计日或自动交易。

[LIVE-01.24 历史回放性能核对](milestones/M6/paired-runtime.md)覆盖同窗拟合复用、五秒档案逐点回退、可选依赖检查和原结果一致性。

[双路采集核验](milestones/M1/sample-receipts.md)按原始请求、实收结果和报道分别复查。收件有返回、可见部分正文与准入是三种状态。研究和影子只读既有回执。

[前瞻对账](milestones/M6/forward-session.md)在证券目录校验失败时保留真实缺失与停报。目录失败不会授予场所身份、基准冻结、预测或计日资格。

[LIVE-01.21 尾盘因子](milestones/M6/late-session.md)沿用训练与回放机制，连续跨年更新。先封每次预测再反馈，输出日均对数分、同格对照、两档实际覆盖率、逐日月报和限定研究用途的模型恢复件。

[LIVE-01.20 历史调参对照](milestones/M6/study-desk.md)在本机研究台中增加早期参数对照、跨期复验和个股日频调参。研究数据分轨，原有独立测试与前瞻计数不变。

[LIVE-01.19 个股日频参数对照](milestones/M6/daily-tuning.md)提供开发期按日再估、持久化、恢复、误差归因、十项配对和本机月报。状态仅限研究，后续受保护数据不参与估计。

[LIVE-01.18 跨期回放](milestones/M6/transfer.md)在另一段已锁交易日历从空状态运行现有训练流程。按相同格的收益、波动和覆盖分列评估，只供历史研究。

[盘中风险、均值和训练速度](milestones/M6/intraday-tuning.md)分别衡量已闭格更新、收益收缩和拟合加速。价格原版、收益均值和区间覆盖各有独立对照。

[历史新闻的观察边界](milestones/M6/observations.md)把原稿、转载、第三方看到和真实收件分开，按原研究日历核对后续标签可得性。

[本机研究台的历史回放](milestones/M6/historical-desk.md)可对照早期年度、训练版本、分时误差、实际区间覆盖和预告时点。仅支持已核本机离线包。

[早期市场逐日回放与同步时钟核验](milestones/M6/early-market.md)提供跨年预热、逐月风险核算和独立的时间戳覆盖检查。压力回放不含实际操作，也不更新封存测试。

[预定公告时点的风险回放](milestones/M6/scheduled-risk.md)按预告安排观察六分钟波动率。月报分别列提前预测、整点预测、普通日同钟对照和两套独立区间。

[六分钟波动率研究](milestones/M6/slot-scale.md)在本机历史回放的“挂量校准”页下方分开显示同一均值下波动率的效果，以及同一波动率下收益均值的效果。可核对绝对与标准化两套 ACI 的逐日覆盖分母。

[个股分钟对照月报](milestones/M6/market-pairs.md)复用已封存的开发期预测，按同一格末对比个股、零收益和市场 β。每月可查看预测分差、区间、误差和缺口。结果仅保存在本机。

[发行人档案回放](milestones/M6/filing-replay.md)接在历史回放的日线页下方，显示截至当天的交叉核对、首次匹配和当期可核财务分项数。第三方时间只用于隔离研究，不改变训练版本、冻结成绩或影子日。

[逐格校准与挂量研究](milestones/M6/depth-replay.md)在原训练程序里检验一个预先登记的候选。Mac 研究台的“挂量校准”可以逐日查看加入前后的对数分差、独立零预测对照、训练版本与有区间的样本数。历史研究不增加前瞻日。

[逐日与月度复盘](milestones/M6/system-replay.md)覆盖历史新闻截止、三周与周末检查、预测封存、同期限对照、因子配对和缺口。研究台另可查看按两分钟格末预测随后六分钟的市场中间价。缺成交与板块资料时，个股预测保持停发。

[按交易日回放](milestones/M6/replay.md)复用现有训练、日线收缩和六分钟计算。在本机研究台进入“历史回放”可选择日期，查看当日版本、区间覆盖、方向命中、误差和零预测对照。历史训练、已看冻结期与实盘分开。

[隔夜与日内分段训练](milestones/M2/raw-segments.md)重用分层基线的计算逻辑，在已核历史原价上分别看隔夜残差和开盘至收盘误差。结果仅供回顾。

[日线留出核验](milestones/M6/closed-holdout.md)可验证在收益区间开始前就已封存的独立研究参数，保留未来两次收盘的实际到达时钟。缺一档、版本冲突或标签尚未成熟时不给出分数。

收盘后可在本机运行[日线滚动训练](milestones/M2/closed-training.md)和[六分钟样件评估](milestones/M6/history-fit.md)。两条入口只检查历史拟合与误差。真实训练文件、模型参数和回执保留在本机，前瞻计日仍须逐日核实。

[查询供应商更新目录](milestones/M1/source-catalog.md)可以核对本机已有日线和源端完整交易日，分别记录本机观察、源端更新与预计刷新。目录不可替代实际行情。

[收盘与夜间对账](milestones/M6/close-log.md)核对原始回件、停报格和截止时点，同步复核手动更新的永久日记。未到的行情留缺，真实收件与有效日分别记。

[核对实际输入](milestones/M6/observed-run.md)可重读日线、停报记录和两路新闻，生成首日开盘前的本机对账快照与 QA 待核件。回放和待核件均不给影子日计数。

[打开本机影子对账说明](milestones/M6/shadow-report.md)可查当前连续天数、停报与空缺、原价日线核对和两路新闻覆盖。报告离线生成，不含原文和标的。

## LIVE-01　真实采集与前瞻影子

[本机运行与对账](milestones/M6/forward-session.md)从受控来源、原始回执和实际运行时钟开始。先看[新闻双路](milestones/M1/news-routes.md)、[日线对账](milestones/M1/history-panel.md)和[基准预登记](milestones/M6/daily-capture.md)。[逐日核算](milestones/M6/live-streak.md)分别列出采集缺口、已成熟的基准、配对和三目标共同交易日。历史原价与停报记录不能替代真实预测。规则和参数见 [LIVE-01 时钟](milestones/M6/live-clock.md) 及[台账](DECISIONS.md)。本机只读研究，不发订单。

[周度估计和每日校准](milestones/M2/weekly-daily.md)可离线复核隔夜与日内基线、事件响应、两档区间和只读先验候选。[盘中因子](milestones/M3/factor-delivery.md)核三路分钟原件并复算标准化，入口仍只给离线诊断。缺件停报，不把算术用例记成真实预测。

[四档分钟同步复验](milestones/M6/split-replay.md)在本机交叉检查独立提供的一分钟与五分钟数据，保留缺格和时段外记录。真实样件不随仓库分发，不用于预测或有效日计数。

[Mac 研究台 v3 和手动更新](milestones/M6/manual-update.md)可在本人电脑查看研究总览、每日跟踪、公司资料与当次停报原因。缺省离线检查。手动更新只取经核准的缺失日线、证券目录和停复牌，不会延长新闻和评分有效期。

[内部分钟回放验收](milestones/M6/minute-audit.md)可对授权的真实样件核验完整日历、分钟缺口、历史波动、K 线和六分钟观察。结果仅作工程验证。

## Mac 研究与影子检查

[运行说明](milestones/M6/desk.md) · [运行参数](config/parameters/README.md) · [日志核验](milestones/M6/journal.md) · [缺陷与回归](docs/defects.md)

本机可读候选研究、来源索引、日线图、每日观测、分层诊断和停报原因。实际运行由有原件的本机独立封存，公开克隆可运行工程测试。缺当前分钟输入和经过核查的先验或模型时只登记缺口。无下单通道。

投资研究与预测提醒系统。M0–M6 工程版已合并并打标。运行状态按实际数据核验。[监工抽核与缺陷修复](docs/defects.md)记录已知限制。系统只提示，不自动下单。

[免费日线](milestones/M1/feed.md) · [官方时钟](milestones/M2/clock.md) · [部分池化](milestones/M2/hierarchical.md) · [时段因子](milestones/M3/seasonality.md) · [同单补件](milestones/M1/supplements.md)

## 本机使用

[Mac 研究版](milestones/M4/mac.md)可从应用直接查看单独核验的本机候选包、逐项追溯原件和试调六项权重。包与原始材料均不随仓库分发。下方三个正式页面在没有获准投递时显示空态。

[研究总览](web/index.html) · [每日跟踪](web/daily.html) · [盘中预测](web/live.html) · [使用手册](docs/manual/pages.md)

从仓库根运行 `PYTHONPATH=src python3 -B -m trading_system.review status` 核对当前参数和权限。该命令不读取业务文件、不联网。其他检查见[运行核验](docs/operations/checks.md)。

在仓库根运行 `PYTHONPATH=src python3 -B -S tests/m1/desk_probe.py`，可用匿名控制数据演练[多刊申请、逐步提示和封账对照](milestones/M1/desk.md)。无需账号。不会打开新闻或登记材料。

## 当前交接

[Skill1 搜索工作台](milestones/M1/desk.md) · [静态检查命令](milestones/M1/ax-input.md) · [映射缺口](milestones/M1/ax-gaps.md) · [原位复核](milestones/M1/held-screen.md) · [逐卡开销](milestones/M1/held-cost.md) · [分刊时限](milestones/M1/publisher-review.md) · [多刊多词](milestones/M1/sequence.md) · [前台原字段](milestones/M1/ax-cards.md) · [未知标题分拣](milestones/M1/headlines.md) · [首屏与工作单](milestones/M1/operator.md) · [总账转整理表](milestones/M1/route.md) · [读后整理](milestones/M1/editorial.md) · [缺项和拟稿](milestones/M1/draft-checks.md) · [财报位置核查](milestones/M1/statements.md) · [原件分源封存](milestones/M1/field-seals.md) · [财季签前核对](milestones/M1/fiscal-drafts.md) · [财季与证据](milestones/M1/fiscal.md) · [原件、时点与核销](milestones/M1/evidence.md) · [工程边界](AGENTS.md)

[M5 停发与换格](milestones/M5/build.md) · [M4 研究页](milestones/M4/build.md) · [M3 盘中模块](milestones/M3/build.md)。无已核数据时仅显示空态。

[Part 1 建造与复验](milestones/M2/build.md) · [M1 工程交接](milestones/M1/handoff.md) · [M1 草稿](https://github.com/Kaizhongmu/trading-system/pull/2)。各环工程独立验收。正式运行走单独审批。

[M0 合并记录](https://github.com/Kaizhongmu/trading-system/pull/1) · [Q02 上游交接](milestones/M1/upstream.md) · [评分预览变更单](docs/changes/Q02-CR01.md)

上游交付顺序为方向选择、公司研究、评分快照。首轮方向由 Mu 选择，后续由监工代选。名单、评分与来源由团队按证据核定。进入 [M1 构建和验证](milestones/M1/build.md) 或 [Skill1 采集流程](.agents/skills/skill1-intake/SKILL.md)。团队验收后可继续下个模块。真实投递和发布仍未放行。下列 M0 材料按当时阶段保存。

## M0 审阅入口

[专业监工流程](docs/governance/supervision.md) · [独立审查、依据与修复单](milestones/M0/supervision.md) · [项目调度说明](AGENTS.md)

| 需要了解的内容 | 入口 |
|---|---|
| 当前授权、R01–R05 执行口径及 R06 代选 | [决策台账](DECISIONS.md) · [早期 Q、R 备选记录](docs/review/03-待确认事项.md) |
| 系统流程、数据边界与失败处理 | [总览](docs/review/01-系统理解.md) · [模块对照](docs/review/02-M0契约草案.md) · [消息契约](contracts/README.md) |
| 参数与来源 | [S01–S73、补充建议及文献](docs/review/04-首批参数表.md) · [参数状态](config/parameters/README.md) · [来源审批表](docs/review/05-GitHub方案.md) |
| 验收与恢复 | [本环范围](milestones/M0/scope.md) · [对照表](milestones/M0/traceability.md) · [证据](milestones/M0/evidence/README.md) · [验收单](milestones/M0/acceptance.md) |
| 接手续作 | [进度](PROGRESS.md) · [记忆](MEMORY.md) · [交接单](milestones/M0/handoff.md) |

公开仓库仅保留可公开的工程资料和受控引用。请勿在提交、Issue 或 PR 中粘贴账号凭据、付费原文、行情或真实回归样本。当前无生产配置，无数据源接入或交易操作。
