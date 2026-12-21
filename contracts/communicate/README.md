# communicate 消息与访问契约　0.1.0

所有跨模块交换走同一入口。业务字段和时序见[模块对照](../../docs/review/02-M0契约草案.md)，例外见[裁决](../../docs/review/03-待确认事项.md)。本环只定义协议，权限、数据库、调度与验证器都没有部署。

## 接收顺序

1. 先校验 [envelope](envelope.schema.json) 与角色权限。message_type 用“域.名称”定位 contracts 下同域的同名 .schema.json。仅允许枚举表中的名称。在受控存储解析 payload_ref，核验原始快照字节的 SHA-256，再按对应 schema 校验正文。不得以外部任意路径或远端 URL 作为内部引用。错误返回独立 fault，不能捏造一个满足正常结构的空结果。
2. 按 message_id 去重。同 ID、同摘要返回原回执，同 ID、不同摘要隔离并告警。业务侧另按证券、目标日、as_of、版本与业务主键去重。事件更正以同事件新 revision 追加。实际重试同任务同截止，回执保留每次 attempt。缺版本、缺依赖、未知 schema、修订逆序或引用不一致即拒收。
3. as_of 表示业务信息截止。首次可知、接收、处理完成、复核、发布、生效各有时间。available_at 是本消息实际可供下游读取的时刻。夜间证据必须在信息截止时或更早实际可知，截止后首次取回的旧稿不得追加入当晚输入。派生消息可在截止后计算、复核，但不得纳入截止后新事实。重放按历史当时已知版本。盘中另见行情协议。t 限定成交发生时间和 bar 边界，版本可用时刻不得晚于本次输入冻结。冻结不晚于实际发布，正式发布不晚于 t 后 10 秒。按历史快照回放，不得用迟到重发的 bar 替换已发布输入。过期、停牌、熔断、过晚或跨日旧卡拒发。缺时区或时间相互矛盾须拦截。
4. 依赖回执须指向同一批、同一批次摘要和同一名单版本。review 的 accepted 才能解除相应业务阻塞。发布正式变更另需 Mu 批准、生效日、QA 与适用影子证据。版本内容变化须重新审核。被拒、仅影子、未批准或回填消息不得伪装成正式实时输入。
5. 版本号按主、次、修订位维护。不兼容的字段、单位或时间语义须新主版本及变更单。新增字段按新 schema 显式切换，旧读端不可静默忽略。文案勘误不改变字段语义。每次变更留旧快照，独立切回须复核上下游兼容性并得到批准。

## 注册表与授权方向

| 域 | 载荷 | 生产与消费边界 |
|---|---|---|
| communicate | task、change、review、quality、fault、view | 总控派发与收回执，人工入口接收 Mu 变更，业务复核独立签结论。质量和故障记录送总控，页面只读 view |
| news | article、trend、company、score | Skill1 登记材料，Skill2 形成方向，Mu 选择后 Skill3 研究评分。正式名单给 Agent 3，页面只读 |
| news | event、observation、delivery | Agent 3 对事件与公司逐条记账，日交付两类引用与质量报告。先发 review，再发阶段二、三或 Page 2 |
| news | label | 独立写入端 label_store。只允许 response_training、evaluation 和 qa 按成熟日、训练截止读取。特征、实时和页面无标签读取权限，禁止借其他引用绕过 |
| markets | session、bar、flow、cost | 已批准来源经日历与数据模块校验。同口径的市场快照给离线、实时和评估。可选订单簿缺失时标明代理 |
| predictions | cohort、baseline、response、prior | 阶段一 → 阶段二 → 独立阶段三。先验卡须有 Agent 3 两项交付的已通过复核引用。盘中只读 |
| predictions | features、forecast | 转换侧仅使用已闭 bar。预测侧六分钟合计或带原因停发。过期状态同步实时页，清除旧值展示 |
| predictions | candidates、training、evaluation、shadow | Learning 仅提案，Training 独立比较，评估与影子留存结果。任何角色均无自动改变正式版本的权限 |

完整性约束还包括消息与载荷日期、证券、版本、模式、成本引用一致。predictions.forecast 仅允许三种传输状态。READY 和 DEGRADED 当且仅当正文 kind 为 PREDICTION，必须有非空白模型和因子版本、复核、质量及至少一份输入快照引用。解析全部快照后必须能定位对应 prior_card_id、feature_snapshot_id 及所用成本依据或不可用原因。NO_PREDICTION 与同名 kind 双向对应，禁止方向或数值，不能因缺正常快照阻止停发。其他故障单独用 fault 记录。cost 的 round_trip_bps 对应预测的 round_trip_cost_bps。合法降级须带原因和质量引用。空候选清单是可核验结果，断源或未覆盖写缺口。只允许有明确降级规则的项继续。

## 失效与解除

通用参数、权重、窗口及格长（parameter、weights、window、slot）的 decision 为 approved 时须有非空白 regression_ref、Mu 批准引用和生效日。接收端还须解析回归引用，核验对应的候选版本、测试结果和 QA 证据。空白、不可解析、版本不符或缺结果均不允许正式生效。业务复核和熔断解除的对应引用也要验证非空白、可解析且已授权。预览和待批状态不能借此转正。

[参数表 S40–S64](../../docs/review/04-首批参数表.md)按任务定义总时限。实时不重试，其他允许一次重试并共用首次截止。格末后第 7 秒未就绪的 L2 走已备代理，正式全链最多 10 秒，20 秒只作清理。单股与全局熔断范围见 R09。用量预警与硬熔断见 R10。缺少必需数据、过期、预算触顶等原因分别记录，逐一解除。故障恢复和 Mu 确认缺一不可。
