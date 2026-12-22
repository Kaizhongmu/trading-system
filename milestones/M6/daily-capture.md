# LIVE-01 本机日频预登记与复核

[入口](../../src/trading_system/daily_capture.py)只读经调用者审核的本机日线目录，返回 JSON 对象，不获取新行情、不写盘、不签发、不记日。以[日频基准](daily-benchmark.md)的原价约束为准。单只证券失败不得阻止其他证券保留各自的结果。

## 登记

调用 `capture_daily(root, codes=..., exchange=..., target=..., market=..., calendar_available_at=...)`。root 为已审的本机私有绝对路径，权限 0700，文件由 market_feed.load_latest 按 0600 和原件哈希核验。codes 为非空不重复的证券代码列表，exchange 为 NYSE、NASDAQ 之一或完整的代码至交易所字典。market 为 SPY 或 None。SPY 只能作为独立 ETF 代理，不能与本批目标重合。calendar_available_at 为实际取得日历的带偏移时间，不能晚于程序开始时刻。target 为美东交易日 ISO 日期。

程序用系统时间取本次读取截止和结束时刻，不接收外部运行时间。交易日开盘前只登记当天，开盘后及休市日只登记下一交易日。交易日与提前收盘由 trading_clock 提供。时钟倒退、执行结束已开盘、越过下一实际交易日均拒绝。R05 周末版本及其他业务截止仍由外层单独核对，入口不豁免这些要求。

返回 as_of、finished_at、交易时段、market_issue 与逐证券 entries。每项含 status、reason、result、day_key。ok 表示该次原价诊断材料可用，不保证有 σ、市场预测或完整停牌证据。缺前收时为 gap 和 MISSING_PREVIOUS_CLOSE，result 中只留前收至开盘、前收至收盘两项零点计划。连有效历史都没有则 result 为空，不补发。基准逐项缺口在 horizons 下。调用者须在开盘前独立封存完整预登记对象和 `digest(canonical(frozen))`，同时记录真实落盘时刻。函数返回的结束时间不证明外部已经落盘。不能重建历史运行时钟或以事后自算摘要取代封存凭据。

## 成熟与拒绝

调用 `mature_daily(root, frozen=..., frozen_sha256=...)`，传整批原件和独立留存摘要。保留同一目录的历史回执。开盘前拒绝，开盘后检查批范围和日历，按原截止逐证券回读重算预登记。旧件缺失、异源替换或预测变动时该证券拒绝复核。再按当前系统时钟读取后续回执。目标日线实际可用且含相邻两日才可计算两段实值，不能将日线用于开盘实时预测。同号异件、修订前收或跨交易日缺口拒绝。后到前收可以核原价误差，预登记缺口状态不消除。结果有 mature 也不说明符合正式口径。

day_key 只依赖诊断类型、目标日和证券，不随读取批次、预测修订或重复复核改变。调用者在永久链内按该键约束同证券同交易日唯一性，版本与复核回执只追加，不以记录条数计日。全批 eligible 恒为假、day_credit 恒为 0。纯读取入口不维护跨进程状态，无法自行证明此前未登记、时钟未被系统管理员修改或确实按时封存。

[测试](../../tests/m6/test_daily_capture.py)用临时空目录、隔离时钟及回执替身复现开盘边界、假期、半日、历史替换、跨股隔离、迟到前收和重复复核。仓库根运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m6 -p 'test_daily*.py'`，使用仓库验证环境。测试不产生真实预登记或影子样本。
