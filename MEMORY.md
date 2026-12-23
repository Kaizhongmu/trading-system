# 接手必读

**LIVE-01.17。** [盘中参数研究](milestones/M6/intraday-tuning.md)的固定比较沿用已核训练版本，禁止把重载计为新的训练。另一个时期须从空状态独立重跑。拟合加速与每日统计提速分开计量。模型区别风险、均值和区间，用已核分母。

**LIVE-01.16。** [第三方时点](milestones/M6/observations.md)只验证观察范围与原价核对。数字字符串匹配、分类、正文语义分别核实。验证后仍须保留无历史版本、无实收和复权未核的缺口。

**LIVE-01.15。** [研究台](milestones/M6/historical-desk.md)离线投影增补以含时段尺度的父包为准。须在挂载前核模板，挂载后只从页面交互查状态。不可跨年累计压力期指标，不得将早期行情的研究拟合接入实际预测。

**LIVE-01.14。** [重放和时轴](milestones/M6/early-market.md)均无投递权。较早年份研究保留单独的日历、时段状态、延迟入账队列和复算回执。后验取得的时轴样件不进训练，目录时段与原件实际日期分列，价格和对应数字不得解读。

**LIVE-01.13**　[预定时点回放](milestones/M6/scheduled-risk.md)的输入只有预告及原价格轨道。事后声明按印刷分钟另查，不能输入行情路径。两边的 ACI 分路累计。普通日高斯分布相同也须核区间。

**LIVE-01.12**　[六分钟尺度研究](milestones/M6/slot-scale.md)只依赖既有开发期价格预报。恢复必须核原协议、原运行和新运行。先按交易日切隔离，再排短市。无预测的有效拟合日、已发无结果和区间未成熟分别报。新增卡只复用已核页面数据，不能为出图重开独立留出。

**LIVE-01.11**　复核[个股分钟基准](milestones/M6/market-pairs.md)时只经开发期清单读原预测与收盘件。不调包含留出的完整载入或复演。市场收益不能用未来实现值，价格缺失的后缀不能剔除此前成立的个股预测。按当时个股尺度比较，旧零尺度另列。

**LIVE-01.10**　按[发行人档案交接](milestones/M6/filing-replay.md)核对版本、资料交集与五类时间。S60 禁止把受理或读取台账直接当作首见。仅有通知、只有条款及后续确认的材料均留待核。三周分项与完整打分分列。重用上一期四季数字不增记新证据，真实账保持原锚。

**LIVE-01.9**　[挂量检验交接](milestones/M6/depth-replay.md)记录单独的预登记、来源、日序、配对、加载与复算边界。二值挂量不作 OFI。按有区间的格数计算 ACI 覆盖率。研究中对零分差与新增项自身的分差是不同问题。禁用已经看过的样本冒充独立留出或真实有效日。

**LIVE-01.8**　按[历史回放交接](milestones/M6/system-replay.md)恢复。S57 的第一版隔离，不得重建首跑覆盖原件。第二版只供敏感性复核。严格按已核首见切分新闻、隔离日不移动，标题不定向。不能用日线、报价或异期样本替代同期股票六分钟预测。继续追踪实收来源、正式签件与真实有效日。

**LIVE-01.7**　按[HIST-03](milestones/M6/replay.md)接手。两种历史时钟分开。校准、缩放及参数到冻结边界一同停止，原测试和另行见证的留出均不可回训。复验使用当前主账外锚核完整性、原方案摘要选取旧时点。日线按已核条数合并的 RMSE 与旧件逐日 RMSE 均值另列。加载检查点不自动发布。

**LIVE-01.6**　HIST-02 在已检查的历史区间分段拟合。目标日前第二个交易日收盘后不再取估计输入，目标日已实现 ETF 只参与事后残差。日内和隔夜共用算术，不共享波动率。正式签件、独立留出和前瞻实账保持原状。

**LIVE-01.5**　单步研究留出和正式实发分开。先核外锚与原训练，再核所有短窗回执。见证完成须严格早于标签起始收盘。原封存时缺前收的事实始终保留，未成熟的结果为空。不得改封、换题、拼价、追补预测或占用实发号。

