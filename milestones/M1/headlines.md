# Skill1 · 先筛可见卡片

旧工作单已有确切标题时，直接走[核卡与阅读](operator.md)。方向研究刚开始、还不知道文章标题时，用本页先整理要核的线索。保留 [Q05–07 的读取边界](../../docs/review/06-Skill1读报源码学习.md)。本步骤不操作界面、不读正文、不判趋势或事件方向。

## 一人控前台，逐屏交核查

1. 总控按本批许可预先定好发布方、确切查询、用途、证据范围、窗口、标签及屏数。原起点在首次操作前记录。每个 [ScreenPlan](../../src/trading_system/headlines.py) 包含唯一 origin、固定渠道 apple_news、publisher、query、state_ref、window_ref、tab_ref。state_ref 绑定用途、信息截止和证据要求。每屏有独立行，须与获准表逐项相符。只交一个窗签下的连续工作。无关任务分开，时限仍查原始台账。
2. 每一屏按计划从零编号。获准操作者核实输入焦点与实际回显。连续下滚只可从刚核实的同范围结果面出发，先重看滚动前视图，再看滚动后完整视图，不能拿旧视图冒充当前状态。每个新结果面需独立识别，标识不得重号。观察器返回一对值，第一项为当前结果 AXView，第二项为完整元数据卡流，每行仅有 publisher、title、target_ref 和可选 version_ref。保留原卡序，不先过滤其他出版者。
3. 逐卡检查原时钟。所有屏走完、最后一张也核过、全部来源仍在原时限内，才一次性交出位置。核查岗可独立核给不可变版本，四项须完全一致。默认无核定版本。不同刊、查询、用途、标题、目标或版本均分开。同屏重复项合并核查，跨屏只合并已核不可变版本。相同目标和版本却异刊或异题，连同之前位置全部隔离。无版也查冲突。范围外卡片可暴露冲突，不得成为候选。
4. 交接只看原位置与原因。groups 每组保留所有出现的零基屏号和卡号，conflicts 中的位置另行核证。review 只表示完成分拣。核查岗从原件核对发布方、目标、标题、版本、时间及用途，另立阅读清单和独立许可。再按[原流程](operator.md#首扫直接交给工作单)核新屏。原位置只用于追溯，不能作开卡定位或凭据。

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

在 cf1fed2 没有确切标题时，直接建阅读目标会被 TARGET_ID 拒绝。此检查保留。新入口用 5 屏匿名元数据逐屏遍历各一次，34 个位置中 4 个超出来源范围，30 个获准位置中 9 个冲突，余下 21 个位置交核查。核定不可变版本数为 0、1、3 的三种情况分别形成 17、16、14 组。按独立逐项比对程序核对原位置和全部冲突，再验 686 种排列和授权组合。三组用的是同一批位置。未测实机时延、检索覆盖或正文读取量。恢复点为[草稿 #10](https://github.com/Kaizhongmu/trading-system/pull/10) 的 cf1fed2，停用本入口时继续走确切目标工作单。
