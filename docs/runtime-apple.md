# Apple News 当前原文核验

## 在本机手动启用

这条入口只检查用户已经打开的一篇原文。普通启动、`--reader`、夜间任务和历史回放都不会代用户操作新闻应用。`--reader` 仍只读取读报库中已保存的七刊题卡和导语。

仅在 Mu 决定实际采集时，在项目目录执行一次命令。先自行打开系统 Apple News 中要核验的文章，再运行下面的命令，按实际来源改刊名。切回原文并保持前台、登录和解锁，直至核验结束。用户自己打开文章可能改变阅读历史。

```sh
./trade capture-apple --publisher 'Forbes' --delay 10
```

支持 Forbes、Barron's、Bloomberg、Yahoo Finance、Reuters、MarketWatch 和 The Wall Street Journal。可用 `--title` 与 `--url` 附加已知标题及原始文章链接，供严格比对。参数不可含私密信息或查询令牌。没有实见链接时，传入链接也不能补证。已知链接仅接受 `https://apple.news/A…` 或 `https://news.apple.com/A…` 的直接文章标识，不跟随跳转。

程序用本机 Swift 编译器临时构建检查助手。首次构建可能需一至两分钟。系统临时目录只复用本用户的编译器模块缓存，辅助程序在单次调用结束后删除。`--delay` 是编译完成后预留的 0 至 30 个整数秒，默认为 0。助手启动后立刻核验当前会话和前台，不等待解锁或自动找回窗口。机上须已有所需辅助功能权限。程序不申请权限、不修改权限，不唤醒或切换应用，不滚动、点击、复制、登录、购买、处理订阅或调用模型。

## 如何判读

- `rows` 统计本地入账件，含缺口。`gaps` 列出停止原因及恢复方式。`approved=0` 表示没有授予新的研究或预测权限。检查过一篇不能证明该刊或七刊已覆盖。
- 两次扫描都要核对系统 News 身份、当前会话、同一窗口和已选标签页。两次的文章容器、刊名、标题、原件定位、内容版本和段落指纹必须一致。无标签栏的窗口必须保持该状态。跳过侧栏、列表、图片说明和推荐内容，拒绝弹窗、订阅遮挡或多个无法区分的文章。
- 助手只读当前文档公开的辅助功能节点。未暴露正文的页面不会触发截图、剪贴板、网页替代读取或扩大选择范围。已辨认的文章角色有完整标题锚点但未暴露链接时，只留本次局部定位及 `source_url` 缺项。通用文档容器还必须提供可核实的 Apple 原文路径。
- 已见片段中，至少三段不同的连续文本、每段至少 60 个字符且含至少 30 个字母和句末标点、累计至少 360 个字符，才登记为部分正文。这是待确认的保守筛选门槛。它会漏掉短讯和特殊版式。单段长导语和重复段落不能凑数。其余按标题或导语登记。程序没有可靠的全文结束证明，统一保留 `coverage=partial`、`observation_only=true` 和独立复核缺口，不自动产生事实、方向、事件或评分。
- `requested_at` 是发起时刻，`started_at` 是本次启动时刻，`first_seen_at` 与 `confirmed_at` 是两次检查完成时刻，`available_at` 是本机收到结果的时刻。正文核到时间取第二次确认。只把明确标为首发且带秒与明确时区的 ISO 时间作为 `published_at`。相对日期、更新时间、仅分钟精度或无时区均不得替代首发。
- `locator`、`source_url`、`surface_ref`、`version_ref`、`observed_fragment_sha256`、`seen_paragraphs`、`seen_characters`、`receipt_sha256` 及助手源码和程序摘要供人工核对。已见片段按原序逐段将 UTF-8 字节长度、单个半角冒号、该段 UTF-8 字节依次写入 SHA-256。此指纹限于本次筛出的段落。原文和图片均不进入账本。单次收件有独立标识，相同原始链接仅形成待核重复提示。人工需复核原文出处、首发、完整性、修订及独立回执，再另行走[研究准入](runtime-research.md)。

## 两路并行

只有在用户同时授权当天的订阅检索和当前单篇核验、已经选定研究标的且处于允许的夜间窗口，才运行下列组合。订阅检索将研究任务所需的公开证券代码交给已登录的订阅会话，遵循每日角色限额、用量登记和余量门槛。不要在同一晚重复发起已经登记的岗位任务。

```sh
./trade research --role agent1 &
web_job=$!
./trade capture-apple --publisher 'Reuters' --delay 10
wait "$web_job"
```

两路共用本机总账，分别落原始收件时间和状态。Apple News 没有可核页面时，订阅链可独立完成。订阅检索没有结果时，Apple News 收件仍保留。程序接口 `apple_intake.collect_routes(enabled=True, publisher=…, search=…)` 可并发运行独立的公共题目检索回调，返回两个分路列表。回调不接收 Apple News 数据。未提供回调会显式记下检索未接通，调用者仍需分别入账。它不自行发起订阅模型会话。

## 停止与恢复

| 原因 | 恢复方式 |
| --- | --- |
| `AX_DISABLED`、`AX_OPTIONS` | 仅由用户显式启动，核对刊名、标题、链接和延时。 |
| `AX_BUILD`、`AX_PERMISSION` | 检查本机工具链与已有的辅助功能权限。程序不会自动安装或索取权限。 |
| `AX_LOCKED`、`AX_FOCUS`、`AX_WINDOW`、`AX_TAB` | 由用户解锁、恢复同一原文阅读窗口和唯一选中标签，重新发起一次检查。 |
| `AX_RESTRICTED`、`AX_OVERLAY` | 停止本次检查。只核对已有权限可见、没有弹窗遮挡的文章。 |
| `AX_ARTICLE`、`AX_ORIGINAL`、`AX_EXPECTED` | 检查用户所选刊名、原文路径、标题和页面结构。不能把栏目页或同名推荐当原文。 |
| `AX_CHANGED`、`AX_CLOCK`、`AX_LIMIT`、`AX_STRUCTURE` | 废弃本次未完成结果。待版本和时钟稳定后重新检查。若仍无法核实页面结构，保留缺口。 |

## 验证范围

```sh
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests/runtime -p 'test_apple_intake.py'
```

Python 测试替换原生调用。macOS 另编译 `CAPTURE_FIXTURE` 目标，编译时排除全部桌面访问代码，只处理匿名合成结构。本轮编译了正式目标，未运行正式采集，没有接触 Apple News 前台、读报应用或订阅服务。真实页面是否暴露原文路径、已选标签、标题锚点及足够正文，仍待用户以后主动核验。
