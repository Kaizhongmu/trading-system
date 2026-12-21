# 专业监工首轮审查 · M0

**审查对象**　PR #1 候选二 `d0e6f3b9144d73dbb9723f01106df60a6bb48f64`。独立只读监工先审查旧候选，建造者接回任务修复，复验绑定新提交。Mu 授权监工以专业证据裁决技术问题。下列意见不作为 Mu 对最终交付的签字。

## 审阅范围

| 材料 | 已做 | 仍未证明 |
|---|---|---|
| 两份受控原件、三份记忆、六份启动材料、M0 验收和交接 | 原件摘要、关键条款、跨文件口径、版本及权限核对 | 设计未定项仍由 Mu 保留 |
| 全部 29 份 schema、参数登记、检查说明 | 逐域阅读，复跑结构命令，按拒绝条件、可见时间和发布链逐项核查 | 未部署权限或业务校验器 |
| 五组 v1 核验记录、候选二恢复记录 | 本地五组摘要与候选二 62 项文件摘要核对，已批准的部分字段约束复验 | 不等于重取付费原文、全量业务消息或模型回归 |

首轮预审退回。已有两项窄范围复验仍有效，本轮扩大了边界条件。下列定位均以旧候选为准。

## 可直接裁决的技术事项

| 单号 | 旧候选中的问题与影响 | 监工裁决、复验及恢复点 |
|---|---|---|
| SVA-01 | tests/contracts/README.md 只验结构。现场校验器缺日期时间和 URI 支持，错误格式可能无声放行 | 依据 E1 独立检查实际格式集合，缺项退出。启用隔离依赖后复验正反标量和已批字段。格式检查通过才恢复对应验收 |
| SVA-02 | communicate/change 只保护普通 parameter，另三类可能跳过证据。批准、放行和恢复可接受纯空白 | 依 P4–7、P88 和 E1 同时覆盖权重、窗口与格长。复查四类、四状态、五种引用情况。引用真实性仍须由运行端核实 |
| SVA-03 | news/article 的两个条件会同时要求关联标题为 lead 和 pending，导致准入无解 | 依据 Q07、E1 让待核关联优先。未取得正文的材料仍只作线索。复查 18 种条件交集。正式方向盲评保持原约束 |
| SVA-04 | communicate/envelope 允许发出缺因子版本或输入引用的预测 | 依据 P58、E2 把版本与快照约束加到 READY、DEGRADED。停发保留原因，不伪造输入。核验状态分支与约束，跨存储解析另验 |
| SVA-05 | 公司与日历的 Nasdaq 拼写不同。Page 2 两日观测不能直接满足阶段三三日输入 | 按 Q08、D57、D128、E2 明确双向交易所映射，未上市不取日历。阶段三独立汇聚三日有版本依据的快照，缺日声明，不代选 R05 |
| SVA-06 | 行情发生、收到、发布和更正时刻混淆会污染回放。最后完整预测窗也可能缺少足时退出价 | 依据 Q25、Q31、E2、E3，分开闭格、实际可知、冻结与发布，晚到修订只追加。C03 只验预测窗，不截短实际持仓期。无合格退出则执行不可评 |
| SVA-07 | evaluation 与 shadow 允许单交易日填按日聚类的 t。此时仅有一个独立簇 | 依据 E4 至少两配对日是必要条件，方差不可估仍不可检验。检验分支限制天数，保留不可评原因。S34、S38 不变 |
| SVA-08 | 缺真 OFI 的禁胜范围过宽。绝对净收益、相对旧版对照、检验族和校准变体容易混用 | 按 Q30、R12、E3–E5，分开两组基准和净收益，按实际分支披露。明确每折拟合和区间后处理，禁止夸大统计保证。未改变批准阈值 |

## 原文与适用边界

