# 从已收盘交易日恢复历史训练

HIST-03 是现有 Training Agent 的离线研究路径。按交易日读取证据、冻结预测、核对成熟标签、更新状态。只用确定性代码，不运行订阅模型、行情下载、交易或定时任务。

## 时钟和样本

- 当前训练面板与[收盘训练](../M2/closed-training.md)相同。用旧协议和独立外锚重新核实原价日线、成员、相邻交易日及日历。旧报告中的最新系数不用于早期模拟。每日的状态顺序由交易日历和逐日文件确定，实际取数和审计时刻保留原值。现行名单有事后选择偏差，未经复权，数据修订与早期首次可知时间缺少证明。
- 前 23 日热身。训练需要 22 个收盘，构成 21 个收益。最早在第 22 日收盘拟合，第 24 日可用。每个开发日计算收盘预测及分段参数，冻结全部预测后才核标签并滚动重训。间隔一日，训练更新最早第 2 个后续交易日生效。紧邻末 60 日的隔离日无训练与评估，其收盘只作为首个验证标签起点。末 60 日锁定同一模型、波动分位与区间状态，不用任何验证误差调参。此前做过探索，这些日期并非新独立试验。
- 每天以 T−2 及以前数据计算[日线收缩](../M2/hierarchical.md)与[隔夜残差和日内均值](../M2/raw-segments.md)。当日实现跳空与市场、行业代理值只出现在核分环节。日线 80% 与 90% 区间先累积成熟绝对误差，达到 S22 窗口后启用 ACI。冷启动不编造区间命中。缺 IV 放宽，按 T09 设置并保持两档嵌套。连续 252 个旧预测尺度后才有高波动分位状态。缺新闻、个股盘前、真实 RV 时不声称完整 regime、先验卡或正式因子覆盖。
- [分钟回放](minute-replay.md)沿用另一时期的原始分钟归档及其既有模型。归档与现行名单不能拼接。无当时可用证据的旧新闻，盘前资料和交易状态均不补造。单只市场样件另以[原报告](split-replay.md)核验，只给出盘前及盘中覆盖范围，不作价格输入。日线之外还保留末次收盘实缺记录。独立留出由[原复核入口](closed-holdout.md)核算。
- 对照采用零预测，市场 beta、昨日波动、真 OFI 及成本缺完整同钟资料，均不报胜出。方向命中分母为有核分且实际收益非零的条数。面板 MAE 与 RMSE 合并全部已核误差，交接另报逐日 RMSE 均值。配对对数分差按日均值等权，正值有利模型。开发与验证独立分组，两轨四个探索性比较作 BY 校正，按 S39 标记复核窗口，不改变历史模型。
- 参考 [Forecasting: Principles and Practice 的滚动预测起点](https://otexts.com/fpp3/tscv.html)、[已知与事后解释变量](https://otexts.com/fpp3/forecasting-regression.html)、[Gibbs 和 Candès 的自适应区间研究](https://proceedings.neurips.cc/paper/2021/hash/0d441de75945e5acbc865406fc9a2559-Abstract.html)。短窗、有缺口或时变序列的覆盖率报告实测，不宣称保证。

## 重放与恢复

所有参数取自仓外受控交接，路径使用本机绝对实路径，输入和输出分目录，目录权限 0700，文件 0600。程序只追加完整前缀的新文件，复核只读。验收从独立保管的摘要开始，不能从待验输出取摘要替代外锚。

1. 采用 [replay_session.replay](../../src/trading_system/replay_session.py)。book 与 anchor 为当前主账和最新外锚。pre_path、pre_pin、plan_path、history_root 指向原 HIST-01 方案、摘要、原计划和长窗。protocol、protocol_pin 为原回放计划和独立摘要。计划固定切分、参数、真实截止、旧主账前缀、原件摘要与保留期。reservation 为独立封存回执。market_context、context_pin 与 context_source 指定覆盖表、独立摘要和样件根目录。程序核全链后按冻结前缀取末次收盘，另从原件重建覆盖表。output 是本次专用目录。
2. 调用 [minute_replay.replay](../../src/trading_system/minute_replay.py)，传分钟档案、独立摘要和单独输出目录。两条路径中断后原参数重跑，先逐文件比较。缺中间件、调换原件、独立摘要不符或多余文件时停止，不重写。verify=True 时禁止续写。
3. 以 [replay_handoff.audit](../../src/trading_system/replay_handoff.py) 重算。daily_args 为第 1 步参数，不含 verify。minute_archive、minute_output 为第 2 步实路径。daily_pin、minute_pin 为两份 summary.json 外部验收摘要。seals 与 confirmation 绑定截止时收盘实件，close_path 为其原始取数计划。witness 与 custody_pin 绑定独立见证目录和**当前**保管索引。验收核两侧原件、历史方案与当前见证，不改写任何留出。
4. 用 shadow_exchange.store_new 和 core.canonical 在输出目录外另存交接件，独立保管摘要。restore(path, pin, daily_output) 恢复末两版日线参数、滚动窗口、分位历史、精确分数表示的 ACI 状态及分钟归档权重。完整延续仍需源档、逐日回执和交接件。没有当前同源分钟或过了可用期时不得把历史参数伪作实时模型。真实路径仍走原数据验收、模型审查、时效与熔断流程。原测试窗和另行保留标签不得回灌。
5. [本机聚合](../../desktop/replay_projection.py) 的 project 只取已核摘要和匿名统计。用新输出根目录调用现有 refresh_release.create_release，将 replay 设为日线目录、日线摘要、分钟目录、分钟摘要、独立聚合摘要五元组。没有此项时保持原应用四页。带回放时在原生应用选择“历史回放”。游标只计算此前及当日统计，研究包失效清空。应用不包含原始行情、逐格样本或模型权重。

## 验证

在现有测试环境运行 tests/m2/test_replay_session.py、tests/m6/test_minute_replay.py、test_replay_context.py 和 test_replay_handoff.py。用 tests/m4/test_overview.cjs 核游标与边界，再在受控本机运行 review_browser.cjs 检查真实本机应用资源。另由监工从原价复算权重和分差，扰动验证窗，核查收盘见证和旧实验。旧样本的历史复验、当前实收及前瞻计日分别保管。
