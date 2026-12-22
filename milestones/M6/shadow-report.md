# 本机影子对账快照

从首次观察草稿启动时，先用[只读投影](forward-projection.md)从独立见证和实账重建首日开盘前的统计。达到开盘、出现已核日线锚或有正式模型后，草稿入口停止，不能沿用旧快照冒充新进度。

[报告生成器](../../desktop/shadow_report.py) 只接受核对后的汇总。调用方将 `render(summary)` 返回的 UTF-8 字节写入仓外本人独占的 0700 目录，以 0600 新建唯一的 HTML 文件。双击文件即可离线阅读，不会自动刷新、下单或修改主账。每次核对另存快照，不覆盖原件。页面不含脚本、联网资源、标的、持仓或原始文章。

## 输入

所有键必须显式提供。数量为非负整数，未知与零分开。时间用含秒及偏移的 ISO 8601，展示为纽约当地时间。报告拒绝未来时钟、多余字段、计数矛盾和缺乏独立回执的有效日。调用方负责复核原始来源、完整性与真实截止，报告无法单凭数值判断来源真伪。

- as_of 为汇总时钟，target_day 为首个计划交易日 YYYY-MM-DD。collection_days 为去重采集日，baseline_days 和 paired_days 分别为至少一项基准成熟、至少一项预测配对的日期并集大小。common_days 为全体必要对照的共同有效日总数，streak 为当前连续数。未核的账传 None。计划日期、无锚零点预案和安全记录不产生有效日。
- slots 包括独立的 as_of 与 expected、withheld、missing、anomalous、observed。后四项互斥且加总为应记格数，分别代表停报、未观察、异常和其余实录。[盘中核对](forward-session.md) 的原始 observed **包含停报**，转换时扣除其中停报和异常，未核异常不能假设为零。日志未核时整项传 None。
- history 包括 symbols、min_days、max_days、matched、total。依次为实际取得有效长窗的标的数、覆盖交易日最小和最大值、[同源短窗](../M1/history-panel.md)核同行数、应核行数。整项可传 None。
- apple 与 web 分别来自[两路登记](../M1/news-routes.md)。planned 为计划入口数，无可靠分母时传 None。covered 为有可读内容的入口数。attempts 分别计点开文章次数和请求次数，failed 为失败尝试次数。full、partial、leads 分别计全文、局部正文、仅标题或索引篇数，admitted 只计审签准入篇数。两路不互相补数，尝试次数与文章数不强行换算。缺一路回执则该路传 None。
- gates 的 minutes、ofi、prior、model、backup 对应分钟行情、真实订单流、先验卡、模型、独立双备份。True 是已核通过，False 是已核未通过，None 表示待核。当前条件与已结算历史分别展示。

## 有效日复验

除采集日外，如有正数，使用 `render(summary, live=report, verified_digest=pin)`。report 是已由独立方核对的 [live_streak.summarize](live-streak.md) 原结果。pin 来自另行保管的独立复核回执，按 `digest(canonical(report))` 比较。不得从待核输入自行签发。摘要只绑定内容，不能替代审核。报告按同一首日、同一截止与完整登记逐对象复核三类目标、各必要基准、交集和连续日。未取得完整确认时保留缺口，不用零覆盖未核结果。满十天仍需单独评估。

在仓库根目录执行 `python3 -B -m unittest discover -s tests/m6 -p test_shadow_report.py`。测试只用合成输入，不产生实际运行记录。
