# 两路新闻的本机核对

[news_routes](../../src/trading_system/news_routes.py) 在采集之后运行。分别保留 Apple News 深读与网页检索原始清单、失败日志、每次调用的计量和凭证。缺实测 token 明记不可测，不从耗时推算。只读本机记录，不访问网络、触发模型、签发消息或计入有效日。

## 输入与留档

调用 merge_routes(apple, web, cutoff=截止时间, failures=失败记录)。前两个参数为各自未经重写的 UTF-8 JSONL 字节。空路传空字节，保留 gap。每行应包含以下字段。

- article_id、正整数 revision、publisher、title、locator、first_seen_at、channel。后者严格对应 Apple News 或 Web Search，网页另需 HTTPS source_url。七刊按真实刊名记录。传入方负责核阅读凭据，写入渠道名称不能证明实际操作。
- evidence_level 为 body、headline、lead 或 title_or_snippet。只有 body 同时要求 body_seen_at，其余留空。coverage 按实记 partial 或 complete。保留摘要、观点、日期原文、公司与领域标签等原始字段，索引摘要不能作为正文使用。
- credibility 沿用事件库四级。官方、媒体、本人账号、二手转述依次为 official、media、first_party_social、secondary。网页转载标记 syndication 及 syndication_unverified 按二手处理。trade_press 保留原等级等待核定，不默认晋为主流。渠道和域名不决定可信度。
- 精确首发才同时填 published_at 和 exact 的 time_precision。首见、正文实见、可用时刻 available_at、首次可知 first_knowable_at 分开，未知留空。后两项不会由观察时刻推定。时钟统一用带时区的时间戳，晚到数据不得带入旧截止。
- failures 是字典列表或元组，每项含 channel、publisher、reason 和 observed_at。按原观察回执记录，可留请求标识。失败为零只说明未传失败记录。单次查询无结果须与拒绝访问分列。汇总覆盖保守标 partial 或 gap，不代表七刊全量扫描。

## 合并与复验

routes 分路保留原清单 SHA-256、行号、每行字节摘要 ref、原字段和各次失败。行摘要不含换行，整批摘要含换行。修订按渠道及文章标识成链，保留各版，旧版不可顶替最新标题。summary 按观察行统计，并列缺当版正文的刊名。admitted 恒为零，未签审条目一律不供业务。

默认每条单列。即使 dedup_key 一致也只列 candidate_matches。标题、网址、相同事件和跨公司关联不证明同稿。需由独立岗核对原件、来源、修订及转载链，按原清单给出 bindings 元组，每项为行摘要、原稿 ID、原稿版本 ID 三元组。用 binding_digest(苹果清单摘要, 网页清单摘要, bindings) 规定核验预像。经独立渠道取得 verified_digest 后两者一并传入。更换任一清单或映射须重验。已标 pending_relation 的关联线索不得作为同稿合并。groups 按同稿同版归组，保留每一路引用，review_first 仅表示待查正文顺序。

进入业务前仍需独立核准来源、时钟、使用范围、正文和修订，按[新闻契约](../../contracts/news/README.md)通过 communicate 走原有登记。禁止把本机诊断包当作消息、审核或时间证据。

运行 python3 -B -m unittest discover -s tests/m1 -p 'test_news_routes.py'。覆盖空路、错路、标题、无首发、晚到、同稿转载、同题异稿、修订及绑定冲突。
