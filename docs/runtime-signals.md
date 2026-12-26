# 盘中预测与夜间训练

入口为 [signal.py](../src/trading_system/runtime/signal.py)。总控在盘前冻结先验和模型。每格只交三路已闭分钟柱，先写入特征、版本、预测和可用时刻，再由独立标签写入器结算。夜间使用成熟标签，盘中没有重训、改阈值、付费调用或下单接口。

| 页面状态 | 本次可解释的内容 |
|---|---|
| `NO_PREDICTION` | 缺先验、必要分钟、冻结版本、完整收益窗或模型需要的因子。清空旧数值，原因见 `gaps` |
| `RESEARCH_DRIFT` | 本格只用 Part 1 剩余漂移和方差。尚无可用系数时为 `DRIFT`，已有模型但尚未到预定适用格时为 `WARMUP_DRIFT` |
| `RESEARCH_FIT` | 隔离研究估计，尚未通过完整检验 |
| `VALIDATED_RESEARCH` | 通过该研究账的样本外和实钟影子门槛。仍无生产权限 |

## 时钟、因子与计算

按 Q24–31、S25–30、R09 和 [LIVE-01](../config/parameters/live-01.json)，格长允许 1、2、3、6 分钟，默认 2 分钟。格末 t 可用恰好结束的柱，目标始终是从 t 起的六分钟对数收益。按交易所实际收盘截断。格末后 10 秒含等时，超过即停，20 秒起取消。每路都核前缀顺序、连续性、来源、复权和可用时刻。股票停牌与恢复柱中断连续窗口，市场或板块故障在 `quality.global_stop` 单列。调用端负责保管跨格故障账。

[signal_factors.py](../src/trading_system/runtime/signal_factors.py) 复用现有蜡烛图几何、精确阈值、Wilder ATR、形态确认、动量及标准化。每个周期按开盘对齐，只取完整 2、6、12 分钟柱。零实体或零幅标缺。单根反转按趋势和新高低限制，未确认保留 0.25，确认须在确认柱之后的下一格才生效。D282 未给黄昏星中间实体比例。独立研究规则 `D282-study-1` 使用 `signal.evening_ratio`，默认 0.25，候选 0.20、0.25、0.35，允许 0.10 至 0.50。取四分之一可要求中间实体明显收窄，调高会增大命中率和假阳性风险。该值待确认，设为其他值时隔离历史，以 `quality.evening_rule` 和 `quality.evening_ratio` 随柱存证。D281 仍固定为 0.30，所有正式参数不变。已有前收时单列隔夜跳空，不从已实现日内收益再扣一次。

每格保留形态连续量、标记、距高低和 VWAP 的位置交互，另算市场与板块残差、10 格均线距离、成交量以及 5、15、30 分钟动量。动量只除以各自过去窗口在冻结先验中的波动尺度。VWAP 缺失不拿收盘价代替。量比用此前同长度 20 日同格均量。连续因子先按相同长度和桶内偏移取 252 日的 1% 与 99% 线性分位缩尾，再取 20 日有限窗、半衰期 10 日的指数权重，以半小时桶常数和一阶 Fourier 平滑，尺度用加权均方根偏差。二值只减 20 日加权比例。短日另算，缺日占位，不顺延填数。

### 开盘暖机与完整日

[开盘计划](../src/trading_system/runtime/signal_plan.py)在模型冻结时按格长、现行因子和影子因子写入 `warmup_plan`。首格编号为 0。动量等到对应分钟数，均线等到第十格。形态要有完整周期，确认形态还要按 [CONFIRM](../src/trading_system/runtime/study_map.py) 满足形态、趋势或 ATR、确认收盘和严格晚于确认的决策时刻。交互项取两个输入较晚的可用时点。交易日内不根据缺值、成败或行情动态改变适用范围。

每次签发保留冻结的 `model_version` 和 `plan_digest`。实际所用方法见 `model_used`，取值为 `DRIFT`、`WARMUP_DRIFT`、`STUDY` 或 `VALIDATED`。只有开盘计划中尚未到时的格可以暂用纯漂移，门控为 1，无因子贡献。三路行情、日卡、已到时因子及交互项已到时的输入仍须齐备。停复牌造成的重新起算、迟到、已到时的标准化缺口都不能借开盘暖机补报。

