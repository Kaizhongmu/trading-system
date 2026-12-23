# 预定声明窗口与区间校准

**S78。** 倍率报告在本轮收盘账中独立重建全部九组误差和校准反馈。需保持错误流原长度再改值测试。旧输出可直接核验，不改原汇总。完整复演仍需独立外钉。

## 资料准备

1. 使用[风险校准研究](risk-bands.md)同一开发前缀的登记、逐日预测、标签、独立价格账、时钟和完整复演见证。拒绝打开保护段。日程依据[逐年原件说明](../../DECISIONS.md)和 policy_calendar 的版本清单。原件、指纹、取得时间、外部登记和结果留在本机。归档时刻与当时可用时刻分开。
2. 事前只读封存 HIST-22，字段见 policy_replay._context。method 使用 policy_windows.METHOD。实际运行时，先外验登记和原始来源清单，再传 protocol、pin、parent、calendar、clock_pin、source、documents、output 给 policy_replay.run。每个输出目录独立。先写日程，核当日父预测，再冻结新分布，之后才读取价格与反馈。观察者可按月取得原子回执。前一晚 23:59 的日程不能证明具体发布时刻或声明内容。缺口日禁止补齐。
3. 固定返回汇总摘要。用原参数和 summary_pin 调用 restore，独立核入口顺序、月包和末态。检查新建与重载两条链。生成独立见证，含登记、日历、汇总、末锚、状态、日期范围、关键读取次序及权限开关。原结果不被后续研究写入。
4. 事件区间另行登记 HIST-23。origin 依次绑定首轮登记、复演见证、日历、汇总、末态和收盘链尾。method 使用 policy_intervals.METHOD。独立准备进程运行 policy_intervals.prepare 读取已复验的研究前缀，将规范化摘要索引写至受控位置。只有日期和哈希供训练时钟使用。以 plan、pin、prior、review、index、index_pin、calendar、source、output 调用 policy_intervals.run。每一天先核预告和已发预测，先落新候选，之后校验结果指针并读取原收盘。按月留痕。新汇总和原参数送入对应 restore。每个日点分别核六次关键读取。复演不增加样本。
5. 两轮恢复均需要外部独立核验，不能靠重算摘要自证。两日队列按当日的反馈摘要重验。口径与候选见[参数](../../config/parameters/README.md)。原始 12 项比较中的混合结果仅属登记的全期对照，实际学习门槛另按启用样本计。事件配对按日而非格数，普通日不能补足。缺独立证据、成本或合格样本保持关闭。参见 [S77](../../docs/defects.md)。

## 交接和验收

policy_reports 与 policy_interval_reports 分别用 render(source=..., summary_pin=..., output=...) 写入本机新目录。verify=True 复验所有离线页。逐日缺口、稳定性诊断、两次重载凭据在本机交接。日历之外不外推。总体均值和分年结果都要看。

Dashboard 沿用[日频组合包](daily-pool.md)。policy_study.overlay 传入已验页面、父包 replay 元数据和两组连续六元组。每组为研究目录、汇总摘要、登记及摘要、复演见证及摘要。用新投影摘要和引用向 refresh_release.create_release 传 policy=(refs, projection_pin)。读轨道时核同一时钟、有效更新日、两种完整度、原同格数量和区间宽度。默认看最近可配对日，可切全部交易日。显示到游标当天收盘核对后为止。父轨不可改变。保留真实前瞻和独立样本。

运行 tests/m6/test_policy*.py、tests/m4/test_overview.cjs 和整库回归。重点查 T−2、缺日、边界、窗口不足、隔离、改签、复算和两档误差分。四种宽度离线核对实际包。独立监工最终结论和合并依据见对应 PR。工程用隔离克隆核恢复和撤销，运行失败切回上一验收包，保留历史日志。
