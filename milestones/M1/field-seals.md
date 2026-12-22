# Skill1 · 原件逐源封存，整批核对

适用 D18、D25–28、D48 的本机原件准备。先读[原件与许可](statements.md)和[财季证据](fiscal.md)。一组原件全部核完后，其他来源可能还在排队。原入口 field_inputs 要等全批结束并满足最早原截止。需分源保留结果时，总控在开单前选 [FieldReview](../../src/trading_system/field_review.py)。原入口不延时，不能在两条路线之间补取。

签字前若需直接按去向整理财季字段，在开单前选[财季签前核对](fiscal-drafts.md)的 finish_fiscal，代替下文 finish。原件、时限和封存不变。

## 谁提供什么

- 公司岗按原序提交非前台、无主备关系的 FieldRequest。总控核 batch_ref、同一研究截止 as_of、每个出版者的实际 source_started、batch_started、原时限和重试预算。已有起点不能改。只用已批准的本机材料。
- 核验岗独立给出逐项同序 approved 和每份 SourceDocument 的 [TablePin](../../src/trading_system/statement_stream.py)。每份原件只限一个发行人。核原件摘要、用途、披露与可用时刻，另给全表顺序约定 full-v1、格数与顺序摘要。未核全表不得走此路径。
- full-v1 按独立核实的原件表序逐格列出完整 CellKey，包括未申请格与重复格。摘要输入依次为文本 full-v1、每格的规范 JSON 数组 `["cell", 从零开始的位置, 完整字段字典]`、末项 `["end", 总格数]`。每行以 LF 结束，按 [canonical](../../src/trading_system/core.py) 编码并求 SHA-256。table_digest 是核验岗的参考实现。禁止拿待验流为自己制证。摘要可核顺序，无法证明提供者已忠实提取或获得许可。

## 同一进程内交接

1. 按上述清单创建 FieldReview。sources() 只给每个来源的全部原请求序号。保留原队列的 take、ready 和 fail。逐票以 inspect_fields(step, read=原件核验, extract=完整原表提取) 查原件。所有回调自行遵守时限。工作单核字节、回执与全表后只报状态和缺失、歧义数。
2. 该来源全部请求终结后，在原截止前调用一次 seal_source(该源原序号元组)。待处理、在途或待重试时 FIELD_PENDING。按原回执复查实际命中位置。仅唯一命中可封存。封存前后都核时，恰到截止整源留缺。已封条数随以后争议可减少。不得用本次结果填数。
3. 全部来源都已封存或超时，才可调用一次 finish()。交总控匿名报告及本机核验清单。全批复查历史、原请求、回执、版次、格位和撤回。只拷贝原时限内封存的结果，不重读原件、不重新定位。inputs 和 originals 与 field_inputs 同格式。complete 只说明收尾完成，仍查 released、withheld 和原缺口。核查岗逐格核原值并另行走[三端核查](fiscal.md)。禁止当作登记、覆盖、投递或批文。

## 失败与恢复

- 原件未核、缺行、尾格变化或摘要不符不收当前提取。分源入口在原件三元组交回时先占非空回执号，字节未核过也不交别组。原入口仍在核过字节后占号。重复回执 REPEATED_FIELD_RECEIPT 撤回涉及该号的所有位置。
- 同出版者、渠道、原件与不可变版本的字节、发行人或披露瞬间冲突，隔离该版。用途和合法的不同可用时刻独立核。相同原件字节、发行人与 full-v1 若两份各自已核的表流不同，连同跨来源早件一起隔离。普通错流不能顶替独立核过的原表。
- 来源纯超时只留该源缺口。批超时、坏钟、封存归属失核或进程中断不交任何核验清单。读件、提取、开始迭代、逐格或收尾发生进程中断，保留原异常，不再取时。旧入口也停止该单。48e2b0f 被退回后，原队列从取票到完成和投影任一取时中断都先停单，重调不再交已成位置。可纠正的待处理状态仍可在原时限内重查。不得重置时钟、换号借件或退回另一条路径复原。按[故障清单](../../.agents/skills/skill1-intake/references/recovery.md)重新核查。

## 本机匿名对照

```sh
PYTHONPATH=src:tests/m1 python3 -B -S tests/m1/seal_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_field_review test_statement_stream test_seal_probe
```

十二组对照每条路线各读件和提取 27 次，核 108 格。两来源在第 301、450 秒截止，分别于第 200、320 秒核毕时，原入口先报 FIELD_PENDING 后报 SOURCE_TIMEOUT。分源保留两个位置。若其中一个来源封存恰逢截止，只保留另一个。异用途的同一原件即使只换末尾未请求格，也撤回涉及的三个位置，保留无关的一个位置。跨来源原表冲突可撤回早件。

该对照不含独立核验岗另备证据的时间，未接入实际原件、行情或外部服务。只能说明保留了哪些合格位置，未测人工节省时间。
