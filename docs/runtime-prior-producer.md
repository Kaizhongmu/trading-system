# 盘前先验卡待核件

在盘前调度中，独立材料收齐后、激活已核影子前，调用 [prior_producer.produce](../src/trading_system/runtime/prior_producer.py) 的 `produce(home, settings, session, at, mode, clock=e.clock)`。传实际读取时刻的 ISO 字符串和目标交易日历。没有配置或没有该日条目时返回 `None`。协作端不触发程序时，原有[已核读取](runtime-approved-daily.md)照常运行。

## 输入

保管岗调用 `dump(weekly=…, daily=…, article_sources=…, received_at=…, reviewer=…, fixture=…)` 编排本机私有原件。前三项沿用[已核归档](runtime-approved-daily.md)的定义。无需已交付日卡。周包含完整面板、HAR 和响应原件，阶段三须已有 Agent 3 双增量、覆盖、对账、签件、前收、校准报告、经复核引用和独立的 `reviewed_digest`。保管岗从外部核实原件、权限、各签件、适用日期和接收复核人身份。摘要只做比对。

工作区私有 `prior-inputs.json` 按目标交易日、版本两层索引。每版单列四项。

| 键 | 内容 |
| --- | --- |
| `source` | 受控原件的绝对路径 |
| `input_pin` | 独立渠道核准的原件 SHA-256 |
| `reviewer` | 原件指定的独立复核人，不能是计算或盘中接收角色 |
| `outbox` | 另设的待核目录，与原件目录分开 |

目录为 0700，文件为 0600，仅限仓外本机。按 R05 的交易日历选截止已到且已配置的最高版。没有 v2 配置时仍用当日 v1。配置 v2 后若收件不足或不合格，返回该版拒因。可显式传入 `version="v1"` 或 `version="v2"`。周五训练不算周一已核日卡。开盘后不补制。

## 交给独立复核

成功后仅在待核目录新增 `交易日.标的.版本.json`。同版重读重算并比对原字节，冲突不覆盖。信封为 `predictions.prior`、`REVIEW_REQUIRED`，仅送指定复核人。返回卡、草案摘要 `draft_pin` 和最小来源摘要。缺件、时钟或范围不合格时返回 `BLOCKED` 和 `gaps`，仅够点预测时保留冷启动原因。两种结果均不发出、不计日。

1. 复核岗调用 `verify(raw, input_pin, draft_raw, draft_pin, settings=…, session=…, reviewer=…, mode=…, at=…)`，以原件重算三阶段并逐字节核对。该调用不会签发。核准身份、来源和权限仍由独立岗位承担。
2. 若外部已批准本次交付，保管岗调用 `handoff` 并传同组参数及独立提供的 `envelope` 原字节、`prior_route`、`gate_evidence` 和最终 `received_at`。该 READY 信封须关联原基线和草案摘要，生成时间不得早于草案。函数核原门控和卡内容，只返回原格式的 `daily.json` 字节。
3. 仍由独立岗位核准该归档摘要、模型和开盘范围。[原接收端](runtime-approved-shadow.md)按既有授权读取。草案不写入已核目录，不产生放行信封、模型、实钟记录或交易权限。

[隔离用例](../tests/runtime/test_prior_producer.py)覆盖草案、独立交付、Part 2 消费、双版与拒绝。测试结果不代表真实资料已经到齐。

## 日卡与盘中的交接

09:00 ET 后待核区收起。进入「每日跟踪」的核准影子日卡复盘，可查看实际交付、收件、生效和启用时间。只有当获准信封明确引用这份本机草案，且当时的选择、版本、卡、周包及日频输入都能核对时，才显示采用的草案和输入编号。同一卡号本身无法证明来源。未引用本机草案的其他独立获准日卡仍按其原始证据展示。

首个实际预测给出预测编号、读取的日卡和特征版本、签发时刻、模型及预期收益。点「查看首格预测与实际值」打开同日同股首次实际使用这张卡的时格。停报和未发出的草案不算消费。`browser_shadow.py --cycle` 在临时环境用独立测试回执跑通服务重启前后的这一流程，`--auto` 覆盖同值但未引用本机草案的交付。
