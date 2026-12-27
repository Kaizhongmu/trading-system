# 已核周包和先验卡交接

总控在接收端调用 [approved_daily.load](../src/trading_system/runtime/approved_daily.py)，参数为 `path, expected_digest, symbol=…, target_session=…, at=…`。路径指向仓外本机私有目录中的单个原件，目录权限 0700，文件权限 0600。受控归档已有原始字节时可改用同参数的 `verify(raw, expected_digest, …)`。标的用原件的证券标识，日期用目标交易日，`at` 用实际读取时刻。独立保管岗须事先确认身份、范围、版本和许可，并从归档外提供该件的 SHA-256。读取后自行算出的摘要不能证明授权。

## 交付材料

归档端用 `dump` 编排下表中的原件，返回私有 JSON 字节。函数不签名、不生成审核回执、不存盘。原件可能包含受限资料，只能在受控环境传递。

| 参数 | 所需材料 |
| --- | --- |
| `weekly` | [verify_weekly](../src/trading_system/reviewed_fit.py) 的完整调用参数，含同类面板、22 日波动、分段审核、响应曲线和对应事件库原件 |
| `daily` | [build_shadow_prior](../src/trading_system/shadow_prior.py) 的完整调用参数，含带审签的周包、Agent 3 双增量、覆盖与对账、前收、波动证据和两个目标的校准报告 |
| `article_sources` | 本轮有来源条目时，传入构造原 `EvidenceIndex` 的参数，包括原信封、条目字节、来源许可和正文核验。历史复用的事件按原准入引用和三份盲票核对 |
| `prior` | 已经交付的 `part1.Packet`，含 `predictions.prior` 原信封和原卡字节。信封关联周包运行号和所用基线 |
| `prior_route`、`gate_evidence` | 原发送与接收角色，以及独立核准的质量、审核、路线信封摘要和 Agent 3 审核引用 |
| `received_at` | 原件实际收齐时刻，必须在开盘前。使用时还须已生效且未过期 |

总控先重算同类、个股与事件响应，再由原阶段三复核交接并重算当日先验。原卡须与重算结果逐字节一致。只有点预测、缺独立审核、错股、过期或跨版替换均返回具体拒因。详见[原交接约定](../milestones/M2/weekly-daily.md)。

## 盘中读取

返回值的 `weekly` 包含已核的同类、基线和曲线，`prior` 包含先验卡，`version` 为 v1 或 v2，精确版本看 `prior.prior_card_id`。用 `archive_digest`、`weekly_receipt`、`reviewed_digest` 和 `sources` 追溯输入。卡的截止、复核、收件、生效及失效时刻分开保留。盘中模块只读取原卡、会话、时钟和审批引用，不接收新闻正文、事件库标签或周度训练输入。

`sources.previous_close` 是审核时使用的完整 `markets.bar` 前一交易日常规时段原件，`previous_close_digest` 绑定其规范字节。核价时同时对照证券、交易日、场所、币种、复权口径和价格。若阶段三未出完整卡，捕获 `DailyBlocked` 可读 `reason_codes` 中的全部有序原因，异常文本保留首因。

`part2(daily, …)` 还需要 M3 独立核准的模型、门控表、盘前时刻、时格、门槛、完整核准引用、输入摘要和因子复核原件，另传实际使用时刻 `at`。它核对同一日卡并构造旧版 `Replay`，保留其来源、训练和逐格保护。离线计算仍为 `OFFLINE_ONLY`，不计影子日，不能替代实钟发出许可。
