# 日线原价交叉核对

历史与短窗是同一来源不同请求时刻的两组回执，不算两家独立行情。comparators 可附独立对照的代码列表，不能与市场、板块或候选重叠。附加对照也必须明确传入所有回执映射，缺少任意成员时共同样本按实际交集计算。

[只读复核](../../src/trading_system/history_panel.py)用于本地来源日志及研究页。取[长窗版本](daily-history.md)和[原桌面至多 100 根日线](feed.md)原件，各按真实可用时间复验。两路同源，仅能说明版本间一致程度。无复权、事件窗和历史停牌证据，不作 Q16 正式估计，也不从当前下载深度推断历史当时可见性。结果中 adjusted、point_in_time、eligible 均为假，不能用作交易、评分或有效日。

## 读取

调用 `audit_history_panel(history_root, daily_root, history_ids=..., daily_ids=..., market="SPY", sectors=..., exchange=..., as_of=..., calendar_available_at=..., daily_as_of=...)`。不发联网请求，不写档案。两目录是本机独立的仓外 0700 私有绝对路径。输入来自受控端，业务岗不能跨过 communicate 直接调用。

- sectors 从每只目标证券映射到事先核准的板块 ETF。目标与两类代理不能重合。history_ids 和 daily_ids 分别按目标、SPY、全部板块代理的完整代码集合传入原始回执编号，未取得的代码也要保留，值用 None。不能静默缩小样本。
- exchange 为共用 NYSE 或 NASDAQ 日历名，或完整代码至日历映射。NYSE Arca 的对应交易日按 NYSE 日历输入。映射只识别日历，不断言上市地。SPY 和板块 ETF 是显式代理。
- as_of 为所核长窗批次的真实截止。calendar_available_at 为日历实际可用时间。daily_as_of 缺省等于 as_of，若旧日线另批取得，传当时同步截止或逐代码时刻，均须带时区且不晚于 as_of。不能通过倒填旧时刻绕过来源可用性。按截止选出的旧路由最新件必须恰为指定版本，失败不自动改读其他件。
- 两路先复核回执、原件摘要与日期，再按摘要重读原始数字并以十进制比对，另核来源内部证券标识。长窗若缺预定交易日，底层整件拒收。旧路由日期缺口单独列出；两路尾日不同、标识不同、错码、无法取得指定版本均留问题。任一路无效不影响其他代码。scope_sha256 绑定请求范围，不是结果签名，调用者另行保留完整回执与验证结果摘要。

## 解释

symbols 每项给出日历、两路深度与原件引用、交集天数 overlap、五项均一致天数 matched。gaps 是短窗首末之间缺失的实际交易日，differences 按交易日只列有差异的开高低收和成交量字段名。差异不自动认定哪一版正确，无因果归因，禁止以补齐或较新数值覆盖旧件。

common.start 至 end 是可读序列最早与最晚日期。按 trading_clock 对应版本的全体开市日升序读取 mask，每个早收日也占一格。0 表示至少一个代码长窗不可用；1 表示全有长窗但不具备全部代码两路核同证据，包括短窗外历史、短窗缺日或数值差异；2 表示全部代码两路该日逐字段核同。history_count 数 1 与 2，matched_count 只数 2。二者均不表示尾部连续或当前已到最新交易日。完全无件时区间为空且深度为零。

[离线回归](../../tests/m1/test_history_panel.py)以两个临时私有目录和生成数值运行，覆核跨周末、双路改版、五列差异、缺代码、缺行、证券标识、原件摘要及截止。运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p test_history_panel.py`。不含真实数据。
