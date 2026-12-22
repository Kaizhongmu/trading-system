# Skill1 · 按原件整理译题、领域和正文

一次获准阅读可能回应不同岗位，网页里也可能有多篇不同稿件。由总控分别核对阅读、整理和结果复核三份依据。读取成功本身不给整理权。按[读报学习记录](../../docs/review/06-Skill1读报源码学习.md)保留单项进度。这个入口只在受控进程里排工作和核回件，不访问原文服务、运行模型、登记或投递。

## 从已结束的工作单核来源

1. 计划整理时就给 [HeadlineReview](headlines.md) 或 [SearchBatch](operator.md) 指定本批已有的 batch_ref。中途不能补。以原批实际终态为准。仍有待派、执行、重试或失钟时暂停。先按原流程处理，禁止为整理补开票据或刷新单源起点。
2. 总控逐行对照核准方独立给出的同序表。每项 [EditorialRequest](../../src/trading_system/editorial.py) 的 position 是原工作单零基位置，target 是最终获准的完整行。保留实际工作组首项 leader、尝试次序、实际回执和观察版本。必须是待登记的成功读取。主路缺失后获准的备用沿用父路原时限，按实际渠道记来源。
3. 每个 Material 指出该回执 record_ref 下的独立原件 article_ref，原始字节摘要、发布方、渠道、标题、目标、用途、版本、证据深度和时点由核准方从原件核定。严禁由工作单占位或搜索词推断。没有确定首发时间时，published_at 留空，保留原时间文本供后续登记，first_seen_at 和 available_at 分开核对。同刊、同渠道、同目标、同版的同一稿件，即便来自不同回执也要对原题、原件摘要和确切首发时刻，冲突退回。等值时区表示可并存，观察和可用时刻各自核。确切首发也不能晚于该版在任一回执中最早被看见的时刻。未知、近似不能掩盖确切冲突，也不能从别件借时间。只取实际可用时点不晚于整理开始的材料。
4. 用 (record_ref, article_ref) 查受控原始字节。开始与收尾分别核原件。每次仅按不同原件核一遍。所缺或已变的原件隔离所有关联位置，其余位置可继续。初核缺件，末核补回仍不算初核通过。执行人不得自行复制一份请求充作授权，独立性的真实来源由总控核验。

## 仅合并相同的整理步骤

单个阅读位置下每件材料占一行。只有同一实际回执、同一件、相同版本和元数据、同一方法 method_ref、相同处理许可 permission_ref 与译题豁免依据的同名字段可共用。相同标题或相同字节不能跨回执共用。同一批内方法与许可须指向明确的语言、要求、领域词表、接收范围及截止。字段集合可不同，各人只取自己的字段。

| 字段 | 交回内容 | 独立核对 |
|---|---|---|
| translated_title | 简明中文标题。确有免译依据的行单列 title_exemption_ref，不能同时要译题 | 据原题核人名、数值、货币、单位、否定和条件。标题释义只作线索 |
| domains | 获准词表中的非空、不重复领域标签 | 逐一对照原文可见内容和许可，不用公司名替代依据 |
| body | 只有正文可申请。Body 包含摘要、逐条事实及逐项发言人和观点。至少有一条事实或署名观点 | 核原句归属、比较周期、时态、数字和不确定性。不能把预期当实现，不能由标题或导语扩写正文 |

如后续另获实际整理许可，只用 Agent 自身订阅用量处理。独立复核者须亲看获准范围内的原件核语义。程序检查类型、非空、内容摘要和时序，不证明真实性、语义正确、审批权限或复核人身份。

## 同一进程的交回与恢复

```python
work = batch.editorial_work(requests, approved=approved_rows,
                            originals=originals_at_start, as_of=start)
tasks = work.tasks
results = work.review(answers, approvals=independent_reviews,
                      originals=originals_at_finish, as_of=finish)
mine = results.for_request(sheet_position)
```

- tasks 中 positions 和 for_request 参数均指整理表的零基行号，不是原阅读位置。工作单、整张表、任务和所有结果由总控保管，禁止把共享位置、其他人的值或原件散给各岗。输出只用对应行。本机值不得写到公共报告。
- 每份 [Answer 和 Approval](../../src/trading_system/editorial_review.py) 引用本单实际任务。复核者在本单核原结果后用 answer_digest 对全字段值、完成时间、任务范围核对，并分别附 review_ref 和 reviewed_at。重复、外单和孤立签件整次拒绝。起点、完成、复核、收尾不得逆序。现有权限下只用匿名标签对照。
- 未交、空白、无有效签件、改值或时间不符分项留缺。只要缺一项便为 incomplete 且无 ready_at，保留其余已验字段。无确切首发为 pending_time，只有标题或导语为 lead，正文缺领域或正文整理权限为 partial_scope。checked_fields 只表明该行申请已核。ready_at 是最后一项复核时刻，不得回填首发或可知时刻。
- 继续沿用原登记、原件、证据、权限与 communicate 规则。两种 summary 只给本机计数，registered 和 delivered 均为假。登记和页面复核拒绝纯空白译题、发布时间文本、领域、重复引用与缺项名称。可空字段的真实空值保持原状。不要靠裁剪替换原件或伪造翻译。

核对后按[缺项清单和拟稿](draft-checks.md)用 results.open_items() 只看缺的步骤。即使未签也先核完成时刻。在同一 results 上用 check_drafts 各行独立对原件，不能传回可编辑副本。

## 复现与回退

```sh
PYTHONPATH=src python3 -B -S tests/m1/editorial_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_editorial test_editorial_reads test_editorial_probe test_article_text
```

以匿名标识逐位对照独立手排。六个原位置、两次读取回调、三件原件、八项申请，共二十一个字段位置。允许重叠时排十五项，译题、领域、正文各五项。只隔离许可时排二十一项。两者逐项值和复核依据均须一致。初核缺一件影响五个位置，复核换件影响十三个。探针还覆盖缺译题、空值、漏签、空白签件、旧摘要和晚到。实际处理时长、订阅消耗节省、真实稿件重复率和翻译质量未测。

首轮 4a92d76 仅核同一版本的字节摘要，跨回执不同原题或确切首发也能通过。监工与独立 QA 分别复现。test_editorial 用未知首发穿插在两张确切回执前后，对三张回执全排列。修复前十二种顺序与冲突组合漏拒。另有四种组合的确切首发晚于其他回执的首见。改为同时核原题及确切瞬间，保留每件自身的证据深度和时间精度。

基线 aa97bfe 的登记与页面能接纳纯空白元数据。新增 test_article_text 与 test_article_text_view 在修复前复现，现两端共用检查。异常时停用可选整理入口，保留原件、已核字段与缺口，按原单单独核对。回退只作隔离演练。旧检查不能用于放行。
