# Skill1 · 核准时仍在同一结果屏

## 什么时候能少一次重新提交

操作者在 Apple News 给一个刊物查一个词，搜索结束后一直停留在同一结果面。独立核查完成时仍能现场确认原窗口、标签、频道、查询、模式和连续停留的依据。此时可在原位重新核全屏。仍须[独立核准、绑定和开卡前复查](sequence.md)。

仅适用于开单前用两张表核过的一次物理 search。入口为 [HeadlineReview.from_requests](../../src/trading_system/headlines.py) 或 [PublisherReview](../../src/trading_system/publisher_review.py) 的当前独立来源。同屏多岗申请仍按原份数核。多词、跨屏、滚动、重查、应用离开过现场或不清楚模式时，保留原先的重新搜索。不得拆计划、调顺序、靠改屏号或重设工单取得资格。

## 现场交接

1. 按[前台原字段](ax-cards.md)和当批许可核当前结果。原 scan 仍要刚观察的搜索框。回调可以交 [HeldScreen(view, cards, hold)](../../src/trading_system/held_screen.py)。其中 view 是新实查的 results，cards 是完整可见的各行。核验表记录 ScreenHold 的 batch_ref、origin、state_ref、mode_ref、session_ref、screen_ref 和 continuous。origin 为该物理步骤首个 ScreenPlan 的申请号，多个申请不得混用。模式和连续段必须有独立现场依据。continuous 只能在确认未切换、未离开时为真。
2. 仍调用原 sequence，选择者和核查岗分别提供位置组与已核身份。只有双方同意、原版唯一、每项都来自同一物理屏，才可继续。如果没取得原位证据，在进入原位复查前选原 inspect。新搜仍须新焦点和新结果面。普通入口不能复用旧屏。
3. 总控对当前段调用 [inspect_here](../../src/trading_system/review_sequence.py)，依次提供原 positions、独立核准岗的 approved_hold、现场 before、现场 observe 和独立 bindings。before() 返回新实查的结果面和本次 ScreenHold 二元组。observe() 返回新的 HeldScreen。初次现场、核准、前检、整屏复查四份声明必须各自取得，内容一致。每次观察的 AXView 必须新取。screen_ref 仍指同一结果面，使用 AXCards 时每次核新的 capture_ref。版本不得从链接猜出。
4. 返回 inspected 后核本段实际已绑位置及缺口。即便同一屏，卡片也可能换序或更正，应逐行重新核到末尾，后面的异名、异刊或异版仍会撤回早件。只有另获准并明确指定 reuse_first 且 offered 成立，首票才可能免输入。按[原工作单](operator.md)继续，发票后重新核当前原标签与所有卡。原位声明仅覆盖本次 inspect_here，不能保证后续前台状态。重试仍用原流程和原时限。
5. 原位成功报告单列 in_place 和 before_seconds，search_seconds 留空。复查计时、原始起点、重试和整批核对沿用原路。完整结束后才可看各岗位置、剩余回执与冲突。只给出匿名统计，不能当作采集、阅读或登记证明。

本机[旧程序学习记录](../../docs/review/06-Skill1读报源码学习.md)支持逐次核真实窗口、原标签与完整可见卡。旧程序没有提供跨审批的连续性证明。仅凭同值对象或焦点信息无法判断期间有没有切换、输入、回车或实际读取。当前没有连接应用或自动生成现场依据。

## 故障与恢复

- 初扫回件到本次 scan 结束期间，保留用于复核的原声明和视图。核准、前检与整屏复查分次交回，直到本次 inspect_here 完成绑定且确认能入队才结束本段核对。时限内按已有取时点检查，动作结束后释放临时引用。后段以冻结的初扫信息为准。各刊共用防重，纯超时的搜索框、前检结果面或声明也不能换刊复用。
- 表面失焦、连续性声明撤回与截止同时发生时，仍报原超时并标 foreground_halted，整批早件不交。单纯来源超时保留别刊资格。用 test_publisher_review 对照初扫、审批、末行、绑定、跨刊重用过期视图及四阶段声明交叉复用。

- 原位复查开始后，任何声明冲突、旧对象重放、模式或焦点失核都停止前台，禁止改走普通重搜继续本单。已到截止也要核已交的身份，之后不取新行。独立来源只有单纯超时才可按[分刊时限](publisher-review.md)留缺。原位和普通两路都不能重设已建立的工单。
- 已交输入明确无效、内建空列表或空元组、AX 原字段的静态列表或元组长度与总数不符，直接停前台。原字段先查范围与捕获号，再查数量。静态数量不合先报 AX_COUNT，位置为最早缺失或多出的一格，此时不读行。惰性流仍按原时限逐格核，禁止在到期后调用自定义长度、真值或迭代。见[恢复清单](../../.agents/skills/skill1-intake/references/recovery.md)。

## 匿名对照

```sh
PYTHONPATH=src:tests/m1 python3 -B -S tests/m1/held_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_held_screen test_inspect_here test_held_probe test_ax_cards test_publisher_review test_review_sequence
```

七个独立来源各单词、每屏两目标，均启用已核的首票复查。

| 离线操作或结果 | 普通重搜 | 原位复核 |
|---|---:|---:|
| 搜索焦点检查 | 14 | 7 |
| 结果面前检 | 0 | 7 |
| 初选、批核、绑定 | 各 7 | 各 7 |
| 原位额外许可 | 0 | 7 |
| 原位现场声明 | 0 | 21 |
| 整屏核对、逐行访问 | 28、56 | 28、56 |
| 独立详情、待登记回执 | 14、14 | 14、14 |

另在末刊核准后、第一票、第二票分别让末行出现早件的另一版本。两路各撤回一件。卡位访问分别为 58、58、57。旧流程的 802 个时钟探针动作及结果摘要不变。这里只验证哪几次重新搜索可以由原位复核替代。没有实测设备上的输入、提交、操作耗时、七刊访问或人员核准成本。多词或未持续留在现场时不能沿用这些数字。
