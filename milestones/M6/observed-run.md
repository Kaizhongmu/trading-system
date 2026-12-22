# 真实输入的一次核对

[本机入口](../../desktop/observed_run.py)将最新已封存的双路新闻与[本机前瞻观察](forward-session.md)放在同一份核对记录。只运行一次。无定时、联网、模型调用、生产数据投递或订单。用户实际研究范围、记录、独立见证与输出均留在 Mac 受控目录。首次运行前先核对真实来源、封存的后台日志、匿名用量和外部摘要。成功意味着取得待审材料，不能授予事件、模型或有效日资格。

## 准备和复核

1. 用已核准的固定提交与项目验证环境。独立核对本机版本和源站访问权限。按[新闻双路](../M1/news-routes.md)分别记录完整的请求、实际返回、正文可见范围和失败。按[实测口径](../M1/news-receipts.md)核状态、耗时、窗口重叠和分母。只读入口只接受尚未放行、无原件绑定授权的新闻批，关联继续留在侧表。原件不搬入公开仓库。
2. 仓外私有根目录中的计划为本人独占的 0600 JSON。version 为 LIVE-01，code_version 由外部操作者核定为受验源码的完整 Git 提交号。anchor 取外部保管的本次主账最新锚。confirmation 取最新 safety 记录的完整独立见证。book、seals、history_root、prices_root、news_root、output 为同根相对目录，0700，输出须与输入分离。keys 中 apple、web 为各路原始 JSONL，apple_log、web_log 为七刊覆盖和 Web 请求汇总，trace 为查询起止 JSONL，merged 为合流原件。六个值须各异，相对新闻根目录，逐一列在最新 news_run 登记。未提供查验依据时拒绝。源文件内容保密。
3. 每次通过独立渠道传入事先核对的计划 SHA-256。调用不从计划旁自行提取信任摘要。下列标准输入均为单个 JSON 对象。在同一目录内另开多个进程不安全，操作期间不得改名或置换。必须保留上一版独立校验结果。

```sh
PYTHONPATH=.:src python3 -B -m desktop.observed_run "$PLAN" --capture < "$CAPTURE_PINS"
PYTHONPATH=.:src python3 -B -m desktop.observed_run "$PLAN" --verify < "$VERIFY_PINS"
PYTHONPATH=.:src python3 -B -m desktop.observed_run "$NEXT_PLAN" --refresh < "$REFRESH_PINS"
```

首次仅传 plan。首次写入的 qa.json 包含[待审信封](../M1/route-intake.md)及原行指纹，须独立留存输出的 qa、receipt 两个摘要。核验传 plan 和 receipt，按原戳核对 QA、原件、实测与 HTML 字节。新观测传新 plan 和前次 qa 摘要。每份合流原件只能生成一份 QA 包，每个主账锚只能生成一次快照。输出按合流摘要与主账锚定名。只有最终 JSON 及其独立摘要齐备的页面可用，孤件先隔离核查。HTML 只显示已核汇总，可离线打开。

仅适用首日开盘前的[未启动草稿](forward-projection.md)。结果不改变主账，缺一条真实新观察就不得刷新出新的记录。主账追加后旧锚不能当成最新锚。历史复验须在隔离、外部锚定的完整前缀上按当时受验提交进行。已获日线锚、有业务投递或资格变化时须切换对应的受验流程。开盘前草稿停用后，不得重新计算旧时刻冒充历史实发。

## 验收

用项目验证环境运行 M1 和 M6。覆盖并发交错的请求回件、时钟区间、复算原日志、独立凭据、摘要置换、跨路径、缺失和不允许的二次写入。测试输入均为匿名构造，不能产生运行天数。实际批次须另验本机外锚与运行原件。
