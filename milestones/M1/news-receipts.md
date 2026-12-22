# 每批双路采集回执核对

[核算函数](../../src/trading_system/news_receipts.py)只处理一个已封存批次。先由受控调用方按原件摘要核实同批范围、截止、版本和实际读取途径，按[双路登记](news-routes.md)重跑合流。已独立核对的同稿映射由原合流入口验证。这里不接收外部路径、不读设备、不联网、不修改准入、不发消息、不计天。

```python
from trading_system.news_receipts import assess_run

metrics = assess_run(merged, apple=coverage, web=groups, trace=query_bytes, at=cutoff)
```

merged 为新重算的 merge_routes 结果，支持无绑定和有绑定两种输入。apple 为七刊覆盖字典，web 为按查询组登记的请求字典，trace 为 Web Search 发出与收回记录的 JSONL 原字节。at 是调用方提供的核对时刻，必须带时区。原件及映射的真实性不能仅由本函数判定。

## 逐条核实

Apple News 正文实见时刻、打开失败和首屏观测均须落在本轮起止之间，边界可取。Web 每行正文的原网址和实见时刻须同属一笔打开返回。有状态批只认 read。旧批只能核 open 原网址与返回时刻，仍须标明缺少状态。检索命中、其他网址、空路均不足以证明读到正文。

## 分母与缺口

- apple.planned 是首屏七刊数，covered 是有文章卡片的刊数，first_screen_cards 是首屏卡片总数。attempts 按正文打开场次，failed 取与合流核同的失败记录数。failure_counts 的 subscription、changed_and_subscription 和 other 分别表示订阅限制、列表变化后错开且受限、其他。复合原因只计一次。timing_conflicts 为已登记的时钟冲突数。
- web.planned 和 attempts 都按实际请求计，covered 只计返回至少一个网址的请求。检索与打开分别在 search、open 给出 attempts、covered、failed 和 failure_rate。每次发出和返回按唯一 k 配对，允许交叉返回。每个请求只属于一个查询组。查询组、网址数、请求次数都不能充当出版方数量。
- Web 的失败按网址列表为空核对，忽略历史 empty 标志。逐件对照合流中的组名、时刻、原因和可用的请求编号。带状态的检索只允许 index 或 empty，打开只允许 read、denied 或 open_failed。failure_counts 中的 empty、denied、open_failed、unknown 合计等于 failed。旧批缺状态时仅能确认有无返回，未返回归 unknown，gaps 列 WEB_STATUS_UNRECORDED。其余类别表示已确认次数，不能据此推断旧批没有拒绝。
- 两路分别按 coverage_rate = covered / planned、failure_rate = failed / attempts 计算。分母为零返回 None。full、partial 和 leads 按本路每个 article_id 的最新记录计一次，前两者要求实见正文。翻页、修订和同一请求的多个 URL 不会直接增加篇数。body_publishers 为实际看到当版正文的出版方名数。原登记应以相同文章身份保存同稿多页，不凭标题推定同篇。两路指标不能相加推断独立稿件总数。
- gaps 还可能包含 NO_WEB_REQUESTS、NO_APPLE_OPENS、APPLE_TIMING_CONFLICT。证据互相冲突时拒绝整批，只返回 NEWS_RECEIPT_BATCH、NEWS_RECEIPT_APPLE 或 NEWS_RECEIPT_WEB 阶段码。不得回填缺测或用前批代替。

## 耗时

时钟转为同一时区后按微秒比较，原登记秒数与时间差允许相差至多 1 毫秒。两路 elapsed_seconds 各自按首尾时钟复算。apple.reported_seconds 保留已核原读数。web.request_seconds 是逐请求耗时之和，active_seconds 是请求时间段并集，剔除空档及重复时间。wall_seconds 为两路首尾总跨度，overlap_seconds 为两路首尾窗口交集，overlap_active_seconds 只计苹果采集窗口与网页实际请求时间并集的交集。不能据此推断前台人员持续阅读或提速。没有网页请求时不推算联合耗时。

运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p 'test_news*.py'`。回归使用合成记录，不接触真实内容。
