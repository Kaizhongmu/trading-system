# M3 · RUN-01 盘中因子离线复算

RUN-01.6 还要在 factor_review 交 prior_envelope 和 prior_route，分别为核准的先验卡原信封与实际两端角色数组。按 canonical(prior) 的原字节及 local: 摘要核验。gate_evidence 另含质量引用、复核引用和 H([prior_route, prior_envelope])，独立核准方负责实际身份与交接链。不能用截止钟替代生成或可用时刻。逐格签发前核有效期，等于到期也停。日内全程用的先验取本日收盘为失效点。半日市按同长度取样，不足时只记缺口。

[Replay](../../src/trading_system/realtime.py) 在原有停报回放上增加显式的 [R02 核验](../../src/trading_system/factor_delivery.py)。消息始终为 NO_PREDICTION，published 始终为 false。只有通过核验的离线方法计算才在 diagnostic 中保留数值，禁止送到页面、消息、评分或有效日统计。旧版本不提供新参数时沿用旧收据和旧规则。RUN-01.1 缺少新证据时，二值项也不放行。

## 接口与证据

上游只经 communicate 读取已授权、已复核的原始版本。独立核验者负责核实原件、审核人、使用权、名单和同业、审核与到期时间、时钟、停复牌、样本与排除账、留出集以及上游原始变换。这里的摘要核对不能证明来源真实或代签审核。下文 H(x) 表示 digest(canonical(x))，分钟原件直接对 UTF-8 字节取摘要。

1. 构建 Replay 时增加 factor_review。原 verified_digest 的输入列表在 clock 后追加整份 factor_review。clock.sessions 交连续的官方日历快照，包含整段历史、评估期及目标日。按 [run-v2](../../config/parameters/run-v2.json) 的固定字节核参，只接受 RUN-01.1、两分钟格和六分钟目标。除原检查，要求目标日开盘前计划的最终截止版本。周末后的首市缺 v2 就停。
2. factor_review 的 decision 固定为 RUN-01.1/R02，method_ref 须等于 run_policy.decision_ref("R02")。按[已核覆盖配置](../../config/parameters/overlay-run01.json)锁定 T10 强度 0.8 和 T22 单尾水平 0.05。input_hash 为 H([prior, session, model, table, as_of, slot_minutes, threshold, clock])。training_end 为模型与评估用样本最后可用时间，须覆盖评估末日收盘且不晚于 fit_at。按 [训练切分](../../src/trading_system/training.py) 的预留时间，fit_at 严格早于开盘前 30 分钟。reviewed_at 不早于拟合及先验冻结且不得超过 as_of。
3. 同一份复核材料须提供 evaluation、family、t22 和 training_digest，后者为 H([model, evaluation, family, t22])。目标标识为 return_6min_bps。重跑 inspect_candidate 比对版本、成对检验、BY、真 OFI 对照、净收益及候选门槛。S31 模型训练窗固定为 252 日。检查训练声明、评估覆盖日数与独立摘要，训练日账本、隔离切分、实际重训和留出集使用记录仍由上游独立核验。评估的配对有效日和 R02 同长日历史分别计数。沿用原 gate_evidence，额外要求其中含先验 agent3_review_ref、评估 review_ref、training_digest、H(roster) 和 H(factor_review)。
4. roster 以 instrument_id 为键，含 market_index、sector_index 和剔除自身和两路指数、无重复的 peers。feeds 分 equity、market、sector，逐件固定 instrument_id、source_ref、venue_scope、currency 和 adjustment_version。history 按因子名、半小时桶内起始分钟偏移的十进制字符串索引至 H(历史点列表)。历史点格式见[日内标准化](seasonality.md)，另附 sources，三路各含 feed、end、available_at 及原始快照 sha256。同一时刻跨因子必须引用同一原件。历史原始标量及逐件摘要由独立复核者从原件校验后冻结，本入口不从历史分钟重构标量。
5. 调用 evaluate 时增加 delivery，追加在原 receipt 输入列表的 at 之后。delivery.history 按因子名给出当格偏移的历史点列表。delivery.minutes 为三路从开盘到当前格末的有序一分钟原件列表，每条含 raw 原文、sha256 和 frozen_at。features.market_snapshot_ref 为 H(delivery.minutes)，transform_audit_ref 为 H(delivery)。各因子的 reference_ref 和历史点 series_ref 均取 series_ref(instrument_id, factor_id, feeds)。连续项的 r02_decision_ref 与 decision 相同。所有上述引用与 order_flow_quality_ref 仍须独立获验并进入 approved_refs。
6. 重建三份 MinuteTape 并核对健康状态、raw_factors、隔夜与开盘后收益。初版仅支持 slot_bps、market_bps、sector_bps、spread_bps、ma10_distance、vwap_distance 和 candle_2m. 加原二分钟 flags 名。初版未接当格盘口，ofi_mode 只允许 MISSING。后续单独获准的因子见下文。只接受当格闭合且当格生效的因子。对比 raw 及 z 或 centered 的精确值，缺值不补。连续项按同长日、同位置 252 日缩尾、末 20 日 EWMA 和单谐波回归，二值只减 20 日加权比例。预测内核仍只做查表、乘加与截断。

