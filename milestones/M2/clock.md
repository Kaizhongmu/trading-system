# RUN-01 · 美国股票交易日与 R05 截止

[交易时钟](../../src/trading_system/trading_clock.py)的 US-equities-20261222.1 于 2026-12-22 核对。仅覆盖 NYSE、NASDAQ 现金股票常规交易，2025–2027 每年分别 250、251、251 个计划交易日。尚未来到的日期只代表已公告安排。临时变更须重新查官方通知，另存日历版本和获知时间，暂停受影响的旧计划，不回写。

## NYSE

[ICE 三年公告](https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx) 核 HOLIDAY 表及三个脚注。[全国哀悼日公告](https://ir.theice.com/press/news-details/2024/The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx) 加入 2025-01-09 全日休市。[NYSE 交易时段与日历](https://www.nyse.com/trade/hours-calendars) 核 Core Trading Session 和 2028 年元旦无补休。

## NASDAQ

[2025 Holiday Schedule](https://www.nasdaq.com/docs/2025/01/06/2025holidayandtradinghours.pdf) 另查 [ETA2025-1](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2025-1) 补 1 月 9 日。[2026 与 2027 交易表](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule) 分年核 Market Status。两市核对结果相同。13:00 ET 早收为 2025 年 7/3、11/28、12/24，2026 年 11/27、12/24，2027 年 11/26。早收只调整常规时段终点。前后边界链接为 2024-12-31 和 2028-01-03，见[跨年提醒](https://classic.nasdaqtrader.com/TraderNews.aspx?id=ETA2024-84)及上列日历。不能用边界链接生成范围外的交易日。

## 接入与缺口

1. calendar_rows 接收含首尾的 date 和真实快照可用时间，每个自然日一条 markets.session。通过 communicate 提供同版已验快照。调用方必须核验来源与真实到达时间。禁止用历史交易日期代填可用时间。本次整理的日历不能证明往日当时可知。
2. version_plan 要求日历至少包含前一交易日至目标交易日，且止于目标日。前交易日夜、跨越的周五和周日、目标日前夜均在美东 23:59:00 截止，同刻合并为一份，最后一夜标 v1。普通隔夜只有 v1。周五休市时周四初版仍保留周五检查点。周一休市则周日检查后周一夜冻结 v1，周二盘前 v2。跨周末时取公告开盘前 30 分钟，当前均为 09:00 ET。
3. live_checkpoint 读系统时间，仅在截止当分钟开放冻结。check_batch_clock 可复核已记录的冻结时间，不能证明真实执行。运行方需按交易所、名单、目标日、版本只追加一次，以原始输入指纹固定 v1，并在 v2 引用已验 v1。漏跑留缺口。校验、计算、审核与发布另记实际时间，禁止补造历史卡。
4. premarket_inputs 只验 v2 预选的单证券连续片段，要求区间落在 [04:00,09:00)，结束、接收、可用依次不晚于截止。返回本地不可变比较字节。原始消息和许可由 communicate 上游验证并保留，完整覆盖和新鲜度需单独确认。沿用 prior 的前收结构，不读目标常规交易行情。旧 daily_update 的前交易日盘前逻辑不能直接代替 v2。
5. 本模块只做计划和输入检查，不启动任务、出卡、接行情或签发评分。要传递独立版本关系，须由架构核对现有消息能否绑定 v1、v2、截止与各版复核指纹，必要时走契约变更。运行日和有效日须由独立日志核实。

按 [M0 校验环境](../../tests/contracts/README.md) 运行以下离线自测。样例时钟只测边界。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests/m2 -p test_trading_clock.py
```

## RUN-01 排班和盘中回放

旧排班只认相邻自然日，旧盘中回放只认前交易日盘前，导致节后排班报未决、有效 v2 被拒。现有 [plan_night](../../src/trading_system/operations.py) 和 [Replay](../../src/trading_system/realtime.py) 增加关键字参数 `clock`，对 2025 年起的交易日必须提供。调用方把 `{"sessions": [...], "cutoff_at": "...", "frozen_at": "..."}` 追加到原核验数组末位再计算摘要。sessions 为截至目标日、至少覆盖上一交易日的同版日历。冻结记录须在截止当分钟且不晚于调用时刻，日历须在截止已知。历史无时钟接口仅留作旧版复验。

- 排班只接截至 now 的最新检查点。周五检查点可安排周批，夜间最终 v1 可排学习训练。v2 依赖已验 v1 和本轮交付复核，只排盘前快照、修订和复核，不加训练。若交付还需从头处理，预算会超时，按延期处理。复核必须早于开盘。
- 回放核对卡片截止与冻结记录。v1 用前交易日盘前，v2 用目标日盘前。周五等中间检查点不得作最终卡。调用方另验卡片来源、v1 关联和复核记录，明确选用哪版。估算与回放均不签发卡片或派发任务。
- 合成反例见 [DST 周一与错版卡](../../tests/m3/test_replay_clock.py)、[周一休市与未来日历](../../tests/m6/test_checkpoint_schedule.py)。若日历变更或冻结不实，暂停该批并保留缺口。
