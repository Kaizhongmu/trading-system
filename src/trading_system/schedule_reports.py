"""Local HIST-11 pages. The caller authenticates the full upstream replay.

Recheck the dated receipt chain, price-score identities and both delayed
calibration streams from the pinned experiment. No external source lookups.
"""
from __future__ import annotations

from datetime import date
from math import fsum, isfinite
from pathlib import Path
import re
from statistics import fmean

from . import depth_pair, replay_reports as ui, schedule_replay, scheduled_risk as risk, trading_clock
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read, timestamp

_SIDES = (("control","原尺度"),("candidate","候选尺度"))
_GROUPS = (("meeting","预定日"),("other","同钟普通日"),("advance","预定日 · 严格提前"),
           ("boundary","预定日 · 整点"),("statement","预定日 · 14:00"),
           ("conference","预定日 · 14:30"),("complete","预定日 · 六格齐全"))
_GAPS = {None:"完整","SHORT_SESSION_EXCLUDED":"早收","NO_ARCHIVE":"缺档",
         "SOURCE_TRUNCATED":"截尾","SHORT_TAPE":"不完整","TIME_DISCONTINUITY":"时钟中断",
         "HALT_OR_UNKNOWN":"停报或未知","INVALID_MIDPOINT":"报价无效","UNVERIFIED_SPREAD":"价差未核",
         "EXTREME_SPREAD":"价差异常","ABRUPT_MIDPOINT":"报价跳变","DEPTH_TRUNCATED":"深度截断",
         "UNVERIFIED_DEPTH":"深度未核"}
_REASONS = {None:"已拟合","NO_PRICE_FIT":"价格预热","SHORT_OR_INCOMPLETE":"缺窗回退",
            "EXCLUDED_SHORT_DAY":"早收","INVALID_MOMENT":"方差无效","INVALID_PHASE":"平滑失败",
            "INVALID_SIGMA":"尺度无效"}
_SETTINGS = dict(S22=dict(window_sessions=risk.POLICY["calibrated_days"]),
                 T14=dict(aci_gamma=risk.POLICY["gamma"]),T09=dict(iv_off_width=risk.POLICY["iv_off"]))
_INTRO = ("只用事前预定时点，预测随后六分钟。预定日将原波动率乘 1.5，收益均值不变。"
          "普通日沿用原尺度，各自继续校准区间。全程不使用事后发布内容。")
_FOOT = ("历史样本已查看。只研究预定时点，不证明当时实际发布或实时可得。"
         "不构成独立验证，不晋级、不交易、不增加真实影子日。破折号表示无分母或未计算。")


def _pin(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}",value),"SCHEDULE_PAGE_PIN")
    return value


def _read(path,pin):
    return decode(private_read(path,_pin(pin)))


def _same(value,expected):
    check(canonical(value)==canonical(expected),"SCHEDULE_PAGE_DRIFT")


def _review(root, row, session, previous, through, applied, streams):
    day,meeting,clean = row["day"],row["meeting"],row["clean"]
    regular = session["session_type"]=="regular"
    check(type(clean) is type(meeting) is bool and (regular or not meeting)
          and clean == (row["source_gap"] is None) and row["source_gap"] in _GAPS
          and row["source_reason"] in _REASONS and row["through"]==through
          and regular == (row["source_reason"]!="EXCLUDED_SHORT_DAY")
          and regular == (row["source_gap"]!="SHORT_SESSION_EXCLUDED")
          and (row["scale_version"] is None)==(row["source_reason"] is not None)
          and row["eligible"] is False,"SCHEDULE_PAGE_DAY")
    _pin(row["source"])
    for k in ("model","scale_version"):
        if row[k] is not None:
            _pin(row[k])
    ticket = _read(root/(day+".forecast.json"),row["forecast"])
    issued,grades = ticket["issued"],row["grades"]
    check(isinstance(issued,list) and isinstance(grades,list)
          and len(grades)<=len(issued)<=(6 if regular else 0)
          and (not issued or row["model"] is not None)
          and (not clean or not row["model"] or len(issued)==6),"SCHEDULE_PAGE_COUNTS")
    # Project the saved distributions and the original control band, not new observations.
    points = []
    for r in issued:
        check(all(type(x) in (float,int) and isfinite(x) for x in (r["mu"],r["sigma"]["control"])),
              "SCHEDULE_PAGE_DISTRIBUTION")
        points.append(dict(step=r["step"],slot_end=r["slot_end"],horizon_end=r["horizon_end"],
                           route=r["route"],model=[r["mu"],r["sigma"]["control"]],
                           bands={"scaled_at_issue":r["bands"]["control"]}))
    rebuilt = risk.freeze(session,points,meeting,streams,_SETTINGS)
    _same(ticket,dict(day=day,previous=previous,source=_pin(ticket["source"]),meeting=meeting,
                      through=through,issued=rebuilt,calibration=digest(canonical(depth_pair.serial(streams)))))
    labels = []
    for grade in grades:
        y,side = grade["actual"],grade["sides"]["control"]
        check(type(y) in (int,float) and isfinite(y),"SCHEDULE_PAGE_LABEL")
        labels.append(dict(step=grade["step"],actual=y,sides={"model":{"log_score":side["score"]}},
                           hit={"scaled_at_issue":side["hits"]}))
    recomputed,feedback = risk.close(rebuilt,labels,meeting,clean)
    _same(grades,recomputed)
    _same([row[k] for k in ("expected","issued","missing","generated","applied","day_credit")],
          [6 if regular else 0,len(issued),len(issued)-len(grades),len(feedback),applied,0])
    review = _read(root/(day+".review.json"),row["receipt"])
    _same(review,dict(summary={k:v for k,v in row.items() if k!="receipt"},feedback=feedback))
    return feedback


