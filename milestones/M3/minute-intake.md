# LIVE-01 本机分钟收件

[收件端](../../src/trading_system/minute_intake.py)只处理当前交易日已结束的一分钟常规盘行情。它不联网、不调度、不生成审批，也没有发布、计天或交易入口。没有获准源时，可直接给运行日志使用以下只读调用。

```python
from trading_system.minute_intake import minute_status
summary = minute_status()
```

缺根目录、缺独立审批摘要或清单失效，status 为 NO_APPROVED_MINUTE_SOURCE。若本机已具备外部独立核准的来源清单，可传 minute_status(root, approval_pin=approval_pin)。通过只报 APPROVED_SOURCE_ONLY。两者都返回本机 UTC 的 as_of、reason_codes、ofi_mode=MISSING 和 released=False。未读取行情或调用外部服务。分钟 OHLCV 不能证明逐笔最优档完整，真 OFI 基准仍不可验。

## 受控目录和授权

root 是仓外、本机数据卷、非云同步的静态绝对实路径，目录权限 0700，文件权限 0600，均由本用户拥有。禁止符号链接和文件硬链接。目录按会话专用。H(x) 表示 digest(canonical(x))。approval_pin 为独立审批者从可信渠道给出的 approval.json 原字节 SHA-256。外部须核对审批人权限、实际数据许可、本机范围、当日获准名单与全量必需指数、来源和交易所对应关系、实发渠道及时间。不能从待验文件自取摘要填进可信集合。组件无法自行证明签署人身份或上游真实性。

approval.json 严格包含以下字段。

- purpose 固定 LIVE-01/minute-shadow。location 为 H([str(root), st_dev, st_ino])，后二者取本机目录设备号及 inode。run_id、reviewer、code_version、data_version 均冻结。复核人独立于 data 和 part2。
- session_date 为美东当日。calendar_available_at 不晚于 approved_at。approved_at 在当日开盘前，valid_until 严格晚于实际接收完成。calendar_version 必须命中[交易日历](../../src/trading_system/trading_clock.py)。
- feeds 按证券标识逐项给 kind、exchange、venue_scope、source_ref、sector、adjustment_version。exchange 取 NYSE 或 NASDAQ。kind 包含一个 market_index、全部被引用的 sector_index 和至少一只 equity。股票的 sector 指向板块指数，adjustment_version 为预核的当时可知复权版本。两种指数的这两字段均为 null。仅收 USD 和已核市场口径，ETF 不替代指数。

## 从首分钟开始连续收件

```python
from trading_system.health import Guard
from trading_system.minute_intake import MinuteReceiver

guard = Guard(restored_faults)
inbox = MinuteReceiver(root, approval_pin=approval_pin, guard=guard)
result = inbox.receive(end=minute_end, verified_packets=verified_envelope_hashes)
```

同一会话串行复用 inbox 和同一 Guard。end 为格末带时区时间戳。每笔 message_id 为 H([approval_pin, 证券标识, instant(end).isoformat()])。固定文件名为 message_id 加 .envelope 和 .bar。verified_packets 只接受外部核实实际来源、投递、原件与时钟后冻结的本次信封原字节 SHA-256 集。信封 snapshot_hash 再核 .bar 原字节，payload_ref 为 local: 后接该摘要。更改空白亦须重核。

[信封](../../contracts/communicate/README.md)遵循 data 到 part2 的单向影子 markets.bar 路由，READY、无回填、无依赖、无父批，approval_ref 为 approval_pin，input_snapshot_refs 为单项 source_ref。quality_ref、review_ref 均为 null。data、code 按清单，rules、parameter 均为 LIVE-01，prompt、model、factor 为 null。as_of 等于 bar_end，bar 的接收、可用，信封的生成、接收、可用、生效依次不倒退，均不晚于本机开始收件时间。

从交易所开盘逐分钟核到实际收盘，早收日从官方日历取界。每分钟将原件以 UTF-8 字符串封入 UTC 格末命名的只增 .batch，文件和目录同步落盘后记 stored_at。再封存含批摘要、授权摘要和落盘钟的 .receipt 并同步目录。只增文件保留拒收尝试，不能以存在回执推定通过。用 [MinuteTape](../../src/trading_system/intraday.py) 重核逐源连续、价格、停牌和复权，独立核对本机复核结束时钟。超过格末十秒一律停。整分钟缺口、存储故障、任一指数故障触发全局停报，单股源错误只在 Guard 锁该股。即使单股错误也核全部指数。上层须保管 guard.snapshot()、恢复前次故障和执行独立解锁。本组件不跨进程复建中断日，不补历史。

仅完整批次返回 MINUTE_ONLY 和本机受控 bars，逐证券给 raw、expected_hash、frozen_at，可交同一口径的 MinuteTape.append。单股异常但其余健康时报 PARTIAL_MINUTE，仅交可用个股及其相关指数。交易所确认停牌或复牌的当根只重置该股历史，不视为数据源故障。后续重新积累已闭 bar，满足预测所需窗口前仍须停报。指数、全局熔断或超时则不输出任何批次。运行日志不得复制 bars、名单或原件。收件耗时占用实际格末预算，下游仍须复核自己的截止时间。回执本身不代表预测或影子有效日。

[匿名回归](../../tests/m3/test_minute_intake.py)仅在临时目录模拟授权和时钟，覆盖无源、半日市、断口、回放、授权替换、跨股指数故障、落盘及过期边界。按[契约环境](../../tests/contracts/README.md)运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m3 -p test_minute_intake.py`。没有接通或验证任何真实供应商。
