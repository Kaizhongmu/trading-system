# 六分钟预测幅度校准

[分时归因](score-attribution.md)显示近期原预测均值在几个时段都落后于同风险零预测。本次固定已经签发的风险尺度与预测方向，检验减小幅度能否改善对数分。只读已看过的市场中间报价开发段。缺同步个股、可信历史新闻、独立市场 β、成交成本和真实订单流。禁止用于晋级、下单或抵扣前瞻影子日。

## 事前登记与时钟

[参数表](../../config/parameters/README.md)列出主项与敏感性。按 [NIST 正态密度](https://www.itl.nist.gov/div898/handbook/eda/section3/eda3661.htm)，均值从零改成 aμ 而标准差 s 固定时，每格对数分差为 aμy/s² − a²μ²/(2s²)。完整收盘后仅需保存两个日平均数 C 和 D，分别为 μy/s² 和 μ²/s² 的均值。缺格日保留可配对结果，不参与拟合。每个交易日先释放截至 T−2 的成熟记录，取最近 252 个交易日位置。至少有 60 个完整日才估计。把 ΣC/ΣD 截断到 [0,1] 再乘 n/(n+先验日数)，零能量直接取零。无截距，不反向。

先做父档案完整性核验，只向时间循环传日历、摘要与设置。每格沿用原签发均值与尺度。先冻结当日方案及自适应区间，再接入实际收益。两分钟和六分钟抽样来自相同交易日。复用 Learning 规则标识与 Training 的按日配对检验、五阶 HAC 和整族 BY 校正。全期和近期、两种步长、三档先验对两个基准共 24 项，含不可估项。主项为近期全部格主方案对同尺度零收益。零差时不报伪显著性，无方向票时命中率留空。

## 本机复验

1. 用受控目录内已核的 HIST-27 五元引用和登记文件构造 `args = dict(refs=prior_refs, protocol=plan, pin=plan_digest, output=empty_dir)`。固定方法、父摘要、父末态、父复核凭证、模块、设置与登记时刻。
2. 调用 `amplitude_replay.run(**args)`，按日写签发、核对和状态，按月保留摘要。另进程用 `amplitude_replay.restore(summary_pin=summary_pin, state_pin=state_pin, **args)` 重跑并核对目录、日序、末态和访问记录。复核凭证在输出树外，核对登记摘要、报告、末态、清单、日数、检验数、限制及复验时间。
3. `amplitude_reports.read((args, summary_pin, state_pin, proof_path, proof_pin))` 重建报告。使用 `pages` 生成本机逐月曲线。研究台经 `create_release` 载入独立核过的展示摘要。原实钟快照保持原时间。
4. 在项目根目录运行 `PYTHONPATH=src:. python3 -B -m unittest discover -s tests/m6 -p 'test_amplitude*.py'` 及 `node tests/m4/test_overview.cjs`。独立用父日归因反推倍率及两组对数分差。计时仅交错比较相同输入上重复拟合逐格与日统计两条路径，排除读取、区间更新和界面，不能外推为全系统提速。

近期主项未胜过零收益。保留原版与研究候选，见 [S95–S97](../../docs/defects.md)。本机复算与研究台只保存匿名汇总到受控目录，公开仓无真实样本。