- **E1**　[JSON Schema Core 2020-12 §10.2](https://json-schema.org/draft/2020-12/json-schema-core) 要求 allOf 的各分支同时成立。[Validation §§6.3、7.2–7.3](https://json-schema.org/draft/2020-12/json-schema-validation) 区分长度、正则与格式声明。[python-jsonschema 4.16 的格式验证说明](https://python-jsonschema.readthedocs.io/en/v4.16.0/validate/#validating-formats)列出可选依赖。校验器通过有限探针不能证明所有 RFC 字符串或网址可达性。
- **E2**　[W3C PROV 约束 37、38、41](https://www.w3.org/TR/prov-constraints/)用于核对生成、使用和派生次序。[分钟线及迟到修订说明](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data)给出已闭 bar 仍可更新的实际例子。只读文档，无数据接入。[防止预处理泄漏 §12.2](https://scikit-learn.org/stable/common_pitfalls.html#data-leakage)与[滚动预测起点 §5.10](https://otexts.com/fpptr/tscv.html)支持切分后估计、按时推进。具体交易时间和延迟仍按项目裁决。
- **E3**　[NYSE 交易时段与早收脚注](https://www.nyse.com/trade/hours-calendars)确认股票常规时段和指定早收日。[Cont、Kukanov、Stoikov §2.1](https://arxiv.org/pdf/1011.6402)支持最优档逐事件定义。项目用 Q25 的左闭右开窗口，不把同期解释当预测结果。
- **E4**　[NIST 配对检验 §7.3.1.1](https://www.itl.nist.gov/div898/handbook/prc/section3/prc311.htm)给出差值样本方差和自由度。[statsmodels 的 cov_cluster](https://www.statsmodels.org/stable/_modules/statsmodels/stats/sandwich_covariance.html)给出簇数修正。两日只是可计算的必要下界，不足以宣称可靠或晋级。
- **E5**　[Benjamini 与 Yekutieli 定理 1.3](https://www.math.tau.ac.il/~ybenja/MyPapers/benjamini_yekutieli_ANNSTAT2001.pdf)论证的是相应多重校正步骤，不覆盖额外 t 通道的并集。[Gibbs 与 Candès 式 2 和命题 4.1](https://arxiv.org/pdf/2106.00170)针对指定递推。加入裁剪和后处理的版本须另报实际覆盖。
- **E6**　[GitHub 的 PR 回退条件](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/reverting-a-pull-request)与[Git revert 的主父选项](https://git-scm.com/docs/git-revert)分别说明原平台已合并 PR 和本地合并提交的回退。两类证据分别记账。

## 已决定可继续的工作与保留项

| 事项 | 可据证据继续 | 未获证据支持的决定 |
|---|---|---|
| R01 | [Gelman 等的部分池化讨论](https://stat.columbia.edu/~gelman/research/published/multiple2f.pdf)支持比较分组估计与收缩。未来按实际成熟事件分组、每个 k 的有效数和样本外表现核查 | 文献不能决定本项目三组门槛及回退次序 |
| R02 | 按 E2 使用相同历史截止和检查窗口比较 20 与 40 日，不能用未来验证资料挑同窗胜者 | 没有批准的本地比较证据，不选日数 |
| R03 | 按 [NIST SP 800-53 Rev.5 AU-11、CP-9](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-53r5.pdf)分别核查留存、备份、保护和恢复对象 | 期限、离机权和到期处置须由数据权利人决定 |
| R04 | 由 Q20 可确定 7 个独立日最多新增 0 个日频自由参数。另列先验及有效日数 | 不擅改估计窗或把 22 日 RV 当作拟合样本 |
| R05 | 依据 E2、E3 可排除截止后首次取得的事实和目标日盘前数据 | 交易日历不能指定用户希望的周末值班安排和盘前日期 |
| S65/S66 | 按共享账户实测披露可计量范围 | 不能把文献中的比例当作个人预算授权 |

未决项只阻塞对应工作。未开通任何数据服务或定时任务。下一步为候选提交自测、独立复验和 Mu 的里程碑门。
