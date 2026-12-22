# 候选与基准的上市和停复牌核对

仅供内部研究。依据 [Nasdaq Trader 目录字段](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs)，分别读取 [Nasdaq 上市目录](https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt)和[其他交易所目录](https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt)。[官方停复牌 RSS 说明](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS)允许自建程序，交易日每分钟最多读取一次。[使用条款](https://classic.nasdaqtrader.com/content/administrationsupport/agreementstrading/THRSSFeedTermsCond.pdf)要求保留原文、不得误述。核对结果另存，不转发源文件。

## 数据岗调用

1. 使用同一专用仓外路径 root，真实路径、当前用户拥有、0700。运行环境提供受信任 TLS 证书。只由一个采集者调用 `symbol_status.capture(root)`，固定三个 HTTPS 地址，不发标的、账户或清单。该调用返回须另行保管的批摘要。抓取或落盘失败会抛出异常，须阻断本批，禁止回退和自动重试。目录锁和请求前保留的限频文件把同一目录 RSS 请求间隔设为至少 80 秒，不协调其他目录、主机或进程的独立网络调用。
2. `symbol_status.review(root, batch_id, expected, as_of=...)` 离线校验。expected 是受验清单代码到布尔值的映射，ETF 为真，其余为假。调用方固定清单版本与批摘要，不从目录反推清单。省略截止时间即核现在，回放传带偏移的 ET 或 UTC 时间，不得早于封存。审核记录包括各文件请求、接收、落地、来源和 SHA-256。原件与批清单独占写入 0600，批摘要校验内容完整性，不能代替独立签名或备份。
3. 由数据岗执行核对。跨模块交接仍走 communicate，当前未接入业务链路。

## 判定范围

- 三次请求须在封存前两分钟内依序完成。按 ET 核目录生成时间与 RSS 频道发布时间。目录须同日且接收时不早于两小时前，RSS 须同日且截止时距发布最多 120 秒。均为本地保守限制，来源无实时保证。过期、错时、文件损坏或结构不符返回 unknown，无可用行。
- screened 仅表示完成检查，逐项看 rows。唯一命中、非测试、ETF 标签一致、市场代码可识别且无停牌记录异常的项为 observed。Nasdaq 目录还要求财务状态正常。其他交易所没有该字段，financial_flag 为空，财务风险未核。非 ETF 不足以证明普通股身份，仍须独立核发行人及品种。缺席或多处命中为 unknown，标记冲突为 blocked。
- 按 RSS 的 IssueSymbol 和条目总数核对。[官方恢复时间定义](https://nasdaqtrader.com/Trader.aspx?id=tradehaltcodes)指计划时刻。恢复报价不能替代恢复交易。命中停牌时即使计划恢复时间已过，也保留阻断，另核实际复牌。缺少命中只代表本次列表没找到。所有状态均不提供可交易结论。

运行 `PYTHONPATH=src python3 -m unittest discover -s tests/m1 -p test_symbol_status.py` 检查目录权限、限频、摘要、输入、类型、停复牌顺序和 XML 安全边界。真实清单只在本机回放，故障保留原件，修复后另采新批。
