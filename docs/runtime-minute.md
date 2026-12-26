# 把已核准的分钟行情接到本机工作台

**已实现，真实连接待验证。** 本次检查时，默认工作台没有 `minutes.json`，无独立授权的收件检查返回 `NO_APPROVED_MINUTE_SOURCE`。尚无符合条件的同步分钟流。匿名夹具仅验证程序，未计入历史成绩或影子日。

[分钟桥接](../src/trading_system/runtime/minute_bridge.py) 使用已有的 [M3 本机分钟收件](../milestones/M3/minute-intake.md)。工作台默认关闭此入口。开启后仅读本机文件，既不购买行情，也不申请权限、生成批准、发布信号或下单。

## 上游取得许可后如何交付

1. 收件方按 M3 契约，为每个美东交易日准备独立的仓外本机实路径。目录归当前用户所有，权限为 `0700`，原件和回执为 `0600`。不放在云同步目录，不用符号链接或文件硬链接。盘前由独立复核方核定数据使用范围、交易所、市场范围、证券和板块的关系、复权版本和有效期，从可信渠道交付 `approval.json` 原字节的 SHA-256。不可用待验目录自算的摘要代签。
2. 获准的数据进程按 [M3 规则](../milestones/M3/minute-intake.md#从首分钟开始连续收件)，从交易所开盘起，每分钟保留每路原始 `.envelope` 和 `.bar`。使用已核实的消息信封摘要集合。个股是当时可知的美元复权价，两个指数用指数点位。不得用 ETF、日线、事后修订或演示数据代替。
3. 在该进程中用下面的包装函数接收，每分钟只调用一次。每个交易日复用同一个接收器。跨日恢复原故障账，故障解锁仍需独立核准。下列变量由获准的上游提供。

```python
from trading_system.health import Guard
from trading_system.minute_intake import MinuteReceiver
from trading_system.runtime.minute_bridge import receive

guard = Guard(restored_faults)
receiver = MinuteReceiver(source_root, approval_pin=approval_pin, guard=guard)
for minute_end, verified_envelope_hashes in verified_minutes:
    result = receive(receiver, end=minute_end, verified_packets=verified_envelope_hashes)
    persist_guard(guard.snapshot())
```

`verified_minutes` 是上游每分钟交来的已闭格末和独立核过的信封摘要集合，`persist_guard` 是同一上游的受控保存操作。不要在普通日志中打印 `result`，其中可能含受限原文和标识。

接收器先写 `.batch` 和 `.receipt`，再执行分钟序列、指数、延迟及熔断检查。即使检查失败，前两件也可能存在。包装函数把实际终态、许可范围、故障快照和上游核过的信封摘要保存在同一 UTC 分钟名下的 `.decision`，同步并回读后再创建带该文件 SHA-256 的空标记 `.decision.<摘要>.ready`。标记丢失就停收。摘要只用于本机一致性核对，来源资格和独立验证仍须由上游证明。只有旧批件或缺终态的历史分钟不得补签。

## 工作台配置和操作

在工作台私有根目录内存放仅本人可读写的 `minutes.json`，每个键为美东交易日。下列占位符不能用于真实收件。按核准内容填写，目录为上游当日实路径，摘要为独立提供的 64 位小写十六进制值。

```json
{
  "YYYY-MM-DD": {
    "root": "<当日收件绝对路径>",
    "approval_pin": "<独立核准的摘要>"
  }
}
```

在仓库根目录执行。示例中的环境变量分别代表私有工作台根目录和已选定的三个代码。也可以提前在页面完成选股。首次启用应在开盘前启动。

```sh
./trade select --root "$WORKSPACE" --symbol "$EQUITY" --market "$MARKET_INDEX" --sector "$SECTOR_INDEX"
./trade start --root "$WORKSPACE" --minute-bridge
./trade status --root "$WORKSPACE"
```

默认入口为 [本机工作台](http://127.0.0.1:8769/)。若服务已经启动，用 `restart` 指定启用项。恢复时沿用原工作台和需要保留的其他启动选项。

```sh
./trade restart --root "$WORKSPACE" --minute-bridge
./trade stop --root "$WORKSPACE"
./trade verify --root "$WORKSPACE"
```

`status` 中的 `minute_bridge` 只表示选项已开。每分钟实际结果保存在私有工作台的 `minute_pull` 消息。正常、迟到、停报和缺源都应按各自原时刻核对。

## 时间、缺口和复验

[MinutePoll](../src/trading_system/runtime/connections.py) 采用当日冻结的选择。按交易所日历从首分钟结束轮询到实际收盘，早收日提前结束。每次只读取当前时刻向下取整的已闭一分钟，核对当日授权、前一分钟的账本、三路原件、时钟和统一口径。三路在一个数据库事务内写入。盘中改选不会改变当日数据组合。重启后已经记账的分钟保持原结论。

| 状态 | 含义和处理 |
|---|---|
| `NO_APPROVED_MINUTE_SOURCE` | 未配备当日独立批准、配置无效或授权失效。检查使用范围、日期、权限和摘要 |
| `APPROVED_SOURCE_ONLY` | 有当日核准，当前没有应收的一分钟 |
| `WAITING` | 当前批次尚未完整到达。在格末十秒的时限内重试 |
| `BLOCKED` | 迟到、整格缺失、证据变化、指数故障、所选股票故障或授权检查失败。保留已核前缀，不补计 |
| `MINUTE_ONLY` 或 `PARTIAL_MINUTE` | 所选三路完整。后者表示其他证券有缺口。另核先验、模型及预测时限 |
| `HALTED` | 交易所确认停牌或复牌。所选股票仅保留中断标记，后续重新积累窗口 |

每条记录保留源接收时刻 `received_at`、源可用时刻 `upstream_at`、本地收件落盘时刻 `stored_at`、接收检查完成时刻 `checked_at` 及工作台实际核收时刻 `available_at`。实际核收、写入检查均须在格末十秒内。默认两分钟格在格末约八秒开始计算，已错过的预测不会因随后到件重算。未见前一整分钟时不向后拼接，下一完整交易日按新核准与原故障账恢复。

指数缺量保持空值，源缺字段记入 `upstream_missing`。个股缺量停收。缺 VWAP 或价差时保留空值。分钟 OHLCV 无法提供真实订单流、逐笔成交或已核交易成本，因此该入口保持 `ofi_mode=MISSING`。见[盘中预测与夜间训练](runtime-signals.md)。

隔离回放只从校验过的本机账本复制当时可见的分钟记录，不能从收件目录倒签。以下用例只生成临时夹具，验证上游核收、重复轮询、重启、盘中改选、缺件、停复牌、时钟、数据隔离及 Part 2 转换。

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m unittest test_minute_bridge tests.m3.test_minute_intake
```
