# 核准影子预测的接入

[工作台](runtime.md)的默认研究服务继续按原方式启动。它会在「每日跟踪」和「盘中预测」展示本机已登记的历史窗口。选择历史日期不会修改选股、日卡或写回标签。隔离回放只能读该运行下的记录，空运行名会被拒绝。

本机影子输出的独立版本为 `reviewed-shadow/1`。下列开关只供已有独立准入的环境使用。本仓库不授予实际接入、正式运行、计日或下单权限。不要从开发夹具、历史封包或试阅评级生成许可。

```sh
./trade start --reader --fetch-daily --approved-shadow
```

`--approved-shadow` 启用受核分钟接收。已有受权三路本机导出的环境可以加 `--minute-producer`，参见[分钟接入](runtime-minute-producer.md)。两者都不改动旧观察账或 `Replay.evaluate` 的停报返回。未提供独立审核材料时，页面保留相应的缺口。

## 盘前的独立原件

1. 已授权的保管人分别指定两个仓外目录。`delivery` 只放待查原件，`verifier` 由独立核验渠道维护，二者不相互嵌套。目录模式 0700，文件模式 0600。接收进程只读。身份、许可、职责隔离和保管路径由独立岗在应用外核实，本机摘要用于验字节。
2. `shadow-inputs.json` 由保管岗安放在工作台私有根下，以美东交易日为键。每行提供 `delivery` 和 `verifier` 绝对路径、独立审核人 `reviewer` 与 `opening_pin`。后者是盘前核准单原字节的 SHA-256，不能从交付方的自报值生成。
3. `verifier/opening.json` 记录 `schema`、`fixture`、`day`、`symbol`、`producer`、`reviewer`、`review_ref`、`verified_at`、`purpose`、`delivery`、`verifier`、`daily_pin`、`model_pin`、`minute_pin` 和 `valid_until`。用途须为 `LOCAL_SHADOW`，两个目录标识均为规范 JSON 数组 `[绝对路径, 设备号, inode]` 的摘要。实钟的 `fixture` 必须是布尔假。岗位和原件版本一经锁定，变更须等下一交易日重新核准。
4. `delivery/daily.json` 是[三阶段原件](runtime-approved-daily.md)。`delivery/model.json` 是同页 `part2` 的全部模型入参，去掉日卡和实际调用钟。还需同日 [minutes.json](runtime-minute.md) 的独立股票、市场和板块指数批准件。模型、分钟与日卡三个摘要须逐项对应。09:00 ET 验收，原模型沿用 [M3 最终截止与履历核验](../milestones/M3/factor-delivery.md)。缺模型时单独保留已查验的日卡。

## 闭合时格

时格文件名为从零开始的十进制序号加 `.json`，0 是 09:32 ET。只处理有完整未来六分钟目标的窗口。所有文件用 `core.canonical` 序列化。

* `delivery/序号.json` 是 `schema, fixture, producer, signal, inputs`。`signal` 对应 `health.Signal`，`inputs` 保存 `health, halted, warm, features, cost, cost_ref, bucket, flags, at, delivery`。其中 `delivery` 含原三路一分钟有序前缀和同位置历史，不能拿未核收件、研究摘要或别的行情代替。
* `verifier/序号.json` 经独立渠道核实原件、身份、权限、收件时钟、质量与计算规则后交付。字段为 `schema, fixture, opening_pin, reviewer, review_ref, verified_at, valid_until, slot, payload, receipt, approved_refs`。`payload` 指向前一件的原摘要。`approved_refs` 为独立审定引用的无重排序列表。`receipt` 的顺序与 [M3](../milestones/M3/factor-delivery.md) 的原输入契约一致。程序不把交付方声称的引用列入准入集合。
* 到齐后可先计算。格末后第八秒的调度任务重新取两份原件、核对盘前批准、收件摘要、三路行情及保护状态，最迟十秒。被撤销、变化、停牌、迟到或缺失均停报。旧格不重新发出。仅在当前格有效时显示当前值。核准过期时旧值只在历史记录中可查。
* `approved_day` 和 `approved_forecast` 使用独立的消息主题，后者携带 `communicate.envelope` 和 `predictions.forecast`。同一账本事务登记输入截止、参数、引用、实际时间与状态。`/api/shadow-result` 只接受 `symbol, day` 与可选的 `slot`，返回同股、同格的后续标签和使用情况。收盘前没有当日标签。成本不可核时显示未知且方向为 `NONE`。有效日另由完整必要对照及独立验收确定。

## 复现

隔离工程验收运行 `test_approved_daily`、`test_approved_shadow` 和 `test_approved_close`。`tests/runtime/browser_shadow.py` 另外在临时目录通过实际 HTTP 和 Chrome 确认日卡、事件链、分钟预测、待成熟与到期结果。`browser_journal.py` 检查本机研究记录跨日回读。所有样本只供工程核算。
