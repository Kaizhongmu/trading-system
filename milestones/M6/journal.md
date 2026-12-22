# M6 本机影子回执

[Journal](../../src/trading_system/shadow_journal.py) 由 communicate 调用。入口先验角色、来源、业务时钟、名单、依赖、真实版本和原始快照。此入口的原件限定为 core.canonical 产生的 UTF-8 字节，写入前即按这些字节固定摘要，不得重编码外来原件后冒充原摘要。台账再核 M0 信封、正文、摘要及影子标志。只收 forecast、fault、quality、review、view，不跟随载荷引用。

- 传入已核准的仓外专用绝对目录。父目录须已存在，末级可新建。仅限本机数据卷、当前用户、目录 0700、文件 0600。避开同步目录、临时清理目录和任何链接。代码拒绝已知同步目录，不能识别所有第三方同步配置。
- 启动或恢复先运行 `verify()`，将 record_count 和 head 与上次独立保存的回执核对。发生权限、完整性、历史回退或存储异常立即停写报警，保留原目录及 SQLite 日志，不清空重建。每笔 `record(envelope, payload)` 在 SQLite 提交后返回 sequence、digest、duplicate。进程异常退出后数据库自动回滚未提交事务，重送原件即可。完整相同才复用原回执，同 ID 异件拒收，停发也占用该证券该格，按 UTC 时刻识别等价格末。故障另记。
- 收盘后 `reconcile(session, expected)` 接受独立核准的交易日字符串与非空 (instrument_id, slot_end) 全格清单。返回缺格、多格、停发或降级等需复核的格及分类型计数。预测按目标日，故障按发现日，其余按 as_of 美东日归集。head 始终覆盖完整账本。run_count 只计不同运行编号。没有独立成熟评估，effective_sessions 恒为零。缺格、故障和停发不可自行补分，核对结果仅留本机。
- RUN-01 R03 要求永久双副本。当前无独立加密介质实证，每次核账均报告缺口，当日交总控告警。无自动清理、排班、挂载、备份、外传或密钥操作。SQLite 触发器限制改删，摘要链供复核，不能防止有磁盘写权限的人整体替换或回退数据库。第二介质核准后须隔离恢复，逐笔验链并核对独立留存的末笔序号与摘要，单盘复开不算双副本。

按 [M6 测试环境](build.md) 运行 `python3 -B -m unittest discover -s tests/m6 -p test_shadow_journal.py`。仅访问隔离测试目录。
