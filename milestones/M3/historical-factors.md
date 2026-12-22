# M3 原价分钟离线诊断

[计算入口](../../src/trading_system/historical_factors.py)接受上游已核的单品种、单日、按时间升序的原价分钟。上游负责核准归档摘要、许可、交易日及收市钟点。以下两个调用各自只产生一张表，键为美东时间带偏移的格末。不得把第二张表回填到第一张表或按标签有无筛选线上输入。

```python
from trading_system.historical_factors import historical_features, historical_labels

bars = sample.minutes(symbol, day, close=close)["bars"]
features = historical_features(bars, day=day, close=close, slot_minutes=2)
labels = historical_labels(bars, day=day, close=close, slot_minutes=2)
```

- 09:30 起按 slots 的计划留足收市前六分钟。只需当前格完整就能出特征。标签另外要求紧随的六根分钟完整，以格末收盘和第六分钟收盘计算对数基点。观察值无法证明实际成交或成本后净收益。
- 缺分钟及显式 halted、resumed、unknown 切断窗口，该分钟不参加计算。归档未给状态时只检查分钟连续性，不能识别未报告的停复牌。半日传 13:00，普通日传 16:00。跨日、越界、重复、混入复权字段均拒绝。若已丢弃标识，函数无法识别上游混股，须直接传单次 minutes 返回的 bars。
- periods 使用 intraday 的开盘锚点，按字符串键给出最新完整 2、5、6、12、15 分钟的 OHLCV、起止时刻、开收对数基点及收盘区间位置。未完成为 None。2、6、12 分钟沿用 candles 的形态、ATR 和连续量，零实体或零振幅返回空形态，参考不足的项省略。未输出反转交易信号。momentum_bps 按连续段复用 5、15、30 分钟动量，刚好满窗时从窗首开盘算起。
- 当前没有已核的同口径 20 日和 252 日参照，normalization 保持 None 并列缺口。隔离原价研究不构造 MinuteTape 的复权版本、到达时刻或资格。无盘口、订单流、预测、训练或正式影子用途。

[合成反例](../../tests/m3/test_historical_factors.py)覆盖截短前缀、未来改价、缺分钟与停复、日界、半日及混入复权字段。用 `PYTHONPATH=src python3 -m unittest discover -s tests/m3 -p test_historical_factors.py` 复验。
