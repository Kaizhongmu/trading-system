# Skill1 · 一次核对同一原表的多个字段

用于 D18、D25–28、D48 的原件核查准备。先读[工作单](operator.md)和[公司口径](upstream.md)。限已获准在本机使用的原件。程序不接网站、不解析任意网页、不算财务值、不填名单评分。目标是一次找全人工须核验的表格位置。

## 派单前

1. 总控逐行比对独立批准的 [Target](../../src/trading_system/triage.py)。所有渠道都核原查询、真实屏、标题与不可变版本。空值不能在派发时补成通配符。有版本时也先核每个来源行，再按原规则判断是否可共享一次读取。
2. 公司岗以 [SourceDocument 和 FieldRequest](../../src/trading_system/statements.py) 描述原件、来源、发行人、版本、用途、原件摘要、披露、可用时刻和研究截止。核查岗从独立凭据给出逐项许可。不得用待核件生成自己的许可。每个请求独占原位置。只在同一批、同一核准组、同一原件与同一截止下共用一次读取。
3. [CellKey](../../src/trading_system/statement_index.py) 逐格核发行人、指标、表、行、列、起止日、期间类型、币种、单位、会计口径和合并范围。时点没有起日，单季、年内累计、全年各自标明起日。期末不得晚于披露的美东日期，披露不晚于可用，可用不晚于截止。

[Regulation S-X 10-01(c)](https://www.ecfr.gov/current/title-17/chapter-II/part-210/section-210.10-01)区分期末余额、单季与年初至今期间。[Form 10-Q 一般说明 A](https://www.sec.gov/files/form10-q.pdf)不要求每财年第四季度另报 10-Q。不能按四份连续表单猜四个季度。[SEC 非 GAAP 问答 102.07](https://www.sec.gov/rules-regulations/staff-guidance/corporation-finance-interpretations/non-gaap-financial-measures)提示自由现金流口径并不统一。保留原口径及合并范围。

多来源的分批收尾可在开单前选择[原件分源封存](field-seals.md)。两条入口均在读件或表流发生进程中断时停单，保留异常，不再取时。

## 操作顺序

- 记录每源实际起点，用 [SearchBatch.from_sheet](../../src/trading_system/search_batch.py) 建一张工作单。仅对已核原件的独立非前台 read 步使用 inspect_fields 代替 advance。无来源起点或涉及主备关系时返回 FIELD_LANE，原票未动，字段步骤不得激活备用。其余路径按原本获准的用途操作。
- requests 按 step.positions 原序，approved 来自独立核查。read 接收原位置，返回现场核实的原件身份、独有回执引用和非空原字节。核对实见身份和字节摘要后立即占用回执。extract 只看这些字节，按原次序交完整 CellKey 流。两项操作必须自行遵守原时限，调用方只能拦截迟交结果，不能抢占阻塞中的回调。
- 扫至末尾才可交回 matches。每个原请求对应一串从零开始的单元位置。missing 和 ambiguous 按原请求位置报告。零命中留缺，多命中保留所有位置，唯一命中仍须逐项对原值。正文、数值与来源引用不出位置报告。字段映射与原表是否相符仍由独立核查承担。
- 只用本批最终 checkpoint。已读最多为 awaiting_registration。原件的读取状态不能证明任一字段可用。真实登记、覆盖和投递各自核验。禁止用部分结果、旧报告或缓存重建许可。

受控核查岗的下一步为[交给公司与接收端的财季证据](fiscal.md)。工作单全部终结后才可以原研究截止调用 field_inputs，在本机交核仅有一个匹配的位置。原件核查和独立审核必须分开。

## 退回与恢复

| 观察 | 动作 |
|---|---|
| FIELD_PERMISSION、DOCUMENT_READ、ORIGINAL_MISMATCH | 查独立表、原件回执和摘要。未核原件不入索引，不替别件占用回执 |
| TABLE_INCOMPLETE、来源或整批到期 | 空表、提取失败或尾行异常均不交前缀。核过的回执继续占用。不得换起点续扫 |
| DOCUMENT_CONFLICT | 同一出版者、渠道、目标、不可变版本对应两份独立核实的不同原件。先后两组均隔离，包含同组别名与普通回执后来实见的同版。原历史保留，最终结果不交引用。其他版独立处理 |
| INVALID_CLOCK | 原时钟失效即停整批。保留已成或已失败项，活动、排队、重试和等待中的备用按缺口交接。核 clock_failed，不再取时或补写结束时刻 |

修复原始原因后由总控按原权限重新核查，不得自动跨批复用。复查[故障清单](../../.agents/skills/skill1-intake/references/recovery.md)。

## 同范围对照

在仓库根运行以下命令。输入仅含匿名位置、日期、边界与不含财务数据的字节。

```sh
PYTHONPATH=src python3 -B -S tests/m1/statement_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_source_scope test_statements test_statement_index test_statement_probe test_document_pin test_batch_clock test_coverage
```

[逐格对照](../../tests/m1/statement_probe.py)的两条路径各读一次、提取一次。8 个请求对照 10 个位置。元数据遍历从 8 次降为 1 次，单元访问从 80 次降为 10 次。5 个唯一、1 个缺失、2 个歧义请求的所有命中位置均一致。未测真实网页、文件读取、解析或端到端耗时。

b125458 对未改和已被改写的非前台请求都可能给待登记回执。[原反例](../../tests/m1/test_source_scope.py)在分派、工作单和原队列回收三处复验。初稿的坏钟、主备误放、同版异件、晚见版本及提取后回执重用另由[时钟](../../tests/m1/test_batch_clock.py)和[原件](../../tests/m1/test_document_pin.py)核对。70790f9 退回时，在一次核准交接的 39 个时钟点各自单独注入一次回拨，其中两处交出失效工作单、两处抛出未处理的队列异常。现按[移交回归](../../tests/m1/test_headline_handoff.py)统一停前台、零结果、不再取时。工程回退至上一受验版本时一并停用此入口，非前台请求不通过旧的宽松路径补交。
