# 产品角色与工作流检查表

这张表是核验入口，不等于运行状态。仓库中的 `.codex/agents` 定义开发/审查角色，`.agents/skills` 定义可调用的方法；产品端的调度和执行独立存在，必须以运行日志验证。每个功能回报四列：定义、接入、隔离运行证据、真实依赖证据。

| 原设计功能 | 现有定义或入口 | 必须证明的实际行为 |
| --- | --- | --- |
| Agent 1 新闻与趋势 | `agent1`；[Skill1](../../.agents/skills/skill1-intake/SKILL.md)、[Skill2](../../.agents/skills/skill2-trend-research/SKILL.md)；[研究入口](../runtime-briefs.md) | 按配置窗口生成能复核的趋势版本并递交 Agent 2，不是假装读到正文；返回为空也须留原因。 |
| Agent 2 公司和打分 | `agent2`；[Skill3](../../.agents/skills/skill3-company-research/SKILL.md) | 方向到冻结清单的版本交接；调权重只重排，不重新打分；手选公司和未上市标杆分开。 |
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

先到“运行记录”核对服务、交易日和下一项任务。应用运行时，`clock.day_tasks` 按美东日历安排 07:10 和 23:50 收件、计划日 23:59 盘前准备、交易日 08:30 更新、09:00 激活和收盘后一分钟复盘。默认首格 09:32:08 核对，目标截至 09:38。提前收盘按实际收市时间截断。服务停止期间不触发，也不补签错过的时格。

在“Agent 实况 → 流程详情”核对同标的、同日期的执行回执。Agent 1 按任务使用 Skill1 和 Skill2，Agent 2 使用 Skill1 和 Skill3，Agent 3 的增量收件用 Skill1，关联公司路径再用 Skill3。文章抽取单用 Skill1。用 `brief-schema` 核对方法版本，再查真实来源、调用、草稿、独立复核和下游引用。已配置和已有草稿都不能证明正式交付。隔离环境用 `test_service_handoff` 核准备与签发，`test_commit_recovery` 核预测和成熟标签在提交前后中断时的恢复。

## 建议首轮验收

在隔离环境保留测试运行 ID、固定提交、工作台引用、实际完成/阻塞任务和持久化证据。至少覆盖一个周末到开盘的闭环、一份成功签发与成熟标签、一次缺输入停报、一次提交后重启及下一轮读对版本。不能连接正式依赖时照样推动其他模块；真实输入不合格，不给正式预测或有效影子日。不要另加一套周期调度或并行生产账本。
