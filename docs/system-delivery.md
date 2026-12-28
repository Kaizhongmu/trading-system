# 设计覆盖与实际入口

核对[产品角色、时钟与交接](governance/product-workflow.md)时，先从工作台页脚区分常驻版 LIVE-01.56 和隔离工程版 LIVE-01.57。后者将独立复核合格的方向自动交给公司普查，最终公司仍由本人决定。各角色的[通知配置](../config/slack/README.md)仅验证到本机报告与隔离测试桥。下列历史回放和研究输出均不代表实钟启用。

工作台使用同一套本机服务。启动、数据与历史时钟见[运行说明](runtime.md)，参数入口见[集中参数表](../config/parameters/README.md)。以下段落号按设计原稿的段落顺序，旧原件及私人数据留在授权范围内。下表里的文件默认在 `src/trading_system/runtime/`，测试在 `tests/runtime/`。隔离结果说明程序能完成交接，实钟许可、真实覆盖及模型效果另计。

| 设计位置 | 谁触发及依赖 | 落盘和下游读取 | 可复跑证据与尚缺项 |
|---|---|---|---|
| 手绘总图、构建指令、`84–99` 总控 | `./trade start` 启动 `service.serve`。`clock` 按美东日历排程，`Engine.run` 消费选股和当时已收材料 | `calendar → task → timing`，重启检查作业键。`desk` 的运行记录和首页实况读取原账本 | `test_application`、`test_service_handoff`、`test_slot_clock`、`smoke_product`。隔离闭环通过。未开启新的实钟能力 |
| `84–99` Communicate | 每个任务通过 `book.Book.once/send` 和带版本的消息接力。入口对主题、身份、资料范围及版本分别核对 | SQLite 的 `jobs/messages/inputs/labels/seals` 共用事务和唯一键。`agent_flow.project` 只认当前范围的发送、复核和消费回执 | `test_commit_recovery` 在提交前及提交后未确认时中断，预测和标签各重启两次。`test_agent_flow` 以待件、到件、复核和实际消费区分连线 |
| `1–14` Agent 1，Skill 1 与 2 | `apple_intake`、`apple_material`、`search_index` 分开收取阅读材料和公开检索。`subscription.run` 在获准夜间调用时加载 `brief_schema.method/instructions` | `model_request → usage → research_draft`。`brief_build.assemble` 与 `brief_review` 核来源、首次可知时间、观点与事实。`research_visible` 向方向页交付 | `test_role_methods`、`test_search_index`、`test_apple_intake`、`test_html_proof`。已测空检索、换版和停用。七刊原文逐篇覆盖未验，标题不可替代正文 |
| `16–46` Agent 2，Skill 3 | 已审趋势或独立公司研究进入 `research_companies`。`financials` 和 `sec_facts` 提供时点化材料 | 六分项和权重进入公司排序，版本被 Agent 3 引用。暂定评分保留出处与未知项，不能用作正式评分 | `test_financials`、`test_company_handoff`、`smoke_product`。隔离调权使排名从第六变为第一。真实评分批准待核 |
| `51–82` Agent 3 | `briefs`、`research_events` 合并新增信息、近期观察与相关公司。仅新增研究对象按条件承接 Skill 3 | `research_submission → research_packet → agent3_review`。`engine.prepare` 读同一有效版本，事件按修订和首次可知时点去重。`outcomes` 另记成熟结果 | `test_role_methods`、`test_event_sources`、`test_agent_flow`、`browser_agent_flow.py`。后审旧稿和证据失效均不能倒改早期结果 |
| `100–114` Part 1 同类 | 周度 `daily_train.fit` 只取可用的成熟记录。`daily_curves.fit_curves` 按同类事件估计曲线 | 同类响应、同类覆盖和回退原因随周度输出交下一阶段 | `test_daily`、`test_daily_diagnostics`。合格历史事件不足时逐类留缺 |
| `115–124` Part 1 个股 | 同类结果和个股面板触发分层估计，冻结上一版并保留候选 | `baseline → fit_review`，新旧风险、市场系数和曲线按版本给日卡。个股 50 条旧门槛按已批准 R01 改为 30 条。成熟 0 至 10 日曲线和缺估计时的三日回退分开 | `test_daily.test_frozen_and_reestimated_next_week_keep_asof_data` 按方法名定位。缺正式系数先验、授权评分或幅度证据时只保留研究估计 |
| `126–133` Part 1 每日与新增日频 | `daily.prior → day_slot.prepare/complete`。周日 23:59 的 v1、08:30 的 v2 独立。09:00 核验、锁定，盘中选股延至下次准备 | `prior → daily`，给出下一交易日的收盘、方向、放量概率、风险和状态。`day_slot.settle` 以原卡和真实交易时长回填。`daily_result` 在每日跟踪展示 | `test_day_slot`、`test_daily_volume`、`test_opening`、`test_daily_result`。缺前收时不能换算价格、方向概率或据此评分 |
| `144–173` Part 2 预测 | `minute_stream → minute_producer → minute_bridge` 分别读取、生成、核收。`signal_factors → signal_kernel` 使用已闭合、先于截止的同格三路输入及冻结日卡 | `slot` 记录时点、六分钟目标、概率、收益、波动、成本和模型版本。`result.project` 及盘中预测读同一原件。档位 1、2、3、6 分钟，默认 2 | `test_minute_stream`、`test_minute_producer`、`test_approved_shadow`、`test_issue_detail`。真实个股、市场指数、板块指数、独立核收和持续延迟仍待验 |
| `174–217` 门控与因子 | `feature_producer` 和 `signal_checks` 核时点、来源、盘口、覆盖和档位。`approved_flow` 与 `approved_execution` 独立核对真实流、代理和成本 | `approved_shadow` 仅在权限和原件齐全时生成隔离测试所见的正向路径。`signal_review` 按同样本配对，真实 OFI 与代理分开 | `test_gate_handoff`、`test_approved_flow`、`test_approved_cost`、`test_signal_review`。未核报价不生成可执行方向，ETF 代理不满足真实指数要求 |
| `219–232` Learning Agent | `Engine.settle` 在标签可知后推进。`learn` 从原预测误差、事件与成熟样本提出候选 | `settlement → learning`，候选、等待池和理由给训练模块。账本可重读，迟到不得回填为早知 | `test_learn`、`test_accuracy`、`test_interruption`。样本不足保留原因，订阅角色仅在授权时提供低频材料 |
| `233–246` Training 与 Review | `daily_train/daily_review`、`signal_training/signal_review` 按允许参数拟合并独立核定。`gate_handoff` 核查签发前的版本关系 | `training → review → model`，后续周期才可加载。`result` 输出下一次实际使用及不采用理由，日内不改参数 | `test_daily_shadow`、`test_gate_handoff`、`test_signal_pairs`、`smoke_product`。已测装载和保留原版两条路径。没有正式晋级 |
| `249–297` 蜡烛图及日频扩展 | `candle_signal` 处理闭柱、前趋势、形态、窗口和确认。`day_slot` 和 `signal_factors` 分别消费，按卡冻结参数 | 日线贡献进入日内分量，分时贡献随六分钟均值一起记账。未闭柱仅传给 `price_board`。规则和边界见[实现说明](day-slot.md) | `test_day_slot`、`test_closed_candles`、`test_candle_distances`。形态解释与交易建议分开，未声称实现书中每种手绘规则 |
| 工作台与历史评估 | `desk.display` 按模式、运行、选股版本、日期和时格投影。`web/console.js` 同一次响应驱动价格、两张卡和 Agent 小框 | `web/price-board.js`、`web/agent-flow.js`、`web/results.js`。`metrics.accuracy` 独立列分母、共同样本和逐日差值。历史取当时可见归档 | `browser_price_board.py`、`browser_agent_flow.py`、`test_accuracy`。已验窄屏、迟到读写、停报、断线和恢复。真实全市场实时源未验 |
| 运行状态与恢复 | `workspace.snapshot`、`__main__._managed_workspace`。可选登记的本机恢复器在标准启动前检查。`status/stop` 查询空目录不建库 | 已有账本优先。缺完整工作区才从私人已核版本恢复。缺件或恢复失败拒绝创建新账本。恢复不增加有效日 | `test_desktop_recovery`、`test_recovery`、`test_commit_recovery`。公仓不带原始样本、个人路径、凭据或私有安装信息 |

