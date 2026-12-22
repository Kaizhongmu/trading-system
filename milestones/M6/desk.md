# 一次本机影子检查和复核

## 入口

从项目根目录调用 Python，依赖同 [M6](build.md)。输入为本机仓外、非同步、本人独占目录内的计划。目录权限 0700，输入文件 0600，不跟随符号链接。计划摘要通过标准输入给定。不可在仓库放业务材料、投递文件、日志、审核签件或排查截图。

```sh
PYTHONPATH=src python3 -B -m trading_system.desk "$PLAN" < "$PLAN_DIGEST"
PYTHONPATH=src python3 -B -m trading_system.desk --verify "$RUN_FOLDER" < "$RECEIPT_DIGEST"
```

第二条核验由外部留存的 receipt.json 摘要选中的本机运行。无预置样本。首次使用仅核工程可运行以下命令。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests/m6 -p test_desk.py
```

## 私有输入契约

- version 对应 [run-v2](../../config/parameters/run-v2.json)，batch、list_version 和 effective_session 固定研究批与生效日。review、index、evidence、articles 和 ledger 各为相对文件名与小写 SHA-256 的二元数组。candidates 指向原始候选根目录，按 index.approved 的顺序重建原 [Mac 包](../M4/mac.md)并逐字对照。evidence 绑定原索引、复算四季与上年同期、检验 T01 分档。不扩大原试阅有效期。
- articles 为逐行原始登记，ledger 按 article_id 绑定行摘要、定位、证券与观察时点。report_through 是该输入的核查截止。缺首发只留线索，确切首发晚于首次可见时拒绝。标题不可作方向。全程不外发研究材料。
- market 指定市场参照，comparators 为附加参照，sector 按主分组指定板块参照。prices 指向[已核日线回执](../M1/feed.md)目录。directory 可绑定[证券目录](../M1/symbol-status.md)及批次摘要，过期时当前状态未知。output 是独立的持久运行目录。命令本身不联网，不触发新任务，不内置客户时钟。

## 运行顺序与语义

1. 验证输入后锁住运行目录，将每次旧收据末笔与 [SQLite 链](journal.md)逐一对照。日志不全、出现未封存运行或旧账回退时停止，保全证据。独立副本的外部锚点仍不可省。
2. 通过 M0 communicate.envelope 地址、版本、父件、可用时间与正文摘要验证消息。日历到数据、Agent 3、Part 1 与 Part 2。日线分别送 Agent 3 和 Part 1，复用同一回执。Skill1 只送登记，Agent 2 送暂定分，Agent 3 送新增列。分层收盘观察、原价日线和新闻线索只绑定审阅附件。
3. 断源或模型未验证时，质量报告发给盘中岗和复核岗。只对扫描时已结束的当前格写 NO_PREDICTION，超十秒和超二十秒逐级标记。已停报的同格保留首笔，严禁回填此前缺格。非交易时段不造格。实时页不接受这份材料。
4. 将只读复核说明绑定于 communicate.view。输出 messages.json、review.json 和最后写入的 receipt.json。收据包含代码指纹、输入固定摘要、首次与结束时间、账本头、缺格和文件摘要。核验命令逐条核收件人、版本、依赖、正文、附件和停报数量。原研究材料封存时间与本次运行时间分开。
5. 只将独立核验过的 review.json 及其摘要交给 Mac 本地构建。宽窄屏逐家公司查六个页签、图表首位及键盘移动、试算复位、输入失效清空、禁止外网请求和三页隔离。交付包不随仓库分发。

## 复验与故障

首轮本机逐件勾对原始日线、分发去重、消息摘要、停报、SQLite、候选试算及图表行为。新一轮已实测上市目录与停复牌核查，复读先前账本及本轮封存的消息。原生核验及浏览器 1280、390 两宽度通过。详见[缺陷台账](../../docs/defects.md)。计数和原件保存在本机。测试中的隔离输入只验边界。缺当前分钟源、先验、成熟评估、真实深度或独立副本均不虚报。单次检查不会建立定时服务，也不能证明有效交易日。
