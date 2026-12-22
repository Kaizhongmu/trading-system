# Skill1 · 一批任务共用一个进程

供获准的新闻、公司与事件核查共用。以下操作仅在本机处理已核材料。入口不会读取屏幕、访问网络、启动应用、自动轮询或投递消息。实际采集还须当批许可和前台操作者。[操作步骤与故障处理](../../.agents/skills/skill1-intake/SKILL.md)和[同屏检索](search.md)配套使用。

只有方向和查询词时先按[可见卡片分拣](headlines.md)核查线索。确认确切标题和独立阅读许可后，才使用以下步骤。原位置不能用作新屏定位，单源和整批从原始操作起计。按[同进程交接](headlines.md#核查后直接交给工作单)已得到工作单时，直接核其 checkpoint 并领取后续步骤，禁止再造工作单。

公告和网页的派发与收件也按批准终表逐字段核，空位不能在派发时补。已有独立原件和字段许可时按[财报位置核查](statements.md)用 inspect_fields 消费同一 read 票，遇 DOCUMENT_CONFLICT 即使早先有匹配也停用。INVALID_CLOCK 停止全批新操作并核对最后的 checkpoint。

若要对读到的材料做本机整理，创建 HeadlineReview 或工作单时传入同一 batch_ref。核终态后按[逐件整理](editorial.md)运行 editorial_work，阅读票、原件、整理许可与独立复核分开。不能由任务数推断已登记数。

## 冻结前减少交错的重复查询

如果一份待定清单按甲、乙、甲三个搜索词排列，即使同一屏上可以读两篇甲，也可能重复输入。总控在尚未取得结果、派票或冻结顺序前，可将同一刊的独立请求交 [suggest](../../src/trading_system/search_order.py)。它只返回原始位置建议，默认保持原序。不跨出版者。

- 每一行是原始 Target。使用独立许可 approved。screen_intents 是按 origin 给出的计划屏标识，不能冒充实际 screen_ref。
- 所有声明都须由原工作单确认。draft 和 untouched 表示未冻结且没有结果、没有票。equal_priority、ready 和 same_window 表示同优先级、均已就绪和同一可用期限。no_dependencies、order_free、no_urgency 表示没有依赖、先后和紧急约束。缺任何一项均不重排。
- 仅同刊 Apple News 主通道，按原词、屏意图和证据状态首次出现的顺序集中，保持组内原序。备用、换刊、已见屏或已核同一版本跨计划屏均维持原序。计划分组不能代替现场核查，采纳建议前按原位置保留每个请求的归属。已有计划、票据、时限及队列顺序不能据此更改。

## 首扫直接交给工作单

首扫后手填目标容易漏掉刚看见的版本。即使已经搜过一次，旧入口还会从搜索框开始。获准的前台操作者可用 [from_discovery](../../src/trading_system/search_batch.py) 在一个进程内接住刚提交的检索。它不操作界面，不产生读取许可。

1. 冻结原始计划、独立获准的 Target 集和本次首扫子集 origins。子集只用同一发布方、精确非空搜索词、同一用途和时限的 Apple News 主任务。逐个保留原始位置。其他屏或渠道仍按原规则逐项核准。整批和每源从首次动作前起计。保持一个前台操作者。
2. 在提交前先核应用、原窗口、选中标签、发布方、搜索框焦点、准确回显和剩余时限。保留当时的 search 类型 AXView。提交后由 observe 现场获取一个二元组，第一项为当下 results 类型 AXView，第二项是全部可见卡片的按需迭代器。全屏核一遍所有目标，包括末卡。外层禁止生成器。读取卡片前后、结束和核定交接均核最早截止，等于截止即停。提供方也要在每次实际操作前查身份和剩余时限，不预取下一张。
3. 已核原表全部字段相符就按原绑定。新见的目标、实际屏或版本须由独立核查岗提供终表。可选 bindings 只接收需核准的原位置，按这些位置返回经过独立核准的 Target 列表或元组，允许其中部分仍待核。只能补原先为空的三个字段，必须与实际结果逐一相同。不得根据匹配返回值自签、更换原词或增添授权。把原计划、原许可、核准后的完整单据与受控凭据分别交给核销方，不能从回执反推原表。
4. 两侧都不见版本时，只允许本屏范围。复查或详情第一次实见的版本必须沿用。原表指定版本而本屏只见冲突版本时保留 CHANGED，首扫见到 v1 而终表未核定时保留 BINDING_REQUIRED。另一个同屏获准任务若未参加本次扫描，也没有既存的明确缺口，则为 DISCOVERY_REQUIRED，含别名、直接卡片和备用。上述都不派票，不放出关联备用。

```python
from trading_system.search_batch import SearchBatch

batch = SearchBatch.from_discovery(
    original_targets, approved=verified_targets, origins=selected_origins,
    search_view=observed_search_field, observe=read_current_results,
    bindings=read_verified_final_targets, reuse_first=True,
    source_started=first_action_times, batch_started=batch_start,
    source_seconds=source_limit, batch_seconds=batch_limit, retries=authorized_retries,
    ax_window_ref=window, ax_tab_ref=source_tab,
)
step = batch.take(ax=True)
```

参数来自本批外部凭据，不能从候选数据补填。默认 reuse_first 关闭。显式开启且首组全部成员符合原权限、原屏、原词和首试条件时，第一步为 recheck。仍需读取一份全新的结果面，按下面的步骤逐个核卡、核详情与原回执。不得沿用首扫定位。群组跨屏、换刊、重试、备用或首项跳过均不能移用本次机会。只有实际完成详情并核准回执后才能进入后续连续复查。

- 领取前已离开原页或取消免填时用 `batch.discard_first()`。重新确认前台与权限后按普通路径重新查询。已有前台步骤时身份丢失要报告失败，停前台。暂时加载只在身份仍可核验时按原期限和次数重试，重试从普通查询开始。
- 观察不完整、错窗或失焦时不能报空或派前台。若超时，仅保留诊断，不把已遍历的前缀冒充整屏。原渠道和关联补证沿用原时限，已核的独立工作继续。全批到时全部停止。
- 退回 d7bbbff 后，首扫零卡按身份未核处理。完整非空屏才可报告本屏未中。错窗、失焦、观测异常或零卡与单源到期同时发生时，原项保留 SOURCE_TIMEOUT，foreground_halted 为真，其他前台停派。只核已经取得的身份，含提交前拿到的搜索框和已返回的结果面。不再调用观察者或读取卡流。纯超时不影响其他刊。
- 只在使用该入口时，checkpoint 的匿名 discovery 分列已花费时间 prior_elapsed_seconds、首扫 scan_seconds、核定 binding_seconds、实取卡片数及状态。offered 只记录是否曾提供免填，实际完成看 timing 内 initial_recheck 路径，后续成功相邻复查仍是 recheck。查询前准备或排队时长不可冒充查询执行时长。

## 已有独立完整清单时

在发起来源的首次获准操作**之前**，用同一进程单调时钟记录整批起点和每刊首次起点。搜索、等待、初扫、核对、重试及备用均占用原时限。已确认扫描却缺起点时，该刊所有通道停派，含首扫未命中或歧义，不得换成网页重置预算。

1. 本批正在首扫时使用上节入口，无需再建第二个工作单。已核静态元数据可按原工作单及独立许可，使用 [locate](../../src/trading_system/targets.py) 一次匹配当前完整视图。人工核窗口、选中标签、发布方和实际回显，核实实际屏、全文标题、目标及已知版本。保留原始任务和首扫证据。不能从候选请求、卡片、定位结果或屏意图反推授权。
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

初选、from_discovery 和每次 card、recheck 的卡片流也可按[前台原字段](ax-cards.md)返回当次 AXCards。原始同屏免输与逐项核准条件不变。fields_checked 不等于原单已接收。

## 首扫、复查与失败必须重新观察

允许同屏免输查询词时，仍要新查前台。初选分拣、核准后首扫、普通清单、相邻复查和重试均遵循同一规则。查询回显、结果面、详情、加载中或部分正文的报障都要读取当下的 AXView。不要把刚核过的界面从缓存传回，不得复制上一步对象冒充观察。

- 结果面先核原对象，再碰任何卡片。查看详情要按实际回执号和本次文章容器分别核，换回执号不能重复使用旧容器。即使是另一个目标、用同一词或换到重试步骤，前次已用视图也不能复用。
- 旧观察按 AX_MISMATCH 停前台，不得转 LOADING 申请重试。回执本身无效时可先报 UNVERIFIED_RECEIPT。若返回时恰好到期，保留原时限原因，后续前台停派。已核的其他结果及仍有时限的独立非前台按原状态处理。失钟停止全批。不得重置原起点。
- 同一工作单用[弱引用](https://docs.python.org/3/library/weakref.html#weakref.WeakValueDictionary)追踪还在使用的对象，用 [id](https://docs.python.org/3/library/functions.html#id) 查找后再核是否为同一实例。不会仅为查重保留已用原件、卡流和视图，地址再用也不会误拦同值的新观察。此检查只能识别同对象重放，无法识别副本或证明实查。禁止依赖跨批缓存。
- 在 a86faa9 可复现十二条旧对象路径，包括用核准后新屏再报故障。test_replayed_views 对照十二条同值独立观察和六种时限并发。重放时惰性卡片访问由七次降至零，四次错误开卡许可全部拦下。同值新观察仍访问七张。test_collection 补底层重试与视图可释放检查。旧版仅用于隔离复现。现场性能未测。

## 如何分析慢点

如工作单接自分拣，先按[分拣计时](review-timing.md)读 `packet.timing()`。新屏与绑定已在分拣端记过，工作单的 discovery 仅供核对。票后重查和详情另见本节。

仅需计时快照时，原队列可用 [timing_summary](../../src/trading_system/search_timing.py)。直接读取已结束的前台尝试，不读钟、不清理、不输出标题或位置。按路径和终态分组。每段报告已测数、未进入数、中位秒和累计秒。空值不进入中位，真实零保留。retries_requested 是已排队的重试，retries_executed 仅计已终结的第二次尝试，skipped 只计跳过的前台组。未派发的备用不打断正在进行的复查。已交出的 recheck 步骤从派票开始计准备时间，观察失败计到核卡阶段，重试重新输入。未派发、无授权、仍在途及原计划缺口另核完整交接。耗时最高的环节用同组各非 total 阶段的累计秒比较，并列一同列出。

实机对照要先锁同一工作范围，保留失败、超时、未完成和实际起止。查询确认次数、数据到达和正文加载分别核验。不要将各阶段中位数或并行时间相加充当总用时。未获准实测前，不报告实机提速或七刊覆盖率。

## 工程复核与恢复

以下命令只运行匿名路径和时钟边界检查。首扫对照见 [discovery_probe](../../tests/m1/discovery_probe.py)。10 组 29 个位置，双方均计初次查询，输入 18 → 10 次。两路均完整核屏 28 次、遍历 132 张卡片、核对 18 份详情与独立回执。25 个位置待登记，2 个本屏未中，2 个有歧义。每个原位置及尝试归属一致。仅计匿名动作，未测前台时延。隔离回退点 2efee06。下述草稿排序为另一组独立对照，不能叠加节省量。

三组独立出版者各有甲、乙、甲的同等优先任务，原流程共 9 次查询，采用建议后 6 次查询和 3 次重新核屏。仍核 9 次卡片、详情与回执，9 个请求的归属结果逐一相同。执行顺序不同，实际时限和失败分布须另测。

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_search_order test_search_scope test_search_batch test_search_timing test_discovery test_first_ticket
PYTHONPATH=src python3 -B -S tests/m1/discovery_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_replayed_views test_collection test_screen_results test_headline_handoff
```

入口问题先停受影响路径，不复用过期票、不补写历史。基线 0da1dc9 仅用于隔离回归。该版缺少对已扫描时间、查询词和父签的完整限制，不能直接恢复到现场。技术副本的撤销与原仓、真实数据恢复分开记录。
