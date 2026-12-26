# 核准影子预测的接入

[工作台](runtime.md)的默认研究服务继续按原方式启动。它会在「每日跟踪」和「盘中预测」展示本机已登记的历史窗口。选择历史日期不会修改选股、日卡或写回标签。隔离回放只能读该运行下的记录，空运行名会被拒绝。

本机影子输出的独立版本为 `reviewed-shadow/1`。下列开关只供已有独立准入的环境使用。本仓库不授予实际接入、正式运行、计日或下单权限。不要从开发夹具、历史封包或试阅评级生成许可。

```sh
./trade start --reader --fetch-daily --approved-shadow
```

`--approved-shadow` 启用受核分钟接收。已有受权三路本机导出的环境可以加 `--minute-producer`，参见[分钟接入](runtime-minute-producer.md)。两者都不改动旧观察账或 `Replay.evaluate` 的停报返回。未提供独立审核材料时，页面保留相应的缺口。

## 盘前的独立原件

1. 已授权的保管人分别指定两个仓外目录。`delivery` 只放待查原件，`verifier` 由独立核验渠道维护，二者不相互嵌套。目录模式 0700，文件模式 0600。默认接收进程只读。仅在明确启用本机特征生产且原件指定该来源时，进程才会向待查目录写入当前格。身份、许可、职责隔离和保管路径由独立岗在应用外核实，本机摘要用于验字节。
2. `shadow-inputs.json` 由保管岗安放在工作台私有根下，以美东交易日为键。每行提供 `delivery` 和 `verifier` 绝对路径、独立审核人 `reviewer` 与 `opening_pin`。后者是盘前核准单原字节的 SHA-256，不能从交付方的自报值生成。
3. `verifier/opening.json` 记录 `schema`、`fixture`、`day`、`symbol`、`producer`、`reviewer`、`review_ref`、`verified_at`、`purpose`、`delivery`、`verifier`、`daily_pin`、`model_pin`、`minute_pin` 和 `valid_until`。用途须为 `LOCAL_SHADOW`，两个目录标识均为规范 JSON 数组 `[绝对路径, 设备号, inode]` 的摘要。实钟的 `fixture` 必须是布尔假。岗位和原件版本一经锁定，变更须等下一交易日重新核准。
4. `delivery/daily.json` 是[三阶段原件](runtime-approved-daily.md)。`delivery/model.json` 是同页 `part2` 的全部模型入参，去掉日卡和实际调用钟。还需同日 [minutes.json](runtime-minute.md) 的独立股票、市场和板块指数批准件。模型、分钟与日卡三个摘要须逐项对应。09:00 ET 验收，原模型沿用 [M3 最终截止与履历核验](../milestones/M3/factor-delivery.md)。缺模型时单独保留已查验的日卡。

## 闭合时格

时格文件名为从零开始的十进制序号加 `.json`，0 是 09:32 ET。只处理有完整未来六分钟目标的窗口。所有文件用 `core.canonical` 序列化。

* `delivery/序号.json` 是 `schema, fixture, producer, signal, inputs`。`signal` 对应 `health.Signal`，`inputs` 保存 `health, halted, warm, features, cost, cost_ref, bucket, flags, at, delivery`。其中 `delivery` 含原三路一分钟有序前缀和同位置历史，不能拿未核收件、研究摘要或别的行情代替。
* `verifier/序号.json` 经独立渠道核实原件、身份、权限、收件时钟、质量与计算规则后交付。字段为 `schema, fixture, opening_pin, reviewer, review_ref, verified_at, valid_until, slot, payload, receipt, approved_refs`。`payload` 指向前一件的原摘要。`approved_refs` 为独立审定引用的无重排序列表。`receipt` 的顺序与 [M3](../milestones/M3/factor-delivery.md) 的原输入契约一致。程序不把交付方声称的引用列入准入集合。
* 到齐后可先计算。格末后第八秒的调度任务重新取两份原件、核对盘前批准、收件摘要、三路行情及保护状态，最迟十秒。被撤销、变化、停牌、迟到或缺失均停报。旧格不重新发出。仅在当前格有效时显示当前值。核准过期时旧值只在历史记录中可查。
* `approved_day` 和 `approved_forecast` 使用独立的消息主题，后者携带 `communicate.envelope` 和 `predictions.forecast`。同一账本事务登记输入截止、参数、引用、实际时间与状态。`/api/shadow-result` 只接受 `symbol, day` 与可选的 `slot`，返回同股、同格的后续标签和使用情况。收盘前没有当日标签。成本不可核时显示未知且方向为 `NONE`。有效日另由完整必要对照及独立验收确定。

