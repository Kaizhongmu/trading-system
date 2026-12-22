# 影子估计、校准与核对

**面板重签**　周签及末签还须绑定阶段一的完整 cohort_audit.reviewed_digest，覆盖所有公司原件指纹、原始观测、权重与统计口径。重新审核同类阶段后须重审周签，不能跨过周签直接补签每日。

复核方核准 daily_delivery 的 released_ref 等于 prior.delivery_ref(batch, manifest, reconciliation)，用规范化的版本、运行号、交付清单、对账摘要求值。输入引用覆盖申请及双增量与质量。weekly_review、签字及计算时刻一起进入末审指纹。旧事件另附 admission_reviews，按已核过往引用绑定正确的 event 全文。所有事件按 event_id 传入 ballot_reviews，逐项包含 verified_at 和三份按引用索引的原 BlindBallot 字段，先校来源及隔离身份并由独立复核方确认。因子已有影子天数时需 factor_report_id 与同范围质量报告及授权一致，整体天数不直接借用。停牌保留名单，停用该股。原始外部凭据由独立岗位审验。参见[链路用例](../../tests/m2/test_shadow_contract_qa.py)、[事件复用](../../tests/m2/test_previous_admission_qa.py)、[逐格交接](../../tests/m2/test_shadow_to_slot_qa.py)。

适用 RUN-01.6。工程入口只返回本地计算与候选。现有研究台没有传递合格周包、先验或训练的权限。缺真实原件、复核身份、成熟史或盘中源时，仍按原路停报。不能从研究台的摘要还原审签包。本版不连接行情商，不计影子日。

## 数据如何交接

1. 阶段一的同类面板按主分类及已审核权重冻结。调用 [cohort_parameters](../../src/trading_system/reviewed_fit.py) 重算隔夜均值、方差和双斜率。聚合表仅用于同类核对。阶段二 [build_baseline](../../src/trading_system/reviewed_fit.py) 从同版面板剔除目标公司，严格按[分段基线](segment-baseline.md)估计，另验完整 22 日、同一调整和会话口径的 HAR。半日市用交易所收盘。报告对象只用于审核，payload 才对应基线契约。
2. [事件响应](event-curve.md)按完整已核库、交易时钟和公告身份复算。独立审核方在周度环境调用 verify_weekly。逐件核同类、分段、历史观察原件摘要、审批范围与各条曲线。回执为 weekly_digest，只跨边界传同类、基线和响应原件及独立核准的输入和结果摘要。摘要仅作比对，不能证明审批人或来源。需独立认证审核者、原件与外部引用并复核历史完整性。
3. 三个不同的生产/接收角色经 [part1](../../src/trading_system/part1.py) 核 M0 信封、用途、时钟、快照引用、消息集合和有效期。weekly_review 含 input_digest 与 reviewed_digest。只核本轮影子版本，规则为 RUN-01.1，参数为 RUN-01.6。缺新回执沿用旧路径，R04、R01 旧阻断仍在。阶段三可重算同类统计，不可访问标签、训练或已实现收益。Agent 3 交付仍须通过双增量及覆盖、复核、原件查验，不能以空事件冒充完整。
4. 独立结算进程按[校准台账](../../src/trading_system/band_history.py)逐个交易日重算，不给每日角色原始历史。入口 interval_report 的历史对象以 instrument_id、rv_basis、version、entries 绑定序列。交易日历从历史首日前一交易日连续到当前目标日。每一日有 session 以及经核缺口 gap_ref 或 issue、previous、outcome、matured_at。历史发行物必须可核版本、发行钟、对应检查点、前收、两段均值、最终区间、IV 模式及原始引用。previous 和 outcome 是同证券、同复权、币种和交易场所口径的已完成日线。履历由独立台账核实，改签或后补不能充作事前发行。外部核准摘要按 canonical([history, sessions]) 求哈希。跨关只交脱离原件的报告和独立摘要。
5. 每日角色按 [build_shadow_prior](../../src/trading_system/shadow_prior.py) 核对最新检查点、已完成前收、独立参数估计、信号强度与波动贡献佐证、两档报告、完整日内份额和历史分位。输入 handoff 是第 3 步参数，review_material 绑定周单、每日结果、前收、原始输入摘要、证据与区间摘要。未审 HAR 到波动率的转换、负向和成交量加载须停，不能把 HAR 水平当预测或缺失加载填零。由复核人查实际模型报告和贡献原件。证据不完整时无卡，有合格点预测且只缺校准史可返回待封存点。输出不是已发行记录。之后的[盘中处理](../M3/factor-delivery.md)另审六分钟目标、规则表与三路来源。

## 计算及边界

两个独立目标分别是前收至开盘、前收至收盘。中心分别为隔夜均值和隔夜加日内均值。误差取各自实际对数收益与既发中心的绝对差，单位 bps。只在已知的结果上推进，后到结果按交易日序等齐，不能重算旧区间代替原件。冷启动仅允许事前留痕的点误差进参考窗，禁止据此计算覆盖或推进 ACI。第一次成窗后须逐条核既发最终区间，实际覆盖按最近最多 120 次已发行完整区间计算，分 IV 开关与样本数，零分母留空。每目标独立自适应，90% 包含 80%。[原始 ACI 文献](https://arxiv.org/abs/2106.00170)提供方法参考，本系统的截断、有限窗、冷启动及延迟处理均需独立实测，无覆盖保证。

[参数表](../../config/parameters/README.md)记录规则和敏感性。回归包括冻结原件交换后均值不变、未来复核、同组样本不足、两个目标互换、跳过历史日、早盘版本落后、回填与首次校准、盘中市场源故障。依[环境说明](../../tests/contracts/README.md)安装受验依赖后分别执行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m2` 和同命令的 tests/m3。测试是算术与契约边界，未证明具备真实发行史、独立复核签章、样本外优势、实时吞吐或上线许可。