先验、训练、审核或时钟不符会在构造阶段拒绝，调用者应保留缺口。逐格缺历史、相位不足、零尺度及当前缺值等分别返回 R02_MISSING_OR_WARMUP、R02_INSUFFICIENT_PHASES、R02_ZERO_SCALE 及 R02_MISSING_CURRENT。坏收据或矛盾快照统一停报，不回传受控内容。每格从头核对，未验实时吞吐。

按[契约环境](../../tests/contracts/README.md)运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m3`。[构造测试](../../tests/m3/test_factor_delivery.py)展示完整输入和反例，不能用作真实先验、训练评估、T22 参数选择、市场证据或独立验收。


## S18 与 S19 复验

旧回放先看申报健康状态，原件出错走单票快照错误分支，导致申报 READY 时指数缺分钟、整路缺失或超时未打开全局熔断。现在先核本格收据及获验的 market_snapshot_ref，再分别重建三路 MinuteTape，核到达、冻结、连续性及申报状态，全部交给同一 Guard 后才处理历史和内核。指数故障在所有证券上持续，单股故障限本股。停牌和尾格沿用原规则。纯历史缺口、未核槽中的分钟数据不据此打开行情熔断。健康摘要仍由独立上游提供。恢复时须沿用完整 Guard 快照。

复核根对象、检验族和逐项报告、名单、三源口径、健康快照、历史点与来源记录、分钟外层和投递包均核字段。测试包含重算收据后夹入标签、混入指数同业、修改模型窗或门槛，以及跨票复用和恢复 Guard。新增键须先明确版本与用途。

## 在复核件内另选闭合形态

以上为原路径，原系列摘要不变。`factor_review.feature_set` 为 `closed-candles/1` 时才额外接受 [闭合形态定义](../../src/trading_system/slot_candles.py)中的 `c2_`、`c6_`、`c12_` 字段。新键的序列引用追加该版本，原键继续用原引用。每次换版需重新复核开盘件，包含至少一个该版字段。几何标记减同位置加权比例，连续量及标记与位置的乘积沿用连续项规则。

`source_bar_end` 为开盘对齐、在连续有效分钟内已闭合的最后一根该周期柱末。形态与本格距离的交互使用两者的较晚时刻。`effective_from` 一律是本次决策格末，历史点同样按决策格取得对应偏移。未闭合或缺参考窗时不得使用上一日的柱或补零。见[接入流程](../../docs/runtime-approved-shadow.md)。

D262 的近距、远距、等距比较当前开盘与上一根收盘的绝对距离。只用之前五根的平均振幅，在十进制阈值上精确判定。实体标准分的十根预热不阻塞这三项。

## 本机动量尺度与复核

`feature_set` 为 `closed-bars/2` 的新复核件至少选择 `momentum_5m`、`momentum_15m`、`momentum_30m` 之一。可同时使用原六因子和已支持的闭合形态。形态保留原定义和序列引用，动量在各自的 `series_ref` 末项追加 `closed-bars/2`。开盘件和整体模型仍需重新冻结。没有这一复核件时不得添加动量。

按 D292，期限 n 取 5、15、30。冻结日卡方差桶按实际分钟均分为 w，经过 i 分钟的格末取 `sigma_day_bps * sqrt(fsum(w[i-n:i]) / fsum(w))`。该分配是沿用时钟模块的工程近似。分母只依赖盘前冻结的权重。起价为 n 分钟前的收盘，恰好积满 n 根时用首根开盘。复牌从连续有效段重新计数。零方差、分钟缺口、独立引用不足均不输出该格。原动量为分钟对数基点收益除以该尺度，历史序列按相同方法准入，随后执行 R02。

按 [slot_momentum.scales](../../src/trading_system/slot_momentum.py)，独立核准引用为 `H(["closed-bars/2", factor_id, H(prior), calendar_version, effective, end, scale])`，其中 effective 为正盘开盘，end 为本格末，均用 UTC `isoformat()`。每条引用必须由复核者从当日日卡和完整原件重算后加入独立 `approved_refs`。签发端检查引用，结算和读取时从同一日卡重建。本机无自动签件。

## 同格量比

D290 的 `volume_ratio` 仅接受有 `factor_review.volume_profile` 的已核模型。复核件至少有一个量比系数，配置严格为 `basis` 取 `same-slot-volume/1`，`days` 取交易所日历中同长度的前 20 日（升序），`slots` 以本日开盘起算的完整格号字符串为键。每格给出依日期排列的 20 个个股成交量，先按日历选日，再录入已核两分钟成交量。真实零量保留，缺项为 `null`。没有覆盖的格不提供量比。三路必须按批准口径对齐，不得把指数成交量并入个股。

历史独立侧按每个交易日自身之前的 20 日先计算该日量比，另备 `R02` 冻结面板。量比序列引用追加 `same-slot-volume/1`。连续历史的 252 个量比均需当时可用的分母，从原量重建时最前面再多备 20 个同长度交易日。严禁整列共用当日分母。独立核准端先核三路的来源原件与接收时点，再将 `H([basis, calendar_version, baseline])` 加入当格 `approved_refs`。`baseline` 按 [slot_volume.window](../../src/trading_system/slot_volume.py) 构造，绑定当日卡、个股来源、完整格号、格末 UTC、20 个日期与原量以及 R02 面板摘要。06 和 36 分钟的格可能有相同的半小时内偏移，不能共享此核准。

本格原量为最近两个已闭合分钟量之和。先求本格原量与历史简单均量之比，再做 R02 截尾和同位置标准化。缺原件、零分母、异格引用和无独立核准时不发。结算、历史页、当前页按原件重新核对，不从新版日卡改算。
重叠的量比面板与同格成交量按日期及完整格号比对。零成交只能对应零量比，正成交只能对应正量比。分母中已披露的成交量给出最小均量，超出对应上限的值拒收。该检查无法重建未披露的成交历史，原始 272 日仍需在独立渠道复算。

## RT18 开盘方案

事前单独核准的 `factor_review.opening_plan` 使用 `method=reviewed-opening-drift/1`。`starts` 完整列出因子及其首格序号（从零起），`first_factor_slot` 等于各项最大值且必须留下可用的完整预测格。按 `signal_plan.first_slot` 的当日开盘边界唯一确定，不可按效果或收件情况延长。预热期间按日卡的剩余方差份额分摊未实现漂移并执行半个六分钟标准差上限。因子贡献为空。到期后全量计算。

每格的独立读取方按 [slot_opening](../../src/trading_system/slot_opening.py) 中规定的字段和 UTC 时钟重算 `application.reference`，与历史序列引用一并交 `approved_refs`。所有原件含当格三路价格、历史面板、已到期因子均照常核验。未闭合因子只传 `MISSING` 与 `RT18_CLOCK_WARMUP`，时点为本格已读前缀末端。中断、迟到、无回执或已到期因子缺失不得使用此分支。`application` 随原预测在同一账本事务留存，收盘按每格实际采用的方法复算。
## D210 两分钟市场与板块残差

独立签件 `opening.json.residual_mapping` 绑定已核原件 `panel_ref`、`list_version`、原基准映射证据摘要 `evidence`、可知与核准时间 `known_at`、`reviewed_at`，以及 `market` 和 `sector`。两腿分别列明 `instrument_id`、`kind`、`price_basis` 和日线 `source_ref`，须能回查原映射为同一市场指数与板块指数（指数点位）。ETF 日线代理不得替代。映射须在周基线时点已知，原件独立核准在日卡交付后、特征复核截止前完成。

`factor_review.residual_profile` 的 `basis` 采用 `cohort-overnight-residual/1`。[slot_residual.binding](../../src/trading_system/slot_residual.py) 以交付的 M2 日卡、周基线全量摘要、两项系数及不确定性、同类与周签、名单和三路映射复建。沿用 R04 同类隔夜斜率，不允许用单独声明的参数。`history` 按日登记当日开盘前已有的日卡、基线、映射摘要及双 β。每个历史点另附 `residual`，列明当日暴露引用、中断位置和三路起止价及起价原件摘要。终价原件仍用 `sources`。独立方核对原件，程序逐点重算后再进入 R02。同一参考系列固定方法和三路来源，不将今日 β 回填历史。

首格和中断后刚满两分钟从本格开盘起算，其他格从两分钟前的收盘起算。三路取同一时段的对数收益，个股减去市场收益乘市场 β，再减板块收益乘板块 β。独立方将 `observation` 对应的 `reference` 纳入本格 `approved_refs`，覆盖方法、标的、日期、完整格号、起止价与原件、重置分界、日卡、基线和面板。签发前经原始分钟和收件库分别重算。成熟标签、当前与历史页按签发时点复核。独立市场 β 对照保留原自身时钟。可复现交付见 `tests/runtime/test_slot_residual.py`。

同一版若核准相邻两个偏移，`residual_profile.joins` 以较早偏移为键，`28` 的后项为下一半小时的 `0`。两端各自按日、UTC 原柱末时、个股、市场、板块顺序，核对 `[日期, 原柱末时, [[角色, 摘要, 浮点收盘价], …]]` 排序列表的 `observations` 摘要。收盘最后一根无下格，首个开盘价无上格。中断后重新从开盘价开始的窗口将其起点按 UTC 排序写入 `reopened` 并从交接中排除，两端都按同一版核。无需取得以后时格的交付件。某一端不符，拒绝正在办理的时格，既有预测和已成熟标签保留。

## D210 与 D289 的逐笔成交因子

`reviewed-tick-rule/1` 的 `flow_profile` 含 `method,factor_id,purpose,instrument_id,venue_scope,source_ref,permission,series_ref,training_ref`。方法、`signed_volume`、`M3_FACTOR`、获准标的、场所、来源及许可摘要均明确登记。`series_ref` 取 `H([method, factor_id, "trade", instrument_id, venue_scope, source_ref, feeds, 2])`。`training_ref` 取 `H([method, series_ref, training_digest])`。独立盘前原件另有同一批准，逐格使用同源面板。

每个历史点的 `flow` 含 `evidence, valid_from, review`，依次为完整成交材料、当次开盘或最近恢复分界和 `H([method, series_ref, valid_from, evidence])`。原件含 `minute_ref` 和实际 `transport_at`，程序按当时来源、逐笔时间、顺序、清单和方向重算。首格无锚点时 `value` 及 `flow` 均为空，后续半小时的同偏移仍采用其自己的历史。

逐格主因子回执包括 `schema,fixture,opening_pin,reviewer,day,symbol,slot,purpose,series_ref,review_ref,complete,verified_at,payload`，`payload` 为 `H({record,minute_ref})`。`record` 指进入收件库的原始记录。交付件 `delivery.flow` 含 `evidence,proof`，进入原件摘要和 M3 逐格回执。`order_flow_quality_ref` 与 `approved_refs` 同时引用 [逐笔观测](../../src/trading_system/slot_flow.py) 的 `reference`。原有独立盘口对照仍须专用核准。

## D204–206 与 D267–286 的弱信号和确认

`reviewed-reversals/1` 记录 `method, decision, weak_scale, periods, factors`。`decision` 为 S29，本地影子试用的倍率为 0.25。依照原规则先判布尔值，按 R02 同时段历史中心化，再乘信号方向和倍率。确认倍率为 1。严格分开既有连续研究信号和本分支的样本、序列标识与系数。

`c{2,6,12}_{weak,confirmed}_flag_{pattern}` 支持 hammer、inverted_hammer、dragonfly_doji、shooting_star、hanging_man、gravestone_doji、bullish_engulfing、bearish_engulfing、morning_star。D282 中间实体比例未定，黄昏星仍只在既有隔离研究中使用。交易日开盘锚定整根周期，停牌恢复后从下一个完整周期重算。单根形态需要之前 14 根，吞没需之前 14 根，启明星首根需有 ATR14。弱信号使用最近完整周期，确认需下一根收盘严格突破整个形态的高低范围且只在之后首个两分钟时格为真。早收日连理论最早使用时间也赶不上的因子不能进入当日配置。

历史每个有效点的 `reversal` 包含 `reset` 和 `bars`。原点为开盘，按周期给出从恢复后到当时可读末根的开高低收、该根最后分钟的来源摘要。不同周期与残差价格共享同一条个股历史，必要时交叉核对开收价格和区间。未观测点同时留空。当前格从本机有回执的分钟原件重算，按股票、交易日、先验、前缀、历史、时刻、方向与触发状态绑定摘要。逐格核收件需单列该摘要。开盘前置时格不写不存在的形态或贡献。

## 最优档主因子

`primary_ofi` 沿用逐笔主因子的独立复核路径，改用 `reviewed-best-quotes/1`、`best_quotes` 和 `quotes` 明细。序列摘要中方法、因子、行情种类三项随之改变。签约的场所、来源、三路映射、训练及评估版本仍逐项核对。当前时格与历史按相同口径重算，不混入同包内的成交量。

窗口为左闭右开两个完整分钟。须有复牌后或开盘后、严格早于窗口的一档，所有原件序号连续、时间不倒退、买价不高于卖价。按 `flow.event_delta` 逐次求净变化后相加。价格不变时，买一挂量增加加分，卖一挂量增加减分。有效零值可参与 R02，缺件不可。主预测写入 `TRUE_OFI`、本格前一档与最后一档的时刻和摘要、更新条数与原始值。完整训练日单列 `primary_ofi_series`，逐笔成交量代理继续沿用 `trade_series`。独立对照须另有 `controls.best_quotes` 和逐格核收。
