# Skill1 · 同一结果页连续检索

基于 [M6 工程](../M6/build.md) 的 d8ac368。此项为可独立撤回的性能改进。原始时限、输入授权、版本、优先来源、归属、核验和登记方式不变。未接入自动读报或修改电脑上的读报程序。

## 前台执行约定

按 [Skill1](../../.agents/skills/skill1-intake/SKILL.md) 先核许可和目标，在原批次内用同一个 ReadQueue 取票。第一项照常搜索，逐字核对实际回显。后续仅当刚完成一张同范围票，才由前台操作者取本次全新结果面和卡片。禁止保存或传给另一进程当作下次开卡许可。

```python
ticket = queue.take(ax=True)
if ticket is not None and queue.can_recheck(ticket):
    opened = recheck_visible(queue, ticket, observe=read_current_results)
```

从 trading_system.targets 导入 [recheck_visible](../../src/trading_system/targets.py)。示例中的 read_current_results 由获准前台适配方提供。它只读一次当前已选源标签，返回一对值。

1. 当前 AXView 的 surface 为 results，须有前台窗口、原标签、发布方、未修改的完整搜索词和当屏标识。结果面不能冒用卡片、文章、父标签或仍在输入的搜索框。
2. 当前完整可见卡片的元数据。每项含 publisher、title、target_ref，可选不可变 version_ref。屏幕标识需经前台方独立确认原结果集仍在，禁止从票中抄回。先核窗口，优先提供按需迭代器，逐卡读前查原截止。已物化列表由前台自行在取数时核窗口和时限。不能核到的目标不打开。

不符合复查前提时按原流程，在首次时限内走查询和卡片确认。若进入复查，旧票立即失效。返回空时先核故障，不允许再次使用原票。仅 open 新票允许按原核准步骤打开唯一卡。详情返回时仍用 complete 核原目标、来源、版本、证据范围、源标签或父标签和独立回执。reused_query 只用于统计。换批、重试、备用、缺少完整上下文或跨屏共享组禁用复用。异常中止前台不会改写其他通道回执。

## 复验

从仓库根用标准库运行计数对照。完整 M1 回归与历史缺口核对另依[原口径](build.md)。

```sh
PYTHONPATH=src python3 -B -S tests/m1/query_probe.py
PYTHONPATH=src python3 -B -S -m unittest discover -s tests/m1 -p test_query_reuse.py
```

| 匿名路由检查 | 原搜索次数 | 当前搜索次数 | 仍须保留 |
|---|---:|---:|---|
| 同屏八目标、十六个请求 | 8 | 1 | 八次卡片核对、八次详情、八份独立回执、十六个请求归属 |
| 四个目标分两屏 | 4 | 2 | 每屏首张票正常查询 |
| 分别换屏、换词、换发布方或换证据状态 | 每组 4 | 每组 4 | 每次正常查询 |
| 十组全部 | 45 | 29 | 53 个请求的结果一致，卡片、详情、独立回执各 45 次 |

[对照程序](../../tests/m1/query_probe.py)比较每个请求结果以及除路径标记外的全部尝试字段。[拒收测试](../../tests/m1/test_query_reuse.py)验证缺失、歧义、重试、窗口标签和时限。另对既有受控档案回放，原渠道缺口仍为五项，两个定向补查分别为未命中和局部可读。未改投业务。次数来自离线路由测试，不代表真实新闻耗时或七刊覆盖率。

撤回优化时停用复查入口，按原确认路径使用剩余时限。不得重发过期票或补造回执。恢复代码使用原受验提交，在隔离环境验证，正式操作走单独审批。
