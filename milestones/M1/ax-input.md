# Skill1 · 用一条本机命令核搜索卡片缺项

开工前已有申请与独立许可、尚未观察时用 [screen-plan](desk.md)。下文只核已有的完整静态观察。

在已经有独立批准和完整静态 AX 观察的情况下，授权方可通过**标准输入**把一份核对包交给本机进程。用它一次查看该屏还要核哪些刊名、链接和版本。无缺口或只缺一项时可直接核原表。见[适用范围与匿名对照](ax-gaps.md)。

从仓库根运行。第一行查看帮助，第二行需要由受控调用方提供输入，切勿在终端粘贴材料。

```sh
PYTHONPATH=src python3 -B -S -m trading_system --help
PYTHONPATH=src python3 -B -S -m trading_system mapping-gaps
```

只核一份静态记录，不操作 Apple News、取时、派单、发票、改表或写入文件。不要经文件名、参数、环境变量、历史记录或公开日志传送原件。独立核准的真实来源、材料使用权和时限仍由操作者核实。不能用本命令证明跨进程防重、当前前台、现场新鲜度或覆盖率。

## 输入

只接一个 UTF-8 JSON 对象。顶层七项必需。名称逐字匹配。各层禁重复键、额外字段、非有限数和孤立代理码位。字段与[原核查](../../src/trading_system/ax_gaps.py)一致，记录用 JSON 对象，序列用 JSON 数组。下表中的空值指 null。

| 字段 | 对象内容和限制 |
|---|---|
| request | 原 [ScreenRequest](../../src/trading_system/screen_plan.py)，含 plan、batch_ref、action。action 为 search 或 rescan。shared_ref 按原申请，仅 search 可给。after 须缺省或为空 |
| approved | 核查岗独立给出的同形同序批准。plan 下须有 origin、channel、publisher、query、state_ref、window_ref、tab_ref。channel 为 apple_news。两表都要完整给出，禁止用请求复制审批 |
| view | 实见 window_ref、tab_ref、frontmost、publisher、surface、screen_ref、query、query_focused。必须明确 frontmost 为 true、surface 为 results、query_focused 为 false。title、target_ref、version_ref、opened_from 须缺省或为空 |
| capture_ref | 此次实际观察编号，与独立 pin 核对 |
| pin | [ScreenPin](../../src/trading_system/ax_cards.py) 的 batch_ref、state_ref、capture_ref、window_ref、tab_ref、publisher、query、screen_ref、total、elements。总数为正整数，逐项保留原序和唯一元素号 |
| nodes | [AXNode](../../src/trading_system/ax_fields.py) 数组。每项有 element_ref、in_sidebar、actions、url。动作是字符串数组。链接缺失时显式留空。另给 publisher、title 或有位置证据的 description，不传正文 |
| table | [AuditTable](../../src/trading_system/ax_inventory.py) 的 batch_ref、state_ref、publishers、share_actions、save_actions、links。两种动作标签组非空且互斥。publishers、links 每项为两个字符串组成的数组。未核定的映射可用空数组，不用占位值 |

elements 的每项有 element_ref，可选 span 和 edition。span 含 text_sha256、publisher、title，后两项均为长度 2 的整数数组，描述码点区间，含起点不含终点。edition 如有，须为核定刊物、完整标题、资源号、版号组成的四元数组。没有证据时缺省或留空，正常的可核候选行报 AX_EDITION_UNKNOWN。

## 结果和恢复

进程退出 0 代表本次诊断完成。先核 status 为 review_only 且 authorized、coverage_verified、delivered 全为 false。再按 [原格号和固定诊断](ax-gaps.md)对照 checked、links、publishers 和 issues。即使没有缺项也不授予操作权。输入或程序错误退出 1，命令行参数错误退出 2，输入或核验阶段中断退出 130。失败后弃用输出，按原件复核，不改原计划和原截止时间。不得打印原材料、堆栈、异常原文或完整路径。

## 在没有业务资料时验证

```sh
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_ax_input test_ax_input_cli test_ax_gaps test_cli
```

[test_ax_input_cli](../../tests/m1/test_ax_input_cli.py) 用匿名字段启动真实子进程，与同版 Python 函数核对每个位置和诊断。另验末行异常、错误命令及中断。旧 plan 和 match 使用原输入。shortlist 保留原时钟域约束，不从静态检查取得起点或许可。
