"""Local, aggregated development reports only. Never expose a price or a symbol."""
from html import escape

from . import replay_beta as beta, replay_reports as ui
from .core import canonical, check, decode
from .history_calendar import evaluation_sessions
from .shadow_exchange import private_read, timestamp

_NAMES = (("model", "个股模型"), ("zero_prediction", "零收益"), ("market_beta", "市场 β"))
_HEAD = ["已核格", "log score", "Δ 零", "Δ β", "Δ 原零", "MAE", "方向命中", "80% 实际", "90% 实际"]
_INTRO = ("每两分钟检查随后六分钟的个股收益。三方沿用同一份当时的个股波动率。市场基准用"
          "个股收缩 β 乘同格市场预测，不使用未来市场涨跌。原零对照另用旧尺度。")
_FOOT = ("来源为 HistoricalData.net 免费样件，仅在本机评估。统计限已看开发段，无独立测试或实发。"
         "没有新增新闻、h、g、因子晋级、淘汰、交易或影子日。缺历史可知性、板块、真实订单流和成本证据。"
         "本轮仅重建基准并复算分差，原预测、原成绩与冻结窗保持不变。")


def _rate(x):
    return "—" if x is None else f"{100*x:.2f}%"


def _cells(summary):
    if not summary:
        return [0]+["—"]*(len(_HEAD)-1)
    row = summary["sides"]["model"]
    return [summary["n"], ui.fmt(row["log_score"], 6),
            *(ui.fmt(summary["delta"][k], 6, signed=True) for k in (*beta._CONTROLS, "original_zero")),
            ui.fmt(row["mae_bps"], 4), _rate(row["hit_rate"]),
            _rate(row["covered_80"]), _rate(row["covered_90"])]


def _overview(metrics):
    x, counts = metrics["primary"], metrics["counts"]
    top = ui.tiles([("有配对日 / 开发日", f'{x["days"] if x else 0} / {metrics["days"]}'),
                    ("可核格 / 目标发出", f'{counts["paired"]:,} / {counts["issued"]:,}'),
                    ("缺结果", counts["labels_missing"]), ("缺市场对照", counts["unmatched"])])
    if x is None:
        return top+'<section>本期缺少完整配对。</section>'
    rows = []
    for k, name in (*_NAMES, ("original_zero", "原零对照")):
        s = x["sides"][k]
        rows.append([name, *(ui.fmt(s[m], d) for m, d in
                             (("log_score", 6), ("mae_bps", 4), ("rmse_bps", 4))),
                     _rate(s["hit_rate"]), _rate(s["covered_80"]), _rate(s["covered_90"])])
    return (top+'<section><h2>同一批个股与时点</h2>'
            +ui.table(["方法", "log score", "MAE", "RMSE", "方向命中", "80% 实际", "90% 实际"], rows)
            +'<p>格内配对，先日内平均，再逐日等权。收益误差以基点计，区间为高斯区间，未做 ACI。'
             '方向命中排除实际收益为零的格。分差是模型减对照，正值为改善。</p>'
            +ui.table(["β 参考窗", *_HEAD], [[label, *_cells(metrics[k])] for k, label in
                                             (("primary", "至少 30 日"), ("strict", "60 日齐全"))])
            +f'<p>不含市场自身。共 {counts["scheduled"]:,} 个目标位置，开盘缺窗 {counts["short_window"]:,}，'
             f'行情缺口停发 {counts["gap_slots"]:,}。已发中，三方都有预测但缺结果 {counts["paired_missing"]:,}，'
             f'未配对且缺结果 {counts["unmatched_missing"]:,}。不插值，不作零分。</p></section>')