**LIVE-01.4**　可用已完整收盘的真实交易日做离线训练。严格复验冻结方案和档案外锚，原价、历史成员及缺格限制明示。日线按目标日隔离，分钟样件仅内部评估。后续样本用新版本。原始记录、模型、评估结果与训练时钟只留本机。不得复用已看过的验证结果作独立晋级证据。

**LIVE-01.3**　来源核查分开看已核目录、实际日线、合格分钟与预测实发。既有目录按外锚读，不重复访问原批。任何预计发布时间、数据集标签和收盘后的修订都不能补入更早的预测。

**LIVE-01.2**　继续以真实接入、运行日志和逐日对账为唯一主线。接续时先验外部最新主账锚、同一批手动更新与日记。按[收盘及夜间说明](milestones/M6/close-log.md)重读真实原件，不从已接入日线推定实时、复权、已训练或已计天。

**LIVE-01.1 实账接续。** [PR #39](https://github.com/Kaizhongmu/trading-system/pull/39) 已合并，LIVE-01 标签指向 eaabcfe，受验 8a29f40。干净克隆 1,358 项，本机含 5 项受控用例共 1,363 项。已用真实并行回执核对网页请求和七刊读取，[一次核对入口](milestones/M6/observed-run.md)保留来源、重叠时长与待核信封。启动资格未变。分钟端缺获准实收，日线仅核原价，预测、备份恢复和逐次用量各自待证。

**LIVE-01 实账复核。** 新增[本机影子快照](milestones/M6/shadow-report.md)，按原件核对观察、停报和缺失，不外发运行记录。独立复审发现对照均值、时钟和跨目标绑定问题，修复见[台账](docs/defects.md)。首轮本机实收仍未产生共同有效日。首日只在全部证据具备时计入，独立双备份尚无恢复证据。

**LIVE-01 接续。** [PR #38](https://github.com/Kaizhongmu/trading-system/pull/38) 已合并，RUN-01.6 指向 733b1e8，受验 66abbc6。公开回归 1,251 项及本机 5 项通过，旧参数仅作离线复现。当前按[前瞻运行](milestones/M6/forward-session.md)核对真实日线、新闻、合格输入、停报和每项对照。已留本机前瞻零点预案及三目标观察范围，未交付模型信号。另有[未获准的分钟输入](milestones/M3/minute-intake.md)、计量缺口及备份状态需持续追踪。不得重建覆盖旧账。

**LIVE-01　2026-12-22 优先级调整**　暂停同业扩展和无指标的读报打磨，先接真实行情、新闻，写运行日志、做影子对账。两路并行，Skill1 读 Apple News，Web Search 查公告和快讯。按 [本轮裁决](DECISIONS.md) 和 [常驻指令](AGENTS.md) 执行。已启用日线与目录核验，日线只能用于事后核账。分钟必需源、完整可比输入与独立备份仍需实际核验。当天开盘后才切换，不能倒发开盘前的卡。连续合格交易日从 **0** 起，首个可候选的完整交易日是 2026-12-23 ET，能否计入取决于实发、成熟与对账证据。真实记录仅留本机。

**RUN-01.6 影子输入**　[PR #37](https://github.com/Kaizhongmu/trading-system/pull/37) 已合并，RUN-01.5 指向 9e30fbb，受验 b346fc9。公开 1,169 项和五个仓外案例通过。历史四档仅验证聚合、标签窗口及时钟，独立复核一致。接续[周度和每日](milestones/M2/weekly-daily.md)及[因子复算](milestones/M3/factor-delivery.md)。新路径在普通交易日可做隔离计算，研究台无权由展示记录签发。真实计分仍 0 日，未签真实先验，短市缺同长历史。

**RUN-01.5 分钟同步核验**　[PR #36](https://github.com/Kaizhongmu/trading-system/pull/36) 已合并，RUN-01.4 指向 f624d08，受验 33c3227。公开 1,152 项通过，另有五个本机案例。研究版 v3 已在 Mac 上打开，手动刷新入口与受控新包已验。接续[调整价同步回放](milestones/M6/split-replay.md)，只核受控样件，未接实时源，真实影子有效日仍为零。

**RUN-01.4 Mac 运行**　[PR #35](https://github.com/Kaizhongmu/trading-system/pull/35) 已合并，RUN-01.3 指向 bce0c35，受验 34fcd9a。公开 1,108 项通过，另有五项本机受控检查。当前接续[研究台与显式刷新](milestones/M6/manual-update.md)。真实运行及刷新已核，应用启动后可查总览、逐日跟踪、停报与公司详情。盘口、完整分钟、正式分数、有效日及独立恢复仍需分别取得证据。

**RUN-01.3 分钟验收**　[PR #34](https://github.com/Kaizhongmu/trading-system/pull/34) 已合并。RUN-01.2 指向 25567cb，受验 314cc9c。公开工程回归 1,087 项，另含五个本机受控案例。Mac v2 已实际打开，展示第二轮研究快照，独立监工核第三轮固定指纹并查旧账未改。接续[分钟历史验收](milestones/M6/minute-audit.md)，对应资料仅限内部试验。业务和影子均不计日。

**RUN-01.2 运行交接**　[PR #33](https://github.com/Kaizhongmu/trading-system/pull/33) 8cea5e6 已合并，RUN-01.1 指向 6508553。受验版本在干净克隆通过 1,054 项，另有五个受控案例。当前接入[本机真实单次扫描](milestones/M6/desk.md)，已完成日线、研究评分复算、消息、停报与日志核对，Mac WebKit 及宽窄窗口验证通过。未获得连续有效日，待接足分钟记录、成熟样本及独立备份。下文是历次里程碑记录，旧授权覆盖规则见 DECISIONS.md。

**当前指令 RUN-01**　M0 已合并并有标签。M1 到 M6 已分别核对合并树并有同名标签。用 git rev-parse M6^{} 可定位工程基线。继续看[已知缺陷](docs/defects.md)及[工作单](milestones/M1/supplements.md)。按[当前授权与激进版 R01–R05](DECISIONS.md)执行。历史上的“待 Mu”不再阻塞，改由建造团队和独立监工查证、裁决、复验，按 PR 合并打标。安全、脱敏、付费、禁下单和剩余 5% 熔断不变。先跑通端到端真实影子。技术通过、运行启动、有效日、胜出分开报告。下文是各批当时状态。

M0 已合并，远端标签 M0 对应 `5593cc8`。M1 至 M6 已通过离线工程复验，真实投递和影子未运行。当前在 feat/mac-research-desk，接续[草稿 #31](https://github.com/Kaizhongmu/trading-system/pull/31) 的 9bcea10。先看 [Mac 研究候选](milestones/M4/mac.md)和[验证版本](config/parameters/README.md)。Mu 已确认 R01–R05 和 S65、S66 七项作为验证起点。以当前状态覆盖下文历史待定标记。正式参数未生效。候选审阅与原三页隔离，名单、评分、交付、发布、合并另批。真实预测仍须真实影子通过后再核准。

总账转整理批接续[草稿 #30](https://github.com/Kaizhongmu/trading-system/pull/30) 的 a811215。见[总账转整理表](milestones/M1/route.md)。Mu 已指定 Mac 本机先用研究页，只在本机重读免费获准来源准备新候选待审。不得改投旧件，正式评分和真实投递须另批。预测通过真实影子后再放行。

逐卡开销批接续[草稿 #29](https://github.com/Kaizhongmu/trading-system/pull/29) 的 d1645d6。按[逐卡核查开销](milestones/M1/held-cost.md)用同一路径前后对照，任何提速都不能取消新观察和全屏核验。

搜索工作台批接续[草稿 #28](https://github.com/Kaizhongmu/trading-system/pull/28) 的 00ce621。先按[总控工作台](milestones/M1/desk.md)跑 desk_probe，核七刊三种收尾。开工前核原申请，原单只读提示，完整封账后总控按批准位置对账。两种超时同样留 36 份回执，下一刊起点不同。

本机核对命令批接续[草稿 #27](https://github.com/Kaizhongmu/trading-system/pull/27) 的 552eae0。授权方已有静态原件时见[本机检查命令](milestones/M1/ax-input.md)。只收标准输入，不能带路径、代签或发票。

映射缺口批接续[草稿 #26](https://github.com/Kaizhongmu/trading-system/pull/26) 的 6009cf2。先看[映射缺口](milestones/M1/ax-gaps.md)。静态核查只输出位置和固定诊断，不替代实见、授权或取证。

单屏原位批接续[草稿 #25](https://github.com/Kaizhongmu/trading-system/pull/25) 的 65af861。先看[单屏原位复核](milestones/M1/held-screen.md)。仅有连续性实证才可免审批后重搜。原位仍须全屏复查和票后实查。现场声明或视图在本段结束前失核须撤回前刊，已到期也不放过。没有实机耗时结论。

财季签前核对批接续[草稿 #24](https://github.com/Kaizhongmu/trading-system/pull/24) 的 7689a91。先看[财季签前核对](milestones/M1/fiscal-drafts.md)。独立核准各字段原用途，整批收尾后只给对应接收人一份核对稿。未签不入业务。

原件分源封存批基于[草稿 #23](https://github.com/Kaizhongmu/trading-system/pull/23) 的 b980ff4。先看[原件分源封存](milestones/M1/field-seals.md)。各来源只在自己原时限内保留已核的唯一位置，全批收尾再核冲突。只做离线工程。

分刊时限批接续[草稿 #22](https://github.com/Kaizhongmu/trading-system/pull/22) 的 3a79a4a。先看[分刊时限](milestones/M1/publisher-review.md)。明确独立且尚未开始、原序连续的刊才按刊首动前计时，整批仍共用原起点和争议账。只做离线工程。

多刊多词批接续[草稿 #21](https://github.com/Kaizhongmu/trading-system/pull/21) 的 93a7452。多范围一次核准按[逐段交接](milestones/M1/sequence.md)走一条前台队列。收尾前禁交前缀，失核整单隔离。保留各刊原截止和回执记录，后见争议撤回各申请位置。

前台原字段批基于[草稿 #20](https://github.com/Kaizhongmu/trading-system/pull/20) 的 b9bcbc7。按[前台原字段](milestones/M1/ax-cards.md)把原观察交原流程核查。实见顺序、权限、原链接和版本分开核，禁止换表改指。只做离线工程，未操作实机。

拟稿核对批基于[草稿 #19](https://github.com/Kaizhongmu/trading-system/pull/19) 的 9e2c1af。按[缺项与拟稿](milestones/M1/draft-checks.md)只查缺失环节，未签也核答复时刻。逐行比登记稿，三时点分开。历史材料只作原 QA 单版对照。没有同工单真实签件和拟稿，不算已跑正向全链。

跨交接视图批基于[草稿 #18](https://github.com/Kaizhongmu/trading-system/pull/18) 的 a86faa9。按[逐次实查](milestones/M1/operator.md#首扫复查与失败必须重新观察)核前台，从初选到回执和报障不能重放同一视图。保留免输搜索词和同值真实复查。未做实机。

逐件整理批基于[草稿 #17](https://github.com/Kaizhongmu/trading-system/pull/17) 的 aa97bfe。先看[逐件整理](milestones/M1/editorial.md)。实际成功读取后另核整理许可和原件。译题、领域、正文分开验，未核完整不作已登记。M1、M4 纯空白字段拒收，空值不擅补。

同屏申请批基于[草稿 #16](https://github.com/Kaizhongmu/trading-system/pull/16) 的 845a219。在计划冻结前核[同屏申请](milestones/M1/shared-screen.md)，总控持表、各岗只收本屏卡号。不要由相同词推定同屏。两种入口都须重新实查前置视图。旧对象重放停前台，旧版仅供隔离对照。

分拣计时批接续[草稿 #15](https://github.com/Kaizhongmu/trading-system/pull/15) 的 27b01d7。按[分拣计时](milestones/M1/review-timing.md)在操作间隙或结束后取 packet.timing()。先核失效、缺测、完整访问与回执。新屏与绑定只计一次，失钟不能以已绑定数恢复票据。

卡片索引批基于[草稿 #14](https://github.com/Kaizhongmu/trading-system/pull/14) 的 d569cfa。按[整批卡片对照](milestones/M1/headlines.md#整批卡片对照)核原屏、新屏及后续复查。不要先筛卡，晚到异刊冲突也能影响首条。只减同次索引工作，未测实机。

财季证据批基于[草稿 #13](https://github.com/Kaizhongmu/trading-system/pull/13) 的 041e678。先看[财季证据和三端接收](milestones/M1/fiscal.md)。M1 独立对账、M2 复核、M4 视图需要新核验，不可用旧签件。上轮原件核对接续[草稿 #12](https://github.com/Kaizhongmu/trading-system/pull/12) 的 b125458。所有渠道先查批准终表，再按[财报位置核查](milestones/M1/statements.md)操作。最终 checkpoint 中争议版全部隔离，坏钟停整批。位置不能当作值或登记。上轮核准交接接续[草稿 #11](https://github.com/Kaizhongmu/trading-system/pull/11) 的 00a07de。同进程选[一次性交接](milestones/M1/headlines.md#核查后直接交给工作单)时独立核准、新屏重查，移交前查联合最早截止，不再另取工作单。未知标题先看[分拣交接](milestones/M1/headlines.md)，原位置不出单，不据此开卡。macOS 的 shortlist 双端须共用 3.10 及以上单调时钟域，3.9 用原进程。首屏走[工作单](milestones/M1/operator.md#首扫直接交给工作单)，首扫、首项复查和后续复查分开核。到期先核已交前置视图，不再请求新观察。到期和前台失核分开记，零卡不报未中。先读[原件与时点交接](milestones/M1/evidence.md)，保留受控资料原路由，只验当前批次。覆盖核销和阶段三本机复核摘要均已换版，旧签件不能沿用。按退回记录查同组、每个截止的已知版本、后时点漏列和消息重号。再核 [检索草稿 #8](https://github.com/Kaizhongmu/trading-system/pull/8) 受验版本及 [Skill1 检索附验](milestones/M1/search.md)，再核 [M6 交接](milestones/M6/build.md) 和同版本 PR 复验，再看 [M5 交接](milestones/M5/build.md)。先读 [M4 页面交接](milestones/M4/build.md)。先读 [M3 交接与边界](milestones/M3/build.md)，再核 [M2 工程入口](milestones/M2/build.md) 和 [M1 交接](milestones/M1/handoff.md)。优先按[工作单与首扫时限](milestones/M1/operator.md)单批核验。原始起点、真实屏与精确查询不可从候选数据推定。真实前台分段耗时待获准实测。未确认真实输入不得投递。先读[进度](PROGRESS.md)、[裁决](DECISIONS.md)、[Q02 交接](milestones/M1/upstream.md)、[上一环验收](milestones/M0/acceptance.md)和 PR 最新审阅。M0 文档保留合并前状态，第三道门以原 PR 和 M0-18 为准。重启或压缩后重读三份记忆与[受控原件](docs/design/README.md)，向 Mu 复述当前进度和限制，按 Q02-R5-02 在已获准范围直接继续。

**长期要求**　遇到问题按[修复流程](docs/governance/team.md#长期修复流程)从失败回到 Skill1、相关 Agent 和实现，补反例复验。先看[M1 工程交接](milestones/M1/build.md)。数据准备优先改善采集，保持单一前台，分渠道记录缺口。上游最近有消息的已验批为 R48，R49 为只读核查，未结批不得替代。以下前序批次顺序仅供追溯。

## 监工与续作

R35 是 R41 最近一个有消息的上游批次。R36–R40、R42–R44 均无业务消息。R45 是测试工具，不能充当业务父批。继续前先查最新已验消息与普通阻断、各项本机回执和时钟。R38–R40 取隔离修订后的终版，R41 另核清单外交接。名录、历史交易及媒体提及都不足以认定当期交易资格。R44 未取得训练、长期保留或服务开通许可。

R29–R31 在 `178e317` 通过技术复验。R32–R35 仍用原工作单，按顺序核验待核登记、跨目录依据和旧持仓表的行引用。R33 的早版和后两批的持仓原稿已隔离，早批失败记录不得充作后批查询。阅读须从本机交接的时点及口径声明开始。R36 是另一次离线来源归属核对，不是业务父件。核准范围、技术复验和未查部分以同一 PR 和各批受控回执为准。

已复核到 R27 的公开版本为 `8072ae7`。R28 无业务信封，用二次复验后的独立清单识别，不能单凭内部版本号取件。R29 的业务父件为 R27。R30 取分列计划披露及采纳日匹配的版本。R31 的历史版本、未命中与不可得必须分开。先核受控回执，再按[申报核查说明](milestones/M1/upstream.md)复验，勿把技术检查等同业务复核。检查器范围之外的材料仅供后续核对。

Q02 在 `134314a` 及修订后受控回执核对到 R22。R15、R21 为无信封索引，各保留当时状态。先核独立清单、最近通过复验的回执和同一草稿 PR，未通过的材料仅作排障。R22 的交易资格仍未知。R23–R27 分批核业务与风险，登记版本仍为原工作单的 `3de9825`。本机索引只供复验，不是新增的消息类型。早期准确时刻和修订依赖例外不顺延。

Mu 已选择 R1 第一方向，选择凭证及摘要仅在本机。往后每次由专业监工代选方向并留痕。正式名单、评分、真实投递仍未批准。补证仅限 QA。每批另设截止，禁止直接复制前一批消息或更换其收件人。先读[建造期协作](docs/governance/team.md)、[交接顺序](milestones/M1/upstream.md)和[CR02](docs/changes/Q02-CR02.md)。未核实的状态与披露时刻不可补齐。连续工作时先检查本机最新额度指令和实显余量，遇到授权边界只暂停受影响项。续作仅用于工程协调。

执行 [项目协作指令](AGENTS.md)和[专业监工流程](docs/governance/supervision.md)。M0-15 允许监工直接裁决证据充分的技术问题并让建造者恢复工作。M0-17 接受隔离回退作为本环技术证据，原仓未执行撤销。独立复验以原 PR 最新 SHA 为准。

PR #1 首次预审的两项退回见 M0-14。接手时查阅同一 PR 中最新候选复验结果。不得把待核关联当成重复或方向评分，正式参数变更不能缺少对应的回归证据。

1. P 管建造，D 是系统设计，U 是 Mu 后续明确修订。读报只限 Skill1 方法。冲突只暂停受影响项，先报监工。超出技术授权或证据不足且需本人判断的事项汇总给 Mu。R01–R05 未获授权代选。其余 R 项限本轮指定范围。
2. Skill1 登记 → Skill2 方向 → 当期选择记录（本轮 Mu、以后监工受托） → Skill3 公司研究、评分 → Agent 3 新增列与事件增量 → 业务复核 → communicate 回执。阶段一、二周末依次完成，阶段三独立生成次日只读卡。周末的补采和盘前归属待 R05。盘中只使用已闭 bar 和已复核的当时版本。
3. 事件与标签物理隔离。历史回填只用当时可知材料。回测、实盘和影子共享一套因子与模型。仅提示，无下单。不得补假数据、假出处或以同期解释作预测表现。
4. 公开仓库不得存放凭据、付费内容、真实样本、原始行情、设备路径和未经许可的文件。仅限订阅，不自行开通服务。五组契约案例 v1 限原用途。Q02-SRC01 是 Mu 委托专业监工批准的本轮只读来源清单。外读逐批交监工核准。已启用本机工程续作，未授权业务自动采集、训练或排班。用量接近上限即记录交接、暂停、通知。
5. 路线为 M0 契约 → M1 事件与新增列数据 → M2 Part 1 → M3 Part 2 → M4 两个独立研究页 → M5 实时页 → M6 至少 10 个有效交易日影子。每环独立分支及 PR。整环工程由各建造 Agent 验收，修实质问题后即按受验版本进下个模块，不等本人逐环确认或合并。正式变更和合并仍待 Mu。普通技术事项先报监工，按 M0-15 处理。保留项与需人工解除的故障仍依原授权。不得通过重开 PR 或自行合并跳门。

[系统图解与模块顺序](docs/review/01-系统理解.md) · [契约](contracts/README.md) · [参数](config/parameters/README.md) · [案例登记](tests/regression/README.md)
