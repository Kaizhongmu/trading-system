# 工作台缺陷与复验

本轮从 `b0892d7` 接续。总控制作 `eafaf8f`，独立监工退回 RT01–14。独立 QA 另在修订中的工作树退回 QA01–09。此处编号限定在本地集成，历史台账不改号。前一实现的失败现象、责任岗位、修复与可重跑反例列在下表。复验绑定的版本和剩余外部条件见 [PROGRESS](../PROGRESS.md)。没有独立提交复验前不发布。

在开发仓库根目录执行。测试程序位于 [tests/runtime](../tests/runtime)，同名文件前缀为 `test_`。所有篡改、缺行、错序和错时反例均在临时目录，测试行情不参与实钟资格。

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m unittest discover -s tests/runtime -v
PYTHONPATH=src:tests/m6:tests/m1 .venv/bin/python -B -m unittest test_live_policy test_skill
```

| 编号 | 原触发及影响 | 主责与修复 | 反例所在测试 |
|---|---|---|---|
| RT01 | 修改或删除标签、待结算基价，恢复校验未发现 | 总控逐笔封存 SQL 索引、负载、待结算与标签，核对链高和计数 | recovery 的 receipts |
| RT02 | 未核独立副本就清理过期备份 | 总控只作 30 日到期提示，核独立加密物理盘、回读和完整性，零自动删除 | recovery 的 aged，media |
| RT03 | 重大事件、成交、独立回执未达计算路径，计天常量 | Agent 3 按可知版本算标记，Training 按时刻与独立证据核共同日，重放无计天 | recovery 的 execution、news_flag，signal_review |
| RT04 | 选股入口丢失盘中研究参数 | 页面岗和总控逐项核选项并持续保存，越界拒绝 | recovery 的 configuration |
| RT05 | 截止后的 IV 改写早期日卡 | 日频岗先投影同一时点的选择、盘前和风险输入，再算摘要与风险 | daily 的 future_ancillary、future_fields |
| RT06 | 次日才可见的盘后值提前出现在观察 | Agent 3 使用相同截止过滤各类附带数值和版本 | research_runtime 的 rt06 |
| RT07 | 冻结分数使停牌状态延迟，标签混用无效口径 | 公司岗逐次重查资格，数据岗拒绝停牌、未知口径、跨复权版本标签 | research_runtime 的 rt07，recovery 的 halts |
| RT08 | 无首版也能修订，临开盘改选导致版本丢失 | 总控以日卡目标锁定首版和配置，v2 必须有父版，强制撤回优先 | recovery 的 revision、late_selection、withdrawal |
| RT09 | 历史游标显示未来训练和新闻 | 页面岗以日末或选中格的实际时钟投影各栏，禁止跨期借用 | recovery 的 late_selection，application 的跨日，audit 的 desk |
| RT10 | 部署前已知分钟未用于预热 | 总控先跑同一任务流的历史前缀，部署日以前不评分 | recovery 的 prewarm，learn 的 raw_feature |
| RT11 | 连续区间完全脱靶仍能发卡 | Review 记录 T16–18 及停报范围，跨日延续，只凭独立证据恢复 | recovery 的 coverage、quality，audit 的 movement |
| RT12 | 未生效成本触发方向、标量 OFI 冒充真值 | 盘中岗逐件验证时钟、原始报价连续性和交易场所，缺证据不出方向 | signal 的 true_flow、s36、best_quote |
| RT13 | 同档分时读漏后续行、坏行中断下游、缺口未入图 | 数据岗按可见集合去重，事务拒收坏件，独立缺口走新闻收件 | recovery 的 same_news、malformed_transport |
| RT14 | 晚到标签改变先前量比与标准化 | Training 固定每折的可得时钟，从当时特征重建 | learn 的 late_label，signal_seasonal |
| QA01 | 指名报告绕过校验，改报告和最新指针可伪造 | 总控比对原账、计划与结果摘要，页面拒绝受损报告 | audit 的 named_and_latest |
| QA02 | 退市或非法同业进入拟合 | 日频岗对周拟合与日复用都检查全部成员 | daily_diagnostics 的 listing |
| QA03 | 盘中事件缺首笔证据，首日残差不可达 | 事件岗单收首个可成交的三方复权证据，禁止以分钟收盘替代 | recovery 的 first_eligible |
| QA04 | 评分内生性监测与文献系数没有生产路径 | 日频诊断从收件箱核截面、来源、独立意见与原单位，送实际周拟合 | daily_diagnostics 的 controller、effective、literature |
| QA05 | 改权误触发三周重评 | 公司岗隔离原分范围与排序权重，预览与正式准备分存 | recovery 的 reweight，research_runtime 的 complete_scores |
| QA06 | 撤回后页面还显示波动率 | 页面岗核发卡资格、目标及撤回，撤回卡只列缺口 | audit 的 withdrawn |
| QA07 | 停复牌记录被批量拒绝，预热路径不可达 | 数据岗保留中断标记，标签不能跨过中断，重新积累连续窗 | audit 的 interruption，minute_bridge 的 halt |
| QA08 | 缺格后持续停发，季节表无法恢复 | Training 分离原始特征日和成熟预测日，重积满完整行情窗口才恢复 | learn 的 recovery_after_a_gap |
| QA09 | 迟交数月的成交证据进入历史共同日 | Training 同时核外层接收、证据、独立复核与当日检查截止 | audit 的 real_transport_clock，signal_review 的 late_review |

## 固定提交 602e516 的复验与补充

| 编号 | 复验问题 | 修复与回归 |
|---|---|---|
| RT07、QA06–07 | 停牌后旧排名和收盘价可能继续生效 | `restrictions` 依当时已收到的独立审核重建暂停区间，核到实际退出。`integrity` 的 halt、`audit` 的 verified_status |
| RT10 | 旧 333 日前缀不足以保留合法折，只有日频输入也会触发分钟停报 | [预热计划](runtime-warmup.md)分开新闻、日频和分钟时钟，腿缺失仍停。`warmup` 及 `recovery` 的 daily_prefix、warm_minute |
| RT11 | T16 窗口混入过期反馈或跳过缺日 | `daily` 的 review_window、aci 检查 0、59、60 份反馈，报告和复核重用交易日历 |
| RT15、QA13 | 同代码异标的、复权或币种混入 | `integrity` 在输入、价格锁定、窗口与复算交叉核验。wrong_identifier、daily_and_event、wrong_instrument |
| RT16 | 外层晚到，内层已核材料被提前采用 | 完整保存来源身份，以实际传输、复核和来源最晚时刻为准。`integrity` 的 transport、envelope |
| RT17、QA11、QA17 | 计算跨过十秒，成本失效或用发出前价格结算 | 最终时钟和成本同时绑定预测摘要。`integrity` 的 inclusive_ten、issue_visibility |
| QA10 | 嵌套测试材料可能混入研究账 | `integrity` 的 nested_and_source 在入口和历史校验双向阻断 |
| QA12 | 历史日期格末不可直接选取或带入后见信息 | `desk` 可选格末并限制各面板时钟。`browser_check.py --replay` 检查历史导航 |
| QA14 | 完整回放后仍可追加合法事务 | `seals` 拒绝变动，核终态计数和见证。`integrity` 的 seal |
| QA15 | 恢复件可声明错误模块 | 按原事故派生恢复对象，核外部独立复核。`integrity` 的 recovery_uses |
| QA16 | 异常成交量或收件前故障造成循环 | `integrity` 的 bad_volume 隔离输入，服务按实际执行阶段登记故障 |

[T15 消融复检](runtime-retirement.md)、[七刊私有计划](runtime-apple-batch.md)、学习资料升级、跨越停牌的退出和隔离参数分别有 `retirement`、`apple_batch`、`readings` 和 `audit` 测试。前台操作只做匿名协议测试和编译，不作真实阅读凭证。

## 固定提交 baa961b 的复验与补充

| 编号 | 原问题 | 修订与复验 |
| --- | --- | --- |
| QA18 | T16 三个入口对口径切换处理不同 | `daily_coverage` 统一有效签发、交易日历、标签时钟与选择、RV、IV、事件叠加口径。`test_daily` 校验一项切换后 60 日降到 59 日 |
| QA19、QA10 | 内层逐笔原文和读报测试记录可混入 | `integrity` 穿透解析嵌套 JSON、来源清单和驼峰标记。`test_integrity` 与 `test_supplements` 分别核原文、读报 |
| RT18 | 预先知道的因子预热缺口会让整日训练和影子无法完成 | `signal_plan` 按锁定版本、参数、格宽和交互项算首个适用格。预热输出纯漂移，整日登记和标签仍需齐全，因子分数、成本与冻结比较按共同适用格。`test_signal_plan` 和 `test_audit` 核 192、190、183 格与早收日 |
| RT19、QA20 | 输入截点有效的交易资格在签发时已过期 | `engine.slot` 再核实际发出时刻，等于失效时间即停，输入截止保持不变。`test_integrity` |
| RT20 | 仅分钟实录可见的中途停牌未贯穿实际退出时刻 | `restrictions.trade_spans` 合并逐分钟与独立状态证据。事件、日频、盘中训练、成本复算核实到首个可执行退出。`test_audit` |
| RT21 | 上游只有线索，需手制底层协议才能交接 | 见[研究交接](runtime-briefs.md)。四角色按结构交草稿，原件、复核、盲评和交付分时保存。`test_briefs`、`test_financials`、`test_apple_material`、`test_sec_facts` 验证正反例。自动收取必须明确开启和核准来源，实人署名不由程序生成 |

## 固定提交 73646f3 的复验与补充

| 编号 | 原问题 | 修订与复验 |
| --- | --- | --- |
| RT22 | 异主体材料可改变上市状态或形成预期差 | `source_rules` 在草稿与入账时逐一核对资格、金额、指标、信号和所引原件。事件须能从公告前已核的同口径指标重算。`test_research_runtime` 复验夜间和盘中 |
| RT23、QA22 | 同一发布方大小写、空白和全角变化可能算成多源 | 按发布方、已知别名、正文、站点和文档去重，保留原始显示。行业观测与公司观测分开。`test_briefs` 复验同源拒绝与独立双源 |
| RT24 | 季报不齐时跳过部分表格核对 | `financials.attach` 先逐件对可匹配的原件、财季、时钟、金额、表内引用和单位，再判是否可自动附齐。`test_financials` 用三份原件覆盖五类错误、时钟和合法部分结果 |
| RT25、QA23 | 复牌后部分模型整日停报，普通修订覆盖中断或签发中途未复查 | 三路在签发时复查中断，冻结价格，按受影响分钟重建连续区间。因子按各自所需的完整柱恢复，全日量价缺口保留。`test_interruption`、`test_signal_plan` 覆盖停牌、恢复、训练、影子及实价 |
| RT26、QA21 | 回到旧正文或同网址换线索仍能复用原审批 | `brief_material` 以相邻版本登记转换。收件即撤下旧依据，已交付件或已封盲评另开待核件，审批与投票不继承。`test_briefs` 验证原文、趋势、论文、投票和原时点读取 |
| RT27 | 底层导入可混用非独立投票 | `brief_review`、`research_events` 共用独立性检查。核三名实人声明、身份和隔离编号，排除作者及复核人。`test_research_runtime` 校验事件库与盘中标记 |

`test_midnight` 使用隔离虚拟时钟驱动实际服务，检查休市日、周五与周日、盘前和开盘、错过截止时间、重启及每日备份。独立复核人身份真实性和材料授权仍由实际保管流程保证。

## 固定提交 148f7e0 的复验与补充

| 编号 | 边界反例 | 修订与复验 |
| --- | --- | --- |
| QA24 | HTML 仅更换页头脚本、空白或等价时区也撤回原结论 | 区分文件摘要与正文版本，保留首个核验凭据及后续文件摘要。正文和首发时间实变会停用原件。`test_briefs` |
| RT22 补充 | 同一事件混入更早的异股官方稿，改变首发和可信度 | 逐条核对直接来源。传导影响逐件另审。`test_research_runtime`、`test_briefs` 验证主体、顺序和早收市边界 |
| RT26 补充 | 仅修订事前预期来源，封存盲评卡住或旧事件消失 | 预期指标和其全部原件进入依赖。按原交付时点复原旧基准，后续重开、重评和换版，保留旧事件历史，异步收件刷新预览。`test_briefs`、`test_financials` |
| RT27 补充 | 底层复核人被写成模型仍发出重大事件标记 | 各入口统一人员校验，保留角色和作者不得签复核。`test_research_runtime` 复核夜间和盘中 |

`test_research_scope`、`browser_scope.py` 另验已核方向、公司线索、未上市标杆与每日跟踪。临时账中查看和取消操作不改留存设置。上市资格、完整市场范围、独立复核及实钟业绩均需另据。

## 固定提交 3cda148 的复验与补充

| 编号 | 边界反例 | 修订与复验 |
| --- | --- | --- |
| RT22 补充二 | 直接报道与间接传导分包送达，合并时错借首发日或来源等级，倒序可能丢掉旧版 | 分开保留归因、时钟和来源，冲突期间暂停使用，既有标签保留，后续估计排除争议事件。`test_event_sources`、`test_daily` |
| RT26 补充二 | 次要材料撤回后，旧三票重发同一评分，重新激活已撤回的事件 | 验前版关联、全部投票时间、轮次与票据。错误重发单独拒绝，独立重评可恢复。`test_event_sources`、`test_briefs` |
| QA24 补充 | 行内标签拆开数字，隐藏值互换，空格位或跨列变化时原始文本相同 | 增加静态可见性与表格位置校验，复杂结构保守识别。`test_html_proof`、`test_briefs` |
| RT28 | 本机回环受限或断连时无法辨认服务状态，停机前后端口可能易主 | 标准错误显示代码与操作提示。停机前复核目录，收到明确连接拒绝才确认关停。`test_cli_status` |

## 固定提交 1153a39 的复验与补充

| 编号 | 边界反例 | 修订与复验 |
| --- | --- | --- |
| RT22 重叠归因 | 争议事件自身未被使用，但同股同段收益全部记到其他事件。16 组中一组有争议，理论值 9 被估成约 8.31 | 联合估计前先扣留受影响的同股、同日、同段收益。16 组余 15 组仍得到 9，全部争议则不估。另验中间未标签日、首次盘中披露和其他标的。`test_daily.Responses` |
| RT26 全部评审批次 | 连续换版后拿第一版票据给第三版，或只改引用重新开启过期十分钟窗口 | 逐事件保存已使用轮次、票据和替代关系。验证最早一票严格晚于撤回，拒绝降级，保留有效后继。`test_event_sources` |
| QA24 预格式金额 | 用空格对齐的财报把同一金额从第一季度移到第二季度，或相互覆盖的显示属性让金额变化不被发现 | 保留预格式位置，复杂显示声明保守重核静态结构与文本。`test_html_proof`、`test_briefs` |

## 固定提交 5b784e2 的复验与补充

| 编号 | 边界反例 | 修订与复验 |
| --- | --- | --- |
| RT26 旧格式 | 无轮次历史输入在第三次增删来源时沿用首版一票或三票，可重复打开重大窗口 | 新旧格式统一核对同一事件、同一评审人、同一绝对时刻。一票重复也拒收，换时区、改大小写或后补轮次不能重复计票。`test_event_sources`。独立来源与首发冲突夹具分别指定复核时钟，原冲突断言保留 |
| QA24 显式换行 | 预格式财报中换行标签被压成空格，金额挪列未重核 | 预格式区分普通空格、换行和块级分隔。`test_html_proof` 校验三种换行标签和字面换行在多列中的位置 |

## 接线时的新反例

- 分钟生产端同步失败曾留下可读取的决定。现在先同步回读终态，再创建摘要绑定的就绪标记。缺标记不收。已封停报的分钟重启不补收。指数缺量只保留原缺失声明。见 [分钟桥接](runtime-minute.md) 的接收和故障测试。
- 同一公告反复拉取不能形成冲突版本，连续失败要保留原时钟。订阅登录方式、额度触线、调用中断、用量缺失与文献版本错误见 `test_connections.py`。
- 副本恢复只到新根目录。来源不明、虚拟盘、同盘分区、损坏收据或回读不一致不满足独立性。只在本机做临时备份和恢复验证，不能把匿名盘映射测试算作实物介质验收。

错误的回放保留原名和原账。修改代码、输入或配置后一律新开回放。旧账如有校验失败则隔离并另取已核副本，禁止改写历史结果或把诊断证据转成真实交易许可。
