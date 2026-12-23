# 日频组合的逐日复演与交接

**S76 复核。** 完整恢复与所有仅读取路径分别检验。用独立留存的复演见证核实外部依赖，再用 replay_terminal 核末态开关、两日反馈摘要和发行项各自的 ACI。增加改签后的反例。参见[缺陷台账](../../docs/defects.md)。

## 研究边界

比较四种日频均值。新组合在同一个高斯分布下给出加权点预测，逐只保留已签发的原联合波动率。对照包括原始三路、同风险零和市场、原联合、等权及漂移。按完整日等权，跨年延续模型。两年均属此前研究过的原价历史，名单事后选取，未通过完整复权、成交或前瞻验收。参见[决策依据](../../DECISIONS.md)、[参数与敏感性](../../config/parameters/README.md)、[只读前缀规则](daily-tuning.md)。

## 数据、恢复与复核

1. 在本机私有目录准备 HIST-17 的登记、摘要、S68 复演凭据、时钟索引和逐日原件。统一使用外部保管的指纹。仅使用开发段，标签禁止提前打开。校验当天预测后，由 daily_tuning 内部观察口先保存组合预测及版本，再核原收盘，评分后保存反馈。当日只使用 T−2 及以前的反馈，末两天仍待学习。父流程的常规入口不启用观察口。
2. 用模式 0400 预先锁定 HIST-21 的 schema、registered_at、method、plan、summary、receipt、scope、time、dates 以及 daily_pool_replay.LIMITS。method 取 daily_pool.METHOD，各项父指纹与 S68 相符，dates 为有序开发日期的规范摘要。plan、summary 和 receipt 分别指向父登记、父汇总和复演见证。
3. 将子登记路径与摘要、原先 daily_tuning.run 的参数字典、父见证和子输出目录传给 daily_pool_replay.run 的 plan、pin、parent、receipt、output。逐日写入新目录，按月回执。中断后从头重建并逐件比对，不能覆盖不同字节。通过外部锚和 summary_pin 调用 restore，重新执行整个验证，重建 ACI、成熟窗与待学习队列。核对访问次序、每次开盘签发在标签之前及未访问保护期。复验不改变原件。
4. 用 pool_review.review 生成两路 S39 诊断与逐日 CSV。pool_reports.render 在新目录生成月报和总览，再用 verify=True 逐字节核。检查附加诊断未回写模型。分数差以候选减对照，命中以预测和实际均非零为分母。留出和真实影子口径不变。
5. Dashboard 从经核的[风险校准版本](risk-bands.md)读取匿名父投影。pool_study.overlay 需要应用页、父清单 replay 段与六元组，依次为输出根、汇总摘要、登记路径与摘要、复演凭据路径与摘要。见证须绑定日序、训练截止、待成熟、文件和输入顺序。发布用 refresh_release.create_release 的 pool 参数传六元组及匿名投影摘要。旧轨道继续可读，拒绝重复叠加。响应式页面只显示游标以前的累计和当日已核结果，跨年累计重置，禁止界面暴露完整标的、样本或收盘值。
6. 验收看 tests/m6 下 test_daily_pool、test_pool_review、test_pool_reports、test_pool_study，以及 tests/m4/test_overview.cjs。独立监工将复验固定到提交，完整自测、回退及 QA结论在对应 PR 记录。代码故障用 revert PR，研究故障退回上一受验包，原始账不可覆盖。
