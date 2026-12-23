# 从实际收盘到夜间截止

## 同次登记跨日核查

首个登记日前沿用开盘前约束。到达登记日收盘后，夜间入口重新计算唯一未发布登记的原始草案，按日历核对截至当前收盘的应有交易日和空成绩。每一条安全行按当时的格末重建预期范围，停报与缺口的并集要逐格相符。开盘前草稿展示不因此延期。下次开盘从日历取，周末及早收不加固定时长。

仍须完成独立收盘核验。完整日记若为全缺格，则在原窗口增加 NO_OBSERVED_SLOTS，实录格为零。无收盘见证或错过窗口时只能保留断档。后续新收盘只能用于自己的窗口，不能补签。重查旧件必须使用该件之前的原前缀。回归见 test_close_log 和 test_forward_projection。

[收盘核账](../../desktop/close_log.py)为本机草稿观察提供单次核对，运行依靠前台调用。适用于当日无预测、尚无成熟模型、分钟源未接通的首批观察。程序不取新数据、不发先验卡、不写实盘端、不计有效日。它将[日线回执](../M1/close-receipts.md)、同一批[实际运行](manual-update.md)与[影子日记](forward-session.md)绑定。账户、证券范围、样本与所有执行产物只在本机受控目录。

## 收盘后

在官方收盘和来源的日线取数门槛都过去后做一次手动刷新。当天同一交易时段内接着做本次安全核算。回执中遇到 0 条新日线应保留原错误。禁止只用昨日缓存补齐当日输入。交易日历校验用本次登记时已核的可用时间。

```python
from trading_system import forward_session
from desktop import close_log

safety = forward_session.reconcile_slots(book, seals, anchor=anchor, path=path, pin=pin)
# 单独保管这份见证与主账新锚，核对外部摘要
confirmation = close_log.capture_close(
    book, seals, anchor=safety["anchor"], safety=safety, path=path, pin=pin,
    update=[update_file.name, update_pin], calendar_available_at=calendar_available_at)
# 再单独保管本次见证与主账新锚
args = dict(book=book, seals=seals, anchor=confirmation["anchor"],
            path=path, pin=pin, confirmation=confirmation)
closed = close_log.verify_close(**args)
```

path、pin 指向本次手动更新的刷新子计划和外部摘要。update_file、update_pin 是同一私有根目录的手动更新核验文件和独立摘要。程序复核文件绑定、原始消息、真实日记和日线原件。两端整份日记必须相等，换一份相同总数的日记也不得接受。最新 safety 必须是上一条记录。只支持当日收盘到美东午夜前采集这组完整的停报格。跨过午夜仍可按旧封签复算，不能用次日记录冒充昨日收盘。同批子计划不重复写。缺件、错序、过期、未实收、口径改为复权等情况分别拒绝或记缺口。

closed 的 audit 是逐项日线原件核验，slots 列实际停报与未观察。未观察数量不得列为主动停报。close_receipt 的观察时间为全部收件核对所用的上界。主账写入及见证落盘时间独立记录。若日线已足，原价基准走 [capture_controls](forward-session.md) 单独冻结，不能从本页授予资格。

## 夜间核对

只适用于次交易日仍处于首次草稿、原价来源仍缺可用先验和合格模型的场景。先按[合流回执](observed-run.md)复核最新批次及外锚。当天有补件时更新 args 中的 anchor 并复验，先于截止冻结所有输入。核对开始时要给本机全量重放与写入留足时间。以下步骤只在实际截止分钟执行，周五与周日的版本按 R05 分立。之后的盘前 v2 不走此路径。

```python
night = close_log.record_night(**args)
# 独立保管夜间回执与主账新锚
args["anchor"] = night["anchor"]
result = close_log.verify_night(**args, night=night)
```

运行时从最后一次原件核对、停报格、登记范围、行情、新闻与分钟缺口取得摘要，连同整个前缀锚写入 NO_PREDICTION。收盘见证和主账末行都不得晚于截止，即使同一分钟也不得使用截止后的来源。核对结果须在截止当分钟写入和同步，否则不能认作准时。复验按该记录前的完整前缀重建，后续补入的数据不改历史结论。缺失当夜核对不能次日回填。只凭理由文本、进度文档或界面截图不能认定已运行。

## 验收

在项目验证环境运行 tests/m1/test_close_receipts.py 和 tests/m6/test_close_log.py。独立用实际原件复验时间、最新交易日、重叠修订、失败分类、日记整表、后续补件与零计日。隔离测试使用构造输入，实际来源核对只能依据仓外原件。
