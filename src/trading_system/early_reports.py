"""HIST-12 local pages. The upstream verifier owns the calendar and full replay.

Only sealed summaries, forecasts, reviews and the final checkpoint are read.
No original prices, statement text, external resources or live desk state.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from math import isclose, isfinite
from pathlib import Path

from . import replay_reports as ui, scale_reports as scale_ui, schedule_reports as event_ui
from . import scheduled_risk as risk, slot_scale as scale
from .core import ET, check, instant
from .shadow_exchange import private_dir

_MONTHS = [f"{year}-{m:02}" for year in (2023,2024) for m in range(1,13)]
_ROLES = {"2023":"warmup","2024":"stress"}
_STAGE = {"warmup":"预热与走步反馈","stress":"后续压力复算"}
_ABOUT = ("仅研究市场中间报价，每两分钟估计随后六分钟的对数收益。2023 年预热并按日走步反馈，"
          "2024 年接续原有状态做压力复算。采用较晚时期得到的研究假设，结果仅限历史压力测试。")
_LIMITS = ("Agent 1、2、3 缺少可核的同期历史新闻，不作方向判断。h 与 g 未估计，市场自身无独立市场 β 对照。"
           "仅使用预定时点，不使用事后发布内容。无实际晋级、交易或真实影子计日。")
_TICKS = {12*(m-lead):(kind,lead) for m,kind in ((270,"statement"),(300,"conference")) for lead in (4,2,0)}


def _count(x):
    return type(x) is int and x >= 0


def _number(x):
    return type(x) in (int,float) and isfinite(x)


def _daily(stats,n):
    if n == 0:
        check(stats is None,"EARLY_EMPTY")
        return
    calibrated = stats["calibrated"]
    check(_count(stats["n"]) and stats["n"]==n and _count(calibrated) and calibrated<=n,
          "EARLY_SCORED")
    sides = stats["sides"]
    for name in scale.SIDES:
        s = sides[name]
        check(all(_number(s[k]) for k in ("abs_sum","squared_sum","log_score"))
              and s["abs_sum"]>=0 and s["squared_sum"]>=0
              and s["abs_sum"]**2 <= n*s["squared_sum"]*(1+1e-10)
              and all(_count(s[k]) for k in ("votes","hits","gaussian_80","gaussian_90"))
              and s["hits"]<=s["votes"]<=n and s["gaussian_80"]<=s["gaussian_90"]<=n,"EARLY_SIDES")
        if name!="model":
            diff = stats["delta"][name]
            check(_number(diff) and isclose(diff,sides["model"]["log_score"]-s["log_score"],abs_tol=1e-10),
                  "EARLY_DIFFERENCE")
    for a,b in (("model","old"),("zero","matched_zero")):
        for key in ("abs_sum","squared_sum","votes","hits"):
            check(sides[a][key]==sides[b][key],"EARLY_MEANS")
    for name in scale.BANDS:
        low,high = (stats["intervals"][name][q] for q in risk.LEVEL)
        check(all(_count(x["hits"]) and _number(x["width_sum"]) for x in (low,high))
              and low["hits"]<=high["hits"]<=calibrated and 0<=low["width_sum"]<=high["width_sum"]
              and (calibrated or high["width_sum"]==0),"EARLY_BANDS")


def _band(values):
    if values is None:
        return False
    check(type(values) is dict and set(values)==set(risk.LEVEL)
          and all(type(v) is list and len(v)==2 and all(_number(x) for x in v)
                  for v in values.values()),"EARLY_INTERVAL")
    lo,hi = values["80"]
    check(values["90"][0]<=lo<=hi<=values["90"][1],"EARLY_INTERVAL_ORDER")
    return True


def _scheduled(row,issued,selected):
    expected = [r for r in issued if r["step"] in _TICKS]
    check(type(selected) is list and len(expected)==len(selected)==row["risk_issued"]
          and len(row["grades"])<=len(selected),"EARLY_CLOCK_COUNT")
    for base,tick in zip(expected,selected):
        step = base["step"]
        kind,lead = _TICKS[step]
        mu,sigma = base["model"]
        event_ui._same([tick[k] for k in ("step","slot_end","horizon_end","route","kind","lead","mu","sigma")],
                       [step,base["slot_end"],base["horizon_end"],base["route"],kind,lead,mu,
                        dict(control=sigma,candidate=sigma*risk.POLICY["multiplier"] if row["meeting"] else sigma)])
        event_ui._same(tick["bands"]["control"],base["bands"]["scaled_at_issue"])
        check(_band(tick["bands"]["control"])==_band(tick["bands"]["candidate"]),"EARLY_INTERVAL_CLOCK")
    labels = []
    for grade in row["grades"]:
        side = grade["sides"]["control"]
        check(_number(grade["actual"]),"EARLY_ACTUAL")
        labels.append(dict(step=grade["step"],actual=grade["actual"],sides={"model":{"log_score":side["score"]}},
                           hit={"scaled_at_issue":side["hits"]}))
    grades,feedback = risk.close(selected,labels,row["meeting"],row["clean"])
    event_ui._same(row["grades"],grades)
    check(len(feedback)==row["risk_feedback"] and len(selected)-len(grades)<=row["missing"]
          and len(grades)<=row["issued"]-row["missing"],"EARLY_FEEDBACK")


def _audit(root,row,rows,previous):
    day = row["day"]
    prior = rows[-2] if len(rows)>=2 else None
    check(row["role"]==_ROLES[day[:4]] and row["previous"]==previous
          and row["version"]==row["model"] and row["eligible"] is False
          and all(type(row[k]) is bool for k in ("refit","meeting","clean","active"))
          and row["active"]==(row["scale_version"] is not None)
          and all(_count(row[k]) for k in ("issued","missing","paired","cycles","news_checks","updates",
                                           "risk_issued","risk_feedback","risk_applied","day_credit"))
          and row["day_credit"]==0 and row["risk_applied"]==(prior["risk_feedback"] if prior else 0)
          and row["through"]==(prior["day"] if prior else None),"EARLY_CHAIN")
    for k in ("version","scale_version"):
        if row[k] is not None:
            event_ui._pin(row[k])
    if row["version"]:
        check(prior and row["model_through"] in {r["day"] for r in rows[:-1]},"EARLY_CUTOFF")
    else:
        check(not row["refit"] and not row["issued"],"EARLY_NO_VERSION")
    review = event_ui._read(root/(day+".review.json"),row["receipt"])
    event_ui._same(review["summary"],{k:v for k,v in row.items() if k!="receipt"})
    ticket = event_ui._read(root/(day+".forecast.json"),row["forecast"])
    issued = ticket["issued"]
    n = row["issued"]-row["missing"]
    check(ticket["day"]==day and ticket["previous"]==previous and type(issued) is list
          and row["paired"]<=n<=row["issued"]==len(issued)<=177
          and row["updates"]==(n if row["clean"] else 0),"EARLY_COUNTS")
    freq = Counter(v["route"] for v in issued)
    check(set(freq)<={"PAIRED","WITHOUT_ONLY"} and row["paired"]<=freq["PAIRED"]
          and n-row["paired"]<=freq["WITHOUT_ONLY"],"EARLY_ROUTES")
    event_ui._same(row["routes"],dict(freq))
    opening = datetime.combine(date.fromisoformat(day),time(9,30),ET)
    last = ready = 0
    for r in issued:
        step = r["step"]
        check(_count(step) and step>last and 384<=step<=4608 and step%24==0
              and instant(r["slot_end"])==opening+timedelta(seconds=5*step)
              and instant(r["horizon_end"])==instant(r["slot_end"])+timedelta(minutes=6),"EARLY_SLOT")
        last = step
        absolute = _band(r["bands"]["absolute"])
        check(absolute==_band(r["bands"]["scaled_at_issue"]),"EARLY_INTERVAL_READY")
        ready += absolute
        check(all(len(r[k])==2 and all(_number(v) for v in r[k]) and r[k][1]>0 for k in scale.SIDES)
              and r["model"][0]==r["old"][0] and r["matched_zero"][1]==r["model"][1]
              and r["zero"][0]==r["matched_zero"][0]==0,"EARLY_DISTRIBUTIONS")
    _daily(row["daily"],n)
    if n:
        check(ready-row["missing"]<=row["daily"]["calibrated"]<=ready,"EARLY_INTERVAL_COUNT")
    if n and not row["active"]:
        check(row["daily"]["delta"]["old"]==0,"EARLY_FALLBACK")
    _scheduled(row,issued,ticket["risk"])


def _groups(rows):
    return {k:risk.aggregate(rows,k) for k in risk.GROUPS}


def _load(root,pin):
    top = event_ui._read(root/"summary.json",pin)
    check(top["schema"]=="HIST-12" and sorted(top["months"])==_MONTHS
          and all(top[k] is False for k in ("eligible","point_in_time","independent_test","orders")),
          "EARLY_SCOPE")
    event_ui._same([top["day_credit"],top["promotions"]],[0,0])
    head = event_ui._pin(top["origin"])
    months,rows = {},[]
    for key in _MONTHS:
        month = event_ui._read(root/(key+".month.json"),top["months"][key])
        segment = month["rows"]
        check(month["month"]==key and type(segment) is list and segment,"EARLY_MONTH")
        for row in segment:
            day = row["day"]
            stamp = date.fromisoformat(day)
            check(stamp.isoformat()==day and stamp.weekday()<5 and day[:7]==key
                  and (not rows or rows[-1]["day"]<day),"EARLY_DATE")
            _audit(root,row,rows,head)
            head = row["receipt"]
            rows.append(row)
        check(head==month["head"],"EARLY_MONTH_HEAD")
        event_ui._same(month["scale"],scale.summary(segment))
        event_ui._same(month["risk"],_groups(segment))
        months[key] = month
    final = event_ui._read(root/"final.json",top["state"])
    check(top["head"]==head==final["head"] and final["as_of"]==rows[-1]["day"]
          and final["eligible"] is False,"EARLY_END")
    event_ui._same(final["day_credit"],0)
    return months


def _progress(rows):
    def total(k):
        return sum(r[k] for r in rows)
    return ui.tiles([("交易日 / 行情有缺口",f'{len(rows)} / {sum(not r["clean"] for r in rows)}'),
                     ("价格预测已核 / 发出",f'{total("issued")-total("missing"):,} / {total("issued"):,}'),
                     ("挂量已核配对格",f'{total("paired"):,}'),
                     ("拟合含初次 / 版本数",f'{total("refit")} / {len({r["version"] for r in rows if r["version"]})}') ])


def _event(rows,groups):
    meeting = groups["meeting"]
    issued = sum(r["risk_issued"] for r in rows if r["meeting"])
    count = sum(r["meeting"] for r in rows)
    delta = event_ui._delta(meeting["delta"] if meeting else None)
    usable = meeting["days"] if meeting else 0
    table = ui.table(["范围",*event_ui._SCORE],[[label,*event_ui._scores(groups[k])]
                                           for k,label in event_ui._GROUPS[:4]])
    return (f'<section><h2>计划时点 · 预定日分差 {delta}</h2>'
            f'<p>预定日 {count} 天，发出 {issued} 格。其中可核 {usable} 天。仅按纽约时间预先安排的 14:00、14:30 调整波动率至原值的 1.5 倍。'
            '严格提前分别取前 4 分钟和前 2 分钟，整点不算提前。普通日取相同时点，作为单独对照。</p>'
            +table+'<p>Δ 原尺度只比较波动率，Δ 同尺度零只比较收益均值。正差表示对数分提高。'
            '同一日的重叠时间格不能当作多个独立日。无分母或未计算处为破折号。</p></section>')


def _details(rows):
    lines = []
    for r in rows:
        event = event_ui._daily(r)
        gap = event_ui._GAPS.get(r["source_gap"],"其他缺口") if r["source_gap"] else ("完整" if r["clean"] else "不完整")
        reason = event_ui._REASONS.get(r["reason"],"未标明")
        lines.append([r["day"],gap,reason,(r["version"] or "—")[:10],(r["scale_version"] or "—")[:10],
                      "是" if r["refit"] else "否",r["issued"],r["missing"],r["paired"],r["updates"],
                      r["cycles"],r["news_checks"],"预定" if r["meeting"] else "普通",
                      f'{len(r["grades"])} / {r["risk_issued"]}',event_ui._delta(event["delta"] if event else None),
                      f'{r["risk_feedback"]} / {r["risk_applied"]}',*_daily_cells(r)])
    return ('<section><h2>逐日进度</h2><p>预测数含只有价格对照的格，配对数只算挂量与价格模型均有结果的格。'
            '反馈来自完整日，隔一个交易日纳入。检查数只记录按期核对次数。向右滚动查看每日分差、误差与覆盖。</p>'
            +ui.table(["日期","行情","尺度","价格版本","尺度版本","拟合","预测","缺结果","配对","反馈","周期",
                       "新闻检查","时点","时点已核 / 发出","时点分差","时点反馈生成 / 纳入",*scale_ui._HEAD[1:]],lines)+'</section>')


def _daily_cells(row):
    return scale_ui._cells(scale.metrics([row]))[1:]


def _render(months):
    files,annual = {},[]
    for year,role in _ROLES.items():
        subset = {m:v for m,v in months.items() if m.startswith(year)}
        rows = [r for v in subset.values() for r in v["rows"]]
        listing = []
        for m,v in subset.items():
            i = _MONTHS.index(m)
            segment,stats,event = v["rows"],v["scale"],v["risk"]
            body = (_progress(segment)+scale_ui._overview(stats)+scale_ui._plots(segment)
                    +_event(segment,event)+(scale_ui._bands(stats) if stats["all"] else
                      '<section>当月无可核结果，覆盖与误差均无分母。</section>')+_details(segment))
            title = f'{m}　{_STAGE[role]} · 第 {i+1} / 24 月'
            files[m+".html"] = ui.page(title,_ABOUT,body,_LIMITS,ui.links(_MONTHS,i))
            x = event["meeting"]
            listing.append([ui._link(m),len(segment),sum(r["paired"] for r in segment),
                            event_ui._delta(x["delta"] if x else None),*scale_ui._cells(stats["all"])])
        annual.append(f'<section><h2>{year}　{_STAGE[role]}</h2><p>选月份查看当月曲线和逐日明细。'
                      '价格预测与计划时点分别统计，时点分差仅列有结果的预定日。</p>'
                      +ui.table(["月份","日数","挂量配对格","时点分差",*scale_ui._HEAD],listing)
                      +'</section>'+_progress(rows)+_event(rows,_groups(rows)))
    files["index.html"] = ui.page("六分钟回放 · 24 个月",_ABOUT,''.join(annual),_LIMITS)
    return files


def render(*,source,summary_pin,output,verify=False):
    """Create or byte-check a separate owner-only directory of 24 HTML pages and an index."""
    root,pages = private_dir(Path(source)),private_dir(Path(output))
    check(type(verify) is bool and root!=pages and root not in pages.parents and pages not in root.parents,
          "EARLY_OUTPUT")
    try:
        files = _render(_load(root,summary_pin))
    except (AttributeError,KeyError,IndexError,TypeError,ArithmeticError) as exc:
        raise ValueError("EARLY_PAGE_SHAPE") from exc
    return ui.seal(pages,files,verify)
