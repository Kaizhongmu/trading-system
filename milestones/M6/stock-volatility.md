# 个股六分钟波动率与同风险对照

[已审开发段](market-pairs.md)和 [R02](../../config/parameters/README.md) 执行边界不变。只允许在本人设备按[提供方条款](https://historicaldata.net/terms.html)内部评估。数据、成员、评估明细及由其生成的报告和应用均不入仓。区别日内风险、收益平均数和成交可实现性。原时点版本、同期新闻与板块、停牌依据、真 OFI、可成交成本及复权仍不完整。

## 跑法与恢复

1. 准备父研究的 plan_path、pin、archive、factors、minute 与 output 六项字典 source。先核开发期、独立摘要和受控目录。不可打开含冻结结果的混合汇总。登记使用模式 0400 和规范序列化，schema 取 HIST-25-v1，method 取 stock_scale_replay.METHOD。还需 registered_at 和 protocol、parent、development、archive 四个独立摘要，分别指向父登记、市场对照汇总、开发清单和样件。
2. 用 stock_scale_replay.run(plan=plan,pin=pin,source=source,output=output)。新目录 0700，所有权和路径由 shadow_exchange 复核。原市场回放只允许验证模式。只取前 98 个交易日的价格及下一天日期字段。对第 62 至 100 日的历史预测与结果分开读取。每次只处理同格已发原预测。双方封存后才打开结果。未成熟的日子不纳入系数估计。按月保存报告和逐日参数。无权把开发结果填入前瞻。
3. 将摘要独立保管。用原参数加 summary_pin、state_pin 调用 restore 完整重演后读取最后一个研究状态。重复验证不能新增拟合数。模型仅包含尺度曲线和原版引用，必须取得对应的原始预测才能复用，不可单独预测收益。子模型不延长到冻结日。
4. 留下符合 stock_scale_reports.read 的复演凭据。核对时钟、四个模块指纹、实际接触文件集合、先写后读日期、训练成果及安全开关。作为 refs 传入原运行参数、汇总和末态独立摘要、见证文件路径与摘要。用 stock_scale_reports.render(refs,output) 输出新本机报告，用 verify=True 核逐页字节。读取报告与发布界面都重演原始受限开发段。
5. 用 desktop.stock_view.overlay 对已验证父模板追加汇总，保留其余轨道。模板须同一历史分钟基础、相同研究编号及逐日版本。用 desktop.refresh_release.create_release 的 stock 参数传 (refs,预期投影摘要)。只接受与当前交易日目标一致的来源凭据。前缀视图不能读取后期成绩。界面按累计命中总数除以累计有效格显示，旧市场对照报告用各日比例等权。两者不可直接作差。

## 交付检查

跑 tests/m6 中 test_stock_scale、test_stock_scale_metrics、test_stock_scale_replay、test_stock_scale_reports、test_replay_beta 及 tests/m4/test_overview.cjs。合成输入检查无实盘权限。验证首末日期、时钟中断、跨桶、格位缺口、类型混淆、反馈先后、不可变历史及改签替换。真实本机另核所有开发日和月报、重载摘要及新旧应用文件。详见[缺陷](../../docs/defects.md)和[决策](../../DECISIONS.md)。回退使用隔离撤销和上一版应用，保留原件与试验史。
