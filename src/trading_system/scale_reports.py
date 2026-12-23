"""Owner-only research summary and monthly scale diagnostics."""
from html import escape

from . import replay_reports as ui, scale_replay, slot_scale
from .core import canonical, check, decode
from .shadow_exchange import private_read

_REFERENCE = (("old","原模型"), ("zero","原零收益"), ("matched_zero","同尺度零收益"))
_BANDS = (("absolute","绝对误差"), ("scaled_at_issue","标准化误差"))
_HEAD = ["配对日","核对格","log score","Δ 原模型","Δ 原零","Δ 同尺度零","MAE","命中率","ACI 格","标准化 80%","标准化 90%"]
_PATHS = (("all","全部可核"),("active","启用时段校准"),("fallback","沿用旧尺度"),("clean_active","启用且行情完整"))
_TITLE = ("市场 ETF 中间价，每两分钟预测随后六分钟。保留历史四项价格模型的预报均值，"
          "用完整的过去 20 个常规日估计半小时时段的误差尺度。缺窗日沿用旧尺度。")
_FOOT = ("数据源为 Stefan Voigt 的五秒汇总报价，仅供本机研究。旧样本已看，独立检验与真实影子均未新增。"
         "此处仅复用早先的资料检查，不加入新闻或事件。h、g 未估，无因子晋级或淘汰。"
         "无个股、板块、真实 OFI 或交易成本，市场自身没有独立市场 β 对照。"
         "早收日已核对原停报时间格。断档处不插值，没有真实标签不打分。")
_REASON = {None:"启用", "NO_PRICE_FIT":"预热", "SHORT_OR_INCOMPLETE":"缺窗回退",
           "EXCLUDED_SHORT_DAY":"短市", "INVALID_MOMENT":"无效方差", "INVALID_PHASE":"平滑失败",
           "INVALID_SIGMA":"尺度异常"}
_GAP = {None:"完整", "NO_ARCHIVE":"缺档", "SHORT_SESSION_EXCLUDED":"早收", "SOURCE_TRUNCATED":"截尾",
        "INVALID_MIDPOINT":"中间价无效", "ABRUPT_MIDPOINT":"异常跳变", "EXTREME_SPREAD":"价差异常"}


def _rate(x):
    return "—" if x is None else f"{100*x:.2f}%"


def _cells(x):
    if not x:
        return [0,0]+["—"]*6+[0,"—","—"]
    s = x["sides"]["model"]
    return [x["scored_days"], x["n"], ui.fmt(s["log_score"],5),
            *(ui.fmt(x["delta"][k],6,signed=True) for k,_ in _REFERENCE),
            ui.fmt(s["mae_bps"],4), _rate(s["hit_rate"]), x["calibrated"],
            *(_rate(x["intervals"]["scaled_at_issue"][q]["coverage"]) for q in ("80","90"))]


def _overview(summary):
    top = ui.tiles([("有结果 / 日程",f'{summary["value_days"]} / {summary["days"]}'),
                    ("已核 / 预测", f'{summary["issued"]-summary["missing"]:,} / {summary["issued"]:,}'),
                    ("启用 / 不同版本",f'{summary["fitted"]} / {summary["versions"]}'),
                    ("有两种区间的天数",summary["calibrated_days"])])
    label = ("启用天数包括盘前可估、随后没有可核结果的日期。" if summary["fitted"] else
             "本月没有启用新尺度。预热、早收、参考窗缺口和价格预测的状态分列。")
    extra = (f'新尺度发出 {summary["active_issued"]:,} 格，缺结果 {summary["active_missing"]:,} 格。'
             f'其余发出 {summary["issued"]-summary["active_issued"]:,} 格，'
             f'缺结果 {summary["missing"]-summary["active_missing"]:,} 格。')
    rows = [[label, *_cells(summary[k])] for k,label in _PATHS]
    return (top+'<section><h2>同格核对</h2><p>'+label+extra+'</p>'+ui.table(["范围",*_HEAD],rows)
            +'<p>对数分先日内平均，再逐日等权。Δ 是模型减对照，正值为改善。与原模型比较只改变波动率。'
             '与同尺度零收益比较只改变收益均值。其余指标按格汇总，方向排除实际不动。误差以基点计。</p></section>')


def _bands(totals):
    rows = []
    for path, label in _PATHS:
        x = totals[path]
        if not x:
            continue
        for k,name in _BANDS:
            v = x["intervals"][k]
            rows.append([label,name,x["calibrated"],_rate(v["80"]["coverage"]),ui.fmt(v["80"]["width_bps"]),
                         _rate(v["90"]["coverage"]),ui.fmt(v["90"]["width_bps"])])
    if not rows:
        return '<section>价格模型预热中。本月没有可核区间。</section>'
    table = ui.table(["范围","ACI","同格数","80% 实际","全宽 bp","90% 实际","全宽 bp"],rows)
    return ('<section><h2>覆盖率与平均宽度</h2>'+table
            +'<p>每个时点各需 120 个成熟误差，报两版共同有区间和结果的格。沿用旧尺度的日期也更新两版 ACI。'
             '仅对完整日反馈，隔一个交易日后生效。缺 IV 时只放宽一次。'
             '总体覆盖接近目标不能代替分组检查。</p></section>')


