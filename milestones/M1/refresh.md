# 单次检查和刷新

数据岗仅供本机内部研究。沿用[本机计划与摘要](../M6/desk.md)、[日线](feed.md)、[上市与停复牌](symbol-status.md)和[日历](../M2/clock.md)的来源、权限、用途和证据限制。无定时器、后台服务、分钟采集、账户访问或订单接口。

- `refresh_sources.check_once(path, pin)` 只读本机原件及回执，不联网。按开始时点检查，目录未绑定时保持未知。
- `refresh_sources.refresh_once(path, pin, directory=None)` 显式调用一次。两种模式均先以实际时钟执行 desk_inputs.load_plan。传入绝对计划路径和外部固定的 SHA-256。第一次无 directory 时必须提供相对计划父目录的专用、既有、本人独占 0700 目录。已有绑定时沿用原目录，不得轮换。单机只运行一个采集者，不能另开目录规避限频。
- 返回 mode、started_at、finished_at、target_session、daily、directory、issues 和内存中的 plan 副本。原计划不写、不删，研究材料、报告截止和有效期不变。调用者将新计划另行封存、固定摘要，扫描时重新验计划和批时效。研究已过期或时钟异常时抛错，已落盘证据保留。结果含私有清单，只能本机受控留存。业务分发仍由扫描入口经 communicate 处理。

## 解释缺口

按开始时点纽约时间，常规及半日都在 16 时起才要求当日日线。其余取上个开市日。跨到新目标日标 SESSION_CHANGED，不能按结束时点报齐。逐项核最近回执在扫描日历内从首日至目标日的连续性，不保证有足够历史供研究。只对无回执、缺目标日或序列缺口逐个调用固定匿名源。每次仅发送一个代码，源方可以看到所请求的代码。损坏归档保留待查。限流、鉴权、证书、网络或存储失败即停止余下日线请求。不自动重试、切源或以旧回执抵消失败。

daily 按代码记录来源、缓存问题、是否调用抓取、超时设置、可得的请求耗时、最新日期、回执和错误。NETWORK 包含可能的超时，原接口不能进一步区分。超时是连接套接字配置，不保证整批耗时。缺项报 DAILY_INCOMPLETE。最后仅调用一次 capture，沿用两个目录和 RSS 的固定地址与 RSS 80 秒保护。directory.attempted 只表示进入采集调用，完整批各请求时刻见有效核验的 sources。失败无新批时计划副本去掉旧绑定。封存成功但复核未通过时保留新批供复查。未证或有冲突报 DIRECTORY_UNRESOLVED。通过也不证明可交易、实时或影子日有效。

离线复验命令为 `PYTHONPATH=src python3 -B -m unittest discover -s tests/m1 -p test_refresh_sources.py`。该命令仅核结构反例。另有[本机实际刷新和复验](../M6/manual-update.md)。
