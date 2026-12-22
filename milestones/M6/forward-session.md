# LIVE-01 实际来源与逐日对账

写入者须在锁内保证记录不早于观测。日线取冻结或对账完成钟，盘中取核算时点，夜间取当次官方截止。重读封签重新从原观察推导边界。冻结须在开盘前、夜间须在该截止分钟结束前写入，晚同步保留审计但不得声明准时。接续时使用[本机只读对账](shadow-report.md)核对合计。

[优先级和窗口](../../AGENTS.md)适用于全部角色。运行只在本人 Mac 受控目录。仓内不含实际研究范围、评分、行情、新闻、令牌明细、日志或验收样本。操作前核对来源授权、周额度、使用条件和交易日，检查目录所有者与磁盘空间。这里没有计时任务、账户接入、订阅开通、订单或信号发布。

## 输入与启动

[研究台](desk.md)的原始计划、逐次刷新与受控研究范围沿用原件摘要校验。通过 [日线](../M1/feed.md) 和 [长窗](../M1/daily-history.md) 获取不同回执。二者只核已收盘原价。不能以批量下载时点倒填预测可知时刻。未获许可和时效双重核验的分钟输入不得替代。官方[美股数据发布说明](https://getmarkethistory.com/docs/guides/historical-stock-market-data/)为次日约 12:00 UTC，非到达保证。收盘时须再看最新实收日，不能为了出卡认作当日已到。

新闻由 [Skill1](../../.agents/skills/skill1-intake/SKILL.md) 与 [Web Search](../../.agents/skills/web-search/SKILL.md) 独立采集，在 [双路登记](../M1/news-routes.md) 汇总。按真实时钟分别统计，不能把两路耗时相加当墙钟，或用错峰批次宣称并行提速。标题、正文片段、全文、可核首发、迟到、仅见更新、需要订阅、零返回各自记录。实物指纹覆盖两路清单、查阅回执、失败明细、覆盖统计和汇总，避免靠总数反推来源。

使用 [live_book](../../src/trading_system/live_book.py) 在独立的本机 0700 目录通过 create 一次建账。把返回的 count 与 head 单独保管。每步输入最近的外部锚，写后另存新锚，读和接续须从头核每一项、链头、计数、顺序、前件和时钟。老件不改，失去最新锚、顺序或封存见证要先复核，不能清空重来。不同信任域的备份仍须另验。下列是程序入口示意，参数须取真实本机原件。不得填测试数据运行。

```python
from trading_system import live_book, forward_session

# 已有的主账 book、单独见证目录 seals 与上一步的待核摘要 anchor
receipt = forward_session.capture_controls(
    book, seals, anchor=anchor, path=approved_plan, pin=plan_digest,
    target=next_session, calendar_available_at=verified_calendar_time)
record = forward_session.verified_seal(seals, confirmation=receipt, book=book)
anchor = receipt["anchor"]  # 接续前另存实际回执与摘要
```

## 计数

1. [前瞻入口](../../src/trading_system/forward_session.py)先核固定范围与原目录，目录过期不清停牌。只从本机时钟取当下。按 [日控制](daily-capture.md)分别登记前收到开盘、前收到收盘。无前收时仅留零点预案。前收有证后、开盘前可另立一项有锚版本。相同标的同日已有锚不覆写。落盘同步完成不能晚于窗口，跨线、缺见证一律不给证据资格。
2. 盘中 reconcile_slots 按官方交易日历及已经结束的格末核[原始日志](../../src/trading_system/shadow_journal.py)，逐股列未观察、停报、异常以及实际计数。没有格的时间不分摊。夜间必要输入缺失时在真实截止分钟调用 night_gap，记录具体缺口、来源指纹和 NO_PREDICTION。错过不能倒填。它不能签发先验卡。
3. 成熟后 reconcile_controls 从实际预登记和原回执重演，单列已结算日键、复核不符、未成熟。仅原价、无停牌史或缺独立 σ 等条件的诊断没有体系统计权。重复观测不增加日数，结算修订保留旧档、另开缺陷。不得拿基准误差充当候选 ACI 数据。
4. [前瞻连续日](live-streak.md) 分别核实单基准成熟、不同配对、分目标共同样本和全体交集。仅已验登记及真实审核记录可计天，缺交易日重置，休市日跳过。满足十日只是时长条件，不构成晋级。当前没有从本机观测日志自动升级为正式预测的入口。

## 模型计量

仅 Agent 1、2、3 和 Learning Agent 的夜间或周期任务可用订阅判断。计算路径不接模型。使用[按次台账](../../src/trading_system/subscription_log.py)在执行前 register，写入角色、周期、单次唯一工作摘要、事前 token 估计和周剩余百分比。剩余不高于 5% 或缺额度证明时不发起业务判断。重试单列新工作摘要。无权限或估算先停止该调用，不影响不依赖它的确定性核验。工具本身不发模型请求。

finish 只收归属单次调用的计数。总数为输入加输出，缓存和推理子项不重复加。[官方 JSON 事件说明](https://learn.chatgpt.com/docs/non-interactive-mode)展示的是回合汇总，不能拆算成每次模型用量。没有逐次回执则明确 missing_reason。既有批次连调用次数也无法分辨时走 report_gap，总数及超额判断待核。搜索请求次数、周额度和 token 不可换算。实测严格大于两倍时保留原读数，须 explain 记录原因和证据摘要。公开台账只写脱敏原因，audit_usage 的 needs_ledger_reason 未清前不报计量完成。不得记录 prompt、正文、密钥或账户内容。

## 恢复与交接

预测和事件主账永久保留。backup_scope 标记最近 30 个纽约自然日内的每日快照保留范围，每份快照需含可恢复的完整链。它不删主件、不复制原件、不验证介质。只有 [双份恢复校验](../../src/trading_system/recovery.py) 具备实际独立加密副本、恢复回执和受控摘要时方可解除缺口。磁盘上两个文件夹不等同于独立备份。交接按[缺陷台账](../../docs/defects.md)绑定受验提交。代码回退走 revert PR，运行停发，原始主账和时钟不得随代码回退。

定向测试在项目验证环境运行 `python3 -B -m unittest discover -s tests/m6`，并复跑 M1 的来源与双路、M2 时钟、M3 时段标准化、M4/M5 展示回归。每次改动要核两份常驻指令、全部角色、计量拒绝路径和实际长期副本状态。仓库恢复演练不能替代本机主账恢复。
