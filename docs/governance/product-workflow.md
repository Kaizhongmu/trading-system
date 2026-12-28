# 产品角色与工作流检查表

在工作台打开「运行记录」查看下一项任务和实际回执，在主屏「Agent 实况」展开当次交接，在「方向与公司」确认最终公司。时间均为美国东部时间。工作台使用同一本私有账本调度，页面刷新只读取结果。队列中的计划、已申请的来源、实际启动和已交付的结果分别核对。

## 先核对运行版本

| 核对项目 | LIVE-01.56 常驻版 | LIVE-01.57 隔离工程版 |
| --- | --- | --- |
| 方向与公司 | 方向提案仍需本人点选，再做公司普查和终选 | 独立审核后全部合格方向自动交给 Agent 2，本人只确认最终公司 |
| 联网读取 | 按原启动参数逐项核对 | 启动时默认请求只读资料和四个角色的订阅检索，受权限、时钟和额度限制，可逐项关闭 |
| 任务与通知 | 查原有运行记录和 Agent 实况 | 增加持久化生命周期、角色简报和本机详情。通道隔离测试有回执，真实发送另核 |

下文描述 LIVE-01.57 的工程接线。先核对当前工作台加载的版本，再用 `./trade status` 查看服务状态和实际开关。核对一项工作时，从「运行记录」核对计划时刻和实际回执，区分已完成、等待与停报。只有带起止时刻的记录才能直接计算耗时。实际时点缺失时保留未知，再到「Agent 实况」查同一批次的产物版本和下游实际读取的版本。例如，方向交接的 `version` 应等于公司普查的 `choice`，日卡检查点的 `card` 应指向同一次激活所用的先验原件。

连续观察要保留相邻核对时刻、未覆盖区间和恢复时间。将休市、无新增、合法等待、权限未开和失败分开记录。观察中断后查原回执，不补写错过的实时记录。

### 同一批材料怎样查到结果

1. **夜间研究。** 未冻结公司时 Agent 3 等本人终选。已有单股设置仍可能生成研究日卡。单看 `prepare = ESTIMATED` 不能确认名单已交接。检查同次 `roster_consumed` 的名单版本、截止、日卡引用与 `eligible`，正式许可另核。
2. **周末估计。** 同类和个股共用清洗后的面板，个股估计取近期三分之一。`cohort.version` 保存在基线中，变动检查共用 `fit_review`。代码完成两段计算不能证明有人分别签署了两次独立审批。
3. **盘前选择。** 遇周一休市，周日可以是周末中间检查点，周一夜才形成周二 v1。08:30 有修订时，核对父卡与冻结配置。普通盘前价格缺项可保留合格 v1。证据撤回产生的阻断不能借 v1 绕过。以 09:00 实际激活结果为准。
4. **预测显示。** 从激活日卡核对 `implied_close`、`day_slot.p_up` 和 `day_slot.heat.probability`。盘中形态滞后一整格。默认格末后 8 秒开始，超过 10 秒不能签发。核对 `prediction.card_version` 与激活日卡的 `version`，再按原标的、目标窗口和成熟时点查标签。日卡内容摘要与展示版本分开核对。

## 13 个产品身份

[运行时身份和阶段](../../src/trading_system/runtime/lifecycle.py)定义 13 个产品角色。每行链接一份独立的 Slack 应用清单。配置、安装、加入公开 `#general` 和真实发送分别核验。「齐备」只表示应用清单可核对，「无回执」表示该步尚无可验证的真实凭据。开发角色、Skill、阶段和外部签署人不占用额外 bot。所有阶段通知使用总控身份，角色通知只使用该角色绑定的应用和 bot。

