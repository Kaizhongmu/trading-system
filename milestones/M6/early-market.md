# 较早年份的市场回放与样件时间轴核验

两项使用分开的只读计划、原件、回执和输出。历史重放不读取另一项的文件。保留现有正式日历、前瞻账、冻结试验及发布边界。研究汇总及模型仅留本人本机。

## NYSE

以交易所母公司公布的 [2021 年版](https://ir.theice.com/press/news-details/2021/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar/default.aspx)和 [2022 年版](https://ir.theice.com/press/news-details/2022/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar/default.aspx)为依据。历史日历单列两年全部休市与早收，核前后交易日、夏令时及两年连接。使用本次实际登记时间作为日历回执时间。预测时钟只在模拟中前移。原实钟入口仍拒绝早期日期。

预定时点仅取联储在 [2022 年](https://www.federalreserve.gov/newsevents/pressreleases/monetary20220624a.htm)与 [2023 年](https://www.federalreserve.gov/newsevents/pressreleases/monetary20230623a.htm)公布的下一年会议安排。参见[声明与记者会时间](https://www.federalreserve.gov/newsevents/pressreleases/monetary20130313a.htm)和[逐场记者会安排](https://www.federalreserve.gov/mediacenter/files/FOMCpresconf20180613.pdf)。会议延期、意外动作和实际发布时刻不会追溯改变预测。2024 年 11 月按预告的周四处理。

## HIST-12

- 来源为[公开档案及其字段说明](https://huggingface.co/datasets/voigtstefan/sp500/blob/main/README.md)的固定版本。原目录只读 README 和清单及两项回执。在独立目录按固定包核日期、路径、摘要、字节、行数、ET 墙钟、截断、收件及计划顺序。只对完整常规日生成反馈。档案、下载、日历三个层次分别核对。早收日可列入档案清单，排除在常规日下载名单之外。缺档或截断保留当日和已发格，不能在预测前按全天质量筛选。短市与数据中断区别登记。
- 使用已有[挂量配对](depth-replay.md)、[时段尺度](slot-scale.md)和[日程窗口](scheduled-risk.md)的模型与算法。2023 年从空状态积累，达到阈值就开始封存和反馈，2024 年直接接上。运行前协议已经锁定。较晚时期的研究知识参与了方法选择，结果仅为压力复算。禁止将此路径接入原测试或实盘。不得用中间报价替代股票成交价、市场对照或板块。
- 每次开盘前经原有整理窗口和三周审核检查证据。此范围没有可逐时点核验的公司材料。缺口、无正式评分与先验未发均留痕。首次交易日前夜保留上年历史不足。日程仅用于研究风险倍率。盘中各特征取格末以前的前缀。整批离线模拟按先封当日逐格预测再揭示收盘标签的顺序执行。重叠六分钟收益逐日配对，标签缺失不填零。历史挂量中心化仅用此前的常规交易日，回归、风险和区间分别执行既定隔离。跨年、节假日和缺档都不改变 T−2 上界。
- 夜间调用旧研究候选及 Training 日检。未建立正式先验交付，不能签发 Learning 建议、替换 g 或估计 h。区分含初训的拟合次数、版本数、新增配对日、重复复核和实际风险反馈。候选在预定日不足十个独立日期时仅作描述。所有期末校准队列和未成熟状态一并封存，最后两日不提前生效。
- 以 `early_replay.run` 传入只读方案与独立摘要 protocol / pin、原说明目录与清单 original / original_index、早期独立原件与清单 earlier / index / index_pin 及空的本人独占 output。外部另存 summary.json 的摘要。使用同样的路径与摘要调用 `early_replay.restore(summary_pin=..., **inputs)`，复算全部文件后才能使用研究状态。再以 `early_reports.render(source=..., summary_pin=..., output=...)` 生成 24 个月的报告和总览。输出为新目录，verify=True 逐件核对。报告读取只限本次汇总，按年展示，不能合并预热和压力段作主检验。

## HIST-13

[FirstRate Data 免费目录](https://firstratedata.com/free-intraday-data)与[许可](https://firstratedata.com/about/license)按取得时网页另存。仅限本人本机内部核验，不再分发。目录所写日期与实际文件时间可能不同。下载只取明确列出的链接，由互不相同的一个股票、一个板块 ETF 与一个市场 ETF 组成。ETF 的时钟不代表指数授权或行情质量。

1. 使用 `archive_axis.audit` 传入单独的只读协议 protocol 和独立摘要 pin、逐份回执摘要 receipts、原件目录 source、实际核对上界 observed_at。协议冻结链接、顺序、时钟范围和用途。若时间与原冻结期交叉，封存目录不读、不改、不给模型访问。对新样件仅验证 ZIP 完整性和时间戳字段，解压后数值列不转为文本、数字或标签。
2. 保留 ET 柱首，拒绝逆序、重复、歧义时间和未闭合柱。日期并集按常规和早收时段生成位置，夜间保留原日期。前两根已结束分钟与其后六个分钟戳独立计数。后者只在事后统计，不能反过来筛掉已具备的输入。另核五分钟戳，禁止填补一分钟缺格。全部同期时点均齐也不构成实收、可交易性、价格核验或前瞻日。按用途隔离，不能把数据缺口当作市场信号。

## 验收与交接

定向运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m6 -p 'test_early*.py'`。包含合成结构反测，不把回归样本当作业务结果。实际验收核两个原件目录、时点前缀、跨年反馈、逐月图、提前与整点拆分、末版恢复。全量测试和独立复核绑定合并前提交。隔离克隆演练撤销和恢复，真实前瞻账及旧报告不变。