## 盘前和盘中自动交接

`--prior-producer` 监测当日[周包和增量](runtime-prior-producer.md)。在美东时间 07:10 到 09:00 锁定前检查 v1，在 08:30 后另查已配置的 v2。按原始资料截止计算，两版分开写。打开「每日跟踪」查看待审卡、事件数和核准依据。原件不齐显示原因，重启后不重记相同草案。被拒和待审稿均不传给盘中。09:00 后查验独立签发的日卡，盘中已有熔断只挡盘中启用。

`--feature-producer` 包含 `--approved-shadow`。已经有独立开盘批准、[连续导出](runtime-minute-stream.md)和独立复核端时，可按下列方式运行。若服务已在运行，更改开关必须用 `restart` 并保留需要的其他参数。用 `./trade status` 核对。实际发出和复盘以「盘中预测」及带日期的历史记录为准。

```sh
./trade start --prior-producer --minute-stream --feature-producer
```

- 开盘原件的 `producer` 须为 `local-r02/1`。按当日模型的 `factor_review.history` 准备 `delivery/r02-偏移.json`，键为因子，值为 M3 `delivery.history` 对应历史序列。偏移为两倍格号除以 30 的余数。每条序列须符合盘前冻结的同位置摘要，历史或版本不全不能试算替代。
- 本机读取已闭合的三路分钟原件、核收记录与有效事件，核价后按原 R02 规则生成特征。在待查目录只写一次本格 `序号.json`，不写 `verifier`。该版本的 `inputs.delivery` 以 `history_ref` 和 `minutes` 传输。独立端先核提交件摘要和三路原始来源，再按冻结偏移展开 `history_ref` 为 `history`，从可信原件复算特征并独立决定核准引用。核验用展开前的 `payload` 和展开后的 M3 `receipt`。预测程序不能批准自己的草案。
- 盘中影子签发须同股同格核对已知价差、中位与压力档、双边滑点样本、原始分钟、实收时间和有效期。有效期届满或补件冲突时只撤下当前成本及方向。历史页面保留签发时的判断。已结束但无标签的窗口单列缺价、中断、口径不符或待结算，查询不写回标签。
- 版本变化后，未改变的历史按原版读取，新格保留停报和执行版。补齐材料后按下一次合法时钟启动，不追补旧格。

## 复现

隔离工程验收运行 `test_approved_daily`、`test_approved_shadow` 和 `test_approved_close`。`tests/runtime/browser_shadow.py` 另外在临时目录通过实际 HTTP 和 Chrome 确认日卡、事件链、分钟预测、待成熟与到期结果。`browser_journal.py` 检查本机研究记录跨日回读。`browser_shadow.py --auto` 另测自动草案、待核特征、重启和窗口到期无标签。`PYTHONPATH=src:tests/runtime .venv/bin/python -B tests/runtime/full_shadow_day.py` 在临时目录推进常规日的三路行情和独立测试回执，半日重启，最后复算三格实际收益。所有样本只供工程核算。

## 签发、复盘和夜间训练

盘中页每格按 D244、Q33 同时记录已收盘两分钟市场对数变动乘以该周基线中收缩后的市场 β。首格从开盘算，后续格从前格末算。市场连续交易时不随个股停牌重置。两端原件、先验基线、签发时钟、预测和对照同时封存。只对当时实际签发的对照计分。旧记录缺这一项时不会产生事后补算的对照。

停牌、复牌分钟只容许原收件记录中的中断标记。恢复后至少要两根完整分钟，特征本身的连续窗口还须满足。中断前的预测在历史区保留，跨中断的六分钟窗口不计误差。重大事件在本格末之前已获准、首次可知距今严格不足十分钟、达到下一生效格时启用。并发事件分别保留证明。阅读或补审时间不能重置首知。

收盘一分钟后，`approved_review` 重新核对同一股票、格末和标签，按签发时的系数、状态、重大事件、方差和标准化值复算原预测。允许展示当日能配对的部分结果。只有交易日所有计划窗口均完整、没有中断且原件一致的样本才交给 `approved_panel`。日终和周五任务在原计划截止读取独立的完整日，和本地诊断样本分开，保留缺日与隔离日。`approved_training` 沿用信号模块的参数、日等权收缩拟合、252 日训练窗、1 日隔离与 10 日分折，显示可用样本、候选处理、因子贡献复检及研究拟合版本。研究拟合本身不修改原已签模型。缺少订单流、可执行价格、共同样本外日或独立放行时不晋级。后续实际启用和第一格使用记录另从实际账本读取。

