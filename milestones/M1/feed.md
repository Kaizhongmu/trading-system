# 只读日线入口

依 RUN-01，数据岗仅请求 [Market History 匿名接口](https://getmarkethistory.com/docs/quickstart)。[使用条款](https://getmarkethistory.com/docs/terms)允许内部存储、研究和回测。不得公开原件、回执或可还原原行情的数据。该接口只返回历史样本，不能据此认定行情实时可用。

调用者先确定获准代码和仓外私有目录（已存在，当前用户持有，0700，无符号链接，传入规范化路径）。逐个调用 `market_feed.fetch(symbol, "1d", root)`。固定 HTTPS 主机，仅取默认最近最多 100 根，不传登录信息，不重定向、不自动重试。系统证书未被 Python 识别时返回 TLS_CERTIFICATE，由运行环境将 SSL_CERT_FILE 指向受信任系统证书集合，禁止关闭校验。

- 成功返回 status 为 ok，bars 按 date 升序。date 是纽约交易日，open、high、low、close 为美元，volume 为股数。[原价规则](https://getmarkethistory.com/docs/corporate-actions/)对应 adjusted 为 false、adjustment 为 raw。拆并股和分红未消除，跨公司行动的收益须另核。
- 源日线按纽约零点标日期，由常规交易时段分钟数据聚合，常规 09:30–16:00，提前收盘日截止 13:00。收盘价为聚合口径，未核官方收盘竞价。保守到当日 16:00 ET 才接纳。缺日不补，使用者仍须对照受验日历核验连续性、最新日期和停牌。
- published_at 未知，request_seconds 是请求用时，不能推算发布延迟。observed_at 是实际接收完毕，stored_at 是原件同步后，available_at 是解析完成后，均为带偏移的 ET。只在回执写成后返回。按 receipt_id 定位本地回执及其对应原件，两者均独占创建、0600。SHA-256 复核文件完整性，无外部署名或双副本保证。
- `market_feed.load_latest(symbol, "1d", root, as_of=...)` 读截止时点可用的最新回执，接受带时区 ISO 字符串，默认当前时刻。禁止将首次观察到的历史序列回填为当时已知。失败返回 status 为 error、error 原因及空 bars。不得自动以旧回执抵消请求失败。模块内只供数据岗读取，跨模块仍走 communicate。
- 1m 返回 NO_FREE_MINUTE_SOURCE，不联网。该源分钟查询需付费，[另一家匿名试用](https://www.marketdata.app/docs/api/authentication/)只允许指定演示品种历史，未覆盖本轮。禁止以日线拆分分钟、以演示品种替代目标或计入影子日。

## 自测和恢复

运行 `PYTHONPATH=src python3 -m unittest discover -s tests/m1 -p test_market_feed.py`。离线反例覆盖请求前拦截、证书、限流、空结构、文件权限、禁止覆盖、回放时钟和摘要错配。真实回执在仓外验证成功读回及截止时间。故障时保留原件，恢复证书或目录后重新请求并生成新版本。原件无有效回执时不供下游读取。