def _load(root,pin):
    run = _read(root/"summary.json",pin)
    check(run["schema"]=="HIST-11" and all(run[k] is False for k in
          ("eligible","orders","released","point_in_time","independent_test")),"SCHEDULE_PAGE_SCOPE")
    _same([run[k] for k in ("day_credit","live_days","promotions")],[0,0,0])
    raw = private_read(root/"bindings.json")
    binding = decode(raw)
    _same(binding,dict(schema="HIST-11",protocol=_pin(run["protocol"]),schedule=_pin(binding["schedule"])))
    head = digest(raw)
    calendar = trading_clock.calendar_rows(date(2025,1,2),date(2026,8,27),available_at=timestamp())
    sessions = [s for s in calendar if s["open_at"]]
    dates = [s["session_date"] for s in sessions]
    keys = sorted({day[:7] for day in dates})
    check(len(dates)==414 and len(keys)==20 and sorted(run["months"])==keys,"SCHEDULE_PAGE_MONTHS")
    streams = {k:{} for k in risk.SIDES}
    months,pending,rows = {},{},[]
    for key in keys:
        month = _read(root/(key+".month.json"),run["months"][key])
        segment = month["rows"]
        check(month["month"]==key and [r["day"] for r in segment]==[d for d in dates if d[:7]==key],
              "SCHEDULE_PAGE_SEQUENCE")
        for row in segment:
            i = len(rows)
            applied = risk.roll(i,sessions,pending,streams,_SETTINGS)
            pending[dates[i]] = _review(root,row,sessions[i],head,dates[i-2] if i>=2 else None,applied,streams)
            head = row["receipt"]
            rows.append(row)
        check(month["head"]==head,"SCHEDULE_PAGE_HEAD")
        _same(month["metrics"],schedule_replay.metrics(segment))
        months[key] = month
    check(run["head"]==head and sorted(pending)==dates[-2:] and any(r["meeting"] for r in rows),
          "SCHEDULE_PAGE_END")
    _same(run["totals"],schedule_replay.metrics(rows))
    _same(run["inference"],risk.inference(rows))
    _same(_read(root/"final.json",run["state"]),
          dict(as_of=dates[-1],through=dates[-3],head=head,pending=pending,
               streams=depth_pair.serial(streams),source=_pin(run["source"]),eligible=False))
    return run,months,rows


def _delta(value):
    if value is None:
        return "—"
    tone = "pos" if value>0 else "neg" if value<0 else "note"
    return f'<span class="{tone}">{value:+.5f}</span>'


def _rate(x):
    return "—" if x is None else f"{100*x:.1f}%"


def _daily(row):
    return risk.aggregate([row],"meeting" if row["meeting"] else "other")


def _signs(series):
    up = sum(x>0 for x in series)
    down = sum(x<0 for x in series)
    return f"{up} / {down} / {len(series)-up-down}" if series else "—"


def _cards(totals,rows):
    x = totals["grouped"]["meeting"]
    values = [_daily(r)["delta"] for r in rows if r["meeting"] and r["grades"]]
    return ui.tiles([("可核预定日 / 全部预定日",f'{len(values)} / {totals["meetings"]}'),
                     ("预定日均分差 · nat",ui.fmt(x["delta"],5,signed=True) if x else "—"),
                     ("改善 / 变差 / 持平 · 日",_signs(values)),
                     ("全部已核 / 发出 · 格",f'{totals["issued"]-totals["missing"]} / {totals["issued"]}')])


