# 契约验收案例及预期 · v1

Mu 已明确批准以下五组及其预期，按 Q39 冻结。变更须另起版本和变更单。这里只登记核对规则和允许公开的元数据。对应材料单独保存在受控本地，校验针对核查记录的文件字节，不能冒充原文哈希。未经授权不得上传实际样本或运行数据。

| 编号 | 核查范围 | 精确预期 |
|---|---|---|
| C01 | NVIDIA 2025-02-26 [IR](https://investor.nvidia.com/news/press-release-details/2025/NVIDIA-Announces-Financial-Results-for-Fourth-Quarter-and-Fiscal-2025/) 和 [SEC 99.1](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000021/q4fy25pr.htm) | 两个来源去重。限定财报、指引两项，共用母事件，两个不同子事件，重读计数不增 |
| C02 | LENSAR 2025-05-08 [原附件](https://www.sec.gov/Archives/edgar/data/1320350/000095017025066375/lnsr-ex99_1.htm)、[更正说明](https://www.sec.gov/Archives/edgar/data/1320350/000095017025066893/lnsr-20250508.htm)和[更正附件](https://www.sec.gov/Archives/edgar/data/1320350/000095017025066893/lnsr-ex99_1.htm) | 同一财报 ID，两个修订版本，保留旧值与适用时间。更正不可覆盖历史 |
| C03 | [NYSE 2026-11-27 早收](https://www.nyse.com/trade/hours-calendars) | 股票 13:00 ET 收盘。两分钟格的最后完整六分钟窗始于 12:54。12:56 起不得正式发六分钟预测，13:00 起按盘后处理 |
| C04 | 匿名 | 同一交易的不同监管主体与不同动作分别登记，保留关联，不判方向 |
| C05 | 匿名 | 仅见更新时间，首发未知。待核，不定交易时段、方向或正式预测 |

案例仅用于结构与业务边界审阅。SEC 受理、文章更新时间及核查时刻都不能替代最早首发或生产首次可知。没有行情回放、实际模型预测或样本外成绩。后续真实停复牌、盘中事件收益、假日延续和故障样本须另行核实。
