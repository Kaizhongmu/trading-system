# LIVE-01 前瞻影子连续日

**实发与审核的时序。** 影子审核件按 as_of ≤ reviewed_at ≤ generated_at ≤ ingested_at ≤ available_at ≤ effective_from ≤ 核算截止核对。未解析的父批及依赖均拒绝。实发号不能跨目标对应不同内容。隔夜和整日的昨日波动率对照与零收益对照均要求均值为零，盘中零预测也同样。失败项单独停计，系统日只取全部必要项的交集。对照明细和[只读报告](shadow-report.md)分开保存。

[核算器](../../src/trading_system/live_streak.py)按 [LIVE-01](../../DECISIONS.md) 读取已独立核验的预登记和影子日志。它只计算天数、缺口和原影子警报，无写入、签字、发布或晋级入口。核算结果不能替代[变更审查](../../src/trading_system/change_review.py)。真实采集另外记账。原始日线诊断、回放、纯安全模式、控制运行不产生完整日。

## 空账初始化

对象、版本、名单、渠道资格、独立复核角色和时间取自本机实际登记。登记函数仅准备数据。登记须在首日开盘和所有实发之前追加到受控账本。独立核验者确认完整对象集合、注册时点和原件后提供 registry_pin(plans) 对应的摘要。禁止从待核数据自行生成信任清单。

```python
from trading_system.live_streak import registration, summarize

plan = registration(object_id=registered_id, part="PART1", target="overnight",
                    candidate_version=registered_model, instrument_ids=approved_instruments,
                    baseline_versions=approved_versions, first_day=first_session,
                    locked_at=locked_at, registration_ref=registration_ref,
                    reviewer=reviewer_id, producer=producer_id)
plans = {plan["object_id"]: plan}  # 多对象时合入本次前瞻登记的全部对象
report = summarize(plans=plans, records={}, first_day=first_session,
                   through=last_day, as_of=read_at, calendar_available_at=calendar_at,
                   verified_pins=independently_verified_pins)
```

所有对象共用首个开市日。PART1 分 overnight 和 close_to_close 两个目标，基准版本分别按 zero_return、previous_volatility、market_beta 提供。PART2 的 return_6min_bps 使用 zero_prediction、market_beta、ofi_only。object_kind 默认 MODEL，aggregation 默认 mean，也可预登记 sum。证券顺序固定。登记后更换对象集、版本、目标或名单须重核，不能拼接为同一连续期。

through 可到 as_of 当天美东日期，不得传未来时钟。已登记次日开始且今天尚未到首日时，through 传今天，返回 NOT_STARTED。正在交易的日期仅列 pending。休市日跳过。到收盘仍缺完整已核证据的交易日记为缺口。每个对象按 benchmarks 分列 matured 和 paired，common 为该对象三对照同日交集。单个对象的共同日期和连续长度只读 objects[id].common。只有完整登记集合的独立核验摘要命中、且同时覆盖 PART1 的 overnight、close_to_close 和 PART2 的 return_6min_bps 时，system.status 才为 COMPLETE，system 取全部登记对象的日期交集，包含同一目标的其他登记对象。COMPLETE 仅描述登记覆盖，未宣告通过考核。未核验时为 UNVERIFIED_REGISTRY，已核但缺目标时为 INCOMPLETE_REGISTRY，均不记系统天数，缺少的目标列在 system.missing_targets。total、current、longest 分别为累计、截至末个应结算交易日的连续长度和最长连续长度。missing 和 reasons 按日列缺。未核验登记或合法空账只报零。未登记对象、重复或未来日期的记录拒绝整批。

## 有实发证据时

records 按 object_id 映射至已收盘日列表。规范摘要 H 为 digest(canonical(x))。verified_pins 只接受外部从已核日志取得的冻结摘要和链锚。外部须先用 [Journal.verify](../../src/trading_system/shadow_journal.py) 核整链及封存点，核独立授权、不可回写时间、同口径复权、来源完整性、真实 OFI、停复牌、排除项、故障与恢复、非回放、真实发件与安全模式原件。摘要比对本身无法证明签署人或市场真实性。组件不读数据库，不把原日志自带的零天统计转为核算证据。

- 每日项包含 session_date、plan_digest = H(对应登记)、mode = prospective、input_snapshot_ref、sample_set_ref、samples、safe_mode、journal。日线按登记顺序逐票，end 取目标交易日实际开盘或收盘。盘中按 slot_schedule 的两分钟格末再按登记票序，最后一格须能覆盖完整六分钟。日期和时刻均用官方日历返回的字符串。sample_set_ref = H([target, 全部有序的 [instrument_id, end]])。input_snapshot_ref = H([session_date, 全部有序 input_ref])。
- 每个样本包含 instrument_id、end、input_ref、outcome_ref、actual_bps、matured_at、price_basis = adjusted、adjustment_version、candidate 和 controls。controls 按三项名称提供，缺测填 null。每个有效预测项给出 version、mean_bps、sigma_bps、issued_at、available_at、issue_ref 和 ofi_mode。日线模式填 null。盘中 OFI 对照仅接受 TRUE_OFI。每笔外部实发摘要为 H([plan_digest, session_date, sample_set_ref, instrument_id, end, input_ref, 名称, 预测项])，候选名称为 candidate。逐笔核时，盘中格末后十秒含等时。逐项重算高斯对数分并按预登记方式聚合，不接受自报总分。
- 同一对象在整个登记期内逐日绑定 issue_ref 与日期、证券、格末及发件腿。候选和三基准不能复用同一笔发件。outcome_ref 绑定证券、格末、目标、复权版本、实际收益和成熟时刻。跨对象可以共用完全相同的结局。按对象编号、对象内按交易日核算，已绑定的引用发生冲突时，冲突日整日记 INVALID_DAY_EVIDENCE，保留此前已核记录。
- safe_mode 使用 [shadow.assess](../../src/trading_system/shadow.py) 的 NO_PREDICTION 回执，含 input_snapshot_ref 和唯一 receipt_ref。外部另核 H([plan_digest, session_date, safe_mode])。缺候选或安全证据时，已核基准成熟与候选配对分开。缺某基准时，其他合格配对仍可单列。只有全部三项交集才记共同日。
- journal 提供 sequence、previous、envelope、payload。用原 journal 规则复算序号和前链绑定的摘要，必须命中独立锚。communicate.review 的 research 回执须来自登记复核者，发给 coordinator，影子、非回填、READY 且已接受。当前没有依赖解析凭据，信封 depends_on 必须为空列表。versions 的 rules、parameter 均为 LIVE-01，model 为候选版。input_refs 与信封 input_snapshot_refs 均为 [registration_ref, plan_digest, input_snapshot_ref, sample_set_ref]。released_ref 和 evidence_refs 必须指向去掉 journal 后的整日项摘要。结局须先成熟，复核与可用时间均不得晚于核算截止。
- 由已验事实派生当前核算窗的 assess 输入，重核各对照、配对与安全约束。派生摘要只用于内部一致性检查。原评估的累计天数与十日统计仍可用于警报，本模块另按应有交易日序列计算连续长度。警报不代表已完成或通过变更审查。

按[契约环境](../../tests/contracts/README.md)运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m6 -p test_live_streak.py`。[匿名测试](../../tests/m6/test_live_streak.py)用临时 Journal 演算完整日、节假日、半日、完整登记与目标交集、缺口、迟到、回填、跨腿跨日复用、结局共享及依赖边界。没有真实发件与复核锚的现场仍为零天。
