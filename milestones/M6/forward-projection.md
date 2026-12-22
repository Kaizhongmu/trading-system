# 从封存回执重算首日前的本机对账

[只读投影](../../desktop/forward_projection.py)供[前瞻运行](forward-session.md)的开跑草稿使用。适用于前一个交易日收盘后、休市期间或计划首日开盘前。报告时钟取自实际复核结束时，盘中记录保留原核查时间。没有轮询、采集、训练、下单、写账、授予资格或增加天数的入口。

## 本机调用

在已配置项目依赖的仓库根目录运行，导入路径需包含仓库根目录和 src。下列变量均由独立核验的本机调用方提供。只向报告传递脱敏后的返回值。

```python
from desktop.forward_projection import project
from desktop.shadow_report import render

summary = project(
    book, anchor=anchor, seals=seals, confirmation=latest_safety_confirmation,
    history_root=history_root, prices_root=prices_root, news_root=news_root,
    apple_key=apple_coverage, web_key=web_access, merged_key=merged_review,
)
html = render(summary)
```

调用方按[报告保存说明](shadow-report.md)在本机仓外独占目录新建 HTML。失败只返回 FORWARD_PROJECTION 加阶段名。不要将异常内部对象、路径、受控输出、原件或日志放入仓库。若正在追加新账，应使用另行核验的新锚重读。不得改写旧记录、退回旧批次或用空值冲掉错误。

## 先由本机调用方确认

- book、seals、history_root、prices_root、news_root 为仓外非同步的真实绝对目录。保持本人独占权限与复核期间内容稳定。anchor 为独立保管的最新主账计数和链头，confirmation 为最新 safety 记录落盘后的完整回执，含独立保存的 seal_pin。不可从待核目录临时反推可信摘要。核验方另行对照原始预测日志、运行封存及范围，投影只核账中已封存的格表和见证，不直接读取原始 SQLite。
- 确认当前仍为未开始计天的研究草稿，采集日尚未完整验收，未制作或批准盘前先验卡、盘中模型、分钟来源或新闻准入，未验证独立备份。确认所有未结缺陷不影响本次复核。新状态若未写入本账，投影不会自动发现。已有训练、基准结算、准入、有效日、计天签件或其他未支持情形时停用本入口。
- 三个 key 是本次新闻清单里各自唯一的相对路径，依次对应 Apple News 七刊阅读覆盖、分来源 Web Search 请求、双路合流结果。调用方核实入口身份、请求与失败回执、两份原始 JSONL 所属渠道及实际读取途径。来源摘要只能证明字节一致，不能证明查阅者身份或用量。清单路径及中间目录禁止软链接。不要在复核期间并发替换文件或目录。

## 复算边界

1. BOOK 以外部锚从头核 [live_book](../../src/trading_system/live_book.py)，只取各类最后一件。核对过程中存在 daily_anchor、daily_outcome、计天记录、正的 day_credit、非停报检查点或不支持的账目即停止。CUTOFF 再核同一锚及开盘时限。
2. DRAFT 复核草稿标志、无训练版本、登记摘要和三目标相同的标的范围。以空记录、无可信签件重算[原报告与当前进度](live-streak.md)，原报告逐字段核同。仅接受首日前的 NOT_STARTED，及首日开盘前仍无已收盘日的 OPEN_SESSION。跨纽约午夜重核，读取途中触及计划开盘时刻即拒绝。采集日、基准误差日、配对日、共同有效日和当前连续日均为零。
3. HISTORY 按主账原参数重读[长短窗](../M1/history-panel.md)，要求整份结果规范字节相同，所有预期成员均有两路回执。长窗列示每项最少和最多交易日。核对分母为短窗总行数，分子为相同标识、日期和原价字段全部核同行数。两次请求同源，未复权，不能作为盘中已知价格。
4. NEWS 逐件复读并核摘要，按两路原始摘要定位原件，用原截止和各路失败明细重算[合流结果](../M1/news-routes.md)。整件及单独保存的 access 汇总都要一致。只支持无签审合并且准入为零的路径。七刊按首屏有卡片入口和点开次数计，网页按至少一项有返回的来源和逐次请求计。正文仅统计 observation 为 body 的记录，complete 算全文，partial 算局部，其余为线索。按原观察记录计数，修订保留，不能解释成去重事件数。入口有返回不保证有正文。
5. SAFETY 对照最新见证和主账原行，按核查当日交易日历和草稿范围重建截至当时已结束的两分钟格。只接受未观察与停报互斥且完整覆盖、无额外格、未计天、独立备份仍待核的记录。原始 observed 包含停报，页面的其余实录与异常均为零。停报不表示给出了零收益预测。

定向测试使用仓库验证环境运行 `python3 -B -m unittest discover -s tests/m6 -p test_forward_projection.py`。仅使用合成文件、隔离账本和受控时钟。