## 用同一应用复验

以下命令只使用临时目录、假时钟、匿名材料和本机回环地址。浏览器检查需提供已安装 Playwright 的 Python 解释器与本机 Chrome。`smoke_product` 启动工作台 HTTP 接口，按预定时钟推进，测试结束移除临时账本。

```sh
export PYTHONPATH=.:src:tests/runtime
.venv/bin/python -B tests/runtime/smoke_product.py
.venv/bin/python -B -m unittest test_role_methods test_agent_flow test_agent_activity test_commit_recovery test_day_slot test_accuracy
node --test tests/runtime/test_agent_flow.js tests/runtime/test_console.cjs tests/runtime/test_collect.cjs
.venv/bin/python -B tests/runtime/browser_agent_flow.py --driver "$(command -v python3)"
.venv/bin/python -B tests/runtime/browser_price_board.py --driver "$(command -v python3)"
```

在匿名样例中，周五拟合、周日 v1、周一锁定之后，09:32:08 记录未来六分钟预测 −0.065943 基点。到 09:38:08 才记录实际 +16.345808 基点，以实际减预测得 +16.411751 基点。收盘后 192 个时格都有标签。未满足预热条件的候选保留旧版，下一交易日读取新日卡和原模型。核对 `/api/result` 的标的、日期、时格、卡版本、原预测摘要及成熟时间。重开账本不重复发送。匿名样例只验证接线和运算。

