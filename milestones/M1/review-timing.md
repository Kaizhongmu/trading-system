# Skill1 · 读屏到派单的耗时与缺口

接[多屏分拣](headlines.md)与[工作单](operator.md#如何分析慢点)。本机诊断只复用原始单调时钟。不会读取应用、排队、消费许可或写入业务消息。

## 操作顺序

1. 新闻岗用同一 `HeadlineReview` 按批准范围查原屏。两次操作之间或收尾后取 `profile = packet.timing()`。前台操作、选择和独立审批回调内部不要调用。并发或重入会被拒绝。途中 collecting 不是最终验收。返回的是独立副本，重复读取不会刷新时钟或截止。
2. 先看 status 和 foreground_halted。没有工作单也能排查。INVALID_CLOCK 时停本批，保留已完整测到的段。未完成阶段的时长可能为 null。审批不符、取消、超时与错窗按原流程处理。统计里的曾核准或绑定计数不能恢复失效工作单、替代申请、证明已读取或重新派单。
3. 总控按下表核 counts，再看 stages。只有真正进入过的阶段才有行。缺计数用 null，实见零保留。原屏只拿到已输入的搜索框，无法测首次键入或更早的加载时间。
4. 交出工作单后，票后状态按原先的 `batch.checkpoint()` 操作核销。该操作会清理超时项。只想看已经结束的票据耗时可按[工作单方法](operator.md#如何分析慢点)读队列快照。逐请求检查未派、到期、无授权、备用及待登记。共享读取按 read_groups 核一次，重试次数另计。不要以票前的 bound 代替待登记数。

| counts 中的位置或组 | 解释 |
|---|---|
| planned_screens、attempted_screens、complete_screens | 获准屏、进入正确步骤的屏、完整扫完的屏。前置视图无效可能已尝试而未观察 |
| cards_fetched、grouped_positions、conflict_positions | 已从原屏流取出的位置含范围外、重复或随后失败的行。后两项只计核完分组的范围内位置。未完成时无可交组 |
| review_groups、transferable_groups | 收尾形成的待核组、其中符合一次性交接的组。只做 finish 时不核交接资格 |
| selected_groups、approved_groups | 经核的选择组数和与独立许可相符的组数。空表为零，取消或未通过不当作有效表 |
| new_requests、new_cards | 进入重查的请求数、新屏实际取出的位置数。原卡不代替新屏 |
| bound、missing、ambiguous、held | 同次检查内的新绑定、本屏未中、歧义和其他保留项。齐备时四者合计应为 new_requests。即使核过绑定，后续失钟仍无工作单 |

## 怎样找慢点

每段报 entered、measured、unmeasured、interrupted 与 sum_seconds。进入数等于已测加缺测数。中断另计，有可靠终点的中断保留耗时。未测段不参加比较。largest_measured 列出正累计用时最高的全部并列阶段。先排除缺测和只处理了部分请求的情况，再比较**同一工作量**的两次路径。

| 阶段 | 包含的操作 |
|---|---|
| search_view、scroll_view | 已见搜索框或连续滚动前置面后，请求结果视图并核实其身份 |
| search_cards、scroll_cards | 逐张读取可见卡、校验与建立索引。没有提前停读 |
| grouping | 核不可变版本及分组。一次性交接同时核可交组 |
| select、approve | 选择回调、独立许可回调的占用时间，含回调内等待。表格逐项比对不在该时间内 |
| new_search | 另核搜索框的回调与返回身份检查。不能由此推断真实提交次数或单独的网络耗时 |
| new_scan、binding | 新屏定位、随后绑定与核实。取自 discovery 原有两段，binding 即使不必调用外部核准表也含本地检查 |

不得重复加 discovery 的 scan_seconds、binding_seconds 和包含前面步骤的 prior_elapsed_seconds。阶段之间有间隔，错误清理、检查和其他等待也可能未计。累计值、各段中位数和票据合计都不能替代整批实际起止。这里的相对秒与计数只在本机核对。无标题、查询词、标识、位置、绝对时刻、私有异常文本或新持久化记录。

## 复验与恢复

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_review_timing test_handoff_timing test_headline_handoff test_headlines test_search_timing
PYTHONPATH=src:tests/m1 python3 -B -S tests/m1/clock_probe.py
```

对照[草稿 #15](https://github.com/Kaizhongmu/trading-system/pull/15) 的 27b01d7 和本版时，使用候选的同一 [clock_probe](../../tests/m1/clock_probe.py) 绝对路径，分别在两份独立目录运行。首项复查 75 个原样点，加载后重试 85 个原样点。各含一次正常路径，并在各样点单独注入回拨、非数、时钟异常、单源到期和整批到期，共 802 例。比对动作、取时顺序、工作单终态和原有时长的完整摘要。

开发中曾等工作单返回才记新屏，在绑定时回拨会丢掉已知的 4 秒，误把 3 秒的搜索列为最慢。现在新屏结束即记，失钟仅把未结束段标为缺测。控制例还测试绑定已用 5 秒、随后建队或核销失钟，此时两段各保留一次，不交工作单。上述秒数只用于控制例。

32de0ad 复验发现交接遇到异常中断后仍标注前台可用。现分别在选择、许可、重搜、新屏、末卡、绑定中断，检查停前台、保留原异常、未测段和原取时次数。INTERRUPTED 必须先停用该前台。输入核验抛出的 ValueError 记 REJECTED，不能从已关闭的包再次交接。原有正常取消与不匹配仍按原结果处理。

恢复时停用新诊断，在隔离副本回到 27b01d7，不恢复旧票或过期许可。未测实际前台和七刊覆盖。
