# Skill1 · 从前台原字段到搜索卡片

按[读报源码学习](../../docs/review/06-Skill1读报源码学习.md)和 Q05–07，借鉴非侧栏、分享与保存动作、可见原题与原链接的核对方法。这个入口把操作者交回的原字段接到现有[分拣](headlines.md)和[工作单](operator.md)。它不操作设备、打开链接、读库或取正文。实际操作须另有授权。

## 如何少做一遍转录

- 当批、同一用途只准备一次 [CardTable](../../src/trading_system/ax_fields.py)。batch_ref、state_ref 来自获准范围。publishers 和 links 分别为原刊名到核定刊名、原链接到已核目标的成对元组。share_actions 和 save_actions 是独立核准的精确动作标签。禁止子串模糊命中。原表只读，同一次观察取独立句柄。
- 对完整原链接逐字查表。只接受本入口支持的两个 HTTPS 主机 apple.news 与 news.apple.com 的明确路径。查询与片段不能自行删改。仅靠链接不能证明目标版本。遇到新刊或新链接先核准，新表可以增加键。相同批次与用途见过的原刊名和链接不能改指别处。其他刊的卡也要录，不得预先滤掉。
- 每张卡提供一个 AXNode，含稳定的元素引用、侧栏标记、同一节点的动作、实际链接、媒体标签与完整标题。能分字段读到的原题直接使用。只有组合描述时，另由独立核查方用 Span 指明该描述原始 UTF-8 摘要、媒体和原题各自从零开始的左闭右开码位范围。不得按逗号、作者、突发字样或相对时间自行切题，不反推首发。不要传正文、导语、截图或账号字段。
- 每次新观察分别核 [ScreenPin](../../src/trading_system/ax_cards.py)。capture_ref 标识这次实际观察，复查同一 screen_ref 也要另有核验。表上同时指明窗口、标签、来源、查询原文、批次、用途、实见卡总数和全部元素的原序。各 Element 的 element_ref 不能重复。总数和顺序由独立清单提供，不从已筛过的候选反推。
- Element 有确切不可变版证据时另附 (核定媒体, 完整原题, 目标, 版本)。无版保持空，不借原链接、目标或时间补版。分拣交接仍按原规则要求另行核准。无链接、未核刊名、分界不清或有缺行时记缺口，暂停这次前台路径，不能宣称空屏或放行前缀。

## 接入原单

原计划与工作单在首次操作前指定 batch_ref，沿用原时限。总控核本次清单与操作者来源。在每次需要结果面与卡片的回调里，使用以下返回方式。已独立核好的原始字典入口保留。切勿事后换入口来复活旧票。

```python
from trading_system.ax_cards import AXCards

def observe():
    view, nodes, pin = current_verified_observation()
    cards = AXCards(view, nodes, approved=pin, table=approved_table)
    return view, cards
```

current_verified_observation 和 approved_table 须来自本次独立许可与观察，示意不提供采集器。实际节点流仅在原有守卫下遍历一次，核卡前后和结束时仍用原时钟。旧视图、旧 capture_ref 和同一输入重用均拒绝。首扫、核准重查、第一与后续免填都要新观察，不能缓存可见位置。禁止从复制对象或自填新编号推断实查。

由总控留本次 cards 句柄查询 summary()。checked 是已成功转换的行数，spans 为其中通过切片核对的行，editions 为另有版本依据的行。gap 给首个失败的零基位置和原因。缺末行时位置指第一处缺口。整屏许可失败不给行号。未处理或中断时不据前缀宣称完成。fields_checked 只表示这次字段核查完成，最终仍核完整工作单的冲突、时钟、版本和各自回执。交回报告不含链接、原题或描述。

## 退回和复验

初验可在同一屏重设对照表，或在下一屏更换表，把同一链接拆成两组。现防重设、核实见映射一致性，普通新观察、晚到异刊冲突和独立获核新增映射各按原义处理。触发 AX_MAPPING 时原批留缺，回原表核对。不能切回无检查版本继续读。隔离对照基线 b9bcbc7。

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_ax_cards test_ax_fields test_ax_cards_probe test_replayed_views
PYTHONPATH=src python3 -B -S tests/m1/ax_cards_probe.py
```

七个匿名来源各九种情况，共六十三对。原卡字典和原字段入口的时间采样、完整观察、逐行访问、结果位置、终态与回执逐项比对。正常组每路二十八次观察、五十六行，二十八行有核定切片，十四次复查，十四条待登记。新入口直接生成每行媒体、原题、目标三项供原流程核对，不用再手录这三项。准备许可、切片和版本依据仍需真实工作。未测手工净耗时、应用提速或七刊覆盖。
