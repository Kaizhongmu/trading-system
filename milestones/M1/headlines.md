# Skill1 · 先筛可见卡片

旧工作单已有确切标题时，直接走[核卡与阅读](operator.md)。方向研究刚开始、还不知道文章标题时，用本页先整理要核的线索。保留 [Q05–07 的读取边界](../../docs/review/06-Skill1读报源码学习.md)。本步骤不操作界面、不读正文、不判趋势或事件方向。

已有原字段和独立顺序清单时，在原观察回调按[前台原字段](ax-cards.md)返回 AXCards，初筛与后续每次复查仍各自实查。缺项或同键被改指时停止，不能提交已通过的行。

## 一人控前台，逐屏交核查

1. 总控按本批许可预先定好发布方、确切查询、用途、证据范围、窗口、标签及屏数。原起点在首次操作前记录。每个 [ScreenPlan](../../src/trading_system/headlines.py) 包含唯一 origin、固定渠道 apple_news、publisher、query、state_ref、window_ref、tab_ref。state_ref 绑定用途、信息截止和证据要求。每屏有独立行，须与获准表逐项相符。只交一个窗签下的连续工作。无关任务分开，时限仍查原始台账。
2. 每一屏按计划从零编号。获准操作者核实输入焦点与实际回显。连续下滚只可从刚核实的同范围结果面出发，先重看滚动前视图，再看滚动后完整视图，不能拿旧视图冒充当前状态。每个新结果面需独立识别，标识不得重号。本包用过的前置对象和结果对象不能再作前置观察。核准后转入[同一工作单](operator.md#首扫复查与失败必须重新观察)也不能重用。重放停前台，即使同时到期也不再请求新观察。真实新观察与上次值可相同。复制不能证明刚查过。观察器返回一对值，第一项为当前结果 AXView，第二项为完整元数据卡流，每行仅有 publisher、title、target_ref 和可选 version_ref。保留原卡序，不先过滤其他出版者。
3. 逐卡检查原时钟。所有屏走完、最后一张也核过、全部来源仍在原时限内，才一次性交出位置。核查岗可独立核给不可变版本，四项须完全一致。默认无核定版本。不同刊、查询、用途、标题、目标或版本均分开。同屏重复项合并核查，跨屏只合并已核不可变版本。相同目标和版本却异刊或异题，连同之前位置全部隔离。无版也查冲突。范围外卡片可暴露冲突，不得成为候选。
4. 交接只看原位置与原因。groups 每组保留所有出现的零基屏号和卡号，conflicts 中的位置另行核证。review 只表示完成分拣。核查岗从原件核对发布方、目标、标题、版本、时间及用途，另立阅读清单和独立许可。再按[原流程](operator.md#首扫直接交给工作单)核新屏。原位置只用于追溯，不能作开卡定位或凭据。

同一次搜索有多个受控申请时，先看[同屏申请](shared-screen.md)。可选的 `HeadlineReview.from_requests` 保留逐申请许可。总控按 `request_groups()` 只安排获准的实际操作，收尾后只向各申请人转交 `positions_for(i)`。未共用的普通计划沿用本页。

## 单进程用法

从 trading_system.headlines 导入 HeadlineReview 和 ScreenPlan。调用方提供真实凭据、原批次时钟和每屏的独立观察。该模块不会自行搜索。

```python
packet = HeadlineReview(
    plans, approved=approved, source_started=original_starts,
    batch_started=original_batch_start, source_seconds=source_seconds,
    batch_seconds=batch_seconds, retries=retries, clock=clock,
)
for i, item in enumerate(plans):
    status = packet.scan(i, search_view=confirm_before(item), observe=observe_current)
    if status != "scanned":
        break
report = packet.finish(verified=checked_revisions)
```

只有最后一行返回位置。checked_revisions 为独立核准的四元组集合 frozenset，每项依次为发布方、完整标题、目标、不可变版本。没有核定版本时省略 verified。核查和等待一律占用原预算。S42–43 单源与 S46–47 整批上限按原表，不从建表、换渠道或重新进入命令时另计。

错窗、失焦、空屏、卡流不全或身份不明一律停前台。AX_MISMATCH 说明前台未核实，INCOMPLETE 说明尚有屏未完成。超时保留 SOURCE_TIMEOUT 或 BATCH_TIMEOUT，时钟异常为 INVALID_CLOCK。前台与超时分开记录。全局检查 foreground_halted，若为真则停派本批所有前台任务，包括源超时同时失焦、空屏或中断的情况。在 7779c6e 上，已交搜索框或滚动前视图失焦恰好遇到截止时，另一刊仍能领取前台任务。修复后先核手上已有的视图，再查时限。到期不调用新的观察者。只有单源超时时，其他来源仍查各自的原时限。联合分拣中的任一来源到期，本次不移交任何位置，不得交出早期前缀。其他获准工作独立核原时限。失败和交接时释放内部索引，不保证抹除进程内存，调用方仍负责保护和释放自己的副本。禁止回放旧签、重置原预算或把空清单算作覆盖完成。

## 核查后直接交给工作单

同包确需交不同刊、词或用途时，在收尾前改选[逐段交接](sequence.md)的 packet.sequence。两种入口互斥，不能在拒绝后切换。

[同进程交接](../../src/trading_system/headline_handoff.py)解决了人工重抄位置和核定版本容易偏离原计划的问题。只在本次逐屏核查尚未结束时用 `packet.handoff` **替代** `packet.finish`。两种收尾方法只能选一次。全流程单一操作者。禁用旧命令输出、跨进程重建、复制工作单、用跨批的同位置回填或按每组另起时钟。

```python
report, batch = packet.handoff(
    verified=checked_revisions,
    select=read_target_sheet,
    approve=read_independent_permission,
    search=confirm_new_search,
    observe=observe_current,
    bindings=read_final_bindings,
    reuse_first=True,
)
if report["status"] == "prepared":
    step = batch.take(ax=True)
```

1. 分拣仍核全屏和尾部冲突。核查岗只见本包中目标与不可变版本唯一、独立核实、无冲突的临时组。每个组的 positions 包含本组全部原屏号和卡号。其他组只供按原计划独立复核。见多版不能猜新旧，晚到无版也不得沿用。
2. select 和 approve 分别读取独立控制的目标表和许可表。各接收同一批组的元组，均返回若干对原组对象与完整 Target，按所选位置逐一匹配，可选子集。同一组只选一次，所选任务必须同刊、同查询、同用途。每个 Target 含独立 origin、apple_news、原发布方、原完整标题、资源、版本、查询与用途。不得夹带备用。新屏尚未观测，screen_ref 必须为空。核查岗不得据选择表自签。程序能拦截同一回调、同一绑定方法、无参包装和不一致的凭据，无法证明岗位与材料现实独立。
3. 按[首扫流程](operator.md#首扫直接交给工作单)另取新搜索框与新结果面。必须重查当前窗签，禁回用分拣前的搜索框对象或任何旧屏标识。bindings 仅接收所选 Target 列表中需核准的原始位置，由核查岗返回当下另核准的完整 Target，补新屏。每次核卡、重试或免填复查遇到同目标其他版本，停止该项。独立指定既有版本的普通工作单保持原规则。
4. 审批与绑定时间计入原时限。05e6e73 复现两处问题，现已删除可接手填报告的独立入口，禁止复制已交工作单。新屏取卡和绑定每步先核联合最早截止，成功交接后仍用所选刊原时限。selected_groups 与所选 Target 顺序相同，保留完整出处。prepared 表明至少一项已绑定，其他任务仍查 checkpoint。unbound 可读缺口，无可派任务。批准不符、无可交组、取消、超时与故障不给新工作单。操作结束即清理私有索引，申请失败不得再次消费本包。先核 foreground_halted，再查每项原因。只有通过新屏核卡、详情与回执后才有待登记项。

## 本机离线复核命令

在仓库根用 `PYTHONPATH=src python3 -B -S -m trading_system shortlist`。macOS 计时端与命令端都需 Python 3.10 或以上，使用同机同次系统启动的 time.monotonic。早期版本在不同进程的原点不同，见[时钟文档](https://docs.python.org/3.10/library/time.html#time.monotonic)。3.9 的命令在读入前退出，请在原进程调用 HeadlineReview。禁止借用另一个解释器重算起点。

由受控进程从标准输入传 UTF-8 JSON，不把内容写在命令行或公开日志。不得传正文、账户、令牌或其他业务字段。命令只复核当批已观察的元数据。

| 输入 | 约定 |
|---|---|
| plans、approved | 两份 ScreenPlan 对象数组。计划按屏原序，独立许可须匹配，不从另一份复制 |
| source_started、batch_started | 本机同一单调时钟域内每刊原起点表及整批原起点。早于或等于开始读取输入的时刻 |
| source_seconds、batch_seconds、retries | 原工作单时间上限与重试上限，命令本身不执行重试 |
| screens | 与计划同序等长的数组。每项仅 search_view、view、cards。前两项是[实际观察的 AXView](../../src/trading_system/collection.py)，最后一项是完整可见卡片数组 |
| verified | 可选，每项为上述四个字符串组成的数组。缺省为空 |

输出附 offline_only，coverage_verified 和 delivered 始终为假。即使 JSON 字段彼此相符，也无法独立证明现场权限、时钟起点、卡片是否读全或采集时逐卡核限。命令只能检查输入、处理与返回时限。不得向后传递可开卡的状态。

## 可复验对照

```sh
PYTHONPATH=src python3 -B -S tests/m1/headline_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_card_index test_headlines test_headline_probe test_shortlist test_cli test_skill
```

在 cf1fed2 没有确切标题时，直接建阅读目标会被 TARGET_ID 拒绝。此检查保留。新入口用 5 屏匿名元数据逐屏遍历各一次，34 个位置中 4 个超出来源范围，30 个获准位置中 9 个冲突，余下 21 个位置交核查。核定不可变版本数为 0、1、3 的三种情况分别形成 17、16、14 组。按独立逐项比对程序核对原位置和全部冲突，再验 686 种排列和授权组合。三组用的是同一批位置。未测实机时延、检索覆盖或正文读取量。分拣恢复点为[草稿 #10](https://github.com/Kaizhongmu/trading-system/pull/10) 的 cf1fed2，停用本入口时继续走确切目标工作单。

交接对照用 `PYTHONPATH=src python3 -B -S tests/m1/handoff_probe.py`。独立两屏 12 个位置中有 7 个待核组、2 个冲突位置，只有 2 个组的 5 个位置满足交接。重新查询 1 次、首扫 1 次、独立绑定 2 项、分别复查 2 次，2 份详情及回执仅到待登记。批准错版或耗尽预算时未发起搜索。交接后到期或复查末卡新增另一版，未读详情。以上是匿名动作核对。停用交接入口时恢复到[草稿 #11](https://github.com/Kaizhongmu/trading-system/pull/11) 的 00a07de，按原分拣与独立阅读流程核准。

交接未能返回工作单也可用 `packet.timing()` 核对[耗时与阶段缺口](review-timing.md)。计时只用于本机排查，和工作单统计分开核销。

## 整批卡片对照

单次交接在锁内只走一遍获准位置。仍核本包实见的全部资源和版本，包括不在申请内的发布方。每组保留出现位置和原序，收齐后才可生成私有绑定。联审多屏也只交一个已独立核准的同刊、同查询、同用途子集。无版、多版、异刊或异题冲突不能用一个已核位置盖过其他位置。

新屏核实后，定位器只为已批准的发布方和完整标题添加所需查找键。资源与版本可各自指定或省略。查找表之外的卡片仍逐张校验并核对重号。通用 locate 先读完卡再读目标，保持惰性输入。卡流截止前没读完就停止，不报未中。后续核卡仍重新观察整屏。

以下仅测匿名回调到工作单核销。使用 [review_probe](../../tests/m1/review_probe.py) 同一个文件，在候选与独立基线目录分别执行。PROBE 指向候选脚本绝对路径。测试用整数编号生成占位符，不能输入业务内容。整批用时含模拟回调、卡片核验、审批配对、票据与对账，不含生成、计算摘要或内存追踪。

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_requested_index test_transfer_groups test_review_probe
PROBE="$PWD/tests/m1/review_probe.py"
PYTHONHASHSEED=0 PYTHONPATH=src:tests/m1 python3 -B -S "$PROBE" --repeat 5 --warmup 1 --trace 1
```

两版按基线、候选、候选、基线的顺序各跑两轮，解释器为 Python 3.11.1。每个情境的输入、动作、去除耗时后的逐项结果摘要和全部计数相等。漏一条观察或颠倒位置都不能仅凭回执总数通过。用时取各版十次中位毫秒。内存峰值另跑，不与计时混合。基线为[草稿 #14](https://github.com/Kaizhongmu/trading-system/pull/14) 的 d569cfa。

| 情境及附加参数 | 卡片访问 | 待登记回执 | 基线毫秒 | 本版毫秒 |
|---|---:|---:|---:|---:|
| 默认，7 个来源各 3 次查询，每屏 48 张 | 6048 | 84 | 103.55 | 85.26 |
| 重复卡 `--case repeat` | 6048 | 84 | 99.69 | 87.65 |
| 新屏混版 `--case fresh` | 5040 | 63 | 86.30 | 74.47 |
| 复查混版 `--case conflict` | 4032 | 21 | 77.56 | 64.60 |
| 联审 21 屏只交一组查询 `--joint` | 1248 | 4 | 20.67 | 14.70 |
| 大屏 `--cards 128` | 16128 | 84 | 189.43 | 152.78 |
| 小屏 `--sources 1 --queries 1 --cards 8` | 48 | 4 | 2.87 | 2.64 |

默认每包核原屏、新屏和四次复查。无漏卡、新增错配或重复回执。新屏混版的 21 项歧义、复查混版的 21 项失配和 42 项随后停读均保留。不同情境的工作量不能互作基准。未测实机查询、全文加载、网络、新闻覆盖或翻译提速。对照有偏差先停新路径，在隔离副本恢复 d569cfa，再用同一输入追查。
