# 收盘日线收件核对

[核对程序](../../src/trading_system/close_receipts.py)只读一次[手动刷新](../M6/manual-update.md)封存的子计划和本机日线回执。它不联网，不登记预测、基准或交易日，不向模型提供数据。各项结果含受控标识，只留在仓外本机独占目录。

## 输入与截止

```python
from trading_system.close_receipts import audit_close

report = audit_close(path, pin=pin, calendar_available_at=calendar_available_at)
```

path 为手动刷新生成的子计划绝对路径，pin 为独立保存的该文件摘要。calendar_available_at 是本次日历的真实可用时刻，须不晚于刷新开始。调用方核对该计划确为本次实际运行，保持目录与原件稳定。程序通过 load_plan 内置的 bind_refresh 核对原计划摘要、研究有效期、范围、刷新前后日历及来源。

默认读取真实本机时钟。只在外部已封存历史整批结果的复验中，另传原报告中的 observed_at 复算并比对原件。调用方负责保存及验证外部封存摘要，不能从待核材料自签。未来时钟一律拒绝。历史复验不改变当时可用性或计天结果。

- close_at 是目标交易日实际收盘，session_type 区分正常与早收，earliest_fetch_at 沿用原价日线入口的美东 16 点门槛。早收后至 16 点之间选择早收当日作目标，返回 DAILY_WINDOW_PENDING，不发日线请求，不接受旧日替代或伪造的新回执。损坏的存档保留原错误。非交易日仅可核对最近已收盘的交易日。
- 需要 earliest_fetch_at ≤ started_at ≤ finished_at ≤ observed_at < next_open_at。实时复核跨过下次开盘时也拒绝。按 started_at 和 finished_at 两个截点分别重读当时最新回执，后续刷新不补入旧报告。
- plan_pin 和 origin_pin 分别绑定子计划及原计划。directory 列原批次目录检查的 status、resolved 与规范字节摘要 sha256。仅在完成检查且没有问题项时 resolved 为真，不能据此证明当前停复牌状态。published_at 始终为空。observed_at 为核查截止，回执内同名字段为本机实见时刻，stored_at 为原字节保存时刻，available_at 为本机校验后可用时刻。

## 分项与总数

rows 按代码组织，kind 为 equity 或 etf。counts 的以下七种状态互斥，合计等于 total。attempted 是实际尝试数，with_revisions 是重叠行存在修订的标的数，两者不再加进总数。

| 状态 | 含义 |
| --- | --- |
| arrived | 本批实际请求并收到目标交易日，交易日序列已核 |
| cached | 刷新前已有合格目标日缓存，本批无新请求 |
| stale | 本批实际返回旧窗口，未收到目标日 |
| failed | 已尝试但失败，保留原错误码，不能用缓存填补 |
| suspended | 前一项触发停源，本项没有发起新请求 |
| not_attempted | 例如原档损坏，未满足刷新条件 |
| invalid | 日序有缺口、出现非交易日或与缓存证券身份冲突 |

previous 单列开始时缓存，receipt 只列本批实收或已核合格缓存。未收件时两者不可互换。latest_session 是实际窗口尾日，lag_sessions 按日历计算相差的交易日数。遇到无效日期无法确定时留空。旧窗口即使存在修订也不能作当日收盘价。

原始回执和行情字节必须通过 [market_feed](feed.md) 核验。按原始十进制数值比较相同证券重叠日的开高低收及成交量。overlap 是实际可比较行数，differences 仅列改动日期与字段名。无独立新件、无旧件或证券身份不符时不做比较。无网络回件的错误只能核对封存的刷新记录和缓存边界，不能独立证明供应商的状态。只核原价，eligible 为假，day_credit 为 0。

运行 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p test_close_receipts.py`。用例使用合成行情字节与本机临时文件。研究候选组装、评分、在线请求及目录采集被隔离。真实计划验收仍需另核。