真实授权、工程通过、历史复盘、有效影子日和正式放行分别登记。历史 K 线使用研究时钟和代理基准，严格收件回放使用实际可知时刻。两者不共享计数。用户自行操作券商，工作台没有登录或交易接口。

## 连续 14 日与签发后恢复

### 可公开复跑的匿名案例

在仓库根目录运行以下两项。第一项用 [14 日样例](../tests/runtime/smoke_fortnight.py) 产生独立临时目录和三路合成 OHLCV。第二项单独检验复核后采用与证据不足时保留旧版。

```sh
.venv/bin/python -B tests/runtime/smoke_fortnight.py
PYTHONPATH=.:src:tests/runtime .venv/bin/python -B -m unittest \
  test_gate_handoff.Acceptance.test_reviewer_matches_then_opening_first_issue_reload_and_label \
  test_approved_candidates.Continuity.test_bad_forward_results_are_rejected_and_the_same_holdout_is_not_reused
```

受验应用代码为 `71838dcef7f5b2c37e96828976bf353ab6016c68`。本次匿名运行的程序指纹为 `b0062c21a2004caefdc398d0e1a4518972b986a6038d7263d57f99ba13b59be9`，计划摘要为 `4d5e55b68bb56e4cd26f0d6817f6f63fe170a453e5483eb7a2a7a047991a0aaf`。计划包含依赖环境，换环境时应先核清单差异。

运行时使用 `workspace.replay`，即 `./trade replay` 的程序入口。仅归档适配器使用匿名夹具和模拟到达时钟。测试固定 `synthetic-rt91-f`、美东起止日、三路清单、此前的预热数据、每两分钟一次及六分钟目标。程序在第一条预测写入后调用停止回调，关闭账本。随后在新进程执行 `./trade resume --root "$CASE" --archive "$CASE/empty" --run synthetic-rt91-f`。恢复时只读封存条件，核对清单字节、预测全文、标签、评估导出和只读结果投影。测试结束清理临时数据，不写默认账本或默认运行指针。

下表均为 2026 年 12 月的美东交易日。三路柱数为当日收到的个股、市场和板块分钟柱总数，包含最后六分钟的结果柱。「合格」按签发时刻的完整输入、时效和特征计数。成熟按实际出现的同一预测键计数。评分为剔除预热后的主模型样本数。

