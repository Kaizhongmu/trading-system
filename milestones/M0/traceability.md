# 需求、证据与未覆盖项

| 依据 | 对象 | M0 核对 | 未覆盖 |
|---|---|---|---|
| P 参数与记忆，Q01、Q35–39 | [决策](../../DECISIONS.md)、[进度](../../PROGRESS.md)、[记忆](../../MEMORY.md)、[参数](parameters.md) | 条款编号、状态、引用、保留项无执行值 | Mu 门、正式生效、运行权限 |
| D6–49，Q05–10、R11 | [新闻与评分](../../contracts/news/README.md) | article、trend、company、score。检查线索准入、缺项、权重与生效边界 | 七刊覆盖、真实名单、实评分 |
| D51–84，Q11–18、R06、R08 | [事件](../../contracts/news/README.md) | event、observation、label、delivery。首日部分段、双交付与修订 | 物理隔离、盲评独立、真实成熟标签 |
| D99–133，Q18–23、R07 | [Part 1](../../contracts/predictions/README.md) | cohort、baseline、response、prior。按日增量、ACI、时间与卡范围 | R01、R04、R05 未决。估计和覆盖未验 |
| D144–217、249–297，Q24–31、R09 | [行情](../../contracts/markets/README.md)、[预测](../../contracts/predictions/README.md) | session、bar、flow、cost、features、forecast。固定六分钟、延迟、停发、代理、成本 | R02、市场权限、延迟实测与净收益 |
| D219–246，Q32–35、R12 | [评估](../../contracts/predictions/README.md) | candidates、training、evaluation、shadow。职责、样本外、基准与影子 | 真 OFI、收益检验、晋级 |
| P 调度及交付，Q02–03、Q37–38、R10 | [交换](../../contracts/communicate/README.md) | 信封、task、review、change、quality、fault、view。逐类注册、只读、故障恢复 | 页面、监控、预算实控和真实备份 |
| P 三道门，Q39、R13 | [核验](evidence/README.md)、[案例](../../tests/regression/README.md)、[恢复](recovery.md)、[回滚](rollback.md) | 元结构、版本、真实 Git 对象和缺口 | 案例 v1 已冻结。隔离演练按 M0-17 验收，原仓撤销未执行 |

证据范围见[结构检查](../../tests/contracts/README.md)。字段间的运算、可见时序、权限和数据真实性均需额外验证。
