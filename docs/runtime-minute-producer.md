# 把获准的本机分钟导出送入盘中预测

已在隔离环境验证从原始导出到预测、成熟标签和页面读数的整条路径。真实三路导出、独立核准和逐分钟核验通道尚未接通，实际延迟未知。现有免费日线入口拒绝 `1m`。此功能从本机获准行情系统的逐分钟导出取数，不联网、不申请权限、不生成批准、不使用密钥。

## 启动与查看

在仓库根目录运行。先完成下一节的盘前准备。股票、市场指数、板块指数必须在本交易日的授权范围内。也可预先在应用选股。已有服务用 `restart` 并保留需要的其他启动选项。

```sh
./trade select --root "$WORKSPACE" --symbol "$EQUITY" --market "$MARKET_INDEX" --sector "$SECTOR_INDEX"
./trade start --root "$WORKSPACE" --minute-producer
./trade status --root "$WORKSPACE"
```

打开[盘中预测](http://127.0.0.1:8769/#live)。默认两分钟一格，09:32 美东时点第一格对应 09:32 至 09:38 的六分钟收益。程序还要核对盘前冻结的版本、输入完整性和时限。交易成本未知就保持未知，不给方向建议。OHLCV 缺少真实订单流证据，OFI 保持缺失。

`--minute-producer` 已包括[原分钟桥接](runtime-minute.md)。已有其他合规进程交付封存批件时可继续只用 `--minute-bridge`，同一收件目录只运行一个写入端。启动状态只说明开关已开，实际结果见每分钟的 `minute_pull` 消息和对应输入。回放仅复制原账已核数据。

## 盘前准备和职责

1. **独立审批方**依 [M3 分钟收件](../milestones/M3/minute-intake.md)核实数据许可、市场范围、三路证券关系、来源、复权、时钟和交付渠道，交付当日 `approval.json` 和可信摘要。工作台的 `minutes.json` 配法不变。
2. **获准的行情系统**把每个已闭合分钟的个股、市场指数、板块指数原始记录原子发布到 `exports` 目录。日线、旧研究样本和 ETF 不能填补这三路。每个交易日按清单的全部来源提供导出。
3. **[本机采集程序](../src/trading_system/runtime/minute_producer_source.py)** 由标准服务中的 [MinutePoll](../src/trading_system/runtime/connections.py) 连续调用。它读取当前已闭分钟，核实来源和时间，保存原件并生成 `data → part2` 的 [Communicate](../contracts/communicate/README.md) 消息。
4. **独立核验端**核实实际来源、投递、原始内容与时钟，在独立的 `verification` 目录交付开盘故障状态和每分钟的信封摘要。核验端需具备外部授权和独立依据。生产端从不向该目录写入。目录权限和摘要无法单独证明提供者身份。
5. **[生产端](../src/trading_system/runtime/minute_producer.py)** 复核独立回执后才调用原 `MinuteReceiver`、`receive` 和 `pull`。三路在一个数据库事务中交给下游，保留本机实际可用时间。每次启动只处理当前一分钟，不给过去时格补签。

三个通道分别使用仓外、本机、非同步、互异的绝对实路径。收件目录沿用 `minutes.json` 中的 `root`。目录权限为 `0700`，文件为 `0600`，归当前用户所有。禁止符号链接或硬链接。工作台私有根目录另放 `minute-producer.json`，以美东日期为键。以下是占位说明，不能直接当作授权。

```json
{
  "YYYY-MM-DD": {
    "exports": "<获准导出目录>",
    "verification": "<独立核验目录>",
    "opening_pin": "<独立取得的 opening.json 原件 SHA-256>"
  }
}
```

### 开盘故障状态

独立核验方在 `verification/opening.json` 交付 JSON 对象。沿用 M3 的 SHA-256 与 `canonical` 定义。开盘前先恢复上一交易日故障，独立复核方负责批准解锁，程序不会每日清空故障。

| 字段 | 内容 |
|---|---|
| `approval` | 与 `minutes.json` 同一份当日审批摘要 |
| `fixture` | 实际通道为布尔值 `false`，工程用例仅可为 `true` |
| `exports`、`verification` | 分别为这两个目录的 M3 位置摘要，即 SHA-256 作用于 `canonical([绝对实路径, st_dev, st_ino])` |
| `reviewer`、`verified_at` | 独立核验身份和带时区的实际核验时间，须在本次批准后或同时且早于开盘 |
| `guard` | 独立核查后的既有 `Guard.snapshot()`，有故障时含 `global` 和 `instruments`，仅确认无遗留故障才为空对象 |

### 行情原件

每个来源交一份 UTF-8 JSON 对象。文件名为 `YYYYMMDDTHHMMZ.<证券代码>.json`，前缀是 UTC 格末。发布前在原目录写完临时文件，再原子改名。只读同一格末，保留当日原件以便核对重启。字段如下。

| 字段 | 内容 |
|---|---|
| `symbol`、`kind`、`exchange`、`source_ref`、`venue_scope` | 与本日受批清单逐项相符。类别为 `equity`、`market_index`、`sector_index` |
| `start`、`end`、`published_at` | 带时区的起止与上游实际发布时刻。起止正好一分钟，结束后才可发布 |
| `is_final`、`is_backfill`、`halt_status` | 前两项严格为布尔值 `true` 和 `false`。交易状态遵守 [M3 行情契约](../contracts/markets/bar.schema.json) |
| `currency`、`price_basis`、`adjustment_version`、`corporate_action_as_of` | 美元。股票用当时已知的 `adjusted`、受批版本与公司行动截止时刻。指数用 `index_points`，后两项为空 |
| `open`、`high`、`low`、`close`、`volume` | 原始 OHLC 和非负整数成交量。仅指数缺量可填 JSON 空值 |
| 可选的 `vwap`、`spread_bps`、`fixture` | 缺失不填数，真实导出省略夹具标记或给布尔值 `false` |

停复牌时只传交易所确认的状态和符合 M3 的原件，工作台仅存中断标志。若缺少行情契约要求的字段就记录缺口，禁止编造价格。

### 逐分钟独立核验

程序按 M3 消息标识保存 `.source`、`.bar`、`.envelope`，全部写完并同步后发布 `YYYYMMDDTHHMMZ.capture`。该文件记录本次批准、开盘依据、环境、格末、逐路原件摘要、实际读取时刻、生成和落盘时间。核验端须从可信渠道对照原始行情与时间，独立检查 M3 载荷和信封后才可交付 `verification/YYYYMMDDTHHMMZ.verified`。

| 字段 | 内容 |
|---|---|
| `approval`、`end`、`reviewer` | 当日审批摘要、与 capture 完全相同的 UTC 格末和开盘绑定的独立身份 |
| `capture` | 已复核的 capture 原字节 SHA-256 |
| `verified_at` | 实际独立核验时刻，不早于交付件落盘且不晚于本机读取 |
| `envelopes` | 每个证券代码到外部已核信封原字节 SHA-256 的映射，须覆盖本格全部来源 |

等待时不改写既有原件。只在当前格末十秒内接收。默认格末后八秒开始预测，稍后才核收的记录不能改写已完成的格。若第八秒缺行情已经触发停报，第九秒收齐资料可供后续计算特征，停报仍需独立解除。重启复核前一分钟已入账的三路、核验依据和熔断状态。仅有批件而无完整终态不可补签。

| 缺口 | 影响与恢复条件 |
|---|---|
| `PRODUCER_PROFILE_MISSING_OR_UNSAFE`、`PRODUCER_OPENING_PIN` | 尚无可用授权。检查当天目录权限和独立开盘原件 |
| `MINUTE_EXPORT_MISSING`、`MINUTE_VERIFICATION_PENDING` | 导出未齐或独立回执未到。时限内由服务重试，到期保留原因 |
| `EXPORT_SCOPE`、`EXPORT_CLOCK`、`UNVERIFIED_PACKET` | 口径、时间或外部摘要异常。停止交付，须由相应来源核实 |
| `LATE_MINUTE`、`MINUTE_GAP`、`MINUTE_VERIFICATION_LOST` | 不补计，不跨断口拼接。保留已核前缀，下一完整交易日按独立批准和故障状态恢复 |

## 本机复验

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m unittest test_minute_producer test_minute_bridge tests.m3.test_minute_intake
```

[匿名回归](../tests/runtime/test_minute_producer.py)用单独的预期信封核对来源，在 09:32 检查已发预测与输入，在 09:38 复算收益和误差，再重开账本核对同一预测版本。缺板块、权限错、改件、超时、熔断和中途崩溃均有反例。测试通过，真实输入待验。工程夹具不用于历史成绩或影子计日。