| 身份与职责 | 入口、触发与等待条件 | 输入版本 → 产物与消费者 | 角色通知及 bot 清单 | 配置清单 | 安装 | 入群 | 真实发送 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 总控 `controller` | `service.serve` 持有应用锁，按 `clock.day_tasks` 和 `Engine.execute` 调度。无标的时只排收件和夜间增量 | 交易日历、配置修订、任务键 → `task`、`fault` 和工作台下一任务 | 服务就绪、停止及各阶段状态由 [Desk Controller](../../config/slack/controller.json) 报告 | 齐备 | 无回执 | 无回执 | 无回执 |
| 消息与恢复 `communicate` | `Book.once`、`send`、`label` 随业务事务提交。重启复用已封存的任务和消息 | 任务键、主题、业务键、可见时刻和内容摘要 → 消费者按原版本查收，重复执行不重复入账 | 服务期交接角色用 [Desk Communicate](../../config/slack/communicate.json)。单条写库不单独发通知 | 齐备 | 无回执 | 无回执 | 无回执 |
| 新闻与方向 `agent1` | `subscription.run` 到期后可在无选股时检索。`owner_flow.advance` 在合格研究材料可用时汇总 | 来源与方法版本 → `research_notes`、待审草稿。复核通过后形成 `direction_proposal`，交 Communicate | 实际检索或方向研判开始、结束用 [Desk Agent 1](../../config/slack/agent1.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 公司研究 `agent2` | `owner_flow._census` 在方向交接或有效目录、材料变化时执行。缺合格目录就等待 | 方向、目录、四季材料与权重版本 → `company_census`，逐公司显示纳入依据、缺项及评分版本，供本人终选 | 公司普查、订阅研究的角色状态用 [Desk Agent 2](../../config/slack/agent2.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 公司和事件增量 `agent3` | `roster_night.run` 在 23:59 核定冻结名单和设置，`recheck` 在盘前复核变更。缺名单或基准时不交卡 | `company_roster`、上次研究和本期收件 → `research`、`roster_report/<名单版本>`、`roster_night`，分列观察与事件增量 | 实际分析或获准检索用 [Desk Agent 3](../../config/slack/agent3.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 研究和事件核对 `check` | `brief_review.decision` 核验独立决定，需盲评时另核 `ballots`。`briefs._accept` 处理回执，`roster_night._review` 核对夜间范围、时点和支持。缺外部回执不得代签 | 草稿、送审包、审核回执 → `research_decision` 和 `research_delivery`。夜间写 `roster_review`，不合格转 `roster_rework` | 核对、暂停或退回用 [Desk Event Review](../../config/slack/check.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 日频先验 `part1` | `Engine.prepare` 消费合格夜间交接，调用 `daily.fit` 和 `daily.prior`。无可用基线、证据撤回或风险暂停时保留原因 | 研究版本、行情面板、成熟标签 → `baseline`、`fit_review`、`prior`、`checkpoint`，由盘前激活和 Part 2 使用 | 日频角色用 [Desk Part 1](../../config/slack/part1.json)。三个阶段共用该业务身份 | 齐备 | 无回执 | 无回执 | 无回执 |
| 盘中数据 `market` | 已启用的 `MinutePoll` 负责收件，`Engine.slot` 读取同标的、市场和板块已闭分钟，核对时效与恢复缺口 | 三路分钟原件、核验版本 → `minute_pull` 等收件记录及可用分钟，供因子转换。图表更新不进入模型 | 进入盘中处理段及结束用 [Desk Market Data](../../config/slack/market.json)，不逐笔推送 | 齐备 | 无回执 | 无回执 | 无回执 |
| 盘中预测 `part2` | `Engine.slot` 调用 `signal.features`、`signal.predict`。时限、先验、停牌或输入检查不过就停报 | 冻结日卡、模型与因子版本 → `slot` 预测或停报原因，合格预测登记到期窗口 | 连续运行段用 [Desk Part 2](../../config/slack/part2.json)，不逐格推送 | 齐备 | 无回执 | 无回执 | 无回执 |
| 标签与评估 `evaluation` | `Engine.settle`、`outcomes.settle_*` 按真实可得时间配对，收盘后一分钟执行 `Engine.review` | 原预测和成熟结果 → `slot`、`daily`、`event_window` 对应标签及 `review`。有效分母与缺口交训练和复盘 | 盘中结算段、收盘复盘用 [Desk Evaluation](../../config/slack/evaluation.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 学习提案 `learning` | 夜间可检索公开论文。`Engine.prepare` 的非 v2 学习分支调用 `learn.propose` | 截止前的获准材料与旧模型 → `learning`，记录候选、先验版本或没有合格新证据的原因 | 研究调用和实际提案用 [Desk Learning](../../config/slack/learning.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 训练 `training` | `signal.train` 和 `signal_training.collect` 筛选成熟样本并按时间分组，样本不足时等待或沿用旧版 | 已封存样本、旧模型、候选和复核凭据 → `training` 中的训练日期、覆盖、缺口、决定和 `model_version` | 实际训练分支用 [Desk Training](../../config/slack/training.json) | 齐备 | 无回执 | 无回执 | 无回执 |
| 模型复核 `review` | `signal_review.factor_watch`、`advance` 在满足重检或候选条件时执行。外部独立审批仍须真实凭据 | 同条件样本、因子及候选版本 → `factor_reviews`、`candidate_decisions`、保留、等待、影子或回退记录 | 复核分支用 [Desk Model Review](../../config/slack/review.json)，不代替外部审批人 | 齐备 | 无回执 | 无回执 | 无回执 |

## 自动交接与本人终选

1. **先核证据。** Agent 1 默认每三周检查一次，周期可调。首轮按日期和来源广搜，不用个股、行业或举例作种子。[Skill1](../../.agents/skills/skill1-intake/SKILL.md) 分开记录来源、首发、实收、修订、事实和观点。[Skill2](../../.agents/skills/skill2-trend-research/SKILL.md) 合并同源转载，区分意向、试点、采购、部署和付费，分别说明短期与约一季度的需求证据、反证和失效条件。缺独立复核时保留 `awaiting-evidence`。
2. **合格方向自动交接。** [owner_flow.advance](../../src/trading_system/runtime/owner_flow.py) 在事务内保存 `direction_proposal` 和 `direction_handoff`。交接人是 `communicate`，交接内容包含当批全部合格方向、提案号、权重、时点和版本。随后立即走公司普查。工作台的 `automatic`、`handoff` 与 `selected` 对应该记录。`choice` 兼容历史选择或自动交接版本。旧已签子集只对原批有效，原请求重试只读回执，新方向 POST 拒绝。旧未签批次须在下一次实际处理时重新核验，打开页面不触发交接。
3. **核目录和档案。** [company_census.build](../../src/trading_system/runtime/company_census.py) 按每个方向核整批证券目录、发行人去重、交易资格、产品或申报依据及排除理由。[Skill3](../../.agents/skills/skill3-company-research/SKILL.md) 核对四个财季、机构披露与媒体原件。壁垒、增长、盈利、成熟度、需求契合及 Rule of 40 的初始权重依次为 25、15、15、15、20、10。缺项留缺，调权只重排。未上市标杆和手选公司分列。目录缺失或过期时等待目录，档案不足时标明待补公司。不能用单股检索证明全覆盖。
4. **本人只做最终公司选择。** 在 `awaiting-company-selection` 时，工作台通过 `/api/owner-choice` 提交普查版本和公司。存在多份适用评分时须指定对应档案版本。只有这一步生成长期冻结的 `company_roster`，从下一合法夜间周期交给量化。新提案、名次变化、图表切股和重启均不改旧名单或已锁卡。本人可重新发起研究。
5. **夜间增量进入日卡。** 目标交易日前一交易日 07:00 至本次 23:59 构成增量窗口，正常周末为周五至周日，休市按交易日历延续。Agent 3 仅更新冻结范围。核对通过后沿 `roster_review → roster_handoff → roster_gate` 交总控，Part 1 写 `roster_consumed`。退回时查 `roster_rework`。程序给出的 `research_only` 只允许研究交接。

## 时钟、方法与来源

- [服务调度](../../src/trading_system/runtime/service.py)按[交易日历](../../src/trading_system/runtime/clock.py)在 07:10、23:50 安排资料收件。23:59 的名单增量先于同刻的日卡准备。收件时间不保证 Agent 1、2、3 同时启动。服务停止期间不补签错过的盘中时格。
- `./trade start`、`restart`、`serve` 默认请求匿名日线、本机读报、获准公告和原件，以及 Agent 1、2、3 和 Learning 四个订阅检索角色。可用 `--no-subscription` 总关，或分别用 `--no-agent1-search`、`--no-agent2-search`、`--no-agent3-search`、`--no-learning-search`。启动参数与当前实例的实际状态分开核对。
- 自动订阅检索只在 20:00 至 23:00 之前按角色检查，每个美东日期每角色至多保留一份请求。无选股时只查 Agent 1。Agent 2 要有有效交接、目录和待补标的，Agent 3 要有本人冻结的名单，Learning 取公开研究。启动前检查会话和额度，余额触及 5% 停派线或额度不明时暂停。委托变更或过期不交付新材料。看 `model_request`、实际启动、`usage` 和 `research_notes`，预订任务本身不能证明运行。
- [研究方法](../../src/trading_system/runtime/brief_schema.py)把适用技能和方法版本绑定到业务路径。Agent 1 用 Skill1/2，Agent 2 用 Skill1/3，Agent 3 的事件路径用 Skill1，关联公司路径再用 Skill3。单篇原件抽取只用 Skill1。`./trade brief-schema --role agent1` 可查看指令。仓库里的开发角色与 [Workflow Skill](../../.agents/skills/trading-system-workflow/SKILL.md) 用于研发协作，产品执行以账本为准。
- 本机读报只读取已保存的卡片。七刊原文、逐题 Web Search 宿主、SEC 与发行人授权范围、真实独立复核都须分别查证。单次订阅最多四条公开线索，不代表七刊已覆盖。缺原件或复核时查看 [研究交接](../runtime-briefs.md) 的待办。

## 量化阶段如何接续

下表是上述产品角色内部的步骤。阶段通知由总控 bot 发送，角色通知仍走各自的 bot。Part 1、Part 2 由确定性程序执行，盘中不逐格调用语言模型。

| 业务阶段 | 实际入口及条件 | 交接版本与未完成处理 |
| --- | --- | --- |
| Part 1 输入收集和清洗 | `Engine.prepare` 的 `day_inputs`、`Feed.panel`、`daily_data.history` 核对截止时点、个股、同类和基准可用日 | 训练面板留 `panel_version`、滞后及研究版本，缺件保留缺口 |
| 第一阶段，同类估计 | 周五训练或尚无基线时，`daily_train.fit → _estimates` 在有同类时执行 `cohort`，剔除目标股 | 同类矩、有效交易日和 `cohort.version` 交个股估计。无同类走固定先验并标注 `prior_only` |
| 第二阶段，个股与响应 | `instrument` 收缩估计个股参数，`fit_check` 比较上版变动，`responses` 用成熟且无冲突的事件标签估计响应 | 参数与精度、HAR、时段方差、`response_version` 和 `fit_review` 绑定基线。训练受阻时保留上版或明确缺基线 |
| 第三阶段，每日更新和激活 | 按[版本日历](../../src/trading_system/trading_clock.py)在交易日前夜 23:59 生成 v1。当两交易日之间含周日时，目标交易日 08:30 另算 v2。09:00 `Engine.activate` 核定当日版本 | `prior → checkpoint → daily`。v2 继承冻结范围并记录 v1 父版本，重新核事件。撤件且材料不足时停用受影响结果。正式待核件另走[盘前先验](../runtime-prior-producer.md)的独立交付 |
| Part 2 行情、形态和预测 | `signal_factors.features`、`candle_signal.minute` 在条件满足时计算闭柱形态和因子。默认每 2 分钟核一次，格后 8 秒启动，目标未来 6 分钟 | `slot` 留输入、模型、预测或停报原因。提前收盘按当日收市截断，跨收盘的格只结算。[分钟接入](../runtime-minute-producer.md)及核准影子另核三路真实原件、时钟与独立凭据 |
| 评估、学习与训练 | 到期标签回写独立标签表。收盘后 `day_review` 核日卡误差。非 v2 的适用准备任务进入 Learning、Training，周度符合条件再拟合 | 按 `learning → training → model` 查样本、候选和版本。Review 按条件复核因子和候选，资料不足、拒绝及回退分别记原因 |
| Adjust 参数更新 | `signal.train` 在已有验证规则、周度重拟合、样本充足且没有待比较影子时更新研究参数。另一条路径由 `signal_review.assess_shadow` 检查连续有效影子回执及配对效果 | 两条路径同属 `adjust`，通过时写研究版本及 `effective_from`，下一周期核对实际加载。盘中保持冻结。结构变化与正式版本晋级另需独立复核和批准 |

## 通知和恢复证据

[Slack 配置与接入说明](../../config/slack/README.md)列出应用清单和 `chat:write` 权限范围。每个角色分别核实获准工作区内的安装回执、独立应用与 bot 身份、已加入目标频道的证明，以及由该身份发出的真实消息回执。还需核准频道标识和配置版本，并接通可安全持有凭据的投递桥。权限或身份未核实、未入群、目标变更、回执错版时不得借其他角色或 CFO 身份代发。当前 [project_delivery](../../src/trading_system/runtime/project_delivery.py) 只接受隔离测试桥。短信通道待接。

**CFO 晨报仅在 08:45 ET 私信本人。** 晨报独立于这 13 个产品角色，不进入 `#general`。私信权限、本人身份和安全持证投递桥未核实前不发送。

- 只有实际执行转换写 `notice_transition`。开工、完工、等待、暂停、失败、中断分开记录。未收到结束凭据时不能报成功。连续盘中处理按段记录首入和结束。定时计划、网页刷新、行情跳动和历史回放不触发真实推送。
- 每次转换给公开频道至多一条标题和 `public_summary`。不带详情、持仓、标的、证据原文、私有原因和个人信息。工作台本机保留摘要与详情。投递尝试和回执沿用 [Communicate 账本](../../contracts/communicate/README.md)，发送在事务外执行。回执不明不自动重发，重启不补发旧实例的公开简报。模拟受理只表示测试桥返回匹配回执。
- 核对隔离证据可看 `test_open_discovery`、`test_owner_flow`、`test_notification_owner`、`test_roster_revision` 的自动交接与冻结范围，以及 `test_lifecycle`、`test_project_delivery`、`test_notification_subscription` 的进程、路由和失败处理。预测与重启证据见[逐项交付记录](../system-delivery.md)及[应用与回放](../runtime.md)。真实资料覆盖、独立核准、有效影子日和正式启用各自以真实记录为准。
