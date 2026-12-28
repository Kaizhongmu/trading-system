# Agent 2 的 SEC 财季待核材料

[sec_facts.project](../src/trading_system/runtime/sec_facts.py) 只读总控已收齐并封存的两份 JSON。它把公司财务数字整理成待核材料，不发请求、不改账本、不打分、不签发。两份输入的结构参照 [SEC EDGAR API 说明](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)。财年、财季、申报日与受理时刻的含义可参见 [SEC 财务报表字段说明](https://www.sec.gov/files/data/financial-statements/aqfs.pdf#page=6)。

## 应用收件

```sh
./trade financials --symbol "$STOCK" --cik "$CIK" --file "$SUBMISSIONS" --file "$COMPANYFACTS"
./trade financials --symbol "$STOCK" --cik "$CIK" --download
```

任选一条。第一条只接收两份仓外私有原始实文件，按上述次序排列。第二条只访问已列于私有 `sources.json` 的 CIK，须提供含公开联系信息的合规 User-Agent。不会申请密钥或向发行人转发标识。只支持本机已选公司或同业。代码、CIK 或主体不符会拒收。完整原始响应仅保存在私有 `financial-receipts`，按内容摘要命名。连续接收同版保持第一次时间。中途若收到不同快照，恢复旧内容时保留最初收齐时间，另按此次实际收齐时间生成待核版本，重新核对完整申报和金额。

待核结果在「方向与公司 → 研究交接」查看。程序将每份已确认路径的申报文件登记为一条 Web 线索，保留文档网址与材料摘要。公司草稿必须按[研究交接](runtime-briefs.md)引用全部对应申报原件，并经独立复核。齐全时自动投影金额、核验报告期间和一致性，最终由公司模块计算 TTM 与分项。未关联、待核或只收到索引的材料不生成已核评分。线下两档、模拟网络、CLI 与公司投影已在临时账验证，真实连接待验证。

公司交接同时记录申报受理、申报正文发布、正文登记和两份 JSON 收齐时间。公司原件与结构化快照能核对到同一主体、文档、期间和金额后，取正文登记与两件收齐的较晚时刻作为联合可知的下限。自动投影进入公司资料后，披露栏取已核申报正文的发布日期，结构化文件收齐时间单列。人工填写的披露时间仍须落在原文发布和登记之间。

同一申报后收新版快照时，仍在送审的提案重新绑定摘要，已交付的提案另开一版复核，原审批不沿用。在「研究交接」展开 SEC 财季，可查当前公司版和实际采用的评分版。「公司研究与排名」分开列本期资料、原冻结分项与逐季收件时刻。手动预览不启动正式评估。已保存日卡按签发时的评分版本复盘。

## 随授权的申报索引收件

LIVE-01.57 工程版将启动时的附加公告索引与定时收件分开。启动遇到当次收件已到期，由同一计划取件一次。晨间收件前后各九分钟、当日首次盘前任务前九分钟至收盘复盘、夜间收件前九分钟至日终，不从启动路径另发同步公告请求。错过的时格不能事后补签。其他时间按原有许可读取索引。

夜间收件晚到时，在每次新的索引、发行人公告或财季请求前检查到 23:59 的余量。少于 20 秒时，保留此前的实收材料并记录 `SOURCE_CLOCK_WINDOW`。这项余量依据现有 18 秒 SEC 传输上限及限速、收件所需时间设置，不保证服务端按时响应。来源配置不合格时，已到点的收件写入失败原因。错过收件且无法核对配置时，仅保留原选择范围与错过时点。明确关闭时不取件。

使用 `./trade start --public-filings` 时，若额外获准定时取财务报表，才向私有 `sources.json` 增加 `financials` 对象。键为已选公司或同业的代码，值是与 `ciks` 列表中逐字相同的 CIK 字符串，同一 CIK 只关联一个明确代码。SEC 公开联系标识须由运营人提供。配置不进仓库。未配置这一项时保持原索引模式。启动、重启和一次性 `./trade filings` 不触发财季下载。

美东 07:10 和 23:50 的收件任务复用当次申报索引，再取已授权主体的 Company Facts。限速等待后重新读取许可和选股范围。保留原索引线索，按申报号和文档网址关联，缺失的申报线索才补登记。索引命中与财务收件分开计数。研究交接显示最近尝试时刻、是否为新版、实际收齐时间。取件失败、错过时限或没有可核财季时另报原因，注明当时已有的上次有效快照。错过的时段不补采。首次超时和换股后的漏收也按原计划时刻的选股与检查时可核的配置定位，不沿用上次收件的主体，不能据此推断过去已有许可。先前申报的财务复核只更改财务材料可知时间，公司声明与交易状态仍按最初声明排序。新送审不得借此撤销较晚的停牌。

## 调用与时间边界

```python
from trading_system.runtime.sec_facts import project

pending = project(
    submissions_bytes,
    companyfacts_bytes,
    symbol=symbol,
    received_at=both_received_at,
    as_of=review_cutoff,
)
```

- `received_at` 由收件方传入，取两件实际收齐的较晚时刻。两项时钟都须带时区。晚于 `as_of` 时返回 `not_received`，不读取原件、不输出其身份或摘要。不能把下载当天的快照回填为历史日当时已知的数据。重演过去必须持有当时真实收件的原件和收件证据。
- `submissions.filings.recent` 中的申报号、表单、报告期末、申报日和受理时间逐列对齐。申报号须在同一发行人索引内，不能从申报号前缀推定公司。两份 CIK、证券代码、发行人名称或登记曾用名互核。股票类别的点号和连字符等价。公司身份矛盾、重复 JSON 字段、列长错位或同号冲突会拒绝整件。
- 只采已可见的 10-Q、10-K 和相应 /A 修订。按美东日期核报告期末、受理日、申报日和收件时钟。事实行须与索引申报号、表单及申报日相符。受理时间单列为 `accepted_at`。两份 JSON 不能证明精确首发时刻，`disclosed_at` 保守取收件方已同时看到两份材料的时间，来源标记为 `both_files_observed`。该字段不得作为首发新闻时刻。
- 同报告期只取截止前最新可核版，保留 `revisions`。修订版缺失的字段不从旧版补齐。若不同申报给出矛盾的财季身份、相同受理时刻有多个版本或事实值冲突，相关财季或字段留缺。无已核财季时返回 `no_quarters`。

## 单季金额、期末余额与同比

使用 `us-gaap` 的 USD 绝对金额，保留定点十进制字符串，不改币种、不自动乘千或百万。按申报焦点 `fy`、`fp` 和 `reportDate` 确定财季，不把自然年 `frame` 作为发行人财年。季度收入等流量必须有起止日期，期末余额只取本期末的时点记录。最近最多四个连续财季按时间正序交接，缺季从断点截开。

| 输出字段 | 允许的来源与计算 |
|---|---|
| `revenue` | RevenueFromContractWithCustomerExcludingAssessedTax、Revenues、SalesRevenueNet、RevenueFromContractWithCustomerIncludingAssessedTax。可用候选值有冲突时留缺 |
| `prior_revenue` | 同一标签及单位。优先采用同件披露的去年同期列，再核历史同期申报。旧期在本次披露之后才修订的版本不能倒填。仅在可比期营收大于零时输出 `growth_pct` |
| `operating_income`、`gross_profit` | OperatingIncomeLoss、GrossProfit。保留负值 |
| `cash_from_operations`、`capex` | NetCashProvidedByUsedInOperatingActivities、PaymentsToAcquirePropertyPlantAndEquipment。资本开支只接受流出正向口径，负号异常交复核 |
| `sbc` | ShareBasedCompensation |
| `cash` | CashAndCashEquivalentsAtCarryingValue |
| `debt` | 同件、同期末的 DebtCurrent 加 LongTermDebtNoncurrent。单个分项不能当总债务 |

优先取直接单季值。差分限定在同一申报号、同一标签、同一币种和相同财年起点。半年或九个月累计可减去截至前一季末的累计数。全年可减前三季累计数。若同一版本逐季列出前段，也可减去期间连续且互不重叠的分项。直接值和可核差分冲突时留缺。单季约 13 周，累计期间以 91 天乘季数并容许前后 14 天作为本机筛选边界。上年同期末须相隔 350 至 378 天。这些边界用于兼容非自然年及 53 周财年。过渡期、跨版本差分、只有全年总数或无法核对的比较列均不能据此生成当季值。

## 交接与复核

输出 `quarters` 与 [research_companies._quarters](../src/trading_system/runtime/research_companies.py) 的字段一致。逐季按 `source_ref` 查 `origins`，复核原始两件摘要、修订序列、申报号、文档链接及各个金额的 `method` 和 `components`。分项保存标签、申报焦点、日期、单位、原值和加减方向。`missing`、`unresolved` 和 `gaps` 分别保留缺口原因、未采用的候选数字和整体问题。整个投影有独立内容摘要 `version`。

`pending_review` 只说明有候选财季。每个季度的 `source_ref` 是待核来源组合的摘要，不能直接充作已获批准的文章编号。支持的表单、标准标签和币种有限，未覆盖的公司自定义标签、外币、境外表单和缺少索引的历史申报需独立复核。经现有证据审核后，才可映射真实获准的来源编号并递交公司岗。程序不授予上市资格、生产发布或交易权限。

离线回归使用[匿名合成数据](../tests/runtime/test_sec_facts.py)，不代表已接通 SEC 实时服务或核过真实公司财报。
