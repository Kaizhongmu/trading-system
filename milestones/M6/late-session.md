# 尾盘方向检验与连续回放

## NYSE

早段沿用[首段时钟](transfer.md)，末段沿用[后段时钟](early-market.md)。中间年份按 [NYSE 2022 假期和早收公告](https://ir.theice.com/press/news-details/2021/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar/default.aspx)，251 个交易日，感恩节次日早收。三段时钟在年界互查前后相邻交易日，共 1,258 天。无资料日不缩短日历。早收日保留时钟，不能拿短市末价替代下一次的完整前收参考。

受控来源与[早期市场](early-market.md)相同。[聚合数据说明](https://huggingface.co/datasets/voigtstefan/sp500)将纽约时钟保存为 UTC 标签。沿用已审的时间语义、时段末中间价、逐件指纹、原始请求回执、空缺及首次异常处截停。没有复权、竞价成交和净收益承诺。仅核验 MIT 许可的既有聚合档案，不随仓分发。

## 运行

[原文](https://www.sciencedirect.com/science/article/pii/S0304405X18301351)讨论的是首段信号与最后半小时的联系。本项目用六分钟收益另做检验。先冻结 late_factor.METHOD、前序方案、日历、历史版本、数据缺口和[参数](../../config/parameters/README.md)。研究输入使用受控根目录，历史稿件和当年名单缺失时按既有三周及入夜时钟记录未交付，不补事件方向。

1. 在原项目环境中保留原方案只读文件及独立校验值。first 与 last 分别是 transfer_study.prepare、early_archive.prepare 的既有参数。bridge、index、index_pin 是新增年份的本地目录、受控清单与独立指纹。只读固定范围。文件夹名、记录条数与命令返回码均不能代替实际证据。
2. 用 late_replay.run 传入上述参数、protocol、pin 和空的 output。按日先推进已成熟队列、拟合与锁定参数，再打开当日行情。逐一生成基础预测，新增信号只读 10:00 与前一完整交易日 16:00 的中间价。价差、收益、时间和对照都沿用既有计算，候选的下一格不读取未完成标签。先保存预测和全格指纹，随后才计算实际值。未完整日保留已核格，所有训练和校准排除该日。月末以 on_month 接收隔离统计，不接触下一月。
3. 学习岗位核查一项事前登记的连续候选，训练复用原估计与日检验。形状为共同非负斜率，不把夜间统计刷新当正式提案。方向命中只计实际和预测均非零。每日报告重估、系数变化、样本数、缺口、覆盖和风险告警。没有新闻标签时 h 无估计，g 保持中性。没有可独立比较的市场 β、真实 OFI、成交与同步板块证据，不晋级。
4. 用 late_replay.restore 传入原参数和独立持有的 summary_pin。逐件重建原目录并对比计划、日数据、训练、结果、月包、末态与队列。可选另传独立空目录 price_logs，重建全时段基础预测、分布和结果，先存预测再写收盘，验证总数与初次封存摘要，不改变主回放。只在全量复验通过后独立记录完整回执，其 audit 为 HIST-18_FULL_REPLAY，绑定 plan、summary、state、head、checked、passed、eligible 和 day_credit。将回执及独立指纹传给 late_state.load 可快速重建研究参数、精确分数校准与待处理队列。继续重估仍要求原始训练窗，禁止热启正式实盘。
5. 用 late_reports.render 传 source、summary_pin、另一个空的 output。复验加 verify=True。比较月表、缺口、年度检验、得分与分母。价格对照记录、每日报告和月报留在本机。运行 tests/m6 下 test_late_factor.py、test_late_state.py 和全库回归。独立监工另验时点、主检验和实际重载，代码回滚只用隔离恢复与撤销，不撤写已有预测。
