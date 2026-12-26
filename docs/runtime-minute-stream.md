# 从一个持续追加的文件接收三路分钟行情

获准的本机行情程序可以把同一交易日的原始行情持续追加到一个文件。工作台自动读取、核对、拆分并交给[原分钟生产端](runtime-minute-producer.md)，无需人工逐分建文件。实钟分钟源、许可和独立核验通道仍须由既有渠道提供。本轮只在匿名夹具中通过从文件到预测、成熟标签和页面数据的验证。

## 启用

先按[盘前准备](runtime-minute-producer.md#盘前准备和职责)完成受批股票选择、当日 `minutes.json`、`minute-producer.json` 和独立开盘原件。沿用原有 `exports`、`verification`、收件目录和故障恢复规则，无需另配流文件路径。

```sh
./trade start --root "$WORKSPACE" --minute-stream
./trade status --root "$WORKSPACE"
```

已运行的实例用 `restart`，保留需要的其他启动选项。`--minute-stream` 自动启用原有生产与接收流程，不授予[核准影子](runtime-approved-shadow.md)资格。已有独立三路拆分文件时仍可单用 `--minute-producer`。同一导出目录只能由一种方式拆分。查看[盘中预测](http://127.0.0.1:8769/#live)和指定交易日的历史结果。

## 开盘前检查与恢复

第一次闭合前，工作台在「盘中预测」及「运行记录」显示本次检查结论。它按当日锁定的选择核对来源批准、有效期、基准映射、目录及独立开盘凭据，也会提示原有停报。检查间隔为五秒，换组时重新核对。缺件可在开盘前按原批准流程恢复。凭据本身须及时独立核验，不能补签。

“等待首根闭合分钟柱”只表示收件准备已通过。此时没有读取原始行情、生成收件回执或发出预测。实际收件逐次重新核对权限与原件。自动收件关闭时不执行上述操作。

## 供应方只追加原始行

- 文件是 `exports/YYYY-MM-DD.jsonl`，日期取美东交易日。须为本用户所有、权限 `0600` 的常规文件，不接受符号链接或硬链接。单日内只在尾部追加，不替换或轮转。
- 每行是一份符合[行情原件](runtime-minute-producer.md#行情原件)定义的 UTF-8 JSON 对象，须有结尾换行。三路使用同一格末，行的先后次序不限。文件内容保留原字节和原始发布时间。每分钟按事先获准清单提供完整数据，避免混入未获准证券、历史回填、日线或尚未收盘的分钟。
- `is_final` 须为布尔真，`is_backfill` 须为布尔假。实钟流不能使用夹具。复权版本、指数类型、单位、交易所、成交量和发布时刻由原校验器逐项核实。生产端会把原件按 UTC 格末及证券代码原样写入同目录，只新增文件。
- [独立核验端](runtime-minute-producer.md#逐分钟独立核验)仍从可信渠道逐格核实原件、时间与信封后交付 `.verified`。程序不会把自己读出的摘要当作批准。

## 到达、断点与拒收

[轮询器](../src/trading_system/runtime/connections.py)只检查最新闭合分钟。[流读取程序](../src/trading_system/runtime/minute_stream.py)以最近一次成功的 `minute_pull.stream` 记录续读，核对文件身份和上一批字节范围，再读取新尾部。每段读取沿用本机单件 512 KiB 限制，整日文件可更大。无需扫描早前的分时文件，也不修改流文件。重启后需保留原账和同一文件。

最后一次检查流文件的时刻记为 `stream.last_read_at`。原生产端第一次实际收齐三路的时刻记为 `producer.last_received_at`，每条输入另保留 `received_at` 和应用实际可用的 `available_at`。核验反复轮询不改变初次收件。读取、落盘、独立核验和入账都要在闭格十秒内完成。格末八秒已经因缺行情停报时，后来收齐不能追发或自行解除停报。

| 情况 | 处理 |
|---|---|
| `STREAM_MISSING`、`STREAM_INCOMPLETE_LINE`、`STREAM_INCOMPLETE_MINUTE` | 文件未到、末行未结束或清单未齐。时限内等待，超时保留缺口 |
| 原字节完全相同的重复行 | 本分钟和上一分钟的原件均可识别，重复次数单列，不重写或重复入账 |
| `STREAM_CONFLICT`、`STREAM_EXPORT_CONFLICT`、`STREAM_TAIL_CHANGED` | 同证券同格内容冲突、目标文件已有其他内容或本轮在等候时被改动。保留原件并拒收 |
| `STREAM_TRUNCATED`、`STREAM_REPLACED`、`STREAM_PREFIX_CHANGED`、`STREAM_GAP` | 断点被截断、文件更换、上一批原字节改变或前格未核收。停止续接，不跨缺口拼接。按核准流程恢复下一完整交易日 |

## 隔离复验

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m unittest test_minute_stream test_minute_producer test_minute_bridge tests.m3.test_minute_intake
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m test_minute_stream
```

[第一条命令](../tests/runtime/test_minute_stream.py)包含 09:32 先存预测、09:38 对齐标签、独立复算误差、重启回读和缺件反例。第二条单独量测提前收市的 210 分钟，第 100 分钟后重启。计时从每次文件已追加完开始，包含本机临时文件、必要复核和数据库操作，不含外部供应商延迟、真实核验人员时间或轮询间的等待。

本机一次隔离运行取得 210 批同步原件、102 个预测和 102 个到期标签。以下是墙钟计时，不能据此认定实际行情链路符合十秒时限。

| 测量范围 | 次数 | 中位数 | 最大值 |
|---|---:|---:|---:|
| 读取追加行、拆分、原件和消息落盘 | 210 | 41.00 毫秒 | 201.03 毫秒 |
| 生成独立夹具回执、复核和入账 | 210 | 70.88 毫秒 | 180.34 毫秒 |
| 两分钟格的调度、计算或尾盘结算 | 105 | 41.12 毫秒 | 86.57 毫秒 |