三路行情各按 `input_cutoff` 查到当时已收到的全部版本。同一分钟一旦出现停牌或复牌，保留首次收到中断的时刻，普通修订和重发都不能把这根柱恢复成可交易价。原始记录不变，计算时剔除该柱的价量、成本和盘口。标签核价同样拒绝含中断的分钟。输入冻结到实际签发之间再查一次三路中断，新增中断只会否决该格并记 `ISSUE_INTERRUPTION`，不更新输入价，也不让新到的成本进入判断。签发后才到的消息不回改旧预测。

个股 `quality.restart_minute` 记录从开盘到最后一根中断柱结束的分钟数。首分钟中断时无法核定开盘价，当日保持停报。其他时段先积累完整一格，再等冻结模型所需的每个因子重新齐备。动量按连续分钟计算，蜡烛和均线从中断结束后第一个完整的开盘网格起算，反转仍要等确认收盘后的决策时刻。全日最高、最低和 VWAP 缺失时，依赖这些量的模型继续停报。恢复后沿用原系数和开盘计划，保留中断标记，影子停评，整日不进入训练、复检或影子计天。市场或行业中断触发全局停报，按故障恢复流程处理。

| 预测字段 | 含义 |
|---|---|
| `forecast_factors`、`shadow_factors` | 冻结的现行与影子因子集 |
| `warmup_factors`、`shadow_warmup_factors` | 当前还未到时的因子 |
| `first_factor_slot`、`factor_applicable` | 现行模型首个适用格和本格是否已到时 |
| `first_pair_slot`、`pair_applicable` | 两边共同计划的首格及本格是否已到时。没有影子时沿用现行计划，适用不等于有完整证据 |

两分钟格的常规日有 192 个完整收益窗。五分钟动量从第 3 格参与，适用 190 格。十格均线交互从第 10 格参与，适用 183 格。两者同日对照取共同的 183 格，未到时的影子不影响已经可用的现行预测。所有 192 格都必须按时签发、留档并结算，缺开头或中途任一格均不能算完整日。`training.warmup_observations` 单列留档的暖机数，因子拟合、T15、样本外检验及影子计胜均不使用这些漂移格。实际回执只覆盖共同计划格，计划内缺一个预测或对照就不能计胜。旧账缺失的预测不补写。

盘口可交最后一分钟的 `flow_evidence`。其中 `quotes`、`trades` 各为按序排列的原始 JSON 字符串，`manifests` 按 [flow.choose_flow](../src/trading_system/flow.py) 绑定场所、来源和逐件摘要。包中还需 `instrument_id`、`slot_end`、`available_at` 与 `verified_ref`。逐分钟的 `ofi` 标量不能替代完整的逐事件证据。7 秒时不能用真 OFI，则只认由逐笔成交按 tick rule 算出的 `signed_volume` 与 `signed_method="tick_rule"`。代理和缺失均不能进入仅 OFI 基准。

[signal_kernel.py](../src/trading_system/runtime/signal_kernel.py) 按日卡方差表预计算所有六分钟窗口，漂移为日内预期减开盘至今收益，再乘未来六分钟占剩余方差的比例，绝对值不超过当窗半个标准差。复用原内核按先验概率混合三组系数。当前因子贡献为门控、混合权重和标准化值的乘积。方向概率为标准正态累计概率，百分比用对数收益还原。盘中事件只影响门控。T10 强度至少 0.8 且带重大标记时，在可知时刻之后的首个格末起生效，距可知时刻满十分钟失效。等时不可用。波动分位不足或门控未胜固定 1 时保持 1。成本采用价差加双边滑点，`slippage_bps` 为双边合计，也可分别交入场与出场滑点。只有数值时保留 `estimated_cost_bps`，方向为 `NONE`。进入方向判定须在最后一根分钟柱提供 `cost_evidence`，绑定 `source`、`verified_ref`、`instrument_id`、`slot`、`slot_end`、`available_at`、`effective_at`、`valid_until`，以及下文同一份 `costs` 和 `samples`。核验时刻不得早于格末或晚于特征冻结，签发时仍须有效。绝对幅度不超过成本时也不给方向。

## 学习输入和状态

[学习登记](../src/trading_system/runtime/library.py)只在本机核验用户提供的尼森 2018 电子版。八章逐章保存锚点、文字量、摘要值和适用性。目录解析和指定位置的概念核对不能证明每幅图表都已读懂。无章节或关键词就不引用。第 1 章仅作背景，第 2 至 5 章可产生 13 个待验映射，含强弱十字星、上下影与截至格末的极值、突破后生效的锤子、流星、吞噬、启明星和趋势、均价偏离交互。第 6 至 8 章的三线反向突破、砖形和钥匙图依价格变化更新，暂不据此推断固定时间收益。

