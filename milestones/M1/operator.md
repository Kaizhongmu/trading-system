# Skill1 · 一批任务共用一个进程

供获准的新闻、公司与事件核查共用。以下操作仅在本机处理已核材料。入口不会读取屏幕、访问网络、启动应用、自动轮询或投递消息。实际采集还须当批许可和前台操作者。[操作步骤与故障处理](../../.agents/skills/skill1-intake/SKILL.md)和[同屏检索](search.md)配套使用。

## 冻结前减少交错的重复查询

如果一份待定清单按甲、乙、甲三个搜索词排列，即使同一屏上可以读两篇甲，也可能重复输入。总控在尚未取得结果、派票或冻结顺序前，可将同一刊的独立请求交 [suggest](../../src/trading_system/search_order.py)。它只返回原始位置建议，默认保持原序。不跨出版者。

- 每一行是原始 Target。使用独立许可 approved。screen_intents 是按 origin 给出的计划屏标识，不能冒充实际 screen_ref。
- 所有声明都须由原工作单确认。draft 和 untouched 表示未冻结且没有结果、没有票。equal_priority、ready 和 same_window 表示同优先级、均已就绪和同一可用期限。no_dependencies、order_free、no_urgency 表示没有依赖、先后和紧急约束。缺任何一项均不重排。
- 仅同刊 Apple News 主通道，按原词、屏意图和证据状态首次出现的顺序集中，保持组内原序。备用、换刊、已见屏或已核同一版本跨计划屏均维持原序。计划分组不能代替现场核查，采纳建议前按原位置保留每个请求的归属。已有计划、票据、时限及队列顺序不能据此更改。

## 只交一次完整清单

在发起来源的首次获准操作**之前**，用同一进程单调时钟记录整批起点和每刊首次起点。搜索、等待、初扫、核对、重试及备用均占用原时限。已确认扫描却缺起点时，该刊所有通道停派，含首扫未命中或歧义，不得换成网页重置预算。

1. 依原工作单及独立许可找目标，用 [locate](../../src/trading_system/targets.py) 一次匹配当前完整视图。人工核窗口、选中标签、发布方和实际回显，核实实际屏、全文标题、目标及已知版本。保留原始任务和首扫证据。不能从候选请求、卡片、定位结果或屏意图反推授权。
2. 把经独立核对的绑定写进本批 [Target](../../src/trading_system/triage.py)。query 按原文逐字比较，空值只用于直达路径。screen_ref 绑定实际屏。已见版本必须沿用。未确认条目保持未派，未授权、未命中与歧义各自保留。对同一 origin 只交一次最终互斥状态。
3. 每批创建一次 [SearchBatch](../../src/trading_system/search_batch.py)。同源同版本的共享读取保留所有原位置。备用独立获准，原件未派不得派备用。备用成功也不能把原失败改为成功。缺少起点或屏证据的请求不能用计划表凑齐。

```python
from trading_system.search_batch import SearchBatch

batch = SearchBatch.from_sheet(
    targets, approved=verified_targets, missing=missed, ambiguous=conflicts,
    source_started=first_action_times, batch_started=batch_start,
    batch_seconds=original_batch_limit, source_seconds=original_source_limit,
    retries=authorized_retries, ax_window_ref=window, ax_tab_ref=source_tab,
)
step = batch.take(ax=True)
```

调用方从原始凭据提供上述输入，时限按 S42、S43、S46、S47。已有独立 requests 时可直接调构造函数，传入 targets、requests 和同样的关键字。核不符就拒绝。其他已核非前台通道单独用 take(ax=False)，同一协调者串行处理各岗交回的结果。

## 按手中这一步操作

step 只给原位置 positions、当前阶段 stage 和尝试号 attempt。每次获准动作前，先实核窗口、前台、标签、来源及权限，再立即用 `batch.ready(step)` 核当前票与剩余时间。届时失败就停。动作后用 `next_step = batch.advance(step, observe=read_now)` 交独立观察。read_now 是受控前台方提供的无参函数，按本次实际界面读取。不能复用旧观察。每次只认返回的新步骤。原步骤副本、重放或跨进程传递均无效。

| stage | 操作与观察 | 拒收示例 |
|---|---|---|
| query | 核实前台与搜索框，输入后观察当前 search 类型 AXView 和准确回显。确认后才可提交 | 父签不空、无焦点或来源错。仅回显不一致且身份有效才按剩余重试处理 |
| card | 查询提交后或直达卡片时，交当前 results 类型 AXView 与全部可见卡片的按需迭代器 | 输入框仍在焦点、错窗、末卡冲突或字段坏 |
| recheck | 免重复输入，重新读取同一结果面与全部可见卡片。其他核验同 card | 跨屏、旧条目、丢失或歧义 |
| open | 核时和核身份后才打开唯一目标。交独立 Receipt，含 record_ref、target_ref、state_ref、version_ref 和 article 类型 view | 原标签携父签、新标签父签错误、版本变更、部分正文或复用其他组的引用 |
| read | 其他已核非界面路径只交独立 Receipt，view 留空 | 证据范围不符或记录引用缺失 |

返回空时先核终态。没有下一步不表示读取成功。用新一次 take 取后续工作。进程丢失先核原回执和剩余时限，禁止复原旧票。只用一个前台操作者。

- 暂时未加载或繁忙时，用 `batch.fail(step, "LOADING", observe=read_now)` 或 TRANSIENT，观察须为仍能确认当前步骤身份的 AXView。只有核过同目标文章页后，才可按 PARTIAL 记录部分读取。不得将未加载、空页或失去权限改报为未命中。无法核实时停前台，保留其他通道进度。
- 交接时调用 `local, report = batch.checkpoint()`。它会检查到期并回收旧步骤。local 含原始核查对象，只准在受控进程调用。report 给全计划、主渠道、备用和分段统计。主渠道缺口不会被已补的备用抹去，备用 not_needed 表示无需执行。任何已读均待独立登记、复核及覆盖验证。

## 如何分析慢点

仅需计时快照时，原队列可用 [timing_summary](../../src/trading_system/search_timing.py)。直接读取已结束的前台尝试，不读钟、不清理、不输出标题或位置。按路径和终态分组。每段报告已测数、未进入数、中位秒和累计秒。空值不进入中位，真实零保留。retries_requested 是已排队的重试，retries_executed 仅计已终结的第二次尝试，skipped 只计跳过的前台组。未派发的备用不打断正在进行的复查。已交出的 recheck 步骤从派票开始计准备时间，观察失败计到核卡阶段，重试重新输入。未派发、无授权、仍在途及原计划缺口另核完整交接。耗时最高的环节用同组各非 total 阶段的累计秒比较，并列一同列出。

实机对照要先锁同一工作范围，保留失败、超时、未完成和实际起止。查询确认次数、数据到达和正文加载分别核验。不要将各阶段中位数或并行时间相加充当总用时。未获准实测前，不报告实机提速或七刊覆盖率。

## 工程复核与恢复

以下命令只运行匿名路径和时钟边界检查。三组独立出版者各有甲、乙、甲的同等优先任务，原流程共 9 次查询，采用建议后 6 次查询和 3 次重新核屏。仍核 9 次卡片、详情与回执，9 个请求的归属结果逐一相同。执行顺序不同，实际时限和失败分布须另测。

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_search_order test_search_scope test_search_batch test_search_timing
```

入口问题先停受影响路径，不复用过期票、不补写历史。基线 0da1dc9 仅用于隔离回归。该版缺少对已扫描时间、查询词和父签的完整限制，不能直接恢复到现场。技术副本的撤销与原仓、真实数据恢复分开记录。
