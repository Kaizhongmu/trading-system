# Mac 本机研究版

**本机候选只交给本人审阅。** 研究资料与应用包均留在受控目录，公开仓只有建造与核验工具。当前版本没有正式证书、公证或公网分发。未开启数据订阅、定时采集、训练、交易或预测。

## 查看

1. 双击受控文件夹里的「交易研究」。程序读旁边固定的 review.json。若无本轮独立核过的显示包，会看到无件提示。不要用旧文件、浏览器缓存或手改版本补齐。
2. 按代码、公司或主类检索。研究摘要列假设、风险和未来两季验证点。财务与经营页签把披露和复算同公司说法分开。点段落前的出处编号定位本公司原件，多个编号先定位首项。可点「返回引用位置」继续。受理时刻属于申报，不能替代新闻首发。网址可复制，程序不打开外站。
3. 在「评分试算」看六项依据、缺项与贡献。起始权重按 D43，合计恰好 100% 才显示结果。缺分按 R11 显示区间和覆盖权重，不补分、不重分权、不排名。定量分位缺足够同类须保留 NA。证据分档和 T01 只供试算。所有调整都在当前窗口内，离开试阅后重置。
4. 点「研究总览」进入[原三页](../../docs/manual/pages.md)，按 ⌘1 或标题栏的返回按钮回到候选。原三页没有批准的投递时保持空态，盘中不发信号。审批、投递和提交正式变更没有本机按钮。

## 受控流程

- 总控先对照来源范围、原时点、截止和独立复验。Skill1 每次为新的已读原件登记，核标题、版本、可见及复核时刻、深度、定位和事实或观点。只读到日期的线索不用于试分。摘录校验只保护已留存片段。研究方向不授予正式名单资格。
- [review_packet](../../desktop/review_packet.py) 从独立给出的有序清单接收每家候选和对应逐件登记的两份字节摘要。每一件都核完整性、重复键、逐行映射、时序、原始摘录摘要、类型与显示范围。只输出所需展示字段及独立核验记录，拒绝覆盖旧包。摘要不能证明谁批准、证据本身是否充分或市场是否完整。还须核实身份和许可，逐项对原件复算。
- 审阅期为本次封存时刻起，至美东当地 21 个自然日后同一时刻前。仅约束本轮本机试阅。不得靠重封同一批旧证据延长。取件、审批和过期各自记录。未核、错版、重复、撤回、内容变动或到期均无可用候选。撤回时停止该包并按已授权的停用程序处理，未经许可不物理删除。
- 原生端只核对约定身份、批次、时间及独立给出的显示包摘要。应用与文件均在仅本人可访问的文件夹，显示件为单一普通文件。[WebKit 读权限](https://developer.apple.com/documentation/webkit/wkwebview/loadfileurl(_:allowingreadaccessto:))限包内静态目录。使用[非持久化存储](https://developer.apple.com/documentation/webkit/wkwebsitedatastore/nonpersistent())。同一应用只让 CandidateDesk 接收显示投影。无远端页面、文件选择、广告、任意脚本消息接口或自动刷新。原件留在受控目录。
- [validation-v1](../../config/parameters/README.md) 记录七项已确认的验证起点。原有验证与生产门保持隔离。参数未经影子验证和另批不能生效。

## 构建与复验

在仓库根执行。Mac 需当前机器能运行的 Swift 和系统命令行开发工具。下方变量只指向总控核过的本地位置。未获准资料时只构建空态。脚本不会安装服务、覆盖已有应用、索取密钥、签正式证书或移除系统保护。

```sh
umask 077
out=$(mktemp -d)
cache="$out/modules"
python3 -B -S desktop/build.py "$out" --check-app --module-cache "$cache"
"$out/试阅核验.app/Contents/MacOS/Research"
xcrun swiftc -parse-as-library -module-cache-path "$cache" desktop/ReviewPack.swift tests/m4/check_pack.swift -o "$out/check_pack"
"$out/check_pack"
PYTHONPATH=src python3 -B -m unittest discover -s tests/m4
node --test tests/m4/test_*.cjs
```

有资格试阅时，先在仅本人可读写的受控父目录下指定一个不存在的子目录作为 PACK。APPROVAL 用经独立核对的 UTF-8 JSON，包含批号 batch、主题 topic 和有序 approved 数组。每项分别为相对候选名、候选原字节摘要和对应登记原字节摘要。另验封存的时间、内容、审计侧车与摘要。PIN 只含独立核定的 batch 和 sha256。只有测试应用支持行内自测，交付应用不接受测试指令。

```sh
python3 -B -S desktop/review_packet.py "$ROOT" "$PACK" < "$APPROVAL"
python3 -B -S desktop/build.py "$PACK" --pin --check-app --module-cache "$cache" < "$PIN"
"$PACK/试阅核验.app/Contents/MacOS/Research" --with-pack
node tests/m4/review_browser.cjs "$PACK" "$PACK/试阅核验.app/Contents/Resources/Web" < "$PIN"
python3 -B -S desktop/build.py "$PACK" --pin --module-cache "$cache" < "$PIN"
```

review_browser 沿用[浏览器测试依赖](build.md)，只使用独立验收人核定的本机显示件。复验桌面和窄屏、每个栏目、逐项出处、调权、缺件、转义、到期清空、切回原页及零外站访问。check_pack 另验时钟端点、夏令时、权限、替换和链接。应用二进制与本机材料不进 Git。若需撤回，关闭应用，保留证据，另行核准版本，未验前保持空态。不得自行合并或部署正式版。
