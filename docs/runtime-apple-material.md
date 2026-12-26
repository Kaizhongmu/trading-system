# Apple News 原文的本机核验

一条已登记的 Apple News 线索可以关联一份另获授权的、同一版次的完整原件。原记录始终保留 `coverage=partial`。原件核验成功只产生一份新的本机证据，仍须独立审核研究结论。缺少授权、首发钟点、原始路径、版次、正文末尾或任一独立回执时，保留已有线索和缺项。

## 第一步　确定可用来源

| 已有线索 | 需另备的来源凭证 |
| --- | --- |
| [单篇](runtime-apple.md)或[批次](runtime-apple-batch.md)前台核验 | 两次一致的系统 News 阅读回执，含实见的直接文章链接。核对刊名、原题、文档、版面指纹、观察时间和版本。若看过正文片段，还须在原件上按原序逐段重算，且片段之后确有未见的新内容。 |
| 读报保存的七刊题卡 | 使用用户已经授权的读报本机分析资料包 `AnalysisPackages`。按题卡首次保存日或再次观测日选取，排除测试记录。只取包内原样的 `manifest.json` 和 `articles.csv`，核对导出时间、文件摘要、条数、原条目编号、刊名、原题、采集秒和唯一直接链接。若包内已有刊发时刻，与原件冲突时须查明原因。 |

现行读报资料包提供身份信息。每日文本存档只有标题。导语、翻译、摘要、笔记、OCR、页面已见段落及“用户提供正文”的标签都不能证明全文。News 辅助功能没有可靠的结尾标记。不得拼接片段、使用网页同题稿、把更新时间当作首发、补造秒数或将 Web Search 材料记入 Apple News。

**两种路径都要求可信的独立原件。** 只有发布方或权利人已明确允许本机保存及核验该版全文，且有权人员已能从授权来源取得准确的原始文本时，才执行后续步骤。若平台只有阅读许可，或不能核实文章在原刊的实际末尾，到此停止。程序不操作 News、读报或订阅，不从屏幕提取或导出受限内容。

## 第二步　由经授权的经办人生成待核单

使用本人私有、非同步、仓库外的目录。每版单独一件，目录权限 0700，原件及回执文件 0600，禁用软链接和硬链接。下面是相对目录示例。

```text
private/
  item-01/
    body.txt
    manifest.json                     仅读报题卡
    articles.csv                      仅读报题卡
  authorizations/
  reviews/
```

`body.txt` 必须是获准保留的同一 Apple News 版次原始 UTF-8 正文，按原段落每段一行，整件最多 8 MiB。保留原始字节和换行。无此格式的合法原件就暂缓。不要把全文或实体原句交给命令行、日志、模型、云盘、版本库或其他外部服务。读报资料包中的个人笔记、报告和附件无需取用。

以下函数示例在已有的本机工作台进程内调用。用真实账本 `book`、原记录的 64 位摘要 `key` 和上面的私有单件目录 `item`。示意的时刻、版次编号和实体均须替换为原件可核信息。无法证明版次时不得自行编造。

```python
from datetime import datetime, timezone
from trading_system.runtime import apple_material, brief_material

now = datetime.now(timezone.utc).isoformat()
observation, received_at = brief_material.source(book, key, now)
request = apple_material.prepare(
    observation,
    path=item,
    published_at="2026-03-10T12:45:00Z",
    edition="issue-001",
    entities={"UNIT": "Unit Industries"},
    authorized=True,
)
```

- `authorized=True` 表示经办人已获本机读取许可。它不会产生授权回执。首发时间必须有秒和 UTC 或真实美东偏移，且不晚于最初题卡或前台观察。版次编号为 3 至 80 位英文字母、数字、点、短横线或下划线，首位为字母或数字。
- 每个实体使用大写证券代码和正文中逐字出现的完整名称。系统核对词界、段号和位置，仅保存代码、位置及摘要。经办角色 `by` 默认为 `skill1`，另可为 `authorized_reader` 或 `local_intake`。不填个人姓名、登录信息或密钥。
- 前台片段从正文中部开始时，可给出 `fragment_offset`。这是原件中过滤后的合格段落从 0 起算的位置，默认 0。必须逐段匹配已见字符数及原片段摘要。分段差异、重复段落或字符计数不一致时保留缺项，不改原文迎合核验。
- 只新增 `material.json`、`authorizations.request.json`、`reviews.request.json`。两份请求均默认待核，所有核对项初始为否。程序不会写入正文或替经办人审批。已有同名产物或中断留下半件时，保留旧件，另建单件目录。

