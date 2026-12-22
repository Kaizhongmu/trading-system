# M3 · RUN-01 R02 日内标准化

[本轮决定](../../DECISIONS.md)覆盖[旧交接](build.md)的 R02 待决项。新增[独立计算入口](../../src/trading_system/seasonality.py)，保留 intraday.normalize_diagnostic 的 20、40 日等权对照及原门禁。当前未接正式模型、业务消息或影子评分。

```python
from trading_system.seasonality import normalize_seasonal

result = normalize_seasonal(current, points, sessions=sessions, fit_at=fit_at,
                            series_ref=series_ref, binary=False)
```

上游经 communicate 取得获验的单序列快照。current 和每条历史点均含 session_date、series_ref、slot_minutes、slot_end、available_at、value。series_ref 须绑定品种、因子、变换版本及复权等口径。调用方用 MinuteTape 和 raw_factors 校验逐分钟闭合、停复牌、重积累、时效及冻结版本，缺值传 None。当前格的截止与行情来源仍由外部核验。函数无法从标量恢复上述证据。

sessions 为连续交易日历，末个交易日即目标，fit_at 不晚于目标开盘。只取该时刻已收盘、时长与目标相同的此前最近 252 个交易日，二值取 20 日。半日与整日分开，短日历史可能长期不足。points 只交上述日期、同一格长及桶内相同起始分钟偏移的各桶点。半小时从美东 09:30 起算，桶和偏移均从零开始。重复点、错位、晚到、混口径、未收盘历史或当日混入抛 ValueError，调用方须扣留。每格可用时刻应在闭合后 0 至 10 秒内。

连续项每桶按 252 个值的线性分位数（零基位置 251p）取 1% 和 99% 界，截取该桶最近 20 日与当前值。最新日龄 j=0，最旧 j=19，按 (19/21)^j 归一加权。各完整桶均值等权回归常数、sin θ、cos θ，θ=2π(桶号+0.5)/计划桶数。用目标桶拟合值作中心，尺度为该桶 20 日相对拟合中心的加权均方根误差，不作自由度修正。结果为截后当前值减中心再除尺度。二值仅减同位置 20 日加权真值比例。

返回 position、observations、buckets 及 missing_by_bucket，后者按当前偏移列各不完整桶缺少的日数。缺失不向前补齐。连续项 phase_df 为可用桶数减三，恰三桶仅可插值，零剩余自由度，不能由此声称拟合可靠。未测其他偏移。当前缺值、目标桶缺历史、不足三相位、恒定样本或零尺度、早收后目标及非完整半小时日均返回 value=None 并列 reason。不得回填旧值。

[NIST §6.3.2.4](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc324.htm)说明历史权重递减。[pandas ewm](https://pandas.pydata.org/docs/reference/api/pandas.DataFrame.ewm.html)给出 span 与 α 的换算和 adjust=True 的归一权重。[Andersen 与 Bollerslev 1997 图 6 及附录 B](https://public.econ.duke.edu/~boller/Published_Papers/joef_97.pdf)以更丰富的周期函数刻画日内波动。本项目的截窗、单谐波、时长分组、线性分位和残差尺度均为工程选择，未验证真实预测收益。

按[契约环境](../../tests/contracts/README.md)执行以下命令。[匿名测试](../../tests/m3/test_seasonality.py)用构造的日历和标量核算，不能作为真实交易样本或独立验收。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests/m3
```