def _charts(rows):
    dates = [r["day"] for r in rows]

    def series(key, scale=1):
        return [(name, [scale*r["primary"]["sides"][k][key] if r["primary"] else None for r in rows])
                for k, name in _NAMES]

    diff = [(name, [r["primary"]["delta"][k] if r["primary"] else None for r in rows])
            for k, name in _NAMES[1:]]
    return ('<section class="plots">'+ui.chart("逐日对数分", dates, series("log_score"))
            +ui.chart("相对基准分差", dates, diff, rules=(0,))
            +ui.chart("80% 实际覆盖", dates, series("covered_80", 100), percent=True, rules=(80,))
            +ui.chart("90% 实际覆盖", dates, series("covered_90", 100), percent=True, rules=(90,))
            +ui.chart("MAE · bp", dates, series("mae_bps"))
            +ui.chart("已核格数", dates, [("同格配对", [r["counts"]["paired"] for r in rows])])+'</section>')


def _month(report, keys, index):
    rows = report["rows"]
    daily = [[r["day"], escape(r["version"][:9]), r["cutoff"],
              *(r["counts"][k] for k in ("short_window", "gap_slots", "issued", "unmatched", "labels_missing")),
              *_cells(r["primary"])] for r in rows]
    body = (_overview(report["metrics"])+_charts(rows)
            +'<section><h2>逐日对账</h2><p>版本为原预测所用版本。截止日是 β 参考窗末日。月内只做描述。</p>'
            +ui.table(["日期", "版本", "截止", "缺窗", "断档", "发出", "未配对", "缺结果", *_HEAD], daily)
            +'</section>')
    return ui.page(keys[index]+"　个股六分钟", _INTRO, body, _FOOT, ui.links(keys, index))


def publish(root, pin, output, *, verify=False):
    """Read a separately verified run by its external hash. Never open the original mixed summary."""
    check(type(pin) is str and len(pin) == 64, "BETA_REPORT_PIN")
    result = decode(private_read(root/"summary.json", pin))
    check(result["schema"] == beta._SCHEMA and result["eligible"] is False
          and result["frozen_evaluated"] is False and result["day_credit"] == 0, "BETA_RESULT")
    dates = [s["session_date"] for s in evaluation_sessions(available_at=timestamp()) if s["open_at"]][61:100]
    keys = sorted(result["months"])
    check(keys == sorted({d[:7] for d in dates}), "BETA_MONTHS")
    months = [decode(private_read(root/(k+".month.json"), result["months"][k])) for k in keys]
    rows = []
    for k, m in zip(keys, months):
        check(m["month"] == k and [d["day"] for d in m["rows"]] == [d for d in dates if d[:7] == k]
              and canonical(beta._summary(m["rows"])) == canonical(m["metrics"]), "BETA_MONTH")
        rows.extend(m["rows"])
    tests = beta._tests(rows)
    check(canonical(beta._summary(rows)) == canonical(result["totals"])
          and all(canonical(tests[k]) == canonical(result[k]) for k in tests), "BETA_TOTALS")
    files = {k+".html": _month(m, keys, i) for i, (k, m) in enumerate(zip(keys, months))}
    table = [[ui._link(k), m["metrics"]["days"], *_cells(m["metrics"]["primary"])]
             for k, m in zip(keys, months)]
    stats = []
    for k, label in _NAMES[1:]:
        t = tests["reports"][k]
        stats.append([label, t["paired_sessions"], ui.fmt(t["mean"], 6, signed=True), ui.fmt(t.get("t"), 3),
                      ui.fmt(t.get("p_raw"), 4), ui.fmt(tests["family"]["q_adjusted"].get(k), 4)])
    body = (_overview(result["totals"])+'<section><h2>按月复盘</h2>'
            +ui.table(["纽约月份", "日数", *_HEAD], table)
            +'<p>首尾月份只有部分交易日。点击月份查看当月逐日明细。前 60 个交易日用于起始估计，随后隔离一日。</p>'
             '</section><section><h2>整段配对检验</h2>'
            +ui.table(["对照", "日数", "分差", "t", "单侧 p", "BY q"], stats)
            +'<p>检验单位是交易日，两个比较共同校正。市场和个股来自同一套拟合。'
             '开发窗不足 60 个评估日，不能据此晋级。</p></section>'+_charts(rows))
    files["index.html"] = ui.page("个股六分钟 · 市场 β 对照", _INTRO, body, _FOOT)
    return ui.seal(output, files, verify)
