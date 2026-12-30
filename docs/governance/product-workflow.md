# 产品角色与工作流检查表

本页对应安装版 [LIVE-01.56-research.2](https://github.com/Kaizhongmu/trading-system/tree/19c3082ea828a6eb06237b1c516546ff0bd76cc0)。用 `./trade status` 核对 `schedule_build` 和已开启的来源，再到[运行记录](http://127.0.0.1:8769/#log)核对当次回执。页脚的 LIVE-01.56 无法区分同系列补丁。旧版要求本人先点选方向，新版仅在确认最终跟踪公司时需要本人操作。

产品进程负责调度和消息交接。`.codex/agents` 是开发与审查配置，Skill 文件说明执行方法。只凭这些文件无法确认产品已经执行。[13 个角色的通知清单](slack-approval.md)列出各自的安装与验收步骤。通知开发版的配置和测试回执不能计为常驻版已入群、已发送。

| 原设计功能 | 现有定义或入口 | 必须证明的实际行为 |
| --- | --- | --- |
| Agent 1 新闻与趋势 | `agent1`、[Skill1](../../.agents/skills/skill1-intake/SKILL.md)、[Skill2](../../.agents/skills/skill2-trend-research/SKILL.md)、[研究入口](../runtime-briefs.md) | 无预选行业或股票，按配置窗口收件。证据和独立复核通过后，Communicate 自动交接该批合格方向。没有原件时列缺口。 |
| Agent 2 公司和打分 | `agent2`；[Skill3](../../.agents/skills/skill3-company-research/SKILL.md) | 核实方向与目录版本。调权只重排。手选公司和未上市标杆分列。本人通过完整公司页确认后才更新冻结名单。 |
| Agent 3 夜间增量 | `agent3`；新闻与事件契约；[研究入口](../runtime-briefs.md) | 截止、审核、公司增量、事件增量、缺口各有回执；标签成熟后另写，绝不回填给当时。 |
| 总控与 Communicate | `project_manager`、`communicate_agent`；[契约](../../contracts/communicate/README.md)；`runtime/service.py`、`runtime/clock.py`、`runtime/book.py` | 用实际应用进程按日历触发、留任务和故障状态，按同一批次交接，在审核通过后接续。重启复用记录，不用聊天会话手工代跑。 |
| Part 1 一、二、三阶段 | `part1_cohort`、`part1_instrument`、`part1_daily`；`runtime/prior_producer.py` 和 [盘前先验](../runtime-prior-producer.md) | 周末同类→个股；夜间收到 Agent 3 审核件后封存 v1，合格盘前更新另存 v2，并给 Part 2 精确入参版本。 |
| Part 2 数据和盘中预测 | `data_builder`、`factor_builder`、`intraday_builder`；[分钟收件](../runtime-minute-producer.md) | 三路已闭输入、版本和时效校验，给预测或有实际理由的停报；图表只能展示，不能改模型数据。 |
| Learning、Training、Review | `learning_agent`、`training_agent`、`independent_qa` 和 `professional_supervisor`；`runtime/learn.py`、`runtime/signal_training.py`、`runtime/signal_review.py` | 同一候选和固定来源按时间推进，定时提交候选/明确空结果、训练、独立复核、生效或拒绝；未授权时不签发正式版本。 |
| 工作台及恢复 | [产品工作流 skill](../../.agents/skills/trading-system-workflow/SKILL.md)；[应用与回放](../runtime.md) | 页面/账本相符；独立环境完成至少一份预测及其成熟标签，并验证中断、恢复、重复投递和下一个周期；正式接入不能从模拟推断。 |

## 已接入的产品路径

[逐项功能表](../system-delivery.md)列出生产者、消费者、定时入口、产品消息和复验命令。`brief_schema.method` 将角色、路径和方法版本写入任务。`subscription.run` 在获准范围调取订阅会话，验证后形成草稿。公开检索、获准阅读和结构化归档各有来源。`brief_build` 和 `brief_review` 不允许草稿给自己签署复核。`service.serve` 依据真实或隔离时钟调度，`Engine` 在同一本地事务账内接力。Part 1 与 Part 2 不按时格调用语言模型。

`./trade brief-schema --role agent1` 可在无账本的环境查看该角色实际使用的公开工作指令。`test_role_methods` 用隔离供应商实测夜间角色、版本收件和重启去重。`test_agent_activity` 查请求执行、失败、换股和服务重启。真实订阅覆盖、正式评分与先验仍须单独核实。已保存的开发角色不能充当订阅运行的回执。

## 如何核对这次是否真正执行

先到“运行记录”核对服务、交易日和下一项任务。应用运行时，`clock.day_tasks` 按美东日历安排 07:10 和 23:50 收件、计划日 23:59 盘前准备、有盘前修订安排的交易日 08:30 更新、交易日 09:00 激活和收盘后一分钟复盘。默认首格 09:32:08 核对，目标截至 09:38。提前收盘按实际收市时间截断。服务停止期间不触发，也不补签错过的时格。

在“Agent 实况 → 流程详情”核对同标的、同日期的执行回执。Agent 1 按任务使用 Skill1 和 Skill2，Agent 2 使用 Skill1 和 Skill3，Agent 3 的增量收件用 Skill1，关联公司路径再用 Skill3。文章抽取单用 Skill1。用 `brief-schema` 核对方法版本，再查真实来源、调用、草稿、独立复核和下游引用。已配置和已有草稿都不能证明正式交付。隔离环境用 `test_service_handoff` 核准备与签发，`test_commit_recovery` 核预测和成熟标签在提交前后中断时的恢复。

## 自动交接与本人终选

### 免费公开研究

[方向与公司](http://127.0.0.1:8769/#research) 的“公开需求”或“公开采购”由 [PublicCycle](https://github.com/Kaizhongmu/trading-system/blob/19c3082ea828a6eb06237b1c516546ff0bd76cc0/src/trading_system/runtime/public_research.py) 调用。标准启动默认启用这条只读路径，`--no-public-research` 可单独关闭。服务启动一分钟后，在非交易时段且距下一项任务至少三分钟时检查。默认周期三周。订阅检索有独立开关。

1. Agent 1 不用行业或选股作种子。美国联邦采购按日期抽样。GOV.UK 线索按日期和部门广搜，限量读取具名需求方的原文。核对发布、修订和实收时刻，转载按事件去重。单项目观察单列，意向与试点不证明交付。新闻索引只计标题，不计七刊覆盖。详见[公开来源范围](https://github.com/Kaizhongmu/trading-system/blob/19c3082ea828a6eb06237b1c516546ff0bd76cc0/docs/runtime-briefs.md)。
2. 核对 `public_source_check` 的来源、时点、覆盖和缺项。合格方向以 `public_proposal.version` 对应 `direction_handoff.proposal`，由 `communicate` 自动交给 Agent 2。按同版采购记录或新闻中的具名供应商核对证券目录。两份目录须同版，在实收当天生成且不超过两小时。目录受阻时看文件级原因，页面的 `retry_at` 是最早重取时间，`next_at` 是原交接有效期。新闻核对后无匹配且部分来源失败时，最早在六小时后重查或随更早到期的下一批重查。此时 `next_at` 先显示最早重查时间。若到点仍在等空闲且提案有效，`source_retry_at` 显示已到的重查时间，`next_at` 改为提案有效期。
3. 以 `public_consumed` 的 `proposal`、`handoff`、`census` 和同版公司页核对交付。若只有新闻核对回执且无可选公司，查看 `public_news_checked` 及未匹配原因。仅有上级单位字段的线索另列待核区，不计分、不再提交。已存意向仍可回看。旧批次不补新闻。程序核对同名无法证明发行人身份、交易资格、行业覆盖或四季度评分，`public_preference` 仅代表研究意向。

**安装与实际产出的区别**　已有采购批次可以核对方向、交接、公司和待核分组。新闻带动的方向须等实际有正文的新批次，按发布和实收时间、方向引用、同版本供应商核对回执及页面共同确认。安装更新不会提前启动下一轮。

### 完整公司普查和夜间跟踪

工作台私有账本保存决定，开发角色不能代替下面的产品步骤。所有时间按美东。白天的页面刷新不发起研究调用。

| 环节 | 入口、产物与消费者 | 已运行与依赖 |
| --- | --- | --- |
| 按来源发现 | `service._dispatch` 在启用订阅且额度可核时于 20:00–23:00 检查到期。Agent 1 默认三周，空选股亦可执行。Skill1 把原文、时点、事实与观点交给 Skill2。后者列大方向、细分、需求方阶段、时间窗、反证与缺口。 | 公开小样本已到原件和送审稿，含人工辅助取证。实际七刊覆盖、自动订阅与独立业务复核逐项查回执。Web Search 宿主回调另行授权，未接通时没有自动扩查。 |
| 自动交接方向 | [owner_flow.advance](https://github.com/Kaizhongmu/trading-system/blob/19c3082ea828a6eb06237b1c516546ff0bd76cc0/src/trading_system/runtime/owner_flow.py) 保存合格的 `direction_proposal` 和 `direction_handoff`。新普查的 `company_census.choice` 必须对应本批交接版本。 | 旧版已签的 `direction_choice` 仅对原批次有效。不接受采购线索或收藏作为正式普查授权。缺独立复核时等待。 |
| 公司普查 | `company_census.build` 核对两份同批证券目录、发行人、产品或申报依据、纳入和排除理由、交易资格。Skill3 对照四个财季、机构披露与媒体原件，保留缺项，按 25/15/15/15/20/10 试排六项。交易资格变化跨研究批次生效，手动评分不移入本批。 | `test_company_census` 使用合成数据。真实目录原件的技术读取不证明逐发行人主题覆盖。机构和媒体资料也须逐件核验。没有受审目录或无法验证范围时不开放名单确认。 |
| 本人定公司 | 本人按 `company_census` 版选择公司，同一公司有多份适用评分时亲选版本。保存 `company_roster`，调权只变显示次序。 | `test_owner_flow` 覆盖自动交接、本人终选、重复提交和重启。新提案不替换旧名单。真实名单仍须本人确认。 |
| Agent 3 与日卡 | 07:10、23:50 按已启用来源收件。23:59 的 `agent3` 在同刻的日卡准备之前运行。范围从目标交易日前一个交易日 07:00 到本次截止，正常周末为周五 07:00 至周日 23:59，遇休市按交易日历延续。公司观察和事件增量分开，程序核对冻结范围与评分，经 `roster_review → roster_handoff → roster_gate` 交总控。Part 1 另记 `roster_consumed`。 | 隔离用例已验按名单处理、拒收、重启和 v2 继承。缺名单记等待，缺单股与基准不交卡。跨方向可跟踪，但量化同类组仍需合格。事件的独立审核与实人盲评不由程序代签。 |

即使细分名称相同，公司研究仍须匹配有效交接或历史已签的方向版本和当时有效的目录。目录修订后先重新核对，系统时钟回拨期间不受理冲突选择或沿用旧委托外发。订阅按当前获准公开代码和单日限额工作，其他公司可以按本批授权交本地稿，目录审核本身不扩大外发范围。

盘前 08:30 的 v2 继承夜间冻结名单，按新的收件截止重新检查事件。撤件后若盘前价也缺失，停用受影响的预测，保留原始 v1。见 `test_roster_revision`。

在本页对应的安装版源码根目录设置 `PYTHONPATH=src:tests/runtime`，运行 `python3 -B tests/runtime/browser_owner_choice.py` 可在临时账本复查自动交接、本人终选、双方向评分版本、刷新、窄屏、夜间审核和日卡引用。需已安装 Chrome 和 Node Playwright，不需要账户或外部服务。

## 建议首轮验收

在隔离环境保留测试运行 ID、固定提交、工作台引用、实际完成/阻塞任务和持久化证据。至少覆盖一个周末到开盘的闭环、一份成功签发与成熟标签、一次缺输入停报、一次提交后重启及下一轮读对版本。不能连接正式依赖时照样推动其他模块；真实输入不合格，不给正式预测或有效影子日。不要另加一套周期调度或并行生产账本。
