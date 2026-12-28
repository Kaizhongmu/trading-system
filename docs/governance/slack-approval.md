# 工作台 Slack 应用审批与首次送达清单

**真实发送关闭。** 本清单对应[工程版文件](https://github.com/Kaizhongmu/trading-system/tree/722c42cf34219968228b03dfd8f6894766ff3c9e)。 13 份[应用清单](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/README.md)已核对，安装、入群、Slack 真实回执均待证。常驻版未部署这套投递功能。工程版的[发送适配器](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/src/trading_system/runtime/project_delivery.py)只接受测试桥，填入凭据不能启用真实发送。

## 先决定能否安装

- [ ] **工作区管理员**核对套餐、现有安装数、管理策略和目标频道的发言限制。Slack 免费版全工作区最多安装 10 个第三方或自建应用，无法容纳全部 13 个独立身份。名额不足只列出可装批次和缺口，保留现有应用，不升级、不合并身份。[Slack 免费版限制](https://slack.com/help/articles/27204752526611-Feature-limitations-on-the-free-version-of-Slack)
- [ ] **项目负责人**已指定公开 `#general`。还需授权实际创建、安装、加入及启用的工作区和应用批次，确定受控凭据保管方。无需提供口令或把令牌发给任何人。若启用应用审批，由 Workspace Owner 或委任的 App Manager 按清单逐个批准。兼任相应管理员时，项目负责人也可办理审批。[Slack 应用审批](https://slack.com/help/articles/360024269514-Manage-app-requests-for-your-workspace)

## 每个角色独立办理

以下是建议验收顺序。按[角色表](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/docs/governance/product-workflow.md#13-个产品身份)逐个记录清单、安装、入群、真实送达四项，工作区和频道标识只存私有配置。

| 批次 | 单独导入的 JSON | 首次观察 |
| --- | --- | --- |
| 1 | [Agent 1](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/agent1.json)、[Agent 2](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/agent2.json)、[Agent 3](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/agent3.json) | 自主发现、公司普查、夜间增量各自真实启动与实际结果 |
| 2 | [总控](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/controller.json)、[Communicate](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/communicate.json)、[事件复核](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/check.json) | 实例就绪或正常停止、工作流阶段、版本交接、核对或退回 |
| 3 | [Part 1](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/part1.json)、[行情](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/market.json)、[Part 2](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/part2.json)、[评估](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/evaluation.json) | 日卡、连续盘中段、结算与复盘，不逐笔或逐格发送 |
| 4 | [Learning](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/learning.json)、[Training](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/training.json)、[模型复核](https://github.com/Kaizhongmu/trading-system/blob/722c42cf34219968228b03dfd8f6894766ff3c9e/config/slack/review.json) | 实际提案、训练、保留或退回，未触发继续待验 |

1. 获准安装人打开 [Slack 创建应用](https://api.slack.com/apps?new_app=1)，选 **From an app manifest**，指定工作区，粘贴一份 JSON。核对名称和 Bot Token Scopes 只有 [`chat:write`](https://docs.slack.dev/reference/scopes/chat.write/)。拒绝频道历史、用户权限、Webhook、`chat:write.public` 和 `chat:write.customize`。确认后创建。[清单导入步骤](https://docs.slack.dev/app-manifests/)
2. 打开 [Slack 应用设置](https://api.slack.com/apps)，选择该应用，进入 **OAuth & Permissions → Install to Workspace → Allow**。安装后授权信息只交受控发送端保管，不写入仓库、工作台账本或日志。[安装说明](https://docs.slack.dev/app-management/quickstart-app-settings/)
3. 有权限的成员从目标频道标题进入 **Agents & apps**，逐个添加并核对对应机器人。确认工作区与频道 ID 均匹配。每个机器人都需有自己的频道成员记录。[频道添加步骤](https://slack.com/help/articles/360001537467-Guide-to-apps-in-Slack)

## 启用前与首次真实任务

- [ ] **工程负责人**先实现并独立复核生产桥。按安装记录绑定角色、应用 ID、工作区、频道 ID、审批版本及运行实例。由受控端用 [`auth.test`](https://docs.slack.dev/reference/methods/auth.test/) 逐个核对 `team_id`、`user_id`、`bot_id`。错配、重复、缺配置时停用该路，禁止借用总控或 CFO 代发。阶段与服务由总控负责。
- [ ] **启用后只等新实钟任务**。先核对已提交的 `notice_transition` 和同版 `project_notice`，再核对一次 `project_attempt`。仅发角色或阶段、时间、状态与固定简报。详情留本机「运行记录」，不得外发选股、持仓、原件、数量、内部标识、链接或原始错误。禁止发测试、历史积压和回放。CFO 的 08:45 美东私信晨报单独运行。
- [ ] **首次接收核对**。对照 [`chat.postMessage` 响应](https://docs.slack.dev/reference/methods/chat.postMessage/) 的 `ok=true`、目标 `channel` 和消息 `ts`，将平台回执与同次尝试、发件身份及 `project_receipt` 私下关联。频道成员核对实际显示的角色、时间与简报。每个开工和结束转换各一条，等待、失败或中断照实显示。平台接受不证明人工已读。
- [ ] **异常与回退**。错版、错身份、错频道立即暂停对应路由并保留证据。超时或回执缺失标为 `uncertain`，先人工核对，不自动重发。恢复后只从新事件验收，既有任务和预测继续运行。

无 Slack 权限也可在上述工程版仓库根目录复查清单及隔离队列。内存桥的 `accepted` 只证明测试回显。

```sh
PYTHONPATH=src:.:tests/runtime:tests/m6 .venv/bin/python -B -m unittest test_slack_manifests test_project_delivery
```
