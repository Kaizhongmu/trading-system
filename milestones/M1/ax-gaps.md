# Skill1 · 搜索卡片的链接和刊名还有哪些要核

[原字段核查](ax-cards.md)遇到一个未映射链接就停。这保护现场，但若要给陌生的刊名和链接准备核对表，逐个定位缺项会反复比对同一份记录。现在可在本机用已经获准的完整静态元数据一次列出整屏缺口。仅在已知有多项需核的场景推荐使用。已齐的表继续走原流程。

## 在什么条件下使用

- Q05–07 的来源、用途和材料使用权须已单独批准。新闻岗交原始位置清单，核查岗提供独立原序、范围和已有映射。只收一个 search 或 rescan 对应的一份完整结果。单独的滚动缺少前屏证据，不能用。
- 结果只辅助本机核对。不能据此访问 Apple News、开卡、选择事件、续用旧屏、宣称覆盖或发出工单。不得把现场流改成交给预检的元组以绕开时限。缺核的现场工单仍按原故障和时限处理。
- 同一份静态原件可以重复核对，不能跨次证明新鲜、生成签件、修改映射或重置时限。真实核定仍由独立岗比对原件。若另有正常读取许可，仍需在[实际工作单](operator.md)重新核当时的整屏、原标签、版号、详情与回执。

## 本机核对

已有完整核对包时，直接用[本机 mapping-gaps 命令](ax-input.md)按字段核对，无须自行建立 Python 对象。它与下方入口使用同一套判定。

```python
from trading_system.ax_gaps import mapping_gaps

review = mapping_gaps(request, approved=approved, view=view, capture_ref=capture_ref,
                      pin=pin, nodes=nodes, table=table)
```

1. request 与 approved 为分开提供的 [ScreenRequest](../../src/trading_system/screen_plan.py)。核批号、用途、原申请号、刊物、检索原文、窗口、标签和动作。程序验证两张表分开且内容一致，两岗的独立性仍需另证。
2. view 是实际结果面的 AXView，capture_ref 是对应观察编号。pin 是独立的 [ScreenPin](../../src/trading_system/ax_cards.py)。逐一核实屏、捕获、原序、非零总数与不重复元素标识。nodes 只能是完整 AXNode 元组。先验原生键类型再建审核用字典，禁止调用自定义比较、迭代或读取。范围、类型、结构或原序错误整屏拒收，无前缀。
3. table 可用原 [CardTable](../../src/trading_system/ax_fields.py)。首次核验时可单独提供 [AuditTable](../../src/trading_system/ax_inventory.py)，同样明确 batch_ref、state_ref、publishers、share_actions、save_actions、links。仅此核对表允许 publishers 或 links 是空元组。分享和保存动作清单须已核准、非空且互斥。它不能代替现场的 CardTable。
4. [mapping_gaps](../../src/trading_system/ax_gaps.py) 始终只回 review_only。checked 表示核对过的原格数。links 和 publishers 各列尚未映射且格式有效的原值对应位置组。位置从 0 起，同值的全部原位放一起，按首个原位排序。issues 给出每种问题的全部位置，同一格可有多项。authorized、delivered、coverage_verified 均为假。勿把空问题表当成批准。

| 诊断 | 核查方式 |
|---|---|
| AX_SIDEBAR、AX_ACTIONS | 侧栏或动作不齐仍记原号，不作为可映射卡片。回查当时界面证据 |
| AX_LINK_MISSING、AX_LINK_UNSUPPORTED、AX_LINK_UNMAPPED | 依次是空缺、格式不支持、有效但未核映射。只给最后一类分组。完整链接逐字比对，保留查询和片段，不打开或解码 |
| AX_LABELS、AX_SPAN、AX_PUBLISHER_UNMAPPED | 核结构化刊名与完整题名，或经摘要和码点范围证明的原文片段。只分组有效且未核映射的刊名。两栏各查各的缺项 |
| AX_EDITION_UNKNOWN、AX_EDITION | 无版本证据或证据与已有信息不符。保留待核，禁止按链接、标题、时间或声称的版号反推映射 |
| AX_CONFLICT | 同一核定目标或同一未核原链接的刊物、标题、目标、版次不一致，标出全部关联原位。已知与未知版并存也须复核。不能凭版号或标题相同把不同链接归到一起 |

## 匿名对照与适用范围

```sh
PYTHONPATH=src:tests/m1 python3 -B -S tests/m1/ax_gap_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_ax_inventory test_ax_gaps test_ax_gap_probe test_ax_fields test_ax_cards
```

一份八格匿名静态原件，完整字段由另一份答案核对。旧路每轮仅核定第一个缺项，用原转换器从头比对，直到八格全验。新路先列出所有待核位置，再按独立核定表全验。两个流程最终原序和字段逐格相同。两路均有八格无版号，未取得正文或阅读权。

| 缺映射数 | 逐错核对轮次 | 原转换器尝试格数 | 新路诊断覆盖格数 | 新路独立全验格数 | 仍要独立核定链接、刊名 |
|---:|---:|---:|---:|---:|---:|
| 0 | 1 | 8 | 8 | 8 | 0、0 |
| 1 | 2 | 12 | 8 | 8 | 1、0 |
| 6 | 7 | 21 | 8 | 8 | 4、2 |

预检另有逐格结构检查和关联核对。新路两列不能相加当作内部总访问数。六个缺项是特定分布，末位与首位冲突时两处都保留。已齐和只缺一项时，直接对照原表更省步骤。以上均是离线静态核对，未测实际来源、现场输入或人工审核时间。
