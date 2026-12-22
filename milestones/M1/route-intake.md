# LIVE-01 双路新闻待核登记

[转换与复验](../../src/trading_system/route_intake.py)消费已封存的[两路采集核对结果](news-routes.md)。只生成 Skill1 给 QA 的待核对象。无采集、网络、模型、持久化、评分、投递或计日动作。条目与消息分别遵守 [news.article](../../contracts/news/article.schema.json) 和 [communicate.envelope](../../contracts/communicate/envelope.schema.json)。返回的本地索引用于追溯，不是新的业务契约。

## 调用

1. 受控端保留原封不动的 Apple News、Web Search 两个 UTF-8 JSONL 字节串及原始 merge_routes 报告 JSON 字节，独立核对报告字节的 SHA-256。空路传空字节。外部须核实际阅读凭证、使用权限和失败日志，工具不会把网页补源投影成 Apple News。
2. 调用 `build_route_intake(apple, web, report, report_sha256=..., run_id=..., code_version=...)`。run_id 使用独立指定的批次标识，由字母或数字开头，可含连字符、点和下划线。code_version 指向实际受验实现。传入报告未经改名或重新序列化，verified_digest 为 null，admitted 为 0。先验报告摘要，再用原清单及报告中的失败行重建完整 merge_routes 结果并比对。报告钉住失败行的版本，不能替代真实失败证据。
3. 返回 JSON 对象。items 的每项含 expected_ref、envelope、payload。按 core.canonical 各自取得信封及载荷字节，禁止修改缩进、补换行或改文件名。载荷引用固定为 records/原文章标识@修订号.json。sources 按原行摘要索引，含渠道、原行号、整路摘要、修订、正文实见和来源时钟。行摘要不含行尾，整路摘要含全部字节。原摘要、观点、locator 等由受控端据此回查原件。candidate_matches 与原行 pending_relation 仅存索引。关系参数 relations 和 relations_sha256 只接受 None，不导入外部关系，不生成同稿结论、主体动作或重复标记。
4. 调用方仅在受控目录不可覆盖地保存 canonical(packet) 及独立摘要。用 `audit_route_intake(packet, apple, web, report, packet_sha256=..., report_sha256=..., run_id=..., code_version=...)` 复验。packet 为已解码对象，其摘要来自独立封存的规范字节。另存单条文件时须先对照原包逐字节验同，再调用 intake.audit_article，route 固定为 qa，expected_ref 使用索引对应路径，cutoff 和 frozen_at 使用本次登记时刻。复验重读原始两路和报告，重算每个投影与信封，并逐条走同一 M0 核验。来源索引、缺失项、隔离原因和顺序也参与核对。调用者负责外部时钟、签件和存储完整性，不能用待验件自算的摘要授权。

## 时钟、分流与隔离

- source_cutoff 是原登记截止。cutoff 是实际执行本次待核转换时的系统时间。投影和信封的 available_at 仅表示本次 QA 登记时刻，frozen_at 取转换完成后的时间。原始 source_available_at 和 first_knowable_at 缺失仍为空，绝不能将投影时刻回填。来源截止晚于登记、时钟回拨、复验时仍在未来均拒绝。精确来源首发仅保留原报字段，不据此认定平台首发。日期线索等特殊粒度保留于来源索引，M0 中回落 unknown。
- 每一版本分开核对。标题或片段绝不继承旧版正文。所有未经独立拆分和核实的主张按 unverified 登记，事实与引述数组留空，正文和摘要仍在受控原行。精确时间下仅标题或导语按契约记 lead，其他记 pending。信封固定 REVIEW_REQUIRED，不含审核或签批引用。任何候选、关联或可信层级都不能单独晋级。
- 原始清单或报告时序、字节或分组不符时整批拒绝。单条缺领域、可信级无法映射、路径不安全或大小写及 Unicode 归一后重名等，仅隔离受影响项并保留原行摘要和原因，不改名修复。缺校验依赖阻断。检查失败后保留旧件，修正源端后追加新批并独立重核。

[离线回归](../../tests/m1/test_route_intake.py)使用不透明标识和生成的边界数据。在仓库根用验证环境运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p test_route_intake.py`。覆盖失败渠道、修订、未知首发、错路、同稿提示、隔离、回拨和重签后换件。测试不证明实际报道、来源授权或 QA 已审批。
