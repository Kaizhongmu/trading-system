"""Render anonymous local summaries only from externally verified HIST-07 runs."""
from html import escape

from . import midquote_months, replay_reports as ui
from .core import check, decode
from .shadow_exchange import private_read

_KEYS = (("model","加入挂量"), ("without","四项价格"), ("zero","零收益"))
_INTRO = ("常规盘每两分钟预测随后六分钟的市场 ETF 中间价。新增项只比较格末最后五秒的"
          "最优档时权买卖挂量，不代表订单流。相同窗口同时评估价格模型和零收益。"
          "市场自身的 β 无独立对照。全程只作研究，真实影子增加 0 日。")
_FOOT = ("Stefan Voigt 发布的五秒汇总档，数据卡标注 MIT。仅在本机复盘。"
         "按交易日等权计算 log score，Δ 为加入挂量后减去对照。MAE 以基点计，越小越好。"
         "缺口不连线，空白不作零分。没有正式名单、审核事件、h 曲线或可校准的 g。"
         "无因子晋级或淘汰，无实发、交易或独立前瞻结论。")
_HEAD = ["已核格","log score","Δ 价格","Δ 零","MAE","方向命中","ACI 格数","80% 实际","90% 实际"]
_REASONS = {**midquote_months._REASON, "SHORT_SESSION_EXCLUDED":"短市另列"}


def _cells(scores):
    if not scores:
        return ["0"]+["—"]*(len(_HEAD)-1)
    x, dif = scores["sides"]["model"], scores["differences"]
    return [x["total"],ui.fmt(x["log_score"],5),
            *(ui.fmt(dif[k]["log_score"],6,signed=True) for k in ("without","zero")),
            ui.fmt(x["mae_bps"],4),ui.pct(x["correct"],x["votes"]),x["interval_count"],
            *(ui.pct(x["covered_"+q],x["interval_count"]) for q in ("80","90"))]


def _rates(scores):
    if not scores:
        return ""
    rows = []
    for k,name in _KEYS:
        x = scores["sides"][k]
        rows.append([name,ui.fmt(x["log_score"],6),ui.fmt(x["mae_bps"],4),ui.fmt(x["rmse_bps"],4),
                     *(ui.pct(x["gaussian_"+q],x["total"]) for q in ("80","90")),x["interval_count"],
                     *(ui.pct(x["covered_"+q],x["interval_count"]) for q in ("80","90"))])
    return ui.table(["预测","对数分","MAE","RMSE","高斯 80%","高斯 90%","ACI 格数","ACI 80%","ACI 90%"], rows)


def _overview(totals):
    tests = totals["last_review"]
    tp = tests["test"]
    return (ui.tiles([("有配对日 / 日历交易日",f'{totals["scored_days"]} / {totals["days"]}'),
                      ("有实际结果 / 发出配对", f'{totals["scored"]:,} / {totals["issued"]:,}'),
                      ("拟合更新",totals["refits"]),("仅对照有结果",totals["base_only"])])
            +'<section><h2>同一批时点比较</h2>'
            +_rates(totals["scores"])
            +'<p>校准按每个时点、每种预测分开累计。先有 120 个过往成熟误差，随后每日自适应更新。'
             '未满时只报高斯覆盖。校准区间在 IV 缺失时放宽一次。</p>'
            +ui.table(["范围",*_HEAD],[[name,*_cells(totals[k])] for k,name in
                                      (("scores","可见前缀"),("complete_only","仅完整日"))])
            +'<p>截至本期末累计比较挂量与价格两版。只有试验末日的一个预登记对比是主检验。'
             '较早记录仅作观察，同日重叠格按日聚合，BY 未跨夜校正。</p>'
            +ui.table(["累计配对日","差均值","t","单侧 p","BY q","距 60 日","本期劣化警报"],
                     [[tp["paired_sessions"],ui.fmt(tp["mean"],6,signed=True),ui.fmt(tests["t"],3),
                       ui.fmt(tests["p_raw"],4),ui.fmt(tests["q_adjusted"],4),
                       tests["s34_shortfall"],totals["alerts"]]])+'</section>')


