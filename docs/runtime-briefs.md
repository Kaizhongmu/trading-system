# 研究草稿、原件和独立复核

[工作台](http://127.0.0.1:8769/#research)的「研究交接」显示原件、复核、盲评、驳回和交付状态。收件路径都在本机私有工作台根目录下，以下命令从仓库顶层运行。`$HOME` 下示例中的路径由使用者指定。原件使用仅本人可读的实文件，目录权限 `0700`、文件权限 `0600`。请勿把原文、真实名单或申请单放进仓库。

## 从线索到草稿

```sh
./trade briefs
./trade brief-schema --role agent1
./trade brief-schema --role agent2
./trade brief-schema --role agent3
./trade brief-schema --role learning
```

- [订阅研究](runtime-research.md)在明确开启、账户和额度合格时，按本机实际完成时刻处理。每个角色的公共资料检索、用量和失败单独记录。校验通过后自动拆成待审草稿，缺少原件则留待补件。论文检索单独保留，不计入财经来源覆盖。未核过的角色答案不能改变公司状态、学习候选或事件方向。
- Agent 1 的完整阅读可以先独立归档。趋势还需至少两家独立发布方、不同正文和对应领域，附驱动因素与证伪条件。Agent 2 交付公司证据、财季、事实与分项依据。分数、权重与同业名次由程序计算。关联记录 `related` 只能把未入选的强关联公司列为 `start`，不能覆盖已选公司的分数。
- Agent 3 分开交接日程、事件、已观测指标和结构推断。只有 `purpose=consensus`、同公司、指标、日期与单位一致、且在事件第一份原文发布前已经复核交付的指标才可用于预期差。取当时最近的一致值，以实际数值与预期数值的高低比较。同刻矛盾、单位不符和事后补件均无基准。预期不触发实际观测的失效检查。
- Learning 提供来源、页码或章节、适用性、定性属性及已实现的规则键。独立核验后才送入夜间候选流程，仍受每日上限、验证和影子门槛约束。

本机已授权的研究岗也可用 `./trade draft --role agent1 --file "$HOME/private-research/draft.json"`。文件含且仅含 `mode`、`symbol`、`role`、`lead_refs`、`findings`、`research`。实机模式填 `local`。标的须与当前选择一致。来源摘要可从「新闻档案」展开或从「研究交接」复制。摘要与逐条短评顺序一致，`research` 采用上述对应岗位的结构，引用从 0 开始。仅写事实和短评，勿粘贴受限原文。无需填底层登记、时钟、审核或评分记录。

## 绑定原件

```sh
./trade material --lead "$REF" --file "$HOME/private-research/article.html" --published-at "$PUBLISHED"
./trade material --lead "$REF" --download
./trade apple-proof --lead "$APPLE_REF" --file "$ORIGINAL_FOLDER" --config "$APPLE_REQUEST"
./trade material --lead "$APPLE_REF" --file "$ORIGINAL_FOLDER"
./trade briefs
```

- Web 接受一份已经合法持有的完整 UTF-8 HTML 或 PDF，核对页面结构、规范网址和明确的发布时间。`--published-at` 填带时区的 ISO 时间，只能来自原文。日期不明确的财经文章继续待核。文件格式检查不能判断阅读是否完整。程序只登记来源、版本和摘要。独立复核者应持有对应原件。
- `--download` 只访问 [sources.json](runtime-research.md) 核准的 HTTPS 发行人主机，或指定 CIK 的 SEC 申报文件。SEC 须有申报用的联系标识。拒绝查询串、重定向和授权范围外的地址，不发送 Cookie、订阅信息或账户数据。
- `./trade restart --reader --fetch-daily --subscription --collect-originals` 可明确开启夜间订阅草稿和公开原件收取。不要在不希望发送单个标的代码时开启订阅。程序只尝试美东当日、当前标的、未完成草稿引用的获准 Web 线索，每条一次。错误在「公开原文收件」列出。缺发布时间的原件由持有人查明后另行绑定。该开关不读取 Apple 受限正文。
- [Apple 原件核对](runtime-apple-material.md)要求本地授权正文目录与独立凭据。`$APPLE_REQUEST` 为私有 JSON，含 `published_at,edition,entities,authorized` 和可选 `fragment_offset`。`entities` 按代码映射到原件中的实体名称。仅在已获授权时填 `authorized=true`。`apple-proof` 只生成待核申请，原凭据由独立保管人提供。发布、首次观察、看到全文、核权、入账按各自时钟保存，题卡沿用原状态。过期凭据不能放行。
- [SEC 财季](runtime-sec.md)仅在原件齐全、全部对应同一家公司和相同申报文档、收件时间合格时并入 Agent 2 待核包。缺字段不填零。与草稿同时提供的数值冲突会阻断该件。

## 主体与原件变更

- 公司事实用 `scope=security` 和原件中明确列出的股票代码。跨行业传导可作解释，不能代替交易资格、财季金额和个股指标。行业统计用 `symbol=*`、`scope=category`、`purpose=measurement`，补充 `sector`、`subsector`、`period` 和 `metric_type`。同一统计期需两份独立来源相互印证，至少三个可比时点才计算趋势。缺少分组资料在对应字段填 `null`。行业统计不触发个股失效规则。
- 同一发布方、已知别名、同一站点或相同正文不能重复计数。Apple News 汇集不同出版方，保留原出版方与原文标识。自动归一不能识别所有转载关系，复核时仍要检查原始出处。
- 即使只收到部分申报，已匹配的财季也要核对主体、文档、时点、单位与金额。部分资料可独立交审，不能填充其余季度。事前预期与事件实测均需通过主体及时间检查。事件导入时再次重算预期差。
- 原文变动会停止后续使用旧证明。相同正文连续获取只算一个版本，改版后再恢复旧文也算新版本。已交付件和已封盲评进入「原件已改版」，新件须重新核实。未交付草稿若指向同网址旧线索，按最新地址与线索重交。改版不修改已发预测、历史可见范围和旧论文的既有研究记录。

- HTML 按可见正文和发布时刻识别版本。网页脚本、排版或同一时刻的时区写法变化不会撤回结论。新字节摘要仍单独保存。PDF、Apple News 原件和授权凭据按各自的原件核验规则处理。
- 事件的每份直接证据都须对应目标公司。间接的宏观、产品或其他事件单独列原件和传导说明，不与直接来源混算首发时间和等级。公司预期差保存事前指标及该指标引用的**全部**原件。任一份发生修订，已封票和已交付事件都要重新核验。新材料无法建立事前基准时改用 `no_baseline`，新评审必须重新投票。原时点保持原版本，更正后旧版留档并停止使用。
- 低层收件与草稿使用同一复核人身份检查。保留角色、制作人或系统身份不得充任复核人。

## 独立复核与盲评

1. 系统冻结 `research-packets/<摘要>.json`，同时生成 `research-reviews/<摘要>.template`。摘要是规范内容的 SHA-256。包内仅含来源版本、短评、结构化提案与数据依据。核实全文、时点与分析依据后，独立保管人将已填写的同名 `.json` 置于复核目录。模板保持不动。`reviewer` 是独立身份，`reviewed_at` 为实际带时区时刻，`decision` 为 `approved` 或 `rejected`，`note` 是必要的复核理由。批准还要求 `complete_originals` 和 `evidence_matches` 均为真。
2. 事件初审后仅登记已复核原件和 `research-polls/<摘要>.json`。三名独立评审分别收到相同材料及 `research-ballots/<摘要>-1.template` 至 `-3.template` 中各自的一份，隔离交付，互不见票。由保管人收齐同名 `.json`。各票须有独立人员与隔离记录、真实时间、方向 −1 至 1、强度 0 至 1，及独立声明。三票齐后产生新的复核包。独立复核确认后按原规则取中位与极差。分歧另行跟踪。
3. 实机服务在非交易时段检查新回执，收件和重启也会处理。`./trade briefs` 可立即核对。更正原文会产生新摘要，旧复核不随之生效。驳回件永久保留，修订后另交。复核到达时才生成底层记录，按实际收妥时间可见，已冻结的旧决策不变。回放只读截至虚拟时钟已可用的原始交接记录。

私有目录是交付边界。程序核验实文件、所有权、摘要、时序、身份字段、隔离标识和结果一致性。人的真实身份、材料使用权和相互隔离由独立保管流程保证。程序不会代签、代投或用同一模型重复回答充票。只完成工程复验不代表已经获得实机材料许可。

```sh
PYTHONPATH=src:tests/runtime .venv/bin/python -B -m unittest test_briefs test_financials test_apple_material test_sec_facts test_connections
```
