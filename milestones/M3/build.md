# M3 · Part 2 离线工程交接

[M2](../M2/build.md) 的版本 `6840235` 为基线与恢复点。首批输入须由外部核验来源许可、当时版本、完整性、角色、审批及清单摘要。纯计算和拒收测试无需真实数据。未读取电子书作为研究证据，未启动订阅、训练、实盘或订单。

## 逐格处理

1. [MinuteTape](../../src/trading_system/intraday.py) 只追加同股、同日、同口径的已核一分钟 bar。市场和板块带各建一份供同一时点复用。每个 slot 从三份带的 snapshot_health 取得实际状态和连续末端。断一分钟不能跳过，复牌后重新积累。raw_factors 同时保留动量原始 bps 和除以对应 5、15、30 分钟波动率的指标。调用者须核准每个期限的估计口径和可用版本，零或缺失逐项标缺。隔夜与开盘以来涨跌分列，隔夜不参加剩余漂移。
2. [形态](../../src/trading_system/candles.py) 按交易所开盘锚定 2、6、12 分钟完整周期。双版十字及 14 周期 Wilder ATR 分列。反转确认只出现在严格晚于确认收盘的首个格末。D282 比例缺失不借用晨星。R02 的 20、40 日只按显式试档比较，未选正式值。形态、交互、阈值与统计方法须有获准版本。
3. [逐事件流](../../src/trading_system/flow.py) 以首个前档及完整连续快照按同场所最优档计算。以格末后 7 秒为 L2 警戒，未及时就绪则选已核的 tick rule 代理或标缺，代理不得用于真 OFI 基准。窗口左闭右开。核准清单必须证明完整，不能从没有取到事件推断零流量。
4. [时钟](../../src/trading_system/slots.py) 按实际收盘预计算剩余与未来 6 分钟方差，跨桶逐分钟分配。只保留完整窗口。[内核](../../src/trading_system/kernel.py) 预混三组权重。消息只能改 g 分支。极端档为已验证终值，不再乘候选常数。没有验证不推定默认 g。核内查表、乘加与规定截断，核外使用标准库 erfc 和 expm1 转换展示值。
5. [回放](../../src/trading_system/realtime.py) 核独立快照并调用 [Guard](../../src/trading_system/health.py)。上游负责把获准特征、当时使用的行情和真实来源绑定在同一清单。三源均须在特征冻结时可用。10 秒含等时，超过即停，20 秒清理。不可返回旧值。未获准的连续标准化项禁止进入模型。回放仅允许隔离诊断，message 始终为 NO_PREDICTION，diagnostic 不得送页面或其他业务模块。
6. Guard 仅用于同一进程或已核恢复快照。全局和逐股原因分栏保留。外部负责恢复原始账本，空表只供确认无故障时冷启动。缺原件或旧格式不得推断正常。解除需恢复证据与 Mu 确认，未提供自动解除入口。

## 夜间和独立检查

[Learning](../../src/trading_system/learning.py) 等 Part 1 完成后检查候选、证据、三档和淘汰窗口。空单不伪造候选。[Training](../../src/trading_system/training.py) 独立做带隔离的时序切分、配对计分、按日聚类、完整检验族 BY、三基准、净收益与影子劣化检查。实际模型选择、获准参数、输入完整性和未动用过的留出集仍待外部核验。训练端的比较不直接上线。

[成本](../../src/trading_system/costs.py) 复核三项之和及等号无方向。[可成交评估](../../src/trading_system/fills.py) 另按实际发出后首个可成交点和持有满六分钟的首个可成交点复核。最后一个完整预测窗可能无法同日实际退出。无滑点不判净收益通过。

使用[契约环境](../../tests/contracts/README.md)，离线 t 检验另按需载入 mpmath，本轮验证版本 1.2.1。五组受控 v1 依 [M1 配置](../M1/build.md)。依次运行以下检查。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests/m1
PYTHONPATH=src python3 -B -m unittest discover -s tests/m2
PYTHONPATH=src python3 -B -m unittest discover -s tests/m3
```

监工与泄漏审计打回晚到源、指数迟到错误缩小影响范围、故障恢复丢全局、坏状态异常与未决引用。修复见 [Skill1 复验表](../../.agents/skills/skill1-intake/references/recovery.md)。固定版结果随本环 PR 保留。未验真实数据链、付费源、正式模型、胜率、吞吐、时延或持久故障服务。M4 仅做两张研究页，M5 再处理独立盘中页面。不得把离线诊断当成实时发布。
