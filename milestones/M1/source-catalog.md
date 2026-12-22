# 同源交易日覆盖核对

[目录入口](../../src/trading_system/source_catalog.py)为本机研究用一次读取。用[官方快速指南第 0 节](https://getmarkethistory.com/docs/quickstart/)明确免账号、免密钥的单证券发现端点。每次运行前由操作者确认用途、[许可](https://getmarkethistory.com/docs/terms/)和外部锚。不得请求目录提供的行情、订单簿或公司行动路径。只允许本地个人核对，不发布清单和响应。

## 手动入口

```python
from trading_system import live_book, source_catalog

rows = live_book.read(book, anchor=anchor)
source = next(r for r in reversed(rows) if r["kind"] == "source_run")
pin = source_catalog.capture(folder, book=book, anchor=anchor)
# 另存本批外部摘要。已有批次复核从下行开始，不重新取数。
report = source_catalog.reconcile(folder, pin=pin, source=source, prices=prices)
```

- folder 是指定的全新仓外路径，父目录事先核准。pin 是本批 batch.json 的外部摘要，source 是外部锚所核的同一 source_run 原记录。prices 是本机日线原件挂载目录。每批输出另行封存。已有原件仅需 verify 或 reconcile。工具不安排后续请求。
- 市场基准先行，其余按已核代码顺序。每项只读一次，HTTPS 固定主机及目录路径，不传密钥、不跟随重定向。逐次核对完整公开计费说明去掉两端空白后的 UTF-8 摘要，原文变化须重新核对许可。状态错误、数据结构与免费说明变化、访问限制或网络失败即停止，已发未成功的分列，剩余项记 not_requested。只读档案缺件、错序、换范围、原摘要不符或多余文件拒绝复核。
- 请求前记录 started_at，读完记录 observed_at。请求前检查前一项实见时刻，回件后先验时钟与单调耗时。倒退时保留已有证据，停止本批，不签发完整批回单。elapsed_seconds 是从保存请求记录之后到响应处理的单调耗时，两个时钟的取点和磁盘开销不同。它们都不能代表源端行情延迟。市场和各项观察可能错开，按各自时钟判断当时已收盘交易日，跨过收盘不能把整批都算作盘后。

## 使用边界

只核美国股票和基金的美元 consolidated 数据目录，日线必须标明取自一分钟数据。按供应商[交易时段定义](https://getmarkethistory.com/docs/bars/)，常规日线日期戳对应纽约午夜，日线和分钟量还可能因收盘竞价范围不同产生差异。只检查来源自述的交易日及时间顺序。记录最后分钟标签并不获取、验证或重构任何分钟价格。

last_daily 是源端最新列为完整的交易日。expected_daily 和 lag_sessions 按每次响应时刻与[官方交易日历](../M2/clock.md)计算。feed_updated 是合并行情更新字段，catalog_updated 是目录整体更新字段。next_refresh_estimate 是提供商的预期更新时间，已过时另标记。首次公开时刻未知，不能将其中一个时钟作为另一个时钟的替代。

reconcile 只重读在对应实见时刻之前本机已经可用的日线原件，逐一分列同日、缓存落后、目录落后和不可比较。只核日期，同日不证明价格相符。目录和缓存属于同一供应商。始终为零根实价、零计日。真实日线到齐仍须通过[收盘核对](../M6/close-log.md)，不赋予分钟、复权或预测资质。