## 第三步　取得两份独立回执

授权方和独立复核方分别使用预填请求，在本机对照获准访问的原始来源。可用下列函数独立计算完整字节、首尾段摘要及段落数。它只返回统计和摘要，不能证明有权使用或全文已经完结。

```python
fingerprint = apple_material.inspect_original(original_file, authorized=True)
```

1. 权利人 `rights_holder` 或经授权的所有者 `authorized_owner` 先核版次和用途，确认允许本机全文核验且禁止转发。由其将核准回执定稿到 `private/authorizations/<material_ref>.json`。
2. 不参与经办和授权的 `independent_qa` 或 `professional_supervisor` 再回查原题、刊名、Apple 直接链接、确切首发与版次、正文首尾、段间完整性、无付费遮挡或后续分页、全文指纹和实体映射。由其将核准回执定稿到 `private/reviews/<material_ref>.json`。

两方分别在自己保管的请求副本中填写角色 `actor`、互不相同的非个人凭据编号 `receipt_ref`、实际核对时间 `checked_at`、失效时间 `valid_until` 和独立核得的全文摘要 `witnessed_sha256`。编号格式与版次相同。不得从请求抄录摘要代替查证。仅将已验证的 `checks` 项改为布尔值 `true`。全部确认后才可将 `decision` 改为 `approved`。保留其余预填字段和原请求，不覆盖任何旧回执。

文件名中的 `material_ref` 取自 `request["material_ref"]`。权限、人员独立性、原始授权和来源真实性需由本机保管流程保证。代码可核对角色、摘要和时序，无法从角色字符串独立验证自然人身份或出版许可。无人能独立核准时不得自审。

## 第四步　重新核验并登记

```python
checked_at = datetime.now(timezone.utc).isoformat()
proof = apple_material.prove(observation, path=item, at=checked_at)
```

核验每次重新读取原件、身份凭证、请求和两份回执。全文摘要覆盖所有原始字节。首尾段摘要按各自首尾去空白后的非空行计算。完整版本指纹绑定原题、刊名、原始链接、首发、版次和全文。前台片段的版本指纹单列。核验结果不含正文、实体原句或本机文件路径。

时序须满足原件核到时间 ≤ 授权核对 ≤ 独立复核 ≤ 本次登记 < 两份回执各自到期时间。文件修改时间也受截止限制。首次可用时间取本次核验登记时间，不能回填到题卡或部分正文出现的那天。正文核验仍标为 `production=false`、`analysis_review_required=true`。它不代表七刊全覆盖，也不授予事件、评分或预测权限。

| 失败码前缀为 `APPLE_MATERIAL_` | 恢复条件 |
| --- | --- |
| `BODY_REQUIRED`、`RIGHTS_REQUIRED`、`GRANT_REQUIRED`、`WITNESS_REQUIRED` | 取得许可、合法原件和两份独立回执。 |
| `READER_…`、`AX_…`、`OBSERVATION`、`FRAGMENT` | 回查原登记及未改动的同版来源。冲突不合并。 |
| `PUBLICATION`、`BOUNDARIES`、`TRUNCATED`、`ENTITY`、`ORIGINAL_CHANGED` | 重新核实首发、头尾、实体和正文。确属修订时另立新件。 |
| `FILE_CLOCK`、`REVIEW_CLOCK`、`UNREVIEWED`、`INDEPENDENCE` | 只按实际时钟和独立回执登记。过期后重新取得核准。 |
| `INVALID_OR_MISSING` | 检查文件格式、目录及权限。错误中不回显路径和原文。 |

隔离回归使用临时合成的读报资料包与前台回执。未运行真实采集，未核实任何实际出版许可或真实全文。

```sh
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests/runtime -p 'test_apple_material.py'
```
