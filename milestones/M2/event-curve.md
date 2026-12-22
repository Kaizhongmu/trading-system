# M2 · R01 公告响应的离线复验

[阶段二入口](../../src/trading_system/event_curve.py)沿用[分层估计](hierarchical.md)的分段、增量和单次缩放。新入口增加条件方差、[响应契约](../../contracts/predictions/response.schema.json)和冻结复算。它不投递消息，不启用生产参数，不计影子有效日。

```python
inputs = dict(rows=rows, sessions=sessions, approved=approved, as_of=as_of,
              group=group, instrument_id=instrument_id, direction_sign=direction_sign,
              previous_announcements=previous_announcements,
              r01_decision_ref=decision_ref("R01"), t07_decision_ref=decision_ref("T07"))
candidate = fit_event_curve(**inputs)
# 只在候选可用且收到独立核验材料后执行
checked = verify_event_curve(payload, verified_refs=verified_refs,
                             reviewed_digest=reviewed_digest, **inputs)
```

上游通过 communicate 取得当时获准、已消歧的整库和交易日历。rows 与 sessions 用有序列表或元组。approved 按 (event_id, instrument_id, k) 映射到 (单条规范摘要, 六元组, 独立母公告 ID, 最早准用时刻)，须与库逐条对应。group 依次为同类、类型、方向、预期差、环境和年代。方向依照 events.direction_group，正组传 1，负组传 −1。中性组无单一符号，暂不拟合。previous_announcements 由同一范围上期账本提供，首次为空。来源权限、完整性、证券归属、公告独立性、环境和年代划分、交易所日历及上期账本真实性均须另核。

[run_policy](../../src/trading_system/run_policy.py)锁定 R01 和 T07，T07 半衰期取 overlay 的 252 个交易日。按已闭合且有可观察标签的不同交易日计算整库库龄，至少 10 日。六维组和每个时段、每个 k 均须至少 15 件独立公告。段内先在同一公告下跨公司平均，再按交易日龄加权。若同一证券存在重叠段，未获联合拟合依据就扣留。无新增合格公告、全组不足或无可用点时返回 degraded 及原因，payload 为空。无已验初值不走 DECAY。部分点缺样本时保留 unavailable_reason 和 eligible_events，阶段三取值处任一段缺失都会停算。

每点有 G 件公告，公告均值 y 已剥离方向，权重为 w，共同增量为 h。条件方差为 G/(G−1) × Σ[w(y−h)]² / (Σw)²。个股具有非零共同增量的可配对公告数 n 不足 30 时用 POOLED，固定倍率 1 的条件方差为 0。满足时用 FITTED，每条观测的权重 a 为 T07 权重除以该公告的配对点数。以共同增量 x 对个股同向残差 y 做无截距拟合，斜率 b 为 Σaxy / Σax²。每个公告先合计得分 S = Σax(y−bx)，再跨公告求平方和。倍率方差为 [n/(n+30)]² × n/(n−1) × ΣS² / (Σax²)²。倍率截至 [0.7, 1.3] 时仍保留收缩后、截断前的方差。该量以共同曲线和样本划分为条件，未覆盖共同层估计误差、公告间相关或截断偏差，不能解释为预测精度。

仅阶段二的独立核验者使用 event_review_digest(payload, **inputs) 计算冻结摘要，覆盖完整载荷、输入、决策及上次公告集合。verified_refs 必须覆盖 r01_decision_ref、history_weight_version、segment_report_ref、response.joint_fit_ref。前两者是方法指纹，后两者分别绑定聚合审计和本次拟合。joint_fit_ref 在此仅记录无重叠样本的整条拟合。摘要本身不认证审核身份。复验逐项重算且比较规范字节。对外只允许经核验的 payload 通过 communicate 交接，标签、批准表和本地审计留在阶段二。published 始终为 false。

按[契约环境](../../tests/contracts/README.md)运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m2`。[测试](../../tests/m2/test_event_curve.py)只用构造算例验证公式和门槛，未验证真实公告库或预测效果。
