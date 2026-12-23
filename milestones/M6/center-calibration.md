# 六分钟均值校准与时段增量

复用已有训练、校准、[风险研究](risk-bands.md)和[研究台](policy-intervals.md)。本次只改变研究用预测中心。方法、敏感性、原始文献与风险见[取值表](../../config/parameters/README.md)和[决策](../../DECISIONS.md)。

## 受控运行

1. 先复核原开发前缀的价格链、分钟预测、结果、交易时钟和独立重载凭据。单独冻结 HIST-24，方法取 center_study.METHOD，来源和开关见 center_replay._context。登记时间必须晚于父研究的核验。原始数据、收件记录、摘要及目录全部保留在本机。
2. center_replay.run 接收 protocol、pin、parent、calendar、clock_pin、output，可用 on_month 取每月回执。parent 含 protocol、review、source 和 prices。仅打开当前日允许的前缀。每次先写当日参数，读同日已发格，先封存新预测再读对应结果。每格仅消费自己的原始预测。按原格末核六分钟终点。未满窗、短市、档案缺失和部分结果留痕，仅完整日进入后续更新。零预测不报方向命中。报警与版本均为研究记录。
3. 用同一组输入和外部 summary_pin 运行 restore，必须从源逐件重载。另存独立见证，含原始登记、时钟、头尾摘要、末态、文件数、有效日期、先后核验计数和用途开关。原始预测不可覆盖。只留聚合成绩的环节须同时使用独立的末态摘要，不能自行从待核汇总取值。末两日留在待成熟队列，不得将末态直接拼接到后续真实日期。
4. 在独立空目录用 center_reports.render 输入 source、summary_pin、state_pin 与 output。verify=True 复验整套离线报告。以同一组外部见证交给 desktop.center_view.overlay。传入父页面、父包 replay 字段以及有序的研究目录、汇总摘要、登记、登记摘要、复演见证、见证摘要。将输出摘要和原引用交给 refresh_release.create_release 的 center=(refs, projection_pin)。在本机核对父包、原有轨道、逐日版本和覆盖分母。

## 验收与交接

运行 tests/m6/test_center*.py、tests/m4/test_overview.cjs、整库回归与隔离恢复和撤销。重点核最早可用日、历史前缀、跨年、部分日、非重叠格、同尺度对照与时钟。检查四种屏宽及游标以前的可用记录。独立监工绑定最终提交，结论见 PR。[S79、S80](../../docs/defects.md)逐项跟踪。真实的新闻方向、市场自身的独立 beta、可成交价、成本和真 OFI 均不能从中间报价补出。没有独立验证和合格数据不晋级。遇异常回到上一研究包，保留所有旧日志。