def _plots(rows):
    dates = [r["day"] for r in rows]
    def values(fn):
        return [fn(r["daily"]) if r["daily"] else None for r in rows]

    logs = [(label,values(lambda x:x["sides"][k]["log_score"])) for k,label in
            (("model","新路径"),*_REFERENCE)]
    diffs = [(name,values(lambda x:x["delta"][k])) for k,name in _REFERENCE]
    parts = [ui.chart("逐日对数分",dates,logs),ui.chart("相对对照的分差",dates,diffs,rules=(0,))]
    for q in ("80","90"):
        def relative(x, key):
            return 100*x["intervals"][key][q]["hits"]/x["calibrated"] if x["calibrated"] else None
        parts.append(ui.chart(q+"% 区间实际覆盖",dates,[(name,values(lambda x:relative(x,k))) for k,name in _BANDS],
                              percent=True,rules=(int(q),)))
    parts.append(ui.chart("MAE · bp",dates,[(name,values(lambda x:x["sides"][k]["abs_sum"]/x["n"]))
                                             for k,name in (("model","四项价格"),("zero","零收益"))]))
    parts.append(ui.chart("可核格与区间分母",dates,
                          [("可核",[r["issued"]-r["missing"] for r in rows]),
                           ("有区间",values(lambda x:x["calibrated"]))]))
    return '<section class="plots">'+''.join(parts)+'</section>'


def _month(report, keys, i):
    rows, totals = report["rows"], report["metrics"]
    daily = [[r["day"],_REASON[r["reason"]],_GAP[r["source_gap"]],escape((r["model"] or "—")[:9]),
              escape((r["scale_version"] or "—")[:9]),r["issued"],r["missing"],r["updates"],
              *_cells(slot_scale.metrics([r]))[1:]] for r in rows]
    details = ('<section><h2>逐日明细</h2><p>只读原价格预测。反馈列为当天可延迟进入队列的格数。'
               '短市的每一个原始停报格均保留核验。原资料核对次数合计 '
               +str(sum(r["news_checks"] for r in rows))+'，不计作新事件。</p>'
               +ui.table(["日期","尺度","行情","原版本","尺度版本","预测","缺结果","反馈",*_HEAD[1:]],daily)
               +'</section>')
    return ui.page(keys[i]+"　波动率与预测区间", _TITLE, _overview(totals)+_bands(totals)+_plots(rows)+details,
                   _FOOT,ui.links(keys,i))


def publish(root, pin, output, *, verify=False):
    """Render only an externally authenticated, fully recomputed replay."""
    check(type(pin) is str and len(pin) == 64, "SCALE_REPORT_PIN")
    run = decode(private_read(root/"summary.json", pin))
    keys = sorted(run["months"])
    check(run["schema"] == "HIST-10" and run["eligible"] is run["orders"] is False
          and run["day_credit"] == run["live_days"] == 0 and keys
          and all(len(k) == 7 and k[4] == "-" and (k[:4]+k[5:]).isascii()
                  and (k[:4]+k[5:]).isdigit() and 1 <= int(k[5:]) <= 12 for k in keys), "SCALE_SCOPE")
    months = [decode(private_read(root/(k+".month.json"),run["months"][k])) for k in keys]
    rows, files, lines = [], {}, []
    for i,m in enumerate(months):
        segment = m["rows"]
        check(keys[i] == m["month"] and segment and all(r["day"][:7] == keys[i] for r in segment)
              and canonical(m["metrics"]) == canonical(slot_scale.summary(segment)), "SCALE_MONTH")
        rows.extend(segment)
        files[keys[i]+".html"] = _month(m,keys,i)
        lines.append([ui._link(keys[i]),len(segment),m["metrics"]["fitted"],*_cells(m["metrics"]["all"])])
    tests = scale_replay._tests(rows)
    dates = [r["day"] for r in rows]
    check(dates == sorted(set(dates)) and canonical(run["totals"]) == canonical(slot_scale.summary(rows))
          and all(canonical(tests[k]) == canonical(run[k]) for k in tests), "SCALE_TOTAL")
    stats = []
    for k,label in _REFERENCE:
        x = tests["tests"][k]
        q = tests["family"]["q_adjusted"].get(k)
        stats.append([label,x["paired_sessions"],ui.fmt(x["mean"],6,signed=True),ui.fmt(x.get("t"),3),
                      "—" if q is None else format(q,".4g")])
    body = (_overview(run["totals"])+'<section><h2>预先登记的三组比较</h2>'
            +ui.table(["对照","启用且有结果的日数","日均分差","t","BY q"],stats)
            +'<p>只对启用时段校准的同格样本作单侧日聚类检验。月份、全部路径和缺口敏感性只描述。'
             '已看历史可能存在选择偏差。</p></section>'+_bands(run["totals"])
            +'<section><h2>每月报告</h2><p>选月份看每日训练版本、曲线和降级原因。下表为每月全路径。</p>'
            +ui.table(["纽约月份","日数","启用",*_HEAD],lines)+'</section>'+_plots(rows))
    files["index.html"] = ui.page("六分钟波动率与区间校准",_TITLE,body,_FOOT)
    return ui.seal(output,files,verify)