[候选定义](../src/trading_system/runtime/study_map.py)列出公式、证据位置和松中严研究档。按设计的中央档生成一次可编码变化，替代档须另立候选再比较。新增观察不回填旧记录，已核过的相同段落和因子不刷新首次取得时钟。按固定格长先计算形态、确认及交互各自所需的最早可用时点。此后缺失仍算缺口。报价不连续、停牌或交易资格失效跨过首个可执行退出会阻断净收益，包括六分钟标签结束后但尚未成交的时间。参见 [T15 因子复检](runtime-retirement.md)。

[learn.py](../src/trading_system/runtime/learn.py) 对照 D221–231 生成 0 至 3 张可执行候选卡。证据由总控从本机 `learning` 类型的输入记录按可知时刻读取，外层含 `kind`、`available_at`、`record`。仅有标题、事后证据、缺适用性审核或没有已实现公式时交空单。程序不会因为存在电子书就登记已读。每条 `record` 包括下列字段。

| 字段 | 含义 |
|---|---|
| `factor` | 已登记的公式键，见 TEMPLATES 和 CONTINUOUS。包括形态、Doji 松严两档、交互、动量、量价、真实 OFI、门控等 |
| `work`、`year`、`chapter_or_page`、`applicability` | 原著或原论文、年份、定位与短周期适用性。日线证据须单列周期差异 |
| `evidence_key`、`first_known_at` | 跨改名的同一原文证据键和首次可知时刻 |
| `verified_ref`、`verified_at`、`applicability_checked` | 独立核验引用、时钟和适用性检查结果 |
| `qualitative` | 是否只有定性依据。只有定性依据时必须有可执行的松、中、严三档 |

候选身份由已登记的公式确定，文本不能作为代码执行。重复项按规则摘要去重。淘汰后的 20 个交易日内，只有此前未见、首次可知晚于淘汰的证据可以重新提出。未成熟候选保存在 `candidate_pool`。旧因子每五个交易日核已发贡献，减去该贡献的诊断与真正重新拟合的剔除对照分列。出现劣化只产生复检、移除或降权建议。

模型保存 `version` 系数版本、`seasonal_version` 标准化版本、`digest` 整体状态、`fit_at` 与 `effective_from`。日卡和标签在总控分别保存，模型不复制原行情和历史卡。三组岭估计采用交易日等权及各自状态概率，残差目标先扣同格漂移，不再加截距。另存样本量、拟合范围和交易日聚类标准误。盘前选择新版本后，旧版仍可从原记录复演。

夜间 `signal.train` 分两路读取历史，均按日期和零起格号升序交入。

- `observed` 逐格交原始 `features` 字典，保留当时的摘要、格末、可用时间、日卡摘要和模型冻结时刻。无须预测或标签。完整、按时、无中断的行情日才进入季节表。停报日可以贡献合格的原始行情，不能贡献训练或评价样本。漏格、超时、重复、跨口径、混用日卡和摘要不符都会让整日原位留空。一个缺口之后，二值项在重新积满 20 个同长度完整行情日后恢复，连续项仍需满足 252 日等原有条件。
- `samples` 只收签发成功并已结算的预测。每格须绑定同一份原始特征摘要，日内任何缺失都会取消整日的训练和评分资格。每折拟合都按本折冻结时间再核整日成熟度。核对报告时，`observed_sessions`、`observed_slots`、`observation_exclusions` 记录原始行情，`complete_sessions`、`observations`、`exclusions` 单列可训练样本。`seasonal_streak` 只统计与下一目标日同长度的连续完整行情日，不计入实钟影子。

每格特征和预测用 `transform_at` 记录当时模型的 `fit_at`。重算每个历史日的标准化与量比时，只看该次冻结前已收盘且当时已知的同长度行情日。迟到标签不会改变标准化或量比。旧账没有 `transform_at` 时，用可核日卡时间或当日开盘。兼容入口 `observed=None` 会标明 `LABELED_ONLY`，只认当时已全部结算的日子。总控始终传入独立的原始特征流。传入空流不会回退取用标签。

## 行情补件、停报与独立恢复

