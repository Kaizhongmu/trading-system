# 离线核验与异常处理

## 先看状态

在仓库根运行。第一条只需要 Python 3.10 或以上。第二条显示可用检查。

```sh
PYTHONPATH=src python3 -B -m trading_system.review status
PYTHONPATH=src python3 -B -m trading_system.review --help
```

`review_only` 表示仅读核验版。检查会核登记表的编号和正式配置开关。`NOT_SUPPLIED` 表示没给本次检查传影子证据，不能推断历史天数。正式名单和评分快照由 Mu 单独确认。状态检查不会启动采集、订阅、调度、训练、上传或下单。

## 接受什么输入

其余命令按[契约环境](../../tests/contracts/README.md)准备依赖。涉及配对检验时另需 [M3](../../milestones/M3/build.md) 的 mpmath。把上方命令末尾的 status 换成下表名称。受控调用方经标准输入提交单个 UTF-8 JSON 对象，字段与表中函数的关键字参数一致。不要把材料放入命令行、公共仓库或终端日志。

| 命令 | 接口和摘要覆盖顺序 | 如何读结果 |
|---|---|---|
| schedule | [plan_night](../../src/trading_system/operations.py) 按 now、session、weekly、prior_baseline_verified、agent3_reviewed | ET 串行最大预算，first_deferred 表示首个赶不上预留期的任务。完整估时表在函数结果。普通夜最早 23:59 ET。R05 未决时周末及跨节假日计划只试算。无新任务下发 |
| usage | [account_usage](../../src/trading_system/operations.py) 仅 receipts | 终态回执的 CPU 与可归因订阅增量。按任务与尝试去重。跨午夜保留原晚。多窗、缺读数或共享账户不折成单一百分比。CPU 达限的已知下界仍报警 |
| faults | [fault_state](../../src/trading_system/operations.py) 按 incidents、clearances、as_of | 未解、阻断和需通知条数。按故障逐项查恢复回执，熔断另查 Mu 批准。普通暂停核通知与恢复，不能通过降级名称绕开 |
| latency | [latency_summary](../../src/trading_system/operations.py) 按 session、expected、readings、as_of | 每个应有股格一个独立键，expected 对应格末时刻，readings 记录格末、类型、完成展示时刻，预测还含转换和发出时钟。缺格、停发、晚于 10 秒与达到 20 秒分列。超时数可能包含停发，不与停发相加 |
| shadow | [assess](../../src/trading_system/shadow.py) 按 plan、ledger、sessions、as_of | 每项基准输出可评分天数和能否计算统计量。全组按共同有效日计数。十天是时长检查，单独看 shadow_alert。详细对照结果只在受控进程 |
| safety | [diagnose](../../src/trading_system/safety.py) 按 part、daily、candidate | 查看覆盖、连续落后、缺失率及待核窗。candidate 可传 null，此时不代填阈值。试档报警只用于评估。逐格必需源故障不等待日统计 |
| change | [preflight](../../src/trading_system/change_review.py) 按 change、manifest、sessions、as_of | 用于单项候选或专项回滚。核版本、适用证明、QA、批准和生效日。晋级候选须附测试窗日历，Part 2 另附已核训练、检验族和原核验摘要。不能以输入文字自批或改变正式版本 |
| backup、restore | [audit_backup、audit_restore](../../src/trading_system/recovery.py) | records 中 manifest、external、remote 和恢复时的 restore 为逐份原始 JSON 文本，verified_digests 为各份原始 UTF-8 字节摘要。另给 as_of，恢复再给 backup_day。MATCH 仅表示元数据相符，R03 仍阻断 |

前八项需给 verified_digest。用 core.canonical 按表中顺序编码数组，再由独立核验方以 core.digest 绑定已核内容。单参数同样放入数组。先按 communicate 检查原始字节、消息权限、版本、时钟、接收范围及复核记录。摘要只能防止核后内容变化，不能证明身份、批准、真实运行或样本完整。程序只回显固定字段、计数及状态，详细诊断通过本机受控接口查看。

## 故障与恢复

1. 检查退出码与结果。CHECK_FAILED 表示拒绝输入，按原任务排查，不复用旧结果。成功退出只表示完成检查，仍须查缺口、报警和阻断。备份或恢复检查的失败立即返回对应失败码，交总控当日报警，留通知回执。
2. 保留初始输入、各次尝试、依赖、版本和原截止。先看[Skill1 问题表](../../.agents/skills/skill1-intake/references/recovery.md)，只处理对应来源或环节。未知费用不给方向，指数断源或超限立即按范围停发。开盘前预留半小时只检查，赶不上则顺延并通知，沿用已验证版本或停发。
3. 备份原清单覆盖事件库、三份记忆、参数和预测日志。外置盘与受控远端必须相互独立，归档加密，凭据由 Mu 保管。业务保留与离机范围未批时不执行复制、清理或真实恢复。
4. 技术副本演练见 [M6 交接](../../milestones/M6/build.md)。真实恢复另需核准的隔离环境、独立原清单、真实副本、逐项比对及真实回归结果。实际回滚需单项批准及 revert PR，首版无稳定版本时保持无预测安全模式。不得覆盖历史或自行恢复正式运行。
