# 已收盘原价的分段训练

HIST-02 是[收盘初训](closed-training.md)之后的探索性研究。它只核算同一组已完成交易日的分段参数和误差，不重新挑选时间、行业、股票或倍率。数据用途遵循[来源许可](https://getmarkethistory.com/docs/can-i/)。所有输入、输出和实际参数都留在本机。

## 先后次序

1. 先以外部保管的指纹核对原训练报告和方案、原主账、独立验收、留出封签和日历。实验清单由程序中的 _SPEC 与 at、report_pin、reference_qa_pin、reference_merge、protocol_sha256、holdout_seal、reference_dates、source_panel 组成，依次绑定制定时刻、前次报告和验收件、合并提交、原协议、留出回执、原验证日及来源面板。登记在查看分段指标之前。原收盘研究和这次分段研究使用相同日期，不再算独立检验。
2. [研究入口](../../src/trading_system/segment_testbed.py)重跑原报告，逐件复核长短窗，读取原价开高低收与量。所有标的和比较基准都必须覆盖完整交易日。复权、历史可得性和停牌状态未经核实，不能构造正式面板。当天只按交易所实际收盘时钟判断是否完成。
3. 对每个目标日 i，取 i−23 到 i−2 的 22 个交易日，得到 21 个相邻开收收益。[原价窗口](../../src/trading_system/segment_research.py)只消费这 22 日。i−1 的收盘只用于标签，目标日及以后的开收价不参与拟合。既有[分段基线](segment-baseline.md)与研究路径共用参数计算。正式路径对面板、投递资格和签件的检查保持不变。
4. 同类中剔除本股，以剩余个股的等权隔夜收益估计市场与板块双斜率。用同类 21 日及个股 7 日按精度收缩隔夜残差均值、日内均值和隔夜残差标准差。只有一家同类则保留 SINGLE_PEER，组间方差不可识别。禁止用事后评分。缺少同类、窗口断开、共线或零方差时中止，不单独跳过难算的目标日。
5. 估计结束才读取目标日。收益采用对数基点。先算前收到开盘，再扣除冻结双斜率乘目标日实际 ETF 隔夜收益，得到事后隔夜残差。直接用开盘到收盘作为日内标签。检查两个未扣除的分段收益之和等于原收盘收益。每个日期都须与原实验的边界和标签一致。最后一组参数只描述截至最近完整日的拟合，不重算更早得分。
6. 逐日先在目标之间计算 MAE、RMSE，再按日等权。零收益对照使用同一标签。仅隔夜残差另给同一尺度的高斯自然对数密度差、正差天数和六段摘要。没有用真实 ETF 结果提前修正预测。[事后评估与事前预测](https://otexts.com/fpp2/regression.html)需区分。未估计完整隔夜总收益、日内密度或 HAR，未检验成本、三基准和显著性。没有新留出、签发、晋级、调仓或影子日。

## 本机复算

所有路径为规范绝对路径，指向仓外 0700 的私有目录，文件为 0600。命令参数依次为主账、最新独立外锚、原协议、计划、原始历史目录、收盘训练结果、对应监工验收记录、单步留出回执和封存件、独立分段方案及输出。标准输入为按行保管的外锚文件摘要和分段方案摘要。复验须另传已生成报告的独立摘要作第三行。新建不覆盖，失败不采用部分输出。

```sh
PYTHONPATH=src python3 -B -m trading_system.segment_testbed \
  "$BOOK" "$CURRENT_ANCHOR" "$PROTOCOL" "$PLAN" "$HISTORY" "$TRAINING" \
  "$QA" "$SEAL" "$LOCK" "$EXPERIMENT" "$OUTPUT" < "$PINS"
PYTHONPATH=src python3 -B -m trading_system.segment_testbed --verify \
  "$BOOK" "$CURRENT_ANCHOR" "$PROTOCOL" "$PLAN" "$HISTORY" "$TRAINING" \
  "$QA" "$SEAL" "$LOCK" "$EXPERIMENT" "$OUTPUT" < "$VERIFY_PINS"
```

沿用项目校验环境。单测运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m2 -p 'test_segment*.py'`。核目标日 ETF、开盘和前收扰动，后续数据不可访问，单同类与样本断口，原许可路径及摘要。对原提交和重构提交的数值输出应使用同一浮点环境进行复核。
