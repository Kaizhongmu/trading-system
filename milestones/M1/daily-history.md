# 按需核对长窗原价日线

**LIVE-01 修订。** 续前逐件核对原始响应、请求和回执。每个请求保存单调钟作用域。[Python 时钟说明](https://docs.python.org/3/library/time.html#time.monotonic)中 macOS 的跨进程起点自 3.10 统一。遇旧版或异时基，必须从本进程载入后另过 30 秒，仍须同时通过真实时间检查。拒收时不自动重试。旧请求无此字段仍按原件读取。

[适配器](../../src/trading_system/daily_history.py)独立于[桌面最近一百根](feed.md)。只供经审核的本机个人历史研究和事后对账。没有实时、分钟、复权或首次发布时间证明。永不授予影子日或交易资格。

## 来源与使用

2026-12-22 核查 [Market History 匿名示例](https://getmarkethistory.com/docs/quickstart)、[美国股票与 ETF](https://getmarkethistory.com/docs/guides/historical-stock-market-data/)、[日线定义](https://getmarkethistory.com/docs/bars) 和[许可范围](https://getmarkethistory.com/docs/can-i/)。允许本人本机保留和内部研究，遵守[使用条款](https://getmarkethistory.com/docs/terms)。禁止公开原件或可还原的数据。免费匿名 1d 路由可按 start 和 end 请求最近两年，带日期的请求同一出口地址每 30 秒最多一次。分钟线和需要授权的付费路由均不调用。即使正式接口文档介绍拆股或总回报处理，本入口也不请求那些选项。

## 一次一件

- 调用 `fetch_history(symbol, root, start="YYYY-MM-DD", end="YYYY-MM-DD", exchange="NYSE")`。仅传获准代码，交易所可选 NASDAQ。传预先建立、当前用户独占的仓外 0700 本地绝对目录，不接受软链接和云同步路径。同一个公网出口必须共用一个固定专用目录，禁止与旧日线或其他档案混放。上线前确认没有其他设备或程序在同一出口调用带日期路由。目录锁不能控制其他目录或设备。
- 开始和结束均按含端点的美东交易日范围核查。要求最近两年与受验交易日历覆盖范围的交集。休市端点不补，至少一日，提前收盘日也保守到 16:00 ET 方可请求当日。以实际响应按美东零点转换后的交易日逐日核对。缺失、重复、错序、假日有值、换代码或内部标识、填充、量价失常均扣留。没有实际 HTTP 实测前不能声称匿名服务返回的端点、长度或字段已通过实测。
- 单次固定 HTTPS GET，无凭据、不跟随跳转、不重试、不轮询。以目录非阻塞锁串行化分布在多个进程的手工调用。联网前独占创建请求凭据并同步，网路错误和 HTTP 错误也记完成回执。自上次完成起系统时钟和单调时钟均至少经过 30 秒方可再试，检测到单调钟重置时另要求模块载入已足 30 秒。RANGE_BUSY、RANGE_COOLDOWN 直接返回。请求中断产生孤件报 UNFINISHED_REQUEST，摘要损坏报 HISTORY_LEDGER。停止并人工核查、原样留证，不删件绕限，不另换目录续抓。
- 原件与请求、回执均以 0600 独占创建。非 200 不下载正文，超出 512 KiB 不入库。完整收到但解析失败的原件隔离保存，带失败回执，永不返回部分样本。成功结果含 bars、receipt_id、请求路径、起始与收到、存储、可用时刻，published_at 留空。时间来自本机，不能把历史标签当时点已知数据。

## 复核

将 receipt_id 与调用目的、审批和运行截止独立封存。用 `load_history(root, receipt_id, as_of=...)` 只读重验指定版本，as_of 为不晚于现在的带时区时间，省略取现在。核请求、回执和原件三层摘要、日历与时间，禁止自动回退到旧版或触发请求。返回原价美元及股数，不推断官方竞价收盘、无停牌、公司行动或调整因子。跨拆股及分红须另行核实。摘要不证明签名、独立备份或原始首次可知时间。

[边界回归](../../tests/m1/test_daily_history.py)在验证环境执行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p test_daily_history.py`。仅用离线数值与 HTTPS 替身，无真实行情或样本。隔离入口可整体停用，旧读取路径不变。