_SCORE = ["日数","格数","原对数分","候选对数分","Δ 原尺度","Δ 同尺度零","MAE","零 MAE","ACI 格"]


def _scores(x):
    if not x:
        return [0,0]+["—"]*6+[0]
    return [x["days"],x["n"],*(ui.fmt(x["sides"][k]["log_score"],5) for k,_ in _SIDES),
            _delta(x["delta"]),_delta(x["paired_zero"]),ui.fmt(x["mae_bps"],3),
            ui.fmt(x["zero_mae_bps"],3),x["calibrated"]]


def _groups(totals):
    summary,bands = [],[]
    for key,label in _GROUPS:
        x = totals["grouped"][key]
        summary.append([label,*_scores(x)])
        if x:
            for side,name in _SIDES:
                for field,title,n in (("gaussian","高斯",x["n"]),("aci","ACI",x["calibrated"])):
                    levels = x["sides"][side][field]
                    cells = []
                    for q in risk.LEVEL:
                        item = levels[q] if levels else None
                        cells.extend([_rate(item["coverage"] if item else None),
                                      ui.fmt(item["width_bps"] if item else None)])
                    bands.append([label,name,title,n,*cells])
    table = ui.table(["时点分组",*_SCORE],summary)
    wide = ui.table(["分组","尺度","区间","格数","80% 实际","宽度 bp","90% 实际","宽度 bp"],bands)
    return ('<section><h2>预定日与同钟普通日</h2><p>两个预定时点为美东 14:00 和 14:30。'
            '严格提前取各自之前 4 分钟和 2 分钟，整点取预定时刻，不宣称在发布前。各分组可能重叠。</p>'
            +table+'<p>对数分（log score）先日内平均，再逐日等权。Δ 为候选减对照，正值更好。'
            '同尺度零只把均值改为零。原尺度与候选均值相同，共用 MAE，以基点计，越低越好。</p></section>'
            '<section><h2>80% 与 90% 区间实际覆盖</h2><p>高斯按全部已核格计。ACI 每个时点须积累 120 个成熟误差，'
            '只纳入完整日反馈，隔一个交易日后生效。两版分别校准，普通日也可能出现区间差异。</p>'
            +(wide if bands else '<p>本期没有可核区间。</p>')+'</section>')


def _concentration(rows,inference):
    pairs = [(r["day"],_daily(r)["delta"]) for r in rows if r["meeting"] and r["grades"]]
    n = len(pairs)
    required = risk.POLICY["min_test_days"]
    if n < required:
        note = f"仅 {n} 个可核预定日，未满 {required} 日，不做显著性检验。"
    else:
        test = inference["primary"]
        note = (f'单侧日聚类检验 · t {ui.fmt(test.get("t"),3)} · p {ui.fmt(test.get("p_raw"),4)} · '
                f'BY q {ui.fmt(inference["family"]["q_adjusted"].get("scheduled_scale"),4)}。')
    text = (f'<section><h2>预定日证据与集中度</h2><p><em>{note}</em> 即使达到检验门槛，'
            f'距 60 日要求仍差 {max(60-n,0)} 日。重叠格不单独计日。</p>')
    total = fsum(abs(v) for _,v in pairs)
    if not total:
        return text+'<p>没有非零日分差，集中度为 —。</p></section>'
    peak = max(pairs,key=lambda p:abs(p[1]))
    rest = [v for day,v in pairs if day!=peak[0]]
    text += (f'<p>绝对分差最大的一天为 {peak[0]}（{_delta(peak[1])}），占各日绝对分差之和的 '
             f'{_rate(abs(peak[1])/total)}。去掉该日后，日均分差为 {_delta(fmean(rest) if rest else None)}。'
             '仅供观察集中程度，不改变主结果。</p>')
    lines = []
    for day,value in pairs:
        width = 49*abs(value)/abs(peak[1])
        left = 50-width if value<0 else 50
        color = "#b33c13" if value<0 else "#006b61"
        bar = (f'<svg viewBox="0 0 100 6" width="100%" height="14" preserveAspectRatio="none" aria-hidden="true">'
               f'<path d="M50 0 V6" stroke="#87a4ac" stroke-width=".5"/>'
               f'<rect x="{left:.3f}" y="1" width="{width:.3f}" height="4" fill="{color}"/></svg>')
        lines.append([f'<a href="{day[:7]}.html">{day}</a>',_delta(value),bar,_rate(abs(value)/total)])
    return text+ui.table(["可核预定日","日分差","← 变差　｜　改善 →","绝对占比"],lines)+'</section>'