[分钟桥接](runtime-minute.md)只读已核准的基础行情。附加证据可以随对应末分钟传入，也可以单独通过 `inbox` 收件。外层 `kind,available_at,minute_ref,record` 中，`minute_ref` 须等于目标柱的 `bar_hash`，无该字段时等于账内整条基础柱的项目 canonical 摘要。`record` 含 `instrument_id,slot_end,available_at,verified_ref`。格末、标的、柱摘要逐项绑定，实际可用时间取外层接收和内层出具时间中较晚者。同格同类矛盾则舍弃该类补件，不能改写已发预测。

- `flow_evidence` 还要有 `manifests`，以及 `quotes` 或 `trades` 中非空的逐件 UTF-8 信封字符串数组。按现有 [flow](../src/trading_system/flow.py) 重验完整性。格末超过七秒才可用的报价不算真实 OFI。逐笔方向量代理和缺失状态分别记录，不能替代仅 OFI 基准。
- `cost_evidence` 还要有 `source,slot,effective_at,valid_until,costs,samples`。零起格号和同股同桶成本证据须匹配，失效时刻起拒绝。缺成本可以保留合格的概率研究值，不给出方向建议。预测时可核成本与事后可成交行情 `execution` 分开。
- `review_receipt` 的记录包含 `symbol,day,purpose,mode,review_ref,available_at`。`shadow` 还需候选版本和样本摘要，`recovery` 还需 `scope,incident,cause_resolved,health_ref`。恢复按已绑定的故障记录读取 `part`，如另填必须一致，值为 `PART1` 或 `PART2`。独立复核方另在工作目录 `reviews/<record摘要>.json` 中交付 `reviewer,decision,receipt,review_ref,purpose,reviewed_at`，恢复时也要绑定 `incident`。审核方须为独立监工或 QA，结论须为 `approved`。首次实际读到的时刻永久保存，不接受事后回填。日频另按[日频影子流程](runtime-daily-shadow.md)核对。两个角色之间的身份和授权隔离依赖独立线下保管，程序内摘要不能证明审核者身份。
- T16–18 使用 [guard](../src/trading_system/runtime/guard.py) 的可逆研究默认值，来源和敏感性见[首批参数表](review/04-首批参数表.md)。缺公共基准可影响全域，个股问题单独保留。不得靠重启或以后某一格补齐就消除故障。连续有效实钟日另由[独立登记](runtime-streak.md)核算。

## 待确认的隔离研究设置

[signal_training.py](../src/trading_system/runtime/signal_training.py) 的 DEFAULTS 只控制研究估计。可在编程接口的 `settings["signal"]` 中覆盖下列三个值。已有确认的门槛不可通过它改动。

| 参数 | 候选与当前值 | 依据、敏感性和允许范围 |
|---|---|---|
| ridge | 0.01、**0.1**、1 | 沿用原历史岭回归起点。越高越偏向零，范围 0.01 至 1 |
| other_penalty | 1、**2**、5 | Q27 的 K 线优先由较小正则体现。倍率越高，其他因子收缩越强，范围 1 至 5 |
| gate_pseudocount | 1、**10**、60 | 向固定 1 收缩的拟合惩罚。越大越难偏离 1，范围 1 至 60 |

初始研究池用两分钟实体比十字、长上影、长下影三个二值项。先用有定义且可同桶中心化的信号观察依赖，再通过单项前向验证扩展。每个状态的研究拟合至少需要两个有可用行的隔离后交易日以计算聚类标准误。该研究门槛不授予晋级资格。Doji 的松、中、严试档为 0.15、0.10、0.05，较松会增加信号。门控用训练窗反方差加权拟合并限在设计规定的各分支范围，极端波动档依原规则再乘 0.8，最终截在 0.5 至 2。市场对照为冻结市场 β 乘最近已闭格市场收益，不读取未来指数。仅 OFI 对照用此前真 OFI 单变量零截距岭回归。

## 评价和晋级

[signal_checks.py](../src/trading_system/runtime/signal_checks.py) 和 [signal_review.py](../src/trading_system/runtime/signal_review.py) 复用原按日隔离、独立配对检验、BY 和可成交价检查。S31–35 固定 252 日滚动窗口、重叠清理、额外隔离一天、每折 10 日。候选一次只变一项，比较双方训练行、卡、风险和检验时格相同。先前已经评过的留出和提案日前的观测不能再用作该新提案的晋级证明。三项基准、去掉候选的版本、净增益与成本压力档都保留，只有共同可核日期进入正式比较。

