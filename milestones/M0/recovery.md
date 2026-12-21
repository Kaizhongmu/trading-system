# 恢复步骤

在本机新建空临时目录。从远端克隆 milestone/M0-contracts 到全新路径，记录源提交，核对 git rev-parse HEAD 与目标一致。用 git fsck --full 检查对象。比较 git ls-files 数量和路径、各文件 SHA-256、git write-tree 与提交树。按 tests/contracts 的步骤重新检查 JSON、参数和链接。确认三份根记忆和配置登记完整。检查失败终止，保留证据并通知 Mu。

恢复只覆盖非敏感仓库。真实样本、个人资料与本地归档另管，R03 未决不建立远端备份。不得将 clone 成功解释为事件库、生产参数或预测日志已经恢复。
