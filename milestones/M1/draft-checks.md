# Skill1 · 只查缺项，逐件核对拟登记稿

接续[读后整理](editorial.md)，上游仍是同一单的实际阅读结果和独立签件。这里不运行采集或模型，不生成新闻、签件、消息和业务回执。输出仅供同一总控在本机找问题。覆盖范围限本次整理申请，不能代表全刊、整批阅读或真实登记。

## 先看还缺什么

总控在同一次 work.review 得到的 results 上调用 `results.open_items()`。每条 [OpenItem](../../src/trading_system/editorial_gaps.py) 只给整理表零基行号 positions、每行都缺的字段 fields、原始原因 reason 和应核步骤 stage。其他岗位只取自己的 `results.for_request(i)`。不得把总表、邻行、跨岗签件或原文转交。下表没有额外派发和重试权。

| stage | 应核步骤 | 保留什么 |
|---|---|---|
| original | 核原回执和实际字节，初验缺件不能靠补回自动通过，换件停用该件旧结果 | 其他原件、同件不同许可的位置和缺项分别保留 |
| processing | 未交或字段无效，回到对应字段核原文 | 合格译题、领域或正文继续留在原单 |
| review | 回件值和完成时刻有效，但缺签或签件不合格式。核复核依据 | 不重新处理有据的原值，不自动补签 |
| conflict | 复核所签内容不符，或答复、复核时序异常。核原始时钟与相应签件 | 保留故障码，不用新签件替换争议历史 |

原件问题优先。其后按未交、内容、完成时刻、复核依据、所签内容和先后顺序检查。完成时刻要在本次整理开始至复核收尾之间，含两端。无签但时间空白、无效、过早或过晚，均记 REVIEW_CLOCK。不得把这些问题列作只欠复核。只有原件、方法、处理范围、免译依据、缺因和全部接收位置都相同才合并。待核时间、线索和范围受限本身不增加重做任务。

## 再对拟登记原件

总控通过同一 results 调用以下方法。输入来自独立的受控表和原始文件，不能把 for_request 返回的可编辑副本或他单回件当凭据。校验器依赖同 M1 的 JSON Schema 环境。普通页面和下游 Agent 不得取得整表。

```python
report = results.check_drafts(
    drafts, approvals=approved_pins, originals=current_original_bytes,
    history=independently_known_versions, content_cutoff=source_cutoff,
    registration_cutoff=receipt_cutoff, frozen_at=check_freeze,
)
counts = report.summary()
item = report.for_request(sheet_position)
```

1. drafts 和 approved_pins 都按原整理表逐位交齐。缺件留 None，不左移。前者为当前拟登记的原始字节，后者为独立 [DraftPin](../../src/trading_system/draft_checks.py)，每项 position 是整理行号，request 是完整申请，request.position 是原工作单位置。request.source.key 是实际回执与回执内稿件号，另由受控映射给出 article_id、revision 和拟登记字节的 sha256。两个稿件号不可互推，拟稿摘要与来源原件摘要也分开核。
2. 原始阅读件按回执与件号在 originals 重核。独立许可要覆盖本次方法、范围和开始时刻。核 basis_ref、authorized_at、checked_at、两项截止，若设 valid_until 则冻结须早于到期。reviews 逐项提供原任务实际 Approval，包括任务身份、原结果摘要、复核依据及时间。每行只核自己的字段，重复、跨单、错版、少签、拼接均无效。
3. 核准方提供本次截止时的完整版本清单。每个 article_id 在本次比对只有一份当前候选。previous 是从第一版至当前候选前一版的原件摘要元组。history 按 article_id 交同序前版原始字节元组，首版也须有独立确认的空元组。核 ID、每版字节、连续编号、同发布者、初版首见和严格递增的可用时刻。已知晚修订不能被省去。是否漏列更新仍靠外部独立清单证明。
4. 同一当前候选的回执、原件、版本、字节及历史冲突时隔离所有争议行。一件来源也不能凭空分成多个登记 ID。同件同版同字节只解析一次，各项处理许可、签件、逐字段检查分别进行。
5. 核 [news.article](../../contracts/news/article.schema.json) 和[字段依据](../../src/trading_system/draft_fields.py)。原题、渠道、发布者、回执、首发精度及证据深度对照已读原件。译题或免译、领域、摘要、事实、发言人与观点逐项对照已核回件，保留次序与数量。其余由独立 Metadata 提供，含首次观察、可用、原链接、原时间文本、可信度、重复引用、待核关联、准入、覆盖和缺项。pending_relation 按组、主体、动作顺序给出。不能用拟稿自己填审批依据。

## 三个时点

- 来源内容截止前要实际取得源版本，标题首见不能代替正文可知。已知确切首发不能晚于原稿首见。修订保留初稿首见，不能回填新版本内容。
- 登记接收截止可以晚于内容截止。整理可在内容截止后完成。拟稿可用时刻不得早于原件实际可用与所用字段最晚复核，迟于接收截止记 LATE_DRAFT，禁止倒填。
- 冻结不得早于接收截止或这次整理复核收尾。拟稿核定不能早于拟稿可用，也不能晚于冻结。按同一瞬间核时区。上述检查不给任何[原消息](../../contracts/communicate/README.md)延长截止或解除故障。

只返回本行固定状态与差异字段名。FIELDS_MATCH 仅说明该行字段一致。PENDING、LEAD、PARTIAL 或 INSUFFICIENT_SCOPE 不升格。任何状态的 registered、delivered、coverage_verified 均为假。仍须另走[登记、待核关联、修订、原路由及完整来源核销](evidence.md)。

## 复验与退回

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_editorial_gaps test_editorial test_draft_original test_draft_fields test_draft_checks
```

74023cc 的复验发现两处外部改写风险。原签件被改可影响同组其他申请，单行诊断也能连带改写五行汇总。现按原任务身份冻结已验签件的摘要、依据及复核时刻。单行只返不可变诊断。test_draft_checks 覆盖换任务、调早时间、换摘要、空依据和一行改写。

在 9e2c1af，完成时间异常的回件可能被送往复核。修订前十种组合错误，现保留好字段并阻断时间错误。匿名 21 个字段位置中，缺一组译题只列受影响的三处，另外十八处无需重做。初验少一件影响五处，收尾换件影响十三处。跨回执、跨单签件、逾时、零时差、摘要争议、字段互换及旧版本用局部对照和不完整字节测试。

已批准的 QA 档只在[原路由重放](../../tests/m1/source_replay.py)内，先验原消息、清单与故障，再用同一原始字节和独立清单摘要核[单版原件](../../src/trading_system/draft_original.py)，前后核档案。保持原部分覆盖和待核状态。绝不把历史材料配给新工作单。未取得同批真实阅读件、整理签件及拟登记依据，真实正向全流程和完整修订链未验。遇到问题停用拟稿对照，查原件和独立清单。旧版仅供隔离复现，不用旧签件自动恢复。
