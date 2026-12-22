---
name: skill1-intake
description: 交易系统的 Skill1 新闻与公告采集。Agent 1、2、3 有重叠检索、Apple News 卡片定位、读取超时、漏采或更正稿时，共用一次采集计划、核验消息权限并定向恢复。适用于本项目，不能授予数据源或业务权限。
---

# Skill1 共用采集

先核本批来源、用途、截止、可用预算及允许的操作。现有许可下只做离线工程，旧研究件只能按原路由做本机 QA。此技能本身不操作界面、不联网、不触发定时任务。获准实际读报时另按本机 apple-news-reader 操作条件执行。公开仓不存请求、正文和原始日志。

## 先集中任务

- 总控收齐当前已知请求，给每次请求唯一 origin 和返回位置。核查、研究与未来事件登记可共享同一读取动作，各自的准入和可见时刻单独核验。业务结果只走 communicate。
- 依[仓库运行说明](../../../milestones/M1/build.md)准备 Python。plan 和 match 可用标准库直接运行。登记、归档与业务契约验证必须使用完整校验环境，缺依赖即阻断。从仓库根用 `PYTHONPATH=src python3 -B -m trading_system plan`。受控进程从标准输入传 JSON 对象，唯一字段 requests 为 [ReadRequest](../../../src/trading_system/collection.py) 数组。必填 origin、publisher、channel、target_ref。Apple News 用 apple_news 渠道，所有 AX 请求还须有准确 title。state_ref 绑定用途、证据深度、已观察的变化及信息截止。version_ref 只用可核的不可变版本，不能用 URL 代填。没有版本时仅在同一已核 screen_ref 内合并同目标。状态未知就独立读。
- 输出 foreground_serial 和 other 各为若干组从零开始的原请求位置。每组仅取一次，将结果连同全组出处交回。由一人控制前台，其他受授权的非界面操作可并行。新批、换版、需补正文或有冲突时重新核查。标题相似、同公司、同交易均不足以合并来源或事件。

## 一屏处理多个目标

1. 前台拥有者确认窗口、选中标签、频道和最新栏目，取一份 AX 可见卡片元数据。每张卡保留 publisher、完整 title 与可核 target_ref，有可靠版本才给 version_ref。失效行号不能作标识。未加载先记待核，不能报空。
2. 标准输入交 `PYTHONPATH=src python3 -B -m trading_system match`，字段为 screen_ref、cards、targets，可附 query。targets 各含 origin、publisher、title、state_ref，可加 target_ref、version_ref。只输入已有、获准的元数据。输出 matches 按原目标位置分组，missing 与 ambiguous 分列。没有唯一匹配就保持缺口，不能改选其他媒体或放宽题名。
3. 需连续执行时在同一个受控进程中调用 [locate](../../../src/trading_system/targets.py)，把各组 requests 展平交 ReadQueue。前台从首次派票就传入已核的 ax_window_ref 和 ax_tab_ref。指定版时，卡片、详情与回执的 version_ref 均须与请求相同，错版或缺版在当前步骤停止，禁止先开错版再确认。初始无版本只对原已核快照有效。卡片或详情首次出现的可靠版本，从该步起约束后续核对和重试，缺失或矛盾即停前台。仅在回执见版时只作追溯，不能回写初始计划。每批共用一个协调者，显式传原批起点、原时限及本次许可的重试次数。仅在已获操作授权后按 take、confirm、complete 执行。每次操作前查当前焦点、频道、目标和快照。变屏后重定位。确认搜索框实际值再提交。卡片和文章分开核，后台新标签须核父标签。不能确认身份就停前台，保留其他通道进度。
4. 每次操作记实际用时、原任务及各出处、实际渠道、失败原因和未完成项。只在原来源与整批截止内用 fail 重试可恢复的失败。重试沿用已核标签，不重新计算预算。进程丢失时先核独立回执及剩余时限，不能靠旧票继续操作。备用来源另记，禁止覆盖原缺口。

## 核对缺口再交接

- 以独立计划建立 [Target](../../../src/trading_system/triage.py)。获批范围由独立依据给出。派发前用 check_scope 对照完整任务与批准意图，只将返回值交队列。按计划的 fallback_for 明确指定备用和原任务的对应关系。同刊备用沿用原时限，原任务已确认失败且预算尚足才可派发。未独立确认的缺口不触发补证。
- 用 reconcile 对齐计划、ReadQueue 的逐请求终态以及本屏 missing、ambiguous。历史回执只供诊断。超时即使有引用也保留失败，重试未发就过期仍保留已发生的尝试。summarize 只报工作量。同组读取一次，保留全部请求方。awaiting_registration 只表示等候登记。
- Agent 3 用 [reconcile_sources](../../../src/trading_system/coverage.py) 核独立扫描凭证、登记版本及来源范围，再由 [preflight](../../../src/trading_system/delivery.py) 对齐实际日历、覆盖窗、两份增量和质量。未完成不报空，备用补证不改变原渠道失败，技术候选不能用于自动投递。

## 交接和修复

交给 [Part 1](../../../milestones/M2/build.md) 时分别保留首发、系统首次可知、修订和每版复核可用时刻。完整交易日的结构观测不能早于该日实际收盘。日历尾部、基线、标签或回执缺口交对应岗位补证，不重新读已核文章。标签仅送获准离线端，新闻和每日更新端不得持有标签。

先按[问题与复验](references/recovery.md)确认失败属于哪一步。按[长期修复流程](../../../docs/governance/team.md#长期修复流程)保留触发条件，补反例，修主责实现及调用方，把新发现写回本技能的复验清单。未通过独立复验不得关闭问题。

精确区分可见卡、成功读到的范围、待核、正式证据。登记版本按[新闻契约](../../../contracts/news/README.md)核验。仅更新时刻、仅标题、同级冲突和事实截止后首次取得的材料不得支持正式方向。发现慢点、重复或误取时，先定位到匹配、排队、读取、登记或下游使用，再交专业监工裁决。把可复现的失败固化成对应层拒收测试，修代码和调用它的角色指令，在原样本对照正确性、耗时及缺口。独立 QA 复核后才报告改进，材料不足时标明未测。
