# 产品角色的 Slack 应用清单

每份 JSON 对应[角色表](../../docs/governance/product-workflow.md#13-个产品身份)中的一个运行角色。阶段由总控应用发送，产品角色各用自己的应用和 bot。Skill、开发者和测试账户不在此清单中。

**现状**　只提供应用清单、私有账本与隔离测试桥。清单不会安装应用或发消息。现有聊天连接不能替各个角色安装应用、绑定各自的发件身份或接收工作台的事件。

## 权限和去向

- 各文件按 [Slack 应用清单规范](https://docs.slack.dev/reference/app-manifest/) 声明一个 bot，仅请求 [`chat:write`](https://docs.slack.dev/reference/scopes/chat.write/)。不申请频道历史、用户令牌、Webhook、任意公共频道写入或自定义发件人。
- 发送权限本身不能锁定唯一频道。接入时必须把已批准的工作区 ID、公开 `#general` 的频道 ID、各角色安装的应用与 bot 身份、批准版本一起绑定。只认频道名称不够。参见 [Slack 发信权限](https://docs.slack.dev/reference/methods/chat.postMessage/)与[机器人身份](https://docs.slack.dev/authentication/tokens/)。
- 公开内容只用角色或阶段、转换、时间和固定短句。完整报告只在本机「运行记录」查看。不得传入选股、持仓、公司数量、来源、原始错误、路径、凭据、任务标识或报告链接。CFO 的 08:45 ET 私聊晨报与此队列分开。

## 如何逐个确认接入

| 阶段 | 需要什么证据 |
| --- | --- |
| 清单配置 | 文件名对应产品角色，应用和 bot 显示名不重用，权限只有 `chat:write`。 |
| 应用安装 | 获准管理员完成独立安装，受控发送端核实安装的工作区、应用和 bot 三者匹配。凭据不得进入项目和运行账本。 |
| 频道成员 | 逐个确认对应 bot 在指定频道内。已有成员或 CFO 加入不能代替此项。 |
| 真实发送 | 安全桥核验工作区、频道和身份，取得对应新运行的真实消息回执。派发失败和回执不明要分开。无回执不补发，禁止用历史或测试占位。 |

现有适配器只允许测试桥。在安全投递桥、各角色授权、安装和入群证据齐备并经独立核验前，保持真实发送关闭。禁止通过共用账户改显示名模拟独立队友。

## 隔离复验

在仓库根目录使用项目 Python。下列测试只在临时账本和内存发送器中核对，既不需要 Slack 登录，也不会发往真实频道。

```sh
PYTHONPATH=src:.:tests/runtime:tests/m6 .venv/bin/python -B -m unittest test_slack_manifests test_project_delivery
```

核对每个角色的起止转换、错版和串用身份、队列重启及回放隔离。测试受理仅代表内存发送器认可该次请求。
