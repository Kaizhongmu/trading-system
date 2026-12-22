# Skill1 · 总账转整理表

[搜索工作台](desk.md)结束后，总控可以少抄一次目标和证据字段。新入口只复原申请方的完整行，交给[原读后整理](editorial.md)核准。仅限同进程，不能自行访问新闻、调用模型、审批或发布。Mac 本机候选试阅也须用新批准和新证据。

## 操作

1. 分刊工单必须成功 finish，取得原结果。总控用 accounting() 查看 waiting 里的实际 row。这个号是从零起算的总账位置。共享屏、跨屏和多个申请人的重复可见位置不增加权限。普通 SearchBatch 仍通过原 checkpoint 及完整取票历史逐次核定，未结、失钟或正在取件均拒收。
2. 按拟整理的原序填 [RowPick](../../src/trading_system/editorial.py)。依次为 row、record_ref、article_ref、method_ref、permission_ref、fields、可选的 title_exemption_ref。一个位置的同一件只选一次。回执号必须与实际位置匹配。
3. 实际原件明细 materials 用 Material 列表或元组，每种回执和稿件组合只列一次，用到的键必须恰好齐全。按独立核定的主体、实际读取、版次、首次可见、可用时间、证据深度和原始字节摘要填写。原件正文 originals 按同一双键本机提供。核查方另交同序、完整的 EditorialRequest 表 approved。不能从它反填申请字段。程序检查一致性，实际独立核验仍由责任人完成。
4. 在分刊结果或已结 SearchBatch 上调用以下入口。后续 tasks、review、open_items 和 check_drafts 与原来相同。结果位置按整理表，不能与总账号互换。

```python
work = result.editorial_from_rows(picks, materials=materials, approved=approved,
                                 originals=originals, as_of=as_of)
```

## 失败与复验

- 串号、误版、撤回、错范围、借旧审批和重复选择均拒收。仅按来源清单引用的原件缺失或字节改变时，逐件隔离关联行。初核缺件不能在结束时悄悄补入。
- 原版可能在检查字段前调用外部对象的比较方法。参照 [Python 的字典键接口](https://docs.python.org/3.11/reference/datamodel.html#object.__hash__) 和 [vars](https://docs.python.org/3.11/library/functions.html#vars)，先按字段对检查类型和键名再建索引，非法 UTF-8 不作替换。准备、回查和拟稿共用原件键检查。运行 `PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_editorial_inputs test_editorial_rows test_route_probe` 核异常输入、同值独立表、共享位置和后续撤回。
- 运行 `PYTHONPATH=src python3 -B -S tests/m1/route_probe.py`。用相同的匿名原件与独立批准逐项比旧全表的任务、指纹、值、状态和缺口。正常、第四刊审批超时和绑定超时分别可见 84、72、72 次，实际整理 42、36、36 行，每件三字段，共 126、108、108。第五刊首条实际位置为 24、18、24。完整批准和材料数均为各自实收行数。
- 网页另核两份回执、三份原件、八行选择。21 个字段合并为 15 个任务。原件缺失、复核时改变分别扣留 5、13 个字段。申请方改写八个简项，独立材料三份，完整批准八行。未测实机耗时。遇到不一致先扣留，核实原件及权限后可在原范围用原全表入口复验。
