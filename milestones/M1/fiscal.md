# 同一份财季证据如何交给三个接收端

范围为 D18、D25–28、D48 与[公司研究契约](../../contracts/news/README.md)。使用 [041e678](https://github.com/Kaizhongmu/trading-system/pull/13) 的原件定位。冻结消息格式仍为 0.1.0。以下核查清单只在受控环境使用，不代签、不发消息、不导入旧研究批。

## 原件与独立核查

独立核查岗可在开单前选[按原位置核对财季稿](fiscal-drafts.md)，使用 finish_fiscal 替代第一步的位置转写。只在本机核原副本，不能免除后续签字和全批复核。

如开单前已选[原件分源封存](field-seals.md)，只以整单 finish 给出的 inputs、originals 代替下文第一步的结果。保留相同研究截止、签件和后续核验。

1. 在原工作单调用 [inspect_fields](statements.md)。全部步骤终结且原来源和整批时限都未到时，用 [field_inputs(as_of=原研究截止)](../../src/trading_system/search_batch.py) 读本机结果。inputs 按原请求位置给唯一的 record_ref、position、cell。originals 按回执给 [SourceDocument](../../src/trading_system/statements.py) 元数据。无匹配、多重、普通回执和被撤回的结果不交。待执行、坏钟或截止不合就停，不准从初版报告手填。
2. 独立核查者逐项查授权原件、原字节摘要、实见回执、列名、币种、金额倍率、期间、取值和计算底稿。审批权、真实签名及材料真实性由核查者验证。程序不会以输入的自算摘要证明核准。近四季按研究截止当时可知的发行人财历选取，不能依固定天数推回。缺报不以更早的第五季顶替。
3. 受控接收方先验原信封和 news.company，再调用 [check_company](../../src/trading_system/fiscal.py)。proof 只含 manifest 与 verified_digest。独立核准摘要按 review_digest 对版本标识、完整公司规范载荷和 manifest 计算。原字节仍以信封及原始快照摘要为准。复核完成时刻与原始可知时刻分开，不能用送审时间倒推当时可知。
4. 同一批的全部单条结果交 check_batch。以出版者、渠道、目标、不可变版本核对原件摘要。不同查询、股类或用途不能使同版异件共存。全批无争议后才有本机候选。不得据此更改正式分数或放行真实数据。

## 核查清单

由独立核查者提供。清单字段见[接收校验](../../src/trading_system/fiscal_evidence.py)。引用均为受控标识，不能靠下载地址推断版次。验件时建议按原表和原位置集中核对，避免为每个字段重开原件。

| 字段 | 核对内容 |
|---|---|
| scope | 公司载荷原样的 company_id、instrument_id、list_version、research_as_of。无证券标杆保留空证券标识 |
| issuer_ref | 已核实与本公司对应的原件发行人。证券与发行人的映射另核 |
| calendar | 一至四个最近实际财季，按期末从早到晚。逐期保留 period_start、period_end、首次 disclosed_at、首次 available_at。核过日历完整性才可出具摘要 |
| originals | 按实际回执列本次所需原件，保留用途和版本。不得携带未用件。独立审核方查每一原件及授权范围 |
| quarters | 以期末对应每行，含 source_ref、主回执 record_ref、非空 fields 和空值说明 missing。两张字段表严格覆盖所有八项，不允许交叉。字段缺项说明逐项对应原 missing_fields |
| quarter_gap | 有四季时为空，少于四季须指明 missing_fields 中对应的原因。完全无季且明确列出 quarters 时可无证明，以带缺口的公司快照留痕。其他无季说明另用只含 scope 与 quarter_gap 的独立凭据 |
| metric_map | 只列确实使用的原指标别名与目标字段。标准字段不能改称其他标准字段 |

单个 fields 项包含 method、calculation_ref、unit 和有序 inputs。原格沿用上一步的回执、单元位置和 [CellKey](../../src/trading_system/statement_index.py)。direct 只接受一格，计算引用为空。reviewed 需完整原格与已核计算引用。单格换单位仍要核对指标归属。同一位置不能既作现金又作负债。多格复核允许共用输入，不自动执行算术或证明算法正确性。

dd47c21 在本机复验被退回。同一原格在两股类可互换现金与负债，单格推算又能把百分比当金额。现按原字节摘要、位置、完整单元标识核双向一致，单格输出指标也须相同。跨股类同格同指标可以重复查证，多格计算可共用原格。单格换算的量纲不能变。金额的当期依据须有相应期间和量纲，不能通过无关的百分比列规避累计差核验。99ddbcf 复验中，已核别名一旦用于多格推算便失去指标约束。现用同一映射核对直列和所有推算输入。原始累计列仍按实际标识配对。同一原格的映射有无也须一致，不得借用其他股类的映射。

单季金额对实际期间。余额按期末。用年内累计或全年减前序累计时，起点、口径、单位、指标和范围一致，前序累计截至本季起始前一日。保留全部原件。计入多份原件的同一行取本版最后一项实际披露，证据可知时间不得早于最后一份依赖。原始日期、各自披露和可用时刻仍可核。参见[原件口径](statements.md#派单前)和[既有公司核验](upstream.md)。持仓只核其自身季末及实际披露，不能套用公司财季或据相同季末合并不同机构。

金额的显式倍率 ones、thousands、ten_thousands、millions、hundred_millions、billions 对应原币单位、千、万、百万、亿、十亿。其他原口径保留，展示为单位未核。比例以 % 存取，零仍须有原件。

## 三个接收端

| 入口 | 截止和本机材料 |
|---|---|
| [M1 单条](../../src/trading_system/observations.py)与[交付预检](../../src/trading_system/delivery.py) | observation_row 接 company_review，截止为观测 as_of。assemble 按证券取 company_snapshots 与 company_reviews，逐件验原始 news.company 快照及全名单、主分类。同批核销清单末项追加按证券排列的公司绑定，含快照引用、原字节摘要、验件摘要及主分类。旧核销摘要失效 |
| [M2 分组](../../src/trading_system/cohort.py) | clean_cohort 的 company_reviews 按公司及证券对索引，截止为同类估计 as_of。所有公司先核再选股类。Panel 保留公司、证券、验件摘要的唯一有序组，纳入 review_digest。verify_prior 另核成员和排除项完整性，不沿用旧签件 |
| [M4 投影](../../src/trading_system/views.py) | manifest.company_reviews 按公司原 payload_ref 索引，纳入已有视图摘要。截止为每个来源信封 as_of，不得越过视图截止。Page 2 另核对应观测截止。先核完整绑定，再移除本机凭据和无须展示的引用。Page 1 的资料编号仅同一公司可对照，Page 2 的事项及提醒引用用本页编号并标待核 |

## 复验与恢复

在[契约测试环境](../../tests/contracts/README.md)中运行。原件定位及财期边界仅用匿名局部输入。浏览器只做空态测试，步骤见 [M4](../M4/build.md)。

```sh
PYTHONPATH=src:tests/m1:tests/m2:tests/m4 python3 -B -m unittest test_field_manifest test_fiscal test_fiscal_cells test_delivery test_fiscal_cohort test_fiscal_view test_daily_labels
node --test tests/m4/test_*.cjs
```

旧观测时钟只核时刻，四个相同季末、无对应原件及披露早于期末都能穿过。另测真实日历日边界、期末与期间、累计差、任何空缺与零、同版异件、同投影换来源、浏览器序列化和切换夏令时。未用真实名单、评分、市场或财报执行整批。异常时保留受影响材料及拒收记录，停用依赖的本机签件。工程回到 041e678 时暂停这些接收路径，不能用旧校验器绕过已知问题。
