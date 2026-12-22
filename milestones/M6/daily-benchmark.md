# LIVE-01 日频基准预登记与事后核对

[计算](../../src/trading_system/daily_benchmark.py)仅产生确定性诊断。每次一只证券。同一前收至下一交易日开盘、收盘分别计算，以自然对数收益乘一万为 bps。两者均从前收起算，不能相加。缺前收时可预登记零收益计划，但没有可比价格起点。结果不授予基准误差日、配对日或有效影子日。采集、对账和计日由外围分账处理。

## 输入

先在受控端用 `market_feed.load_latest` 按实际截止取得经原始字节和元数据摘要复核的 1d 完整成功回执。不要从研究台的展示序列反推。外围另核真实发行人、证券身份、交易资格、可用时间和权限，并独立保存原件与先验摘要。只接受该路由已有的美元、常规时段、原价、未知交易场所与未知停牌状态。显式缺行、非正价格、异常 OHLCV、日期乱序和改口径拒绝。可见日期连续也无法排除盘中停牌、拆股或其他行动。不能据此证明复权或无停牌。

调用 `freeze_daily(receipt, symbol=..., target=..., as_of=..., calendar_available_at=...)`。交易日为 ISO 日期，时间为带偏移 ISO 字符串，exchange 可指定 NYSE 或 NASDAQ。日历取 trading_clock，calendar_available_at 为日历实际可用时刻。目标必须是尚未开盘的真实交易日。冻结前最多取到它的上一交易日。可选 market 仅收独立的 SPY ETF 同源日线回执，不能标为指数。调用方负责限制适用清单、版本时标及真实冻结时间，禁止回填。冻结时独立保留 `digest(canonical(frozen))` 及输入链。

## 同一日的两段各自登记三项

- zero_return 事先固定零点。没有该基准独立的已核正 σ 时只比较点误差。
- previous_volatility 要求上一交易日截至当时已经核准的同预测区间波动率，均值为零。无证据时整体缺失。日线一根的涨跌或高低区间不能代替该分布。
- market_beta 以已核的同频收缩 β 乘目标区间市场事前预测，零截距。要求 SPY 和个股两套连续历史起止一致，至少有一对相邻交易日。外部须审核估计窗口、收缩规则、时点、实际代理映射和相同区间。严禁将目标日市场实现收益、昨日涨跌或收盘间 β 填入隔夜预测。独立正 σ 缺失时仅可保留点预测。

可选 sigmas 按 open 或 close 再按基准名索引。market_forecast 仅按 open 或 close 索引。证据均含 symbol、previous_session、target、horizon、receipt_digest（完整个股回执的规范摘要）、price_basis 为 raw、currency 为 USD、available_at。σ 证据另含 kind 为 sigma_bps、benchmark、value。市场证据另含 kind 为 preopen_market_forecast、market_digest（完整市场回执规范摘要）、proxy 为 SPY、beta、expected_market_bps。每项完整证据的规范摘要必须在外部独立复核集合 verified_inputs 中。集合本身没有认证能力，真实调用者必须独立核来源，不能从本次待核件生成许可。无已审证据省略这些输入，不补造正态分布。

## 对账

调用 `reconcile_daily(frozen, receipt, as_of=..., frozen_sha256=...)`，receipt 为后续取得的同证券同路由完整回执。日线在目标日收盘并实际可用后才可同时核两段，不把日线当开盘即时报价。缺目标日或相邻前收时 mature 为假，所有实值和误差留空。冻结前收若在新回执中修订，原预测不重算，退回复核。若冻结时缺前收，只能使用后来的紧邻前收做事后诊断，永久保留 MISSING_PREVIOUS_CLOSE。残差为实际减预测，另报绝对误差和平方误差。仅在点预测及锁定 σ 均有效时调用 calibration.log_score。mature 只描述结果材料齐全，eligible 恒假。

[算术和拒绝测试](../../tests/m6/test_daily_benchmark.py) 在仓库根用验证依赖运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m6 -p test_daily_benchmark.py`。测试只用不透明数值边界，不代表实盘观测。

### LIVE-01 同号异件修复

监工反例中，成熟回执沿用旧编号却增加目标日，旧函数曾允许结算。现在同一编号必须匹配冻结时整份回执的规范摘要，包括当时的元数据和全部历史行。内容有变报 RECEIPT_CONFLICT，原件未变且缺目标日仍未成熟。冻结格式和既存原件不变。[回归](../../tests/m6/test_daily_benchmark.py)覆盖替换目标日和单改元数据。
