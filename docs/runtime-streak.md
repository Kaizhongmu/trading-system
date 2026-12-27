# 实钟影子对账

从工作台的「运行记录 → 实钟对账」或仓库根目录执行 `./trade streak` 查看。接口为 [streak_view.summarize](../src/trading_system/runtime/streak_view.py) 的 `summarize(home, at=带偏移的时刻, mode="local")`。查询采用美东交易日和实际收盘，截止不能晚于本机当前时钟。回放或夹具环境传入对应的 `mode` 后直接返回零，不读实账。

**没有独立见证时，正式连续日从零开始。** `verified=false` 表示尚未核实完整登记与原始日记。零表示能证明的日数为零。界面保留 `gaps` 和 `recovery`，不能据此判断是否曾经采集或运行。日频或盘中研究候选的进度单独查看。

## 各列如何核对

| 字段 | 统计方法 |
|---|---|
| `collection_days` | 通过逐笔外锚、行情字段、实收时钟和交易状态核验的行情日期并集。多票或重复传送只记一天。单条合格记录仅证明当天确有采集。|
| `benchmark_days`、`baseline_days` | 至少一项基准有已核成熟误差的日期并集。|
| `paired_days` | 至少一个候选和一项基准在完整同样本、同口径及安全模式证据下完成配对的日期并集。|
| `common_days` | 全部已登记对象的全部必要对照在同一天完成配对的交集总日数。同一目标的每个对象都参与。|
| `live_streak`、`longest` | 截至最后应结算交易日的当前连续长度和最长连续长度。休市跳过，半日按实际收盘，在途日列于 `pending`。到收盘仍缺项会中断连续长度。|
| `objects`、`days` | 对象按匿名序号、目标、各基准的 `matured` 和 `paired` 日数分列。日期行的 `benchmarks` 和 `paired` 是当天合格的对象与基准组合个数。|

采集和预测分账。单独的采集回执不能补足任一预测项。只有独立核实过来源的实发、结局及安全证据才参加影子交集。缺少采集导出单列 `NO_COLLECTION`，`collection_verified` 表示至少有一天的采集回执可核。完整登记缺少某天发件时仍能显示其余已核单项。满十个连续共同日只满足时长要求。核算器不改变生产状态，不授权发布或下单。

## 接入已有受控原件

接口只读。工作台根目录及下列资料目录要求本机独占权限 0700，文件要求 0600、当前用户所有、单链接，禁止符号链接、云同步目录和仓库内路径。实际工作台、原始登记、行情、见证、摘要及标识均留在本机私有存储。不得从待核文件生成自己的信任清单。

1. 独立核验方按[前瞻登记及逐笔契约](../milestones/M6/live-streak.md)核实首日开盘前已锁定的全部登记。隔夜和收盘至收盘分别要求零收益、昨日波动率、市场 β 三项。盘中六分钟要求零预测、市场 β 和真实 OFI。真实来源、权限、首次可用时间、不可回写、完整样本、实发时限、停复牌、复权、故障和安全模式均须核原件。更换集合或版本须重新登记。
2. 将同一冻结时点的原件交给本机受控目录。工作台下的 `live-01/packet.json` 是逐笔导出，`live-01/journal/` 仅含原始 [Journal](../src/trading_system/shadow_journal.py) 的 `journal.sqlite3` 与空文件 `initialized`。使用已封存且没有活动事务的副本。运行中数据库、残留事务文件、缺失日记或未核链锚均不能证明影子日。
3. 独立方另存见证，令 `TRADING_LIVE01_WITNESS` 指向工作台以外的绝对路径。进程环境的 `TRADING_LIVE01_ANCHOR` 必须来自独立保管的该份见证原始字节 SHA-256 小写十六进制摘要。该摘要不得由工作台、接收者或包内字段自行提供。更新冻结批次或到期时重新核验并更换独立见证及外锚。摘要仅绑定内容，不能代替签署人身份、市场真实性及前瞻时序的独立核查。
4. 由工作台查询，核对逐日缺项。程序在内存中沿用 `Journal.verify` 复核完整链、每个运行的封存点、末端、索引及原始审核回执。需要带 `sqlite3.Connection.deserialize` 的运行环境和项目的契约校验依赖。再由 [live_streak.summarize](../src/trading_system/live_streak.py) 逐笔复算，不接受自报天数或得分。审核生效最迟为目标交易日美东 23:59，跨日补到的审核不恢复旧日。截止始终取查询时钟，旧快照不能把已过的缺日藏在窗口之外。

### 输入字段

逐笔导出只含以下字段。各时间为带时区偏移且精确到秒或更细的 UTC 或美东时间。

| 字段 | 约定 |
|---|---|
| `schema`、`mode` | 依次为 `LIVE-01/packet/1`、`prospective`。|
| `first_day`、`calendar_available_at` | 共同登记首个交易日和当时已知的日历快照时刻。|
| `plans`、`records` | 按对象编号索引的登记字典和逐日列表，字段遵循上述前瞻契约。每个 LIVE-01 研究复核回执都须对应原日记中的序号、前链、信封和正文，不能删选。|
| `collections` | 实收项列表。每项恰含 `mode="prospective"`、`received_at` 和 `row`。行取 [Feed](../src/trading_system/runtime/inputs.py) 的原始 `minute`、`pre` 或 `daily` 行。实收和可用均须在当日，实收不得晚于本机可用时刻。分钟行从柱末起十秒内可用，日线须收盘后实收，盘前须开盘前可用。迟到、停报、回填及演练均不计。|

仅有实收证据而尚无登记时，`plans` 和 `records` 可为空字典。已核采集仍可单列，影子统计留零。

独立见证只含以下字段。

| 字段 | 约定 |
|---|---|
| `schema`、`mode`、`decision` | 分别为 `LIVE-01/witness/1`、`prospective`、`approved`。|
| `reviewer`、`reviewed_at`、`valid_until` | 独立核验人、见证时刻和失效时刻。核验人不能是协调者或登记的生产者。实收、登记和原日记的生效时刻均不得晚于见证时刻。|
| `packet_digest`、`journal_digest` | 各自原始文件的独立 SHA-256 摘要。|
| `registry_digest` | 独立预登记全体对象集的 `registry_pin(plans)` 锚。|
| `journal_anchors` | 原日记独立封存的链摘要到运行编号的映射，覆盖每个运行及末端。|
| `verified_pins` | 无重复的独立核验摘要列表，含完整登记锚、逐笔候选与基准实发锚、安全回执锚及逐日复核链锚。采集另核 `digest(canonical(["LIVE-01/collection", 实收项]))`。|

只有采集时，未取得的登记及日记摘要置空值，运行锚用空字典。缺少外部见证时不读取待核内容。日记损坏、复核遗漏、登记不匹配时影子统计留零。输出不含原始摘要、路径、名单、行情、评分和身份。

## 隔离复验

在仓库根目录执行下列命令。全部测试用临时日记和构造数据，任何测试结果都不能登记为实际影子运行。

```sh
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests/runtime -p test_streak_view.py -v
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests/m6 -p test_live_streak.py -v
```

[接入测试](../tests/runtime/test_streak_view.py)覆盖漏登目标、同目标额外对象、缺候选、缺安全回执、代理 OFI、个别实发缺锚、回放、夹具、迟到、假日、短日、连续十日后缺日、见证篡改或过期、日记缺失或损坏、只读性与输出脱敏。
