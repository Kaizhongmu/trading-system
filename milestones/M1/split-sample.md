# 拆股调整分钟样件的本机读取

只在已核准的本机工程验收中使用 [FirstRate Data 免费样件](https://firstratedata.com/free-intraday-data)，按[来源许可](https://firstratedata.com/about/license)限制使用。原件、标识、回执、摘要和实际输出留在受控区。读取器不联网、不写盘、不解包到文件系统、不执行内件，不向业务或影子投递。

`trading_system.split_sample.read_sample(root, ticker, pin)` 的 pin 来自独立保留的回执原字节 SHA-256。回执再锁定 ZIP。验收端应独立核准样件清单和 pin，现场重算只适合测试读取。沿用历史读取器对仓外目录、属主、0700 目录、0600 单链接普通文件和路径的要求。拒绝多字段、错链接、未核准用途和倒序时钟。下载开始、收到、落地均须带时区，落地不晚于核验时刻。它们无法证明历史时点的首次公开、实时可用或传输延迟。

只接受六件平铺的 DEFLATE ZIP32，压缩总长至多 2 MiB，展开总长至多 4 MiB，单件至多 2 MiB 及压缩长度的 40 倍。逐件核名称、边界、长度及 CRC。返回 meta 原回执、members 各内件字节数和 SHA-256。仅解析 1min 与 5min，其他内件只做完整性核对。任一失败整组拒读。

两种粒度均按 ET 的柱起点索引，保留前夜原日期、所有时段与缺格。拒绝重复、逆序、错格、夏令时歧义、无效时刻及收件时尚未走完的柱。五项 OHLCV 使用 Decimal 原精度，按拆股调整，未调分红，量允许小数，不能当原成交量。无成交可缺格，缺格原因待核，禁止插补。coverage 中 first_at 与 last_at 是实际首末柱起点，rows 是原行数，outside_wall 仅统计早于 09:30 或不早于 16:00 的行。节假日、早收及有效会话须由调用端另核日历。

合成回归命令为 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p test_split_sample.py`。
