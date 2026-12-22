# Skill1 · 从申请到封账

总控在开工前查一次物理顺序，操作时随时看下一步，封账后按原申请查去向。三个阶段分别使用已独立批准的申请表、原工单和最终结果。没有阶段能调用下一阶段的权限。

## 不用新闻或账号就能试

从仓库根运行以下命令。第一条使用固定的匿名字段，完整对照原流程和逐步提示流程。第二条看本机命令帮助。

```sh
PYTHONPATH=src python3 -B -S tests/m1/desk_probe.py
PYTHONPATH=src python3 -B -S -m trading_system --help
```

[离线演练](../../tests/m1/desk_probe.py)只输出动作和数量。七个匿名来源各核三个检索词，每个物理屏有两份获准共用的申请和两项目标。42 个原申请只有 21 个物理屏，回执数另外按实际阅读核算。这里的操作由测试响应，不启动 Apple News、服务、采集或定时任务。

| 情景 | 入列目标 | 实际详情核对 | 待登记回执 | 已入列后扣留 | 第四刊在总账的行区间 |
|---|---:|---:|---:|---:|---|
| 全部及时 | 42 | 42 | 42 | 0 | [18, 24) |
| 第四刊核准时到期 | 36 | 36 | 36 | 0 | [18, 18) |
| 第四刊绑定时到期 | 42 | 38 | 36 | 6 | [18, 24) |

后两次都留 36 份回执，**第五刊第一项分别在总账第 18 和第 24 行**，行号从 0 起。核准时到期没有形成第四刊目标，原申请仍在。绑定时到期六项已入列，包括先前完成的两次详情检查，整刊受限。若按申请号或回执数推算下个刊的行号，可能把不同目标拼在一起。

## 开工前看物理顺序

已有原申请与独立核准时，受控调用方可用下列只读入口。标准输入为一个 UTF-8 JSON 对象。不要用命令行、文件名、环境变量、终端粘贴或公共日志携带原始材料。

```sh
PYTHONPATH=src python3 -B -S -m trading_system screen-plan
```

- requests、approved 均为完整 [ScreenRequest](../../src/trading_system/screen_plan.py) 对象数组，依次给原 plan、batch_ref、action 以及适用的 shared_ref 和 after。plan 含 origin、channel、publisher、query、state_ref、window_ref、tab_ref。channel 为 apple_news。两表必须由不同岗位提供，逐项同序相符。程序无法证明外部审批真实独立。
- 顶层还要给本次 batch_ref，draft、untouched、no_retries 三项均须明确为 true。可另给 independent、unstarted，提供时必须是布尔。只收这些字段，不接收时间、观察或正文。已经冻结、已操作或重试中的申请不能重新预排。
- [screen_summary](../../src/trading_system/screen_summary.py) 复用原[同屏审批](shared-screen.md)。只有相邻且明确获准同一次搜索的同范围项才共用。steps 列出每个物理 screen、原申请号 requests 和 action。滚动的 prior_screen 是上一个物理步，after 是原申请号，可能指该组内另一位申请。rescan 单独占一步。原序不得改动。
- 只有两项可选声明都为真且同刊连续，才报 publisher_plan 和 sources 分刊步骤。其余有效草稿报 joint_required，只保留原物理顺序，sources 为空。此时核[联合时限](headlines.md)，不能随意拆单、重设起点或自动转成联合作业。两表错位仅在能确定时报告第一处原申请号，整单不出布局。命令的错误与中断按[本机输入](ax-input.md)处理。
- 输出供核对，不产生时钟、工单或授权。操作者按真实许可和原起点另行建立 [PublisherReview](publisher-review.md) 或联合包。下面的提示和封账只适用于分刊工单。

## 进行中只看下一步

总控在原进程、原分刊实例上调用 `book.prompt()`。返回的是当下提示，不能当作票、许可、当前时间或剩余时间。它不执行回调，不启动或推进动作，不读取新时钟。反复查看不会刷新时限。调用期间和最终 finish 后不可再读。

| action | 总控核什么 | 原实例上的人工回应 |
|---|---|---|
| begin | screens 对应的全局物理号和原申请 | 在本刊首次允许动作之前显式 begin |
| scan | screen、kind、requests 和现场范围 | 按原计划核提交前状态，再 scan 一屏。滚动保留前屏依赖 |
| sequence | 本刊所有实见位置和确有依据的版本 | 选择岗与批准岗独立提交。不能复用选择结果冒充批准 |
| inspect | positions 是该刊实际入列目标的局部号 | 核原词和范围，用 inspect 重新搜索。符合[原位条件](held-screen.md)且另有证明才可 inspect_here |
| take | 有待处理的队列 | 显式 take(ax=True)，保留返回的原票。没有返回时再查提示，不能判为无新闻 |
| ticket | 原票 positions、stage、attempt | 操作前重新核原时限及 ready，再按原票 advance 或 fail。阶段和重试仍由原单决定 |
| finish_source | 当前刊已到收尾点 | 显式 finish_source，查实际终态。没有提前交付 |
| finish | 全部来源终结或整单停用 | 显式 finish。halted 时不操作后续来源，任何失败都不提取结果 |

执行前仍须检查操作权、实际前台和原截止。提示不能代替任何一次现场核验。总控不保存提示供下批复用。可见原字段有待核映射时，单独按[静态核对](ax-gaps.md)处理，不改本单。

## 封账后按原申请回查

只有 `report, result = book.finish()` 返回 complete 且 result 存在，才可在总控处读取 `result.accounting()`。来源本人仍只按原 `book.positions_for(i)` 查看获准的本屏片段。禁止向申请人传总账、其他申请人位置或总控视图。

- [对账实现](../../src/trading_system/source_accounting.py)逐项核上游实际批准的组、原目标与版本、所属范围和全部原卡位。将每刊的目标局部号按原 source_ranges 左闭右开区间映到总账。封账还核对撤回状态、已核回执和原截止。不能从候选组、申请号或最新回执的数量重建许可。
- 顶层 selected 只数已入列目标，awaiting_registration 只数有核验凭据的待登记目标，withheld 只数入列后暂扣的目标。read_groups 按实际读取组计。sources 逐刊保留终态和分项。总数不把共用申请和跨屏出现重复相加。
- requests 按原申请排列。每项有 request、source、screen、source_status、selected、withheld。完整刊另报 conflicts 冲突卡数与 unselected 仍可见但未选的组数。未选不代表可批准。NO_VERIFIED_GROUP 与 SOURCE_TIMEOUT 两数均为空，不能写成 0。无入列目标与入列后无有效回执要分开。
- waiting 各项仅在原位置与待登记凭据一致时给总账 row 和该屏原卡号 cards。漏绑、超时、后刊发现异版或其他被扣项均不给可用位置。共用申请和跨屏卡片可能指向同一个 row，不能给每个申请重复登记。读后仍要按原始回执、材料和独立批准走 [editorial_work](editorial.md)。对账单不能代签或当作登记结果。

## 工程对照与恢复

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_screen_summary test_plan_input test_manual_prompt test_source_accounting test_desk_probe
```

三组演练原路径与提示路径的动作、5,408 个时钟读取点、所有原账行与申请投影逐项一致。另核不等长刊段、共享屏、滚动、重查、跨屏重复、跳选、末行撤回、重试和失核。计数约束的是原流程保真，不代表现场节省了多少秒。原件错位、故障和交接见[恢复清单](../../.agents/skills/skill1-intake/references/recovery.md)。
