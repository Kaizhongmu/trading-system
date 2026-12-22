# Skill1 · 一次搜索有多个申请人

不同岗位有时需要观察同一个结果面。总控先查是否获准共用同一次观察。每个申请人仍有自己的申请和范围。没有同次许可时，继续按[逐屏计划](headlines.md)操作。本流程只处理本机分拣，不控制前台或读取正文。

## 冻结前核准

由受控申请表和独立许可表分别提供按原序排列的 [ScreenRequest](../../src/trading_system/screen_plan.py)。表必须严格逐项一致。即使合并后只排一步，也要核对其中每个申请。拒绝把同一表对象直接用作许可。仅靠对象或字段比较不能证明外部授权独立，操作人须核两份表的真实出处。

- plan 为原 ScreenPlan，origin 在本批唯一。每项的 batch_ref 必须匹配本批。一包只用一个窗口与标签。state_ref 严格绑定用途、截止和证据要求。不同用途申请不得靠重复填一份编号取得同次许可。
- search 可以带 shared_ref。只有相邻申请明确指向同一次搜索，发布方、渠道、检索词、用途、窗口和标签一致时才能共用。未指定 shared_ref 的申请总是各自占一步。同一个标识不可跨段复用，不能用作实见屏号。仅同词、同刊或同一篇文章均不够。
- scroll 要求 after 指向紧邻的上一物理屏中的一位申请人，并保持原范围。rescan 另取新搜索框。两种动作都占独立一步，不给 shared_ref。每一步核实际动作、前置视图和新的完整结果面。滚屏、重查和重试各有原意，禁止互换。
- 三项声明都要有实据。draft 表示尚未冻结，untouched 表示本次申请尚无操作或结果，no_retries 表示未夹入执行或重试。retries 仍是受控工作单的原许可预算。本入口不处理重试，不刷新整批或各刊时限。资格不清就停下核对，禁止根据已出现的结果重新编排许可。

## 单一前台与局部返回

总控在同一受控进程内运行。以下示意不提供实际取数回调。时间取自同一次操作的原始台账，approved_requests 来自独立核准方。

```python
packet = HeadlineReview.from_requests(
    requests, approved=approved_requests, batch_ref=batch_ref,
    draft=is_draft, untouched=untouched, no_retries=no_retries,
    source_started=source_started, batch_started=batch_started,
    source_seconds=source_seconds, batch_seconds=batch_seconds, retries=retries,
)
steps = packet.request_groups()
```

1. 总控独占 packet 及 steps。steps 按物理顺序列原申请的零基位置。仅按该顺序和对应的授权动作使用 [scan](headlines.md#单进程用法)，每个位置组只操作一屏。禁止提前滤卡、按申请人数反复读取同一屏或跨组借用旧屏。中断和超过时限时按原屏规则停止，不重开申请。
2. 全部原屏按顺序处理后，只在同一包调用一次 finish 或 [handoff](headlines.md#核查后直接交给工作单)。未收尾查位置会拒绝。交接仍须独立核准、新查询和绑定。实见物理位置组不拆分，核准、阅读和回执不能复制给别的岗位。各方只取原本允许的分拣信息。
3. 总控根据受控表逐个核接收岗位与原序号 i，使用 `packet.positions_for(i)`，仅交该屏内零基卡号分组与冲突卡号。跨屏同一组只保留本屏片段。不交全包、其他申请人、标题、位置映射或凭据。正常分拣和成功移交的局部状态均为 review，不显示后续读取资格。未全扫、取消、未绑定、故障或超时只交对应状态和空位置。末屏新增矛盾会同时撤下各自此前命中。
4. 总控依[被动计时](review-timing.md)分报申请数、实际完成屏、卡片访问、原始组与冲突位置。各接收岗位返回的局部位置可能重复，不能合计为新闻、独立证据或覆盖率。任何后续正式引用仍须独立登记。

## 对照与恢复

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_screen_plan test_screen_results test_shared_probe
PYTHONPATH=src python3 -B -S tests/m1/shared_probe.py
```

[匿名对照](../../tests/m1/shared_probe.py)的基准是总控已逐行确认的同一份手排物理计划。比较每次观察、全部时钟样点、位置顺序、冲突及失败终态。

| 范围 | 申请 | 计划观察 | 实见卡片访问 | 申请人收到的无冲突位置 |
|---|---:|---:|---:|---:|
| 七个来源各三次检索，无重叠 | 21 | 21 | 1008 | 1008 |
| 同一计划，每次检索两份同次申请 | 42 | 21 | 1008 | 2016 |
| 含滚动、重查及末屏异刊冲突 | 10 | 6 | 37 | 39 |

前两行各有 3161 次原取时，与人工计划一致。混合例中 4 次搜索、1 次滚动、1 次重查。24 个可分拣位置组成 14 个组，9 个冲突，4 个范围外。末屏取时回拨、单源到期或整批到期时，全部 10 份申请均未释放位置。首次分拣有两份申请时只生成一个核准组和一张待登记回执的独立示例见[交接测试](../../tests/m1/test_screen_results.py)。

这些数字不估计真实重叠率或前台耗时。恢复点为[草稿 #16](https://github.com/Kaizhongmu/trading-system/pull/16) 的 845a219。停用新入口后恢复独立人工核准的物理计划，不复用开始过的动作或时钟，不重发已完成的阅读。