| 日 | 计划 | 收到的三路柱 | 合格 | 发出 | 成熟 | 评分 | 停报 |
|---|---:|---|---:|---:|---:|---:|---:|
| 11 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 14 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 15 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 16 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 17 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 18 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 21 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 22 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 23 | 192 | 390 / 390 / 390 | 192 | 192 | 192 | 192 | 0 |
| 24 早收 | 102 | 209 / 210 / 209 | 101 | 101 | 100 | 100 | 1 |
| 合计 | 1,830 | 3,719 / 3,720 / 3,719 | 1,829 | 1,829 | 1,828 | 1,828 | 1 |

12、13、19、20 日休市，四天盘中计划和实发分别为零，调度仍推进周末任务。24 日 12:54 的板块输入缺失，末格停报。12:58 的个股结果缺失，前一格已发但无标签。日卡发出 10 份，成熟 10 份。缺真实订单流，全基准共同配对为 0。匿名样例与真实影子计日分开，实钟新增 0 日。

- **中断与标签。** 11 日 09:32:08 首次记录，先验 `0fae47e26427`，预测摘要 `d9e25d3ed7febfb5cc36a2c60d1c37a770c821a9470aa243aebc49fd35b1c41e`。重开后原文未变。09:38:07 查不到结果，09:38:08 出现同一窗口标签。独立复算实际 +8.327614 基点，预测 −0.042702 基点。1,828 条成熟标签逐条核对，提前与重复均为 0。
- **保留旧版。** 11 日 23:59 学习收到 192 个样本，返回 `NO_ELIGIBLE_NEW_EVIDENCE`。14 日 09:32:08 已读取先验 `35ccdd3550a8`，六分钟模型仍为 `b42b7599d68c`。24 日早收的缺件日不会变成完整训练日。
- **通过复核后首次使用。** 另用 [复核交接样例](../tests/runtime/test_gate_handoff.py)。3 月 27 日夜间拟合后保留 `39677d09b919`，候选 `1303339dd22c` 待复核。独立复核材料在该样例中由测试合约提供，服务不能自签。3 月 31 日 08:31 复核，08:58 批准，09:31 尚无第一次使用记录。09:32:08 的首格预测 `bbb9587c3dbb` 才消费 `afde698369f9` 的 0.8 系数。重开后 09:38:08 标签仍关联该首格。原夜间决定逐字段不变。此例仅检验版本交接，未用作方向命中证据。

### 已封存的受控历史

历史研究使用与上述案例相同的应用入口。恢复对应引擎与已获准的行情组后，在每个独立目录中运行下式。标的、原始材料、运行名、逐日实测表与清单留在受控存储。

```sh
./trade replay --root "$CASE" --archive "$CASE/empty" \
  --first 2026-12-11 --last 2026-12-24 --bar-study "$SYMBOL" --run "$RUN"
```

旧历史组由封存源码 `e281ff6e82895fd226a2f846b92a9c3c32ac24b3ee4d3371d185414ea959b95e` 运行。它早于 `1fc2e9a` 且有差异，不能用该 Git 提交替代。逐字节复演还要沿用原计划的环境和截止时刻。已在单独恢复目录对一组有实发的历史计划进行签发后中断、两次续跑和连续运行比对。原预测、标签、非计时消息、输入、任务与评分报告一致。运行耗时和包含耗时的校验链分别核验，耗时不要求相等。

历史组的代理行情使用研究时钟。严格收件回放按各自实际到达时刻推进，不共用上述分母。已看过的历史和重命名样本不能成为独立检验数据。未验证新样本方向命中、真实三路时效、独立审核全覆盖和正式有效日，保留原上线条件。

## 新发回放中的模型对照

[两项隔离候选](drift-comparison.md#隔离残差对照)经同一次 `Engine.activate` 或 `Engine.slot` 写入，`result.project` 读取单笔，`metrics.report` 汇总发出、到期、方向票和概率误差。用 `test_residual_handoff` 对照按时与迟到的事件，用 `browser_journal.py` 核对两个屏宽下的日期选择、单格、到期及刷新。旧档、实钟与自动参数更新不使用候选。
