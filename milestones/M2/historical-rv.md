# 原价分钟回放与已实现方差

[离线回放](../../src/trading_system/historical_rv.py)只评估[历史样件](../M1/history-source.md)的处理流程。调用 `evaluate_history(sample, symbol, sessions, cutoff=..., evaluated_at=...)`，传已验样件和独立核对的 markets.session 日历，覆盖回放起始日至截止所在美东日期。调用方核对来源和日历版本。两个时间均带时区。evaluated_at 是实际评估时刻，用于检查日历快照可用时间。cutoff 限定历史观察终点，不晚于评估时刻。按实际收盘时间取已结束的交易日，恰在收盘可纳入。未证明当时发布时间、到达时间、停牌、调整版本或历史可用性。

## 读数

- days 逐交易日排列。按美东 09:30 开始的连续原价分钟检查整日 390 格或提前收盘 210 格。缺任何一分钟则 minutes_missing 计缺格数，rv_5min_bps2 留空。无记录日同样处理，不推断无成交，不向前借日。
- 第一段从开盘价起算，后续从前一段收盘起算。每五分钟取末格收盘，按 [Part 1](../../src/trading_system/baseline.py) 对 78 或 42 段对数收益按基点计平方和，隔夜跳空不进入。原价样件缺正式复权及可用时点证据，不能构造正式 VarianceDay。
- 每行 har_inputs 使用截至该日含当日的连续 22 个已闭交易日，完整半日按实计入，不按时长放大。返回最近 1、5、22 日 RV 均值，单位 bps²。少于 22 日或窗内有缺分钟时三项一起留空。
- profile_30m 按开盘后顺序列 13 个半小时份额。每六段收益平方和除以当日 RV，22 日等权平均后用 [variance_shares](../../src/trading_system/prior.py) 归一。检验日内 U 型分布时保留实际形状，不强制两端较高。含半日或零 RV 日的窗口保留 HAR 输入，份额留空，分别标 HALF_DAY_PROFILE 或 ZERO_RV_PROFILE。短窗和缺格同样不输出份额。
- 顶层 har_inputs、profile_30m 和 blockers 只反映末个已闭日，未闭日不读分钟。无已闭日标 NO_CLOSED_SESSION。即使 blockers 为空，也仅表示上述计算完整。scope 固定 HISTORICAL_RAW_ONLY，point_in_time 和 eligible 恒为 false。未训练、未估 HAR 系数、不生成预测或先验卡、不计影子有效日。结果限本机内部评估。

在具备项目契约校验依赖的环境运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m2 -p test_historical_rv.py`。回归只使用合成价格，涵盖截止前缀、夏令时、日历断链、缺格退出窗口、半日和零方差。
