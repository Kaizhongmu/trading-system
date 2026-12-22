"""Local-only monthly report components. No JavaScript, network or portfolio export."""
from __future__ import annotations

from html import escape
from math import isfinite

from .core import check, decode, digest
from .shadow_exchange import private_dir, private_read, store_new

_CSS = """
*{box-sizing:border-box}body{margin:0;background:#f2f5f5;color:#102d37;font:15px/1.6 -apple-system,'PingFang SC',sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1400px;margin:auto;padding:28px 4% 55px}article,section{margin:18px 0;padding:22px 24px;background:white;border-radius:15px;border:1px solid #dae5e6}
header{background:#0d3545;color:white;border-radius:18px;padding:24px 30px}header small{color:#91d9d6;letter-spacing:.1em}
h1,h2,h3,p{margin:0 0 .5em}h1{font-size:29px}h2{font-size:20px}h3{font-size:16px}header p{max-width:940px;color:#dceff1}
a{color:#075891;text-decoration:none}a:hover{text-decoration:underline}nav{display:flex;justify-content:space-between;gap:10px;padding:0 1px 14px}
.cards,.plots{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(min(215px,100%),1fr))}.plots{grid-template-columns:repeat(auto-fit,minmax(min(465px,100%),1fr))}
.cards div{border-left:3px solid #09948c;padding-left:12px}b{display:block;font-size:23px;color:#123747}em{font-style:normal;color:#af421e}.note,small{color:#506e78}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse;font-size:13px;white-space:nowrap}th,td{padding:8px 10px;text-align:right;border-bottom:1px solid #e0e8e8}th{background:#f1f6f6}td:first-child,th:first-child{text-align:left;position:sticky;left:0;background:#f8fbfb}
tr:hover td{background:#e9f6f6}.plot svg{display:block;width:100%}.plot{min-width:0}.legend{display:inline-block;padding-right:13px;font-size:13px}svg text{font-size:12px;fill:#57737f}.neg{color:#b33c13}.pos{color:#006b61}code{font-size:12px;color:#41606c;overflow-wrap:anywhere}
details{margin-top:8px}summary{cursor:pointer;font-weight:600}footer{overflow-wrap:anywhere;padding:0 5px;font-size:13px;color:#4d6672}@media(max-width:650px){main{padding:14px}section,article,header{padding:14px}h1{font-size:23px}.cards{grid-template-columns:1fr 1fr}b{font-size:19px}}
"""
_COLORS = ("#006e68", "#cc5125", "#5369b5", "#8463ad")
_PHASE = dict(warmup="热身", embargo="隔离", development="滚动", frozen="冻结", missing="缺档")


def page(title, intro, sections, footer, nav=""):
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            f'<title>{escape(title)}</title><style>{_CSS}</style><main>{nav}'
            f'<header><small>REPLAY　 /　纽约时间　 /　仅限本机研究</small>'
            f'<h1>{escape(title)}</h1><p>{escape(intro)}</p></header>{sections}'
            f'<footer>{escape(footer)}</footer></main></html>').encode()


def fmt(x, places=2, *, signed=False):
    return "—" if x is None else format(x, ("+" if signed else "")+f".{places}f")


def pct(num, den):
    return f"{100*num/den:.1f}%" if den else "—"


def tiles(pairs):
    return '<section class="cards">'+''.join(
        f'<div><small>{escape(name)}</small><b>{escape(str(value))}</b></div>'
        for name, value in pairs)+'</section>'


def table(head, rows):
    return ('<div class="scroll"><table><thead><tr>'+''.join(f'<th>{escape(x)}</th>' for x in head)
            +'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{x}</td>' for x in r)+'</tr>'
                                           for r in rows)+'</tbody></table></div>')


