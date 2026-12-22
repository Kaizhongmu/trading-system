# Skill1 · 财季字段签前核对

公司岗曾需要把已核位置搬入财季清单。手填一个非负格号时，单看字段无法证明它来自该原件。即使手填位置在原表以内，两格互换也可能各自说得通。此处在独立签字前直接按去向带入原件信息，并与同一批冻结的副本逐项核对。已签的 review_digest 和[三端接收检查](fiscal.md)保留。

## 开单前锁定用途

按[分源封存](field-seals.md)核原件、TablePin、实际原起点和时限。若要拟稿，公司岗另给 routes，核验岗从独立许可提供 approved_routes。两份表必须分开制作、内容与顺序一致。只有原单获准的本机非前台原件可以使用。本入口不证明签名、发行人和股类的真实对应关系。

[去向表](../../src/trading_system/fiscal_routes.py)各层按元组原序。

| 对象 | 需要核准的字段 |
|---|---|
| FiscalRoute | batch_ref、company_id、instrument_id、list_version、research_as_of、issuer_ref、periods、aliases。无证券标杆保留空证券标识。指标别名只列本路线实际申请的原标识及目标指标，不能覆盖标准名 |
| FiscalPeriod | period_start、period_end、currency、primary、fields。只按独立核实的实际财季顺序给一至四季。primary 独立指定主原件的 FieldUse，未指定保留空，绝不取第一件补上 |
| FiscalMetric | name、method、calculation_ref、unit、uses。直列 direct 一项、无计算引用。复核推算 reviewed 必须另给计算依据及有序输入。单项禁重复同一物理格。跨字段、股类单独核准 |
| FieldUse | index 对应原请求从零起算的位置，另核 origin 和 state_ref。不是原表中的物理格号。每个输入和主件都核对批次、用途、发行人和研究截止 |

## 读件与核稿

1. 用上述两张表创建 [FieldReview](../../src/trading_system/field_review.py)。沿用原工作单逐票取件和 seal_source。在整批原截止内调用一次 finish_fiscal()。不接受外部清单、手填位置、旧副本或临时改向。普通单继续用 finish()，一张单不能两边取件。
2. 总控先看匿名报告。complete 只代表完成处理。subjects 为去向数，fields 和 missing_fields 分开报完整项及缺项，released 只计实际引用的不同原请求数。一个请求在两字段重复使用仍算一次。审批、实际交付和覆盖均未完成。
3. 对准授权接收人，再按原路线序号调用一次 [packet.draft(i)](../../src/trading_system/fiscal_drafts.py)。只在本机进程交核。fields 保持接收端原字段结构，逐项带入真实回执、零基物理位置和完整 CellKey。主件缺失时 record_ref 留空。任一依赖不可用则整项不交，gaps 只列该项内部所缺的零基输入序位。未申请字段不算缺项。只带确实用到的 originals、metric_map。latest_disclosed_at 和 latest_available_at 分开取所含依赖的最晚时间。缺件时不代表整个财季的时间。
4. 核验岗对原字节、字段值、财季覆盖、主件、用途和计算过程分别核查。签字前用 packet.compare(i, draft) 比对当次交出的同一副本，只核一次。精确匹配仍需独立审核和真实凭据。手抄件、重建副本、自算摘要或其他批次的同值稿都不能替代。禁止以核对返回值证明后续改动、身份或签字。
5. 保留[公司证据](fiscal.md)的独立批核与 M1、M2、M4 检查。本稿不带金额、评分、业务缺失原因、真实审批或完整日历，不能当作正式清单。真实名单、评分、投递仍由 Mu 确认。

## 缺依赖和重放

初版 c377393 的字段缺一格时会略过同项已核输入的指标归属。两个股类分别把同格认作营收、其他金额或没有映射时，会误交完整的那一项。现先核所有仍有效的实见输入，逐原件、格号、单元、指标映射及维度比对。缺项的已见格只参与查冲突，不添原件、时间、映射或已发数量。未见格和已撤件不参与。主件只按主件用途核。

同次退回还发现已发稿可以被重设。现禁止重新初始化原单、重设拟稿包或用返回类型和手写稿自行建包。保护范围是本机正常接口。原件真实性、接收人身份和进程安全另核。

## 退回和复验

申请错位在读件前退回。整批坏钟、中断、超时、已核输入的单位、财期或同格归属冲突均不交稿。原件撤回影响相应输入，不能用另一份件填原空位。比对失败后冻结该稿，查原件与批次，不重放。工程恢复点为 [#24](https://github.com/Kaizhongmu/trading-system/pull/24)，只复现原定位，不用自填格号替代签前核对。详见[恢复清单](../../.agents/skills/skill1-intake/references/recovery.md)。

```sh
PYTHONPATH=src:tests/m1 python3 -B -S tests/m1/fiscal_draft_probe.py
PYTHONPATH=src:tests/m1 python3 -B -S -m unittest test_fiscal_routes test_fiscal_drafts test_fiscal_draft_probe test_field_review test_fiscal_cells
```

匿名八行四列，按列请求，原表按行读取。选 16 格和 32 格，分别直接带入 224 和 448 个定位字段，每格含回执、位置和 12 项单元标识。两路逐格相同。交换第一季两个合法格号后，旧的字段局部校验仍通过，签前比对两次均拒绝。两路均读件一次、提取 32 格一次，另核一份独立表序证据的 32 格。新路线需要计划和独立核准各一份，每份明确 16 或 32 处字段绑定及四次主件指定。统计是转写量，未测实际节省时间、实件交付或签署。