长整日夹具可单独运行。用匿名独立复核件、虚拟时钟和一次中途重启，检查 192 个预测的同窗标签和日终训练去留。此命令不接触本机实钟账。

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B tests/runtime/full_shadow_day.py
```

## 盘口和执行复盘

只有盘前核准的 `opening.json` 可增加 `controls`。这是一个可选对象，键为 `best_quotes`、`trade` 或 `execution`，值为两个非空字符串组成的数组 `[venue_scope,source_ref]`。原件不带该字段时维持旧口径。数据仍经同一[行情收件](runtime-signals.md)和独立复核渠道投递。不能在收件文件内自批，也不能将测试授权用于本机影子。

独立渠道交付 `verifier/flow-序号.json` 或 `verifier/execution-序号.json`。`schema` 为 `reviewed-control/1`，包含 `fixture,opening_pin,day,symbol,reviewer,slot,verified_at,review_ref,complete`，还要提供 `kind`（`flow` 或 `execution`）及 `payload`（所核对象的规范 JSON 摘要）。日期、证券、范围、原件、见证者、完整性和可知时间必须相符。每份回执只证明一个标的和一格。

* 盘口按 `{minute_ref,record}` 取摘要，须匹配已收个股分钟和原始逐笔序列。真实最优买卖盘口要有开格前锚点，在格末后 7 秒内到达并核准。中断后重取锚点。成交方向代理须有 `tick_rule` 标记，单独展示，不进入真实盘口基准。提案与预计算仅对同一格、同一线程、同一校验器和完全相同的规范字节复用结构检查。签发前重新读授权、原件、收件记录和复核件。最终时钟后于十秒、资格过期或时钟回退时记录停报。只有成本过期时撤销方向和成本覆盖。
* 真盘口按股票、场所、供应方、时长和半小时内位置分开。沿用 R02，连续值需 252 个相同长度交易日，截尾后按 20 日、半衰期 10 日和 Fourier 平滑标准化。周五留一个交易日隔离，在训练窗口内至少有 60 个合格完整日才拟合独立盘口对照。模型留存拟合截止、输入摘要、斜率和首个可用交易日。对照和主预测同格封存，用同一成熟价格评价。盘初缺锚点保留缺口，实际发出量、对照样本和完整有效影子日分别核算。不会把单独的对照并入已签主模型。
* 执行复核按 `record` 取摘要，另有 `execution_digest` 绑定主预测、交易时段、可执行价格带、两档成本、历史样本、时格和独立核验时点。原件需有 `forecast_id,issued_at,opening_pin,minute_ref` 并满足[既有成本和成交规则](runtime-signals.md)。从签发后第一个可执行时点算起，至少持有六分钟才退出，跨停牌和闭市都不可用。收盘后计算进程在收到补件时立即检查，复核件单独到达时最多每 30 秒再读，最后 30 秒每秒读一次。实际完成时间不能晚于当日 23:59 ET。收盘版与夜间版分别保存，周末不补签。
* 盘中历史按格列出已核的独立模拟和排除原因，全天按单一持仓排除重叠。单格成交不能填补价格标签。缺计划时格、必要成本或成交时不报告全天净收益。可复现命令为 `python3 tests/runtime/browser_shadow.py --flow`、`python3 tests/runtime/browser_shadow.py --execution` 和 `PYTHONPATH=src:tests/runtime .venv/bin/python -B tests/runtime/full_shadow_day.py --controls`。后一项使用程序生成的参考历史和单日原件，纯工程测试，没有实际收益含义。

每日训练显示完整日的成本、盘口和独立执行原件覆盖格数。重叠窗口可参与不同模型的独立比较，日净值只能按单一持仓结算。收盘和夜间两次结算各取当时的有效见证。后一次撤回不改写前一次，也不能沿用前一次做训练。

主预测和主面板始终要求完整的 192 格或 102 格。第一格没有同日盘前盘口锚点，历史共同对照按预先固定的最晚可比较起点配对。仅受盘口限制时为 191 格或 101 格。训练折要求至少 60 个完整盘口交易日，缺一条适用盘口就排除该日。样本外 60 个共同日是另一项要求。实际计日仍依赖全部原有条件。
