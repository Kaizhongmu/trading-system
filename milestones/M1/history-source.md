# 离线分钟样件的内部评估

[免费样件](https://historicaldata.net/samples.html)及[许可第 1、3 节](https://historicaldata.net/terms.html)允许免费评估，限制再分发。只验证读取和历史回放工程，禁止对外发布原件或足以重建大量源数据的输出。不得把样件用于确认本期名单、真实影子天数或历史当时可知性。

## 输入与核对

数据岗用 `history_sample.load_sample(path, expected_sha256)` 一次载入，path 取仓外私有目录中规范绝对路径，目录 0700、文件 0600。预期摘要须来自独立保管的本机指纹。包内清单本身不能证明来源。失败抛 ValueError，停止整批。无网络、磁盘解压或附带脚本执行。

只接受 2022 下半年指定格式。压缩包至多 16 MiB，固定 12 个成员，拒绝路径别名、重复、特殊文件和加密。展开声明总量至多 48 MiB，每个 CSV 上限 16 MiB，其他成员各 1 MiB，单文件压缩比上限 40。逐一核 8 个 CSV 的成员名、字节、摘要、表头、行序、日期范围、价格区间和成交量，按证券配对日线和分钟日期、退市后缀及事件。仅消费 OHLCV 和行动字段，未对 VWAP、交易笔数或复权因子做独立经济验证。该读取器限这个有完整调整列的样件，不适用于空调整列、无成交事件行等其他格式。

## 时间与接口

按[产品选择说明](https://historicaldata.net/choosing.html)及包内说明区分原始与调整数据。sample.symbols 为代码元组，first_day、last_day 是覆盖区间的 ISO 起止日期。单票实际日期由 daily(symbol) 返回的 date 确定。退市后不续接，不跨票补缺。

- daily(symbol) 和 minutes(symbol, day, close=...) 只给原始 open、high、low、close、volume。价格为浮点，原量为整数。日线不推断盘中可见时刻。
- 调用者按独立交易日历只传开市日及纽约时间收盘字符串 `16:00` 或 `13:00`。分钟只选 reg，原始时间为分钟起点，start_at 和 end_at 带 ET 偏移，区间左闭右开。09:30 起，末格结束于收盘。时段标记冲突拒绝。bars 只含源中实有记录，missing 列所有缺格起点，complete 只表示该窗口无缺格。无记录的区间全缺，不推断停牌或零成交。
- adjusted_daily 和 adjusted_minutes 单独返回带 adj_ 前缀的事后调整列，禁止送入预测。actions(symbol) 单独按日期给出 dividend、dividend_type、split 原文字段，盘前标记也核对。只供事后核验，不推断公告时间。
- 源未证明历史发布时间、实际接收和处理延迟。格末只能用于回放排序，不能等同于历史可用时间。真实时点证据另核。样件未覆盖本期交易日。

离线结构测试运行 `PYTHONPATH=src python3 -m unittest discover -s tests/m1 -p test_history_sample.py`。真实验证在私有区按证券逐日遍历，与独立日历核对，缺格保留。不得用其他证券、日线或调整数据修补原始分钟。