def chart(title, dates, series, *, percent=False, rules=()):
    """Missing values break lines. Do not zero-fill or connect across a gap."""
    check(dates and all(len(values) == len(dates) for _, values in series), "PLOT_ALIGNMENT")
    vals = [v for _, values in series for v in values if v is not None]
    h = f'<div class="plot"><h3>{escape(title)}</h3>'
    if not vals:
        return h+'<p class="note">本期无可核配对值。</p></div>'
    check(all(isfinite(x) for x in vals), "PLOT_NUMBER")
    if percent:
        check(all(0 <= x <= 100 for x in vals), "PLOT_COVERAGE")
    lo, hi = (0., 100.) if percent else (min(vals+list(rules)), max(vals+list(rules)))
    if lo == hi:
        lo, hi = lo-1, hi+1
    def xy(i, v):
        return 66+i*458/max(1, len(dates)-1), 185-(v-lo)*164/(hi-lo)
    lines = ['<svg viewBox="0 0 550 218" role="img" aria-label="'+escape(title)+'">']
    for v in (lo, (lo+hi)/2, hi):
        _, y = xy(0, v)
        label = f"{v:.0f}%" if percent else fmt(v, 4 if hi-lo < .1 else 2)
        lines.append(f'<path d="M66 {y} H524" stroke="#dfe8e7"/><text x="59" y="{y+4}" text-anchor="end">{label}</text>')
    for v in rules:
        _, y = xy(0, v)
        lines.append(f'<path d="M66 {y} H524" stroke-dasharray="4 3" stroke="#839da4"/>')
    for i in sorted({round(k*(len(dates)-1)/4) for k in range(5)}):
        x, _ = xy(i, 0)
        lines.append(f'<text x="{x:.1f}" y="209" text-anchor="middle">{escape(dates[i][-5:])}</text>')
    for j, (name, values) in enumerate(series):
        color = _COLORS[j]
        path, dots, prev = [], [], False
        for i, v in enumerate(values):
            if v is None:
                prev = False
                continue
            x, y = xy(i, v)
            path.append(f'{"L" if prev else "M"}{x:.2f},{y:.2f}')
            prev = True
            dots.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.7" fill="{color}"><title>'
                        f'{escape(dates[i])} · {escape(name)} {v:.5f}</title></circle>')
        lines.append(f'<path d="{" ".join(path)}" fill="none" stroke="{color}" stroke-width="1.8"/>')
        lines.extend(dots)
        h += f'<span class="legend" style="color:{color}">● {escape(name)}</span>'
    return h+''.join(lines)+'</svg></div>'


def seal(root, files, verify=False):
    root = private_dir(root)
    check({p.name for p in root.iterdir()} <= files.keys(), "REPORT_EXTRA")
    pins = {}
    for name, raw in files.items():
        check("/" not in name and name not in (".", ".."), "REPORT_PATH")
        path = root/name
        if not path.exists():
            check(not verify, "REPORT_MISSING")
            store_new(path, raw)
        pins[name] = digest(raw)
        private_read(path, pins[name])
    check({p.name for p in root.iterdir()} == files.keys(), "REPORT_CHANGED")
    return pins


def links(index, i):
    def arrow(j, text):
        return f'<a href="{escape(index[j])}.html">{text}</a>' if 0 <= j < len(index) else '<span></span>'
    return ('<nav>'+arrow(i-1, '← 上一月')+'<a href="index.html">全部月份</a>'
            +arrow(i+1, '下一月 →')+'</nav>')


def _link(month):
    key = escape(month)
    return f'<a href="{key}.html">{key} ↗</a>'

def _metric(row, name, key):
    if not row["daily"]:
        return None
    side = row["daily"]["sides"][name]
    if key in ("covered_80", "covered_90"):
        return 100*side[key]/side["interval_count"] if side["interval_count"] else None
    return side[key]


def _diff(r, ctrl, key="log_score"):
    return r["daily"]["differences"][ctrl][key] if r["daily"] else None


def _summary(metrics):
    if not metrics:
        return ["—"]*9
    model = metrics["sides"]["model"]
    diffs = metrics["differences"]
    return [model["total"], fmt(model["log_score"], 4), fmt(diffs["zero"]["log_score"], 5, signed=True),
            fmt(diffs["market_beta"]["log_score"], 5, signed=True), fmt(model["mae_bps"]),
            fmt(diffs["zero"]["mae_bps"], signed=True), fmt(diffs["market_beta"]["mae_bps"], signed=True),
            pct(model["covered_80"], model["interval_count"]), pct(model["covered_90"], model["interval_count"])]


