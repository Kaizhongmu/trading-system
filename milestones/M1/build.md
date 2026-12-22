# M1-B01 · 工程交接

Mu 已放行与 Q02 并行的工程实现和技术验证。正式名单和评分仍待确认，真实投递及整环验收均未放行。没有上线、自动采集、行情、训练或订单。冻结契约维持 v0.1.0。前一技术恢复点为 `012af04`，失败时停用本批入口，保留原件、失败记录和分支历史。

## 先使用共用入口

从仓库根目录使用 Python 3.9 或更高版本，需有系统时区数据和[契约测试依赖](../../tests/contracts/README.md)。以下命令只处理标准输入中的受控数据，输出从零开始的请求位置，不保存输入。参数和访问条件见 [Skill1](../../.agents/skills/skill1-intake/SKILL.md)。

```sh
PYTHONPATH=src python3 -B -m trading_system plan < "$REQUESTS"
PYTHONPATH=src python3 -B -m trading_system match < "$SCREEN"
PYTHONPATH=src python3 -B -m unittest discover -s tests/m1
```

- 计划入口按状态、版本和目标分组。匹配入口只扫描一次已核快照。调用者在核准时限内使用 [ReadQueue](../../src/trading_system/collection.py) 逐项复查。队列保存在本进程，不能跨重启恢复浏览器状态。
- [登记预检](../../src/trading_system/intake.py)要求调用者提供独立获准的用途、出版者、渠道、记录引用和原始信封与正文摘要。核正文、冲突和旧版本。没有独立授权不能从输入反推许可。未解析的依赖拒收。无业务发送接口。
- [事件](../../src/trading_system/events.py)检查母子关系、来源、版本、时序及三票，按生效时刻在内存中重放。[观测](../../src/trading_system/observations.py)按公司研究截止、可用时间和实际交易日核对两日结构列，派生观测冻结另计，不写排名。[标签](../../src/trading_system/labels.py)仅独立内存连接，逐日按成熟状态写入，公开写入口只返新增数。没有部署持久隔离或操作系统权限。
- 新故障按[长期修复流程](../../docs/governance/team.md#长期修复流程)补入[技能复验项](../../.agents/skills/skill1-intake/references/recovery.md)，要求主责角色按新方法重跑。技能说明、调用者和代码必须在同一版。

## 已做的技术自测

五组 [v1](../../tests/regression/README.md) 仅做获批关系和时刻投影。运行者从受控交接提供 M1_CASES、M1_CASES_SHA、M1_FIELDS、M1_FIELDS_SHA，分别为目录、独立清单摘要、关联与准入字段文件及其独立摘要。不提供四项时明示跳过，缺任一不可认定完成。不得以现场重算的摘要代替历史授权。

本机 QA 对照用以下命令，按顺序传入前 43 批受验目录，目录名和独立回执留在本机。

```sh
PYTHONPATH=src:tests/contracts python3 -B tests/m1/archive_replay.py "${BATCHES[@]}" \
  --receipts "$RECEIPTS" --receipt-sha256 "$RECEIPTS_SHA" --repeats 5
```

先验独立回执、逐件原始字节和历史路由，再以同一组实际引用交替运行逐项读取和合并读取，最后复核原件。1,232 个登记版本中，本地文稿的 644 处登记引用涉及 195 个确切版本。五轮逐条一致，每轮少读 449 次。计时分开报首次核档、引用处理和终检。该结果仅覆盖本地引用复核。未测 Apple News 实际前台速度、七刊完整率或整批耗时。

## 未完成事项

先补独立复验。下一工程步为同批两项增量与质量、来源覆盖、复核请求的联合核验。停复牌、真实盘中部分日收益、假日顺延、实际故障和持久化恢复仍缺实证。没有使用研究档案生成业务事件、盲评分或行情。R01–R05、未决参数、生产权限及三道门不变。实际证据只在同一草稿 PR 和本地交接分别留存。
