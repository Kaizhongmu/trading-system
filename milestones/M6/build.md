# M6 · 影子评估与运行核验

受验上游为 [M5](../M5/build.md) 的 de77bb1。工程检查和业务验收分开。本环没有新的真实样本、有效影子日、自动服务或生产权限。先看[运行核验](../../docs/operations/checks.md)与[三页手册](../../docs/manual/pages.md)。

## 数据路径

1. 独立核验方按 [communicate](../../contracts/communicate/README.md) 核实审批、版本、时间与完整清单，逐项锁定候选及对照。稳定版与候选共享输入和评估样本。首次发布分开比较各自的三项基准，安全模式核停发且不打分。每个对照有自己的执行与审计引用。共用版本编号不能代替独立算法及其原始证据。
2. [影子统计](../../src/trading_system/shadow.py)按已结束交易日和成熟结果逐日计数。缺日和代理订单流明确列出。每个交易日有独立的输入、样本和评估引用。日内逐笔时钟、样本掩码、日聚合方法、缺口完整性及审批真伪仍由受控复核方验证。
3. [运行诊断](../../src/trading_system/safety.py)与 [S39 报警](../../src/trading_system/training.py)分开。S39 只看最近十个有效配对日，均值为负、t 严格小于 −2，且绝对幅度严格大于 0.005 nats/日才报警。试运行只给报警结果。浮点等号误报已用原始十进制日差复核。不可估计时保留缺口。
4. [变更预检](../../src/trading_system/change_review.py)逐项核对回归、共同有效天数、对照胜出、样本外、净成本、独立复核和 Mu 专批。同一交易日可并行记录多项，预检以一项为单位。回滚另验目标和恢复证据。没有自动发布、合并、解除、回滚或清除历史的操作。
5. [运行保障](../../src/trading_system/operations.py)按原晚和额度窗统计，核对开盘预留、延迟和故障回执。备份模块只验证元数据，不保管凭据，不碰数据副本。遇到告警时总控负责通知，当前无后台服务代发。

## 复验与恢复

依[契约依赖](../../tests/contracts/README.md)和 [M3 依赖](../M3/build.md)复跑。使用实际已审提交作为最后一个参数。技术演练只对已经审查的本地 Git 对象运行，所有合并和撤销发生在独立临时副本。可选 --validators 仅用于指定已核本机验证依赖目录。

```sh
PYTHONPATH=src python3 -B -m trading_system.review status
PYTHONPATH=src python3 -B -m unittest discover -s tests/m6
PYTHONPATH=src python3 -B -m unittest discover -s tests/m3
python3 -B tests/m6/drill.py 6 de77bb1 "$(git rev-parse HEAD)"
```

[演练程序](../../tests/m6/drill.py)核树、文件模式、字节清单、三份记忆与配置，复跑对应环测试，隔离合并再撤销，逐项核对基线。M1 技术副本跳过受控 v1 组，单独在受控环境复核。M1 至 M5 已分别隔离回退至 5593cc8、aa3931f、6840235、bc6a940、b76f1f0。每次树均相同。M6 本次结果和固定版本随草稿 PR 留存。

## 下一步所需真实证据

由 Mu 核定正式名单、评分快照及保留项。对已许可来源核对历史、延迟和留存范围，补齐必需日历、行情、原始收件与版本审批。正式影子须用真实同输入，单独汇报样本外、实际覆盖、净成本、每一有效日和未通过项。未启动的场景保持无预测。技术通过不能计入十日、代办合并或替代真实业务恢复。