_STATS = ["配对", "对数分", "Δ 零", "Δ β", "MAE", "Δ 零", "Δ β", "80% 实际", "90% 实际"]
_INTRO = ("日线收盘至收盘的原价研究。模型与零收益、市场 β 使用同一预测期和尺度。"
          "名单为事后选取，历史原价版本在当时能否取得未经证实。缺少同日个股、市场及板块的分钟组合，六分钟正式预测没有发出。")
_NOTE = ("Δ 为模型减基准。对数分按日等权，越高越好。MAE 以基点计，越低越好。"
         "覆盖率分母仅含实际有区间的配对。破折号表示无分母或未计算。月内冻结段与滚动段分列。")


def _summary_table(groups):
    return table(["阶段", *_STATS], [[_PHASE[k], *_summary(v)] for k, v in groups.items() if v])


def _plots(rows):
    dates = [r["day"] for r in rows]
    controls = (("model", "模型"), ("zero", "零收益"), ("market_beta", "市场 β"))
    def stats(k):
        return [(name, [_metric(r, key, k) for r in rows]) for key, name in controls]
    series = [(name, [_diff(r, key) for r in rows]) for key, name in controls[1:]]
    return ('<section class="plots">'+chart("日均对数分 · nat", dates, stats("log_score"))
            +chart("对数分差 · 高于零为改善", dates, series, rules=(0,))
            +chart("80% 区间实际覆盖", dates, stats("covered_80"), percent=True, rules=(80,))
            +chart("90% 区间实际覆盖", dates, stats("covered_90"), percent=True, rules=(90,))
            +chart("绝对误差均值 · bp", dates, stats("mae_bps"))
            +chart("两分钟时点 · 缺源停发", dates, [("全局停发", [r["expected"] for r in rows])])
            +'</section>')


def _period(report, index, i):
    rows = report["details"]
    eligible = sum(bool(r["source_evidence"]) for r in rows)
    news = sum(bool(r["unique"]) for r in rows)
    parts = tiles([("交易日", report["days"]), ("日线更新", report["refits"]),
                   ("三周检查 / 周估计", f'{report["direction_cycles"]} / {report["weekly_fits"]}'),
                   ("有材料 / 有合格正文的日数", f"{news} / {eligible}"),
                   ("六分钟已发 / 时点", f'0 / {report["slots"]:,}')])
    parts += ('<section><h2>收盘对照</h2><p>'+_NOTE+'</p>'+_summary_table(report["scores"])+'</section>')
    parts += _plots(rows)
    values, notes = [], []
    for r in rows:
        mark = '<em>复核</em>' if r["alert"] else "—"
        values.append([escape(r["day"]), _PHASE[r["phase"]], *_summary(r["daily"]),
                       "是" if r["refit"] else "—", mark, escape((r["version"] or "—")[:10])])
        tags = []
        if r["cycles"]:
            tags.append("三周复核")
        if r["week"]:
            tags.append("周估计" if r["weekly_fit"] else "周检查")
        if r["incomplete_window"]:
            tags.append("新闻窗不全")
        if r["changes"]:
            tags.append("研究记录 "+str(r["changes"]))
        if r["preview"]:
            tags.append("盘中暂定评分 "+str(r["preview"]["count"]))
        if r["phase"] == "missing":
            tags.append("当日收盘缺档")
        notes.append([escape(r["day"]), r["checkpoints"], r["observed"], r["duplicates"], r["unique"],
                      r["uncertain"], r["source_evidence"], r["usable_research"],
                      r["high"] if r["high"] is not None else "—", r["expected"], " · ".join(tags) or "—"])
    parts += '<article><h2>逐日账</h2>'+table(["日期", "阶段", *_STATS, "重训", "劣化", "在用版本"], values)+'</article>'
    parts += ('<article><h2>当天缺口与证据</h2><p>按盘前 v1 的三交易日观察窗计数，包括周末。每条只在可见后出现。'
              '时间不详仅留线索。滚动窗有重叠，跨日不能直接加总。高波动列表示具备波动分位时进入高档的研究标的数。</p>'
              +table(["日期","时点检查","材料","重复","去重后","首发不明","正文证据","趋势可用",
                      "高波动","停发时点","核查事项"], notes)+'</article>')
    parts += ('<section><h2>复盘与处置</h2>'
              f'<p>对零收益的十日配对劣化提示共 {report["alerts"]} 个窗口。保留全部负结果，不据此重选样本或调冻结权重。</p>'
              '<p>每一天都缺可用于模型的当期名单、审定事件、盘前组合、同档个股与两类基准分钟、成本与真实订单流。'
              '日线可降级运行的部分已单列。受理与观察时刻不代替首发，禁止用旧收盘补缺。</p>'
              '<p>事件标签和成熟日均为 0，h 不可估。缺完整的盘前先验和冻结状态，g 不校准。'
              '本轨没有可配对的六分钟因子，晋级 0，淘汰 0。其他样本的试验单独计。'
              '修复记录按实际建造时间归档，不编造模拟日期的修复。真实影子不计日。</p></section>')
    title = report["month"]+"　历史回放月报"
    return page(title, report["start"]+" 至 "+report["end"]+"。"+_INTRO,
                parts, "最后收盘摘要 "+report["last_close"], links(index, i))