def _chart(rows):
    days = [r["day"] for r in rows]
    def series(field):
        return [(name,[ui._metric(r,k,field) for r in rows]) for k,name in _KEYS]
    dif = [(name,[ui._diff(r,k) for r in rows]) for k,name in _KEYS[1:]]
    return ('<section class="plots">'+ui.chart("日均对数分",days,series("log_score"))
            +ui.chart("对照分差 · 正为改善",days,dif,rules=(0,))
            +ui.chart("80% 校准区间",days,series("covered_80"),percent=True,rules=(80,))
            +ui.chart("90% 校准区间",days,series("covered_90"),percent=True,rules=(90,))
            +ui.chart("MAE · bp",days,series("mae_bps"))
            +ui.chart("已核配对格",days,[("配对数",[r["scored"] for r in rows])])+'</section>')


def _counts(rows):
    issued = sum(r["status"].get("WITHOUT_ONLY",0) for r in rows)
    closed = sum(r["base_only"]["n"] for r in rows)
    gap = sum(r["unscored"] for r in rows)
    dates = [r["day"] for r in rows if r["scored"]]
    status = ("末次配对评分日为 "+escape(dates[-1])+"。" if dates else
              "本期无新配对，累计统计不构成本期新证据。")
    return (f'<section><h2>两组结果分别核对</h2><p>{status}'
            f'配对缺结果 {gap:,} 格。仅对照发出 {issued:,} 格，已核 {closed:,} 格，'
            f'缺结果 {issued-closed:,} 格。训练窗向前移动时，旧样本退出也会触发重估。</p></section>')


def month_page(report, keys, i):
    rows, totals, month = report["rows"], report["metrics"], report["month"]
    check(month == keys[i] and all(r["day"][:7] == month for r in rows), "QUEUE_MONTH")
    daily = [[escape(r["day"]),_REASONS[r["reason"]],r["train_days"],(r["version"] or "—")[:9],
              r["paired"],*_cells(r["daily"]),r["unscored"],r["status"].get("WITHOUT_ONLY",0),r["base_only"]["n"],
              r["news"]["checks"],"复核" if r["alert"] else "—"] for r in rows]
    context = ('<section><h2>逐日核对</h2><p>同格缺前 20 个常规日中的任何一项时不补日。'
               '有已拟合对照时可单独发出。S57 质量规则从坏点起停用，此前已发结果保留。'
               '不完整日不更新权重或校准。短市全日另列，异常后不插值。</p>'
               +ui.table(["日期","行情","训练日","版本","配对发出",*_HEAD,"配对缺结果","仅对照发出","仅对照已核","资料检查","警报"],daily)
               +'</section>')
    return ui.page(month+"　挂量候选",_INTRO,_overview(totals)+_counts(rows)+_chart(rows)+context,
                   _FOOT,ui.links(keys,i))


def publish(root, pin, output, *, verify=False):
    result = decode(private_read(root/"summary.json",pin))
    check(result["schema"] == "HIST-07" and not result["eligible"] and result["day_credit"] == 0,
          "QUEUE_REPORT_SCOPE")
    keys = sorted(result["months"])
    months = [decode(private_read(root/(m+".month.json"),result["months"][m])) for m in keys]
    files = {k+".html":month_page(m,keys,i) for i,(k,m) in enumerate(zip(keys,months))}
    rows = [[ui._link(k),m["metrics"]["days"],m["metrics"]["scored_days"],*_cells(m["metrics"]["scores"])]
            for k,m in zip(keys,months)]
    body = (_overview(result["totals"])+_counts([r for m in months for r in m["rows"]])
            +'<section><h2>按月复盘</h2>'
            +'<p>点击月份查看逐日分差、实际覆盖、缺口及版本。该研究未使用先前隔离段及其后的行情。</p>'
            +ui.table(["月份","交易日","有配对日",*_HEAD],rows)+'</section>')
    files["index.html"] = ui.page("挂量候选与逐格校准",_INTRO,body,_FOOT)
    return ui.seal(output,files,verify)