每个历史评价日只认该日美东 23:59 与本次核验时刻中较早者之前或同时已知的标签、成交证据及影子回执。总控从独立复核记录中取 `reviewed_at` 和首次登记时刻 `seen`，二者必填且受同一截止时间限制。跨日到达不能补足此前缺失的配对日或恢复中断的连续日数。

- 至少 60 个共同样本外交易日。三基准逐一要求单侧 t 大于 2。新增因子须先通过 t 大于 2，再满足 t 至少 3 或 BY 校正 q 小于 0.10。启用门控另须胜过固定 1。
- 扣成本净增益须通过 t 大于 2，净额显著为负时否决。缺可成交证据时不计收益。可选的独立 `execution` 样本字段含 `verified_ref`、`symbol`、`instrument_id`、`day`、`slot`、`adjustment="adjusted"`、`interruptions`、`complete_through`、`available_at`、`points`、`costs`、`samples`。各点与两份历史滑点成本按 [fills](../src/trading_system/fills.py) 表示，时段键是零起格号的十进制字符串。发出后第一可成交点入，满六分钟后首个可成交点出。收盘前已无完整执行窗口的格预先排除在净额比较之外。
- 过样本外门槛才入影子。受审候选不影响原版本。独立实钟回执还须匹配 `day`、`candidate`、`samples`、`review_ref`、`available_at` 和已核验的 `mode="local"`、`verified=true`。旧记录的 `samples` 为全部计划格依次取预测摘要、实际对数基点和 UTC 成熟时间戳组成三元数组后，按项目 canonical 与 digest 计算的摘要。接收端只核字段绑定，真实性及独立审核由外部见证负责。回放、夹具、缺测和迟到不增加实钟有效日。缺日重置连续日数。连续至少十日仍胜现行与三基准，且费用后表现合格，才可切换已验证研究版本。生产发布和自动下单始终关闭。

### 候选从检验到次日交接

开盘首格没有符合 `flow.choose_flow` 规则的前置盘口。`research-ofi/1` 在读取结果前确定双方因子和订单流共同可用的首格，取三者最迟的起点。两分钟格长最早从第二格开始比较，常规日最多 191 格，提前收盘日最多 101 格。原预测仍要求完整的 192 或 102 格。缺主预测、日内交易中断或任一适用格缺真盘口，整日均不能以剩余行补足。纯因子移除预警仍按原观察窗口计算。

候选自身、对照和订单流系数在同一批完整日上前向检验。训练只接受当格行情核对过的 `flow_receipt.version`，签量代理没有该资格。新候选 `samples` 摘要的对象按顺序为 `[候选版本, comparison_plan, 整日所有时格]`。每格为 `[零起序号, 主预测摘要, 实际对数基点, UTC 成熟时刻, 盘口比较引用或 null, 执行原件摘要或 null]`。主预测摘要包含当格候选及特征引用。最早几格未参与比较时，其主预测和标签同样绑定。旧回执不能用于新候选。

新计划要求候选登记不晚于冻结、冻结早于开盘，且已到生效日。首格到收盘采用同一冻结时刻。每笔候选的独立摘要、版本、签发时刻、漂移与波动均须通过同格核对。候选不合格时保留已核的主预测，当日不能据此认定配对。

在运行记录查当前设置的训练、候选处理原因和配对日。若当期只有计数，另列此前最近一次有决定的同配置训练，沿用原时间和版本。没有后续训练时只能回看激活当时已知的决定。「盘中预测 → 本机研究时格复盘」分别显示同期候选与主预测，误差按实际减预测计算。候选只展示当时保存的值，不影响主方向或正式版本。

在空的临时目录运行 `PYTHONPATH=src:tests/runtime .venv/bin/python -B tests/runtime/full_signal_cycle.py --out "$TEMP/cycle"`，再运行 `PYTHONPATH=src:tests/runtime .venv/bin/python -B tests/runtime/browser_candidate.py --home "$TEMP/cycle" --driver "$BROWSER_PYTHON"`。其中 `TEMP` 可用 `mktemp -d` 生成，`BROWSER_PYTHON` 指向已有 Playwright 的 Python。生成的既往特征和执行样件仅在夹具中作为历史输入。周五起沿用实际调度、训练、数据库与查询。测试使用另一允许格长六分钟，默认仍为两分钟。

在仓库根目录使用运行环境复验。测试只使用隔离夹具。

```sh
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests/runtime -p 'test_signal*.py'
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests/runtime -p 'test_learn*.py'
```
