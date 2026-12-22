# Skill1 同一批中的多刊、多词查询

## 什么情况使用

在计划冻结前先判断[各刊是否本来就独立](publisher-review.md)。联合核准与逐刊核准是两条互斥路径，不能用一份已开始的计划切换。

总控收到一个本来就共同核查的计划，可能来自[同屏申请](shared-screen.md)。只有一个范围时原 [packet.handoff](headlines.md) 仍可用。多刊、多词或不同用途的目标同时获准，事前选 `packet.sequence` 替代 handoff 或 finish。一次计划只能收尾一次。旧入口拒绝混选，不能用已经封存的结果重开。这里没有实机、联网、自动派工、登记或投递。

仅单个原始物理搜索屏且能证明持续停留时，可以按[原位复核](held-screen.md)用 inspect_here 代替下文第三步。多屏或多词不改顺序。

## 前台与收尾

1. 同一进程创建 HeadlineReview。每刊填首次操作之前的真实原起点。窗口、标签、用途、截止、权限和屏幕原序核准后保留副本。逐屏完成原分拣。读者和核准岗独立提供原位置组与精确 Target，两个回调必须不同。核查仍以[原件和许可](operator.md)为准。
2. 总控调用 `info, series = packet.sequence(verified=proofs, select=choose, approve=review)`。两张表顺序均按整组首次出现，跨屏同组保留所有出处。只有 sequenced 才继续。info 的 scopes 只含所选组从零起算的全单位置。连续且同刊、同词、同用途的请求同查一段。中途换过范围即分开，即便中间一段没有选中。初选卡号和冲突不从这里交给各岗。
3. 逐段调用 `series.inspect(positions, search=focus, observe=screen, bindings=verify)`，每次只取 scopes 的下一项。手动核当前搜索焦点，核本次新屏标识，完整观察后由独立岗用全单位置核最终新屏绑定。不能借上一段的焦点、卡片、绑定和回执。可交[已核原字段](ax-cards.md)。同一稿件在不同范围下保留各自的读权和证据。
4. inspected 才可在此段按[工作单](operator.md)执行 series.take(ax=True)、ready、advance 或 fail。确认允许时可给 inspect 加 reuse_first=True。只有 offered 成立才可能免首票输入，仍须现场重新看当前屏和每一行。换屏后发票前调用 series.discard_first()。后续相邻复查仍需前票读成。重试不能沿用首票优惠。所有票、重试与在途动作终结后再查下一段。
5. series.progress() 仅保留逐段匿名诊断与票后耗时，不能据此当作可登记。每段的 prior_elapsed_seconds 是此前累计，不相加。收尾用 `report, batch = series.finish()`。只有 complete 且拿到唯一整单，才查 batch.checkpoint() 的每个终态、原件及登记许可。各申请人只收 packet.positions_for(i) 的本身卡号和冲突。核准范围内可再按[逐件整理](editorial.md)验原件。缺失、歧义、未绑都保留，不算已读。

## 阻断与恢复

- 每段新搜索到独立绑定完成前一直查整包最早截止。按时入列后仅本段票使用本刊原截止，且不超过整批截止。同刊跨词共一次重试，不能新建工作单恢复额度。联合核查时钟过期、坏钟、中断、前台失核、重复回执或取消都不交前缀。已交身份在截止瞬间仍核，不能再启动卡流。要放弃时用 series.cancel()，再收匿名诊断。保留缺口，核准前不得另派。
- 每张新屏、普通核卡、首项和相邻复查均核所有实见行。已选目标的其他版本、无版、异题或异刊会冻结关联读权。即使早先完成，DOCUMENT_CONFLICT 也隔离原回执，原号仍占用。对应申请人的各个原位置改为冲突。未受影响项按自己的证据核查，不能由同一目标的另一查询补洞。
- 发现问题先停止相关派发，登记版本、终态、缺口和原受控引用。隔离恢复点为 [#21](https://github.com/Kaizhongmu/trading-system/pull/21) 的 93a7452，只复现单范围和原故障。不要在旧版继续工作。正式变更另走审批。

## 闭账中断复验

首验 4fd2ebf 在闭账读钟时中断后还能继续换刊或重做收尾。现从检查点到原位置投影都在同一保护范围内。中断先停前台并原样抛回异常，再收尾只返 INTERRUPTED 匿名诊断，不再取时。普通提前调用返回的 SEQUENCE_UNFINISHED 仍可在原单接续。核坏钟则 INVALID_CLOCK。分别复验提早调用、三种中断信号和投影中断。

## 离线验收

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_review_sequence test_sequence_queue test_sequence_probe test_headline_handoff test_screen_results
PYTHONPATH=src python3 -B -S tests/m1/sequence_probe.py
```

七个匿名来源各三个查询，每段两件。两路对照的完整观察均为 84 次，逐行 168 次，独立详情与待登记回执各 42 次。初选和分段重搜各 21 次。明确免首项重复输入后，票上额外查询从 21 次减到 0 次，保留全部首项和相邻复查。旧单域入口只验证 MIXED_SCOPE，不拿它当性能对照。

共十八对原卡和原字段对照。末段新屏、首项、相邻复查的十二种末行争议均撤回首件，仅留 41 件。末件回执重号时没有出单。跨三词三次短暂加载只重试一次。另验初选授权独立副本、未选中间段、原申请回投、原起点、回调重入与失钟。未计实机操作、人手核绑定和审批用时，也未验证七刊真实覆盖、每源五分钟内能完成的数量或订阅节省。