def _coverage(x,side,method,q):
    band = x["sides"][side][method] if x else None
    return band[q]["coverage"] if band else None


def _plots(rows,values):
    dates = [r["day"] for r in rows]
    logs = [(label,[x["sides"][k]["log_score"] if x else None for x in values]) for k,label in _SIDES]
    differences = [("预定日 Δ 原尺度",[x["delta"] if x and r["meeting"] else None for r,x in zip(rows,values)]),
                   ("同钟普通日 Δ 原尺度",[x["delta"] if x and not r["meeting"] else None for r,x in zip(rows,values)])]
    charts = [ui.chart("逐日对数分 · nat",dates,logs),
              ui.chart("候选相对原尺度的分差",dates,differences,rules=(0,))]
    for method,label in (("gaussian","高斯"),("aci","ACI")):
        for q in risk.LEVEL:
            lines = []
            for side,name in _SIDES:
                rates = [_coverage(x,side,method,q) for x in values]
                lines.append((name,[100*v if v is not None else None for v in rates]))
            charts.append(ui.chart(f"{label} {q}% 实际覆盖率",dates,lines,percent=True,rules=(int(q),)))
    return '<section class="plots">'+''.join(charts)+'</section>'


def _details(rows,values):
    daily,intervals = [],[]
    for r,x in zip(rows,values):
        label = "<em>预定日</em>" if r["meeting"] else "普通日" if r["expected"] else "早收"
        counts = f'{r["expected"]} / {r["issued"]} / {len(r["grades"])}'
        daily.append([r["day"],label,_REASONS[r["source_reason"]],_GAPS[r["source_gap"]],
                      counts,r["missing"],*_scores(x)[2:]])
        cells = []
        for method in ("gaussian","aci"):
            for side,_ in _SIDES:
                cells.append(" / ".join(_rate(_coverage(x,side,method,q)) for q in risk.LEVEL))
        intervals.append([r["day"],len(r["grades"]),x["calibrated"] if x else 0,*cells])
    return ('<section><h2>逐日核对</h2><p>常规日最多六格，早收无对应时点。窗口不足时沿用原价格尺度，'
            '预热期无预测。缺结果只计已发出但缺标签的格。表格可横向滚动。</p>'
            +ui.table(["日期","类型","时段尺度","行情","计划 / 发出 / 已核","缺结果",*_SCORE[2:]],daily)
            +'<details><summary>逐日实际覆盖 · 每列依次为 80% / 90%</summary>'
            +ui.table(["日期","高斯格","ACI 格","原高斯","候选高斯","原 ACI","候选 ACI"],intervals)
            +'</details></section>')


def _render(run,months,rows):
    keys = list(months)
    files,lines = {},[]
    for i,key in enumerate(keys):
        month = months[key]
        period,totals = month["rows"],month["metrics"]
        values = [_daily(r) for r in period]
        meeting = totals["grouped"]["meeting"]
        lines.append([ui._link(key),len(period),totals["meetings"],*_scores(meeting)])
        body = _cards(totals,period)+_details(period,values)+_plots(period,values)+_groups(totals)
        files[key+".html"] = ui.page(key+"　预定时点波动率",_INTRO,body,_FOOT,ui.links(keys,i))
    totals = run["totals"]
    body = (_cards(totals,rows)+_concentration(rows,run["inference"])
            +'<section><h2>每月报告 · 预定日口径</h2><p>点击月份查看所有交易日，包括普通日、预热和缺口。'
            '日数仅统计有结果的预定日。</p>'
            +ui.table(["纽约月份","交易日","预定日",*_SCORE],lines)+'</section>'+_groups(totals))
    files["index.html"] = ui.page("预定时点与六分钟波动率",_INTRO,body,_FOOT)
    return files


def publish(output,result_pin,pages,verify=False):
    """Create or byte-check 20 month pages plus the local index in a separate private directory."""
    root,dest = private_dir(Path(output)),private_dir(Path(pages))
    check(type(verify) is bool and root!=dest and root not in dest.parents and dest not in root.parents,
          "SCHEDULE_PAGE_DIRECTORY")
    try:
        run,months,rows = _load(root,result_pin)
        files = _render(run,months,rows)
    except (KeyError,IndexError,TypeError,ArithmeticError,AttributeError) as exc:
        raise ValueError("SCHEDULE_PAGE_SHAPE") from exc
    return ui.seal(dest,files,verify)