def library(summary, reports):
    index = sorted(reports)
    check(set(summary["months"]) == set(index) and summary["issued"] == 0 and
          summary["day_credit"] == 0 and not summary["eligible"], "RESEARCH_REPORT_ONLY")
    result, rows, overview = {}, [], []
    for i, key in enumerate(index):
        report = reports[key]
        check(key == report["month"] == report["start"][:7] and len(key) == 7
              and all(x["day"][:7] == key for x in report["details"]), "MONTH_SCOPE")
        rows.extend(report["details"])
        result[key+".html"] = _period(report, index, i)
        groups = [(k, v) for k, v in report["scores"].items() if v] or [("warmup", None)]
        for phase, group in groups:
            overview.append([_link(key), _PHASE[phase], report["phases"][phase], *_summary(group),
                            report["refits"], report["alerts"]])
    check(len(rows) == summary["scheduled"] and [r["day"] for r in rows] == [r["day"] for r in summary["days"]]
          and all(not r["issued"] and not r["day_credit"] for r in rows), "REPORT_DATES")
    parts = tiles([("回放交易日", len(rows)), ("滚动 / 冻结评分日", str(summary["development"]["days"])+" / "+
                   str(summary["frozen"]["days"])), ("日线拟合", summary["refits"]),
                   ("新闻检查时点", summary["checkpoint_count"]), ("六分钟正式发出", 0)])
    parts += ('<section><h2>原价模型与两项基准</h2><p>'+_NOTE+'</p>'
              +_summary_table(dict(development=summary["development"], frozen=summary["frozen"]))+
              '<p>市场 β 对照使用历史市场收益均值的一半乘以当时的市场 β。只取拟合截止日及以前的 21 个市场收益。'
              '最后 60 个交易日锁定模型及其校准状态。该段是已查看过的研究数据，单独保管的测试题未使用。</p></section>')
    parts += ('<article><h2>按月查看详情</h2><p>点击月份查看每日曲线、版本及缺口。跨阶段月份的更新与报警为月总数。</p>'
              +table(["月份","阶段","天",*_STATS,"更新","报警"],overview)+'</article>')
    parts += ('<section><h2>运行覆盖</h2>'
              f'<p>按三周节奏检查 {summary["cycles"]} 次，有材料的盘前观察窗 {summary["news_days"]} 日，'
              f'其中含证据级正文 {summary["evidence_days"]} 日。未获得可正式计分的历史名单与事件。'
              f' {summary["weekly_fits"]} 次周末原价估计独立留档，未并入滚动对照。'
              f'{summary["slots"]:,} 个全局时点因必需源不齐停发。原价研究结果不能证明完整系统有效。</p>'
              '<p>h 缺标签，g 缺经核实的状态。没有因子晋级或淘汰，没有正式回滚。'
              '用量、事件和真实影子记录按实际时间另账保存。</p></section>')
    result["index.html"] = page("历史回放　"+rows[0]["day"]+" — "+rows[-1]["day"], _INTRO,
                                parts, "仅研究 · 不下单 · 历史日不计入真实影子")
    return result


def publish(*, summary_path, summary_pin, months, output, verify=False):
    summary = decode(private_read(summary_path, summary_pin))
    files = {k: decode(private_read(months/(k+".json"), pin)) for k, pin in summary["months"].items()}
    return seal(output, library(summary, files), verify)
