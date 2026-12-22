# 真实分钟历史文件的隔离验收

## 边界

只允许监督岗在有权评估的机器上核对 [HistoricalData.net 免费样件](https://historicaldata.net/samples.html) 的读取和计算。在源站[条款第 1、3 节](https://historicaldata.net/terms.html)范围内验证。本工具不联网，不执行档案脚本，不传输、不展示实际样本。原始文件、观察、输出、摘要和逐条核对结果只能存放在受控目录。

## Calendar

日历独立取自 [NYSE Group 2022–2024 正式休市表](https://ir.theice.com/press/news-details/2021/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar/default.aspx)，与 [Nasdaq 感恩节公告](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2022-99)交叉核。覆盖 2022 年下半年全部 184 个自然日，按 ET 做日期与夏令时换算。7 月 4 日、9 月 5 日、11 月 24 日和 12 月 26 日休市。11 月 25 日 13:00 早收。共 127 个交易日。首尾外链分别是 6 月 30 日及 2023 年 1 月 3 日。日历记录的可用时刻为本次核验时间，不能解释为历史已收件。

## 执行

在项目根目录，使用与 [M6](build.md) 相同的环境。输入来自受控原件及独立保留的 SHA-256，输出是另一个私有目录。原件审查约束见[历史来源](../M1/history-source.md)。

```sh
PYTHONPATH=src python3 -B -m trading_system.history_audit "$ARCHIVE" "$OUTPUT" < "$DIGEST_FILE"
PYTHONPATH=src python3 -B -m unittest discover -s tests/m6 -p test_history_audit.py
```

同一验收进程独立调用历史读数、[波动](../M2/historical-rv.md)与[因子](../M3/historical-factors.md)的纯计算。只传入所测字段。无业务交付、跨岗资料传递、运行队列或标签回写。对所有有记录的证券日依次做以下校验。

- 按 M0 markets.session 匹配交易日与收盘，日线有记录才核该日分钟。日线全缺与日内缺格分开计数，退市后不续接。
- 独立采用首开和五分钟末收的对数价格差平方和复算 RV。逐日比对 1、5、22 日水平，要求 22 日完整。30 分钟份额全日归一，含半日窗不混用。
- 先计算特征，用半日内前缀重算，逐格比对完整结果的对应前缀。每个周期只读已闭合的整根。再独立核是否具备连续的前置一格和后续六分钟，按格末收盘与六分钟后的收盘复算合计标签。缺失不插值。标签不送入特征。
- 样件的事后调整、历史可知性、缺失交易状态及交易成本均不能作为实时证据。没有完整 252 日参考窗时拒报标准化、拟合、晋级和预测表现。结果中 point_in_time 与 eligible 必为 false，effective_sessions 恒为 0，无任何正式或影子日入账。

## 自测和交接

完整受控样件已经过一次一体复核。逐份核过包内 CSV 摘要、原价与调整价路径、公司行动、日历、缺格、波动率、特征前缀和六分钟标签。原件存在整日无记录和零散缺分钟，计数留在本机。以前一节的命令重跑，不将一次成功当作样本外收益、报价延迟或数据完整性保证。工程测试覆盖错包、路径、摘要、缺格、半日、跨时区、跨日、前缀和独立复算。
