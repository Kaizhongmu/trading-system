"""Offline HIST-20 report from a pinned replay. No market reader or model deployment.

The original price and forecast replay, custody of the registration and its independent
verification belong upstream. Here the sealed daily labels, clocks, queued moments and
issued distributions are checked before any page is written.
"""
from __future__ import annotations

from collections import deque
from datetime import timedelta
from math import fsum
import re

from . import early_archive, flow_archive, late_archive, late_factor, late_reports as view
from . import late_state, replay_clock, replay_reports as ui, risk_bands as risk
from . import schedule_reports, system_replay, trading_clock, transfer_study
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read

_GROUPS = ("低", "中", "高")
_LABELS = {"with":"分组校准", "without":"原价格组合", "matched":"同尺度零", "zero":"原尺度零"}
_GAPS = dict(schedule_reports._GAPS, BASE_WARMUP="底模预热", SCALE_WARMUP="分组预热",
             INTERRUPTED="时序中断")
_ABOUT = ("每两分钟估计随后六分钟的市场中间报价收益。按原组合与基础波动率之比分组，"
          "低于 0.80 为低组，高于 1.25 为高组，其余为中组。只调整波动率 σ，预测均值和方向不变。")
_LIMIT = ("已阅历史研究，缺少当时实收时钟与获准新闻。h 无成熟标签，g 固定为 1。"
          "缺少独立市场 β、真实订单流及成交成本。中间报价不能代表成交或净收益。"
          "没有正式学习提案，不晋级、不交易，正式影子计日为 0。")


def _calendar():
    # Same three segments as calibration_archive.aligned. Only the session dates
    # and early closes are needed here. Do not manufacture an availability clock.
    parts = (flow_archive.dates(), transfer_study.dates()+late_archive.dates()+early_archive.dates(),
             [d.isoformat() for d in trading_clock._OPEN if "2025-01-01" <= d.isoformat() <= risk.METHOD["end"]])
    days = [d for part in parts for d in part]
    short = set(flow_archive.SHORT + transfer_study.SHORT + late_archive.SHORT + early_archive.SHORT)
    short.update(d.isoformat() for d in trading_clock._EARLY if d.isoformat() in days)
    check(list(map(len,parts)) == [754,1258,414] and days == sorted(set(days))
          and days[0] == risk.METHOD["first"] and days[-1] == risk.METHOD["end"]
          and short <= set(days), "RISK_REPORT_DATES")
    return days, short


def _pin(pin):
    check(type(pin) is str and re.fullmatch("[0-9a-f]{64}",pin), "RISK_REPORT_PIN")
    return pin


def _read(root, name, pin):
    return decode(private_read(root/(name+".json"),_pin(pin)))


def _same(a,b,tag):
    check(canonical(a) == canonical(b),tag)


def _count(x):
    return type(x) is int and x >= 0


def _check_slots(row, issued, outcome):
    """The grouping variable itself is verified on the separate price replay."""
    day = row["day"]
    start = instant(replay_clock.et(day,"09:30"))
    groups = [0,0,0]
    check(type(issued) is list and len(issued) == row["issued"] <= len(risk.SLOTS)
          and row["missing"] <= row["issued"], "RISK_ISSUES")
    for k,item in zip(risk.SLOTS,issued):
        t = start + timedelta(seconds=5*k)
        j = item["group"]
        check(type(item["step"]) is int and item["step"] == k
              and instant(item["start"]) == t and instant(item["end"]) == t+timedelta(minutes=6)
              and _count(j) and j < 3, "RISK_GRID")
        groups[j] += 1
        sides, bands = item["sides"], item["bands"]
        mu, old = sides["without"]
        width = old * row["multipliers"][j]
        check(all(len(sides[s]) == 2 and all(map(late_factor.finite,sides[s])) for s in _LABELS)
              and old > 0 and sides["with"] == [mu,width] and sides["matched"] == [0.,width]
              and sides["zero"][0] == 0 and sides["zero"][1] > 0, "RISK_CENTER")
        check((bands["with"] is None) == (bands["without"] is None), "RISK_ACI_PAIR")
        for name in late_factor.BANDS:
            b = bands[name]
            if b is not None:
                check(set(b) == {"80","90"} and all(len(v) == 2 and all(map(late_factor.finite,v))
                      for v in b.values()) and b["90"][0] <= b["80"][0] <= mu <= b["80"][1] <= b["90"][1],
                      "RISK_ACI")
    _same(row["groups"],groups,"RISK_GROUPS")
    n = row["issued"]-row["missing"]
    expected = list(risk.SLOTS[n:row["issued"]])
    _same(outcome["missing"],expected,"RISK_MISSING")
    actual = outcome["actual"]
    check(len(actual) == n and all(a["step"] == k and late_factor.finite(a["y"])
          for k,a in zip(risk.SLOTS,actual)), "RISK_OUTCOMES")
    labels = {str(a["step"]):a["y"] for a in actual}
    feedback = outcome["feedback"]
    pair = feedback["pair"]
    clean = row["regular"] and row["market_gap"] is None
    check((pair is not None) == (clean and row["base_n"] == len(risk.SLOTS)), "RISK_TRAIN_DAY")
    if pair is not None and n:
        errors = [[],[],[]]
        for f,a in zip(issued,actual):
            mu,sigma = f["sides"]["without"]
            errors[f["group"]].append(((a["y"]-mu)/sigma)**2)
        _same(pair,[[v/n for v in groups],[fsum(v)/n for v in errors]],"RISK_MOMENTS")
    marks, _, updates = late_factor._grade(day,issued,labels,set(expected),pair)
    _same([actual,feedback],[marks,updates],"RISK_GRADE")
    _same(row["all"],late_factor.total(marks),"RISK_TOTAL")
    _same(row["six"],late_factor.total(marks[::3]),"RISK_SIX")
    return feedback


def _verify_chain(root,run,rows,days,short):
    head = run["origin"]
    origin = _read(root,"origin",head)
    check(origin["pin"] == _pin(run["pin"]) and origin["empty"] is True and late_state.no_credit(origin)
          and origin["learning"] == risk.idea(), "RISK_ORIGIN")
    history = deque(maxlen=risk.METHOD["lookback"])
    queue, last = {}, None
    for i,r in enumerate(rows):
        d = days[i]
        check(r["day"] == d and r["regular"] is (d not in short) and r["slope"] is None
              and all(_count(r[k]) for k in ("issued","missing","train_days","base_issued","base_n",
                                              "checkpoints","cycles","pending","applied"))
              and type(r["base_refit"]) is type(r["alert"]) is bool
              and r["market_gap"] in schedule_reports._GAPS and r["reason"] in _GAPS,
              "RISK_ROW")
        _same(_read(root,d+".close",r["receipt"]),{k:v for k,v in r.items() if k != "receipt"},"RISK_CLOSE")
        if i >= 2:
            mature = queue.pop(days[i-2])
            history.append(dict(day=days[i-2],pair=mature["pair"]))
        model = risk.fit(history)
        issue = _read(root,d+".issue",r["issue"])
        intake = _read(root,d+".intake",issue["intake"])
        check(issue["day"] == intake["day"] == d and issue["previous"] == intake["previous"] == head
              and issue["cutoff"] == r["cutoff"] and issue["x"] is None
              and issue["orders"] is issue["eligible"] is intake["prior"] is False
              and late_state.no_credit(issue) and late_state.no_credit(intake)
              and intake["events"] == "NO_REVIEWED_NEWS", "RISK_DAY_LINK")
        _same(model,issue["model"],"RISK_MODEL")
        refit = model["active"] and (not last or model["version"] != last["version"])
        changed = bool(refit and last and last["active"] and model["multipliers"] != last["multipliers"])
        check(r["refit"] is refit and r["change"] is changed and r["version"] == model["version"]
              and r["train_days"] == model["n"] and r["matured_pair"] is bool(history and history[-1]["pair"])
              and r["applied"] == (len(mature["labels"]) if i >= 2 else 0), "RISK_UPDATE")
        _same([r["multipliers"],r["exposure"]],[model["multipliers"],model["exposure"]],"RISK_SCALE")
        full = len(risk.SLOTS)
        gap = r["market_gap"]
        reason = risk.reason(dict(session_type="regular" if r["regular"] else "early_close"),
                             dict(complete=gap is None,reason=gap),issue["version"],model)
        check(reason == r["reason"] and (gap == "SHORT_SESSION_EXCLUDED") == (d in short)
              and r["base_n"] <= r["base_issued"] <= full
              and (not r["base_issued"] or (issue["version"] and r["regular"] and gap != "NO_ARCHIVE"))
              and (gap or r["base_n"] == r["base_issued"] == (full if issue["version"] else 0))
              and (0 <= r["base_issued"]-r["base_n"] <= 3)
              and (r["base_issued"] == full or r["base_n"] == max(0,r["base_issued"]-3))
              and r["issued"] == (r["base_issued"] if model["active"] else 0)
              and r["all"]["n"] == (r["base_n"] if model["active"] else 0), "RISK_GAP")
        outcome = _read(root,d+".outcome",r["outcome"])
        review = outcome["review"]
        check(outcome["day"] == d and outcome["issue"] == r["issue"]
              and _count(review["effective_sessions"]) and review["effective_sessions"] == 0
              and review["eligible"] is review["production_changed"] is review["released"] is False
              and late_state.no_credit(review) and review["diagnostic"]["shadow_alert"] is r["alert"]
              and review["learning"]["previous_review_sha256"] == head
              and review["learning"]["rule_key"] == model["rule"]
              and review["learning"]["inspect_learning"] == "NOT_RUN"
              and review["learning"]["formal_proposal"] is review["learning"]["changes_applied"]
              is review["learning"]["part1_receipt"] is False, "RISK_REVIEW")
        queue[d] = _check_slots(r,issue["forecasts"],outcome)
        check(len(queue[d]["labels"]) == r["pending"], "RISK_FEEDBACK")
        head,last = r["receipt"],model
    state = _read(root,"state",run["state"])
    check(state["pin"] == run["pin"] and state["head"] == run["head"] == head
          and state["as_of"] == days[-1] and state["through"] == days[-3]
          and state["requires_verified_history"] is state["base"]["requires_verified_history"] is True
          and state["eligible"] is state["production"] is state["orders"] is state["base"]["eligible"]
          is state["base"]["orders"] is False and all(map(late_state.no_credit,(state,state["base"]))),
          "RISK_STATE")
    _same([state["history"],state["queue"],state["fitted"],run["nightly"],run["labels"]],
          [list(history),queue,last,review,system_replay.cold_status([])],"RISK_END")


def _load(source,pin):
    days, short = _calendar()
    run, months = view._verified(source,_pin(pin),days,risk,"HIST-20",_GAPS)
    check(run["tests"]["primary"] == risk.METHOD["primary"],"RISK_PRIMARY")
    for value in run["months"].values():
        _pin(value)
    rows = [row for m in sorted(months) for row in months[m]["rows"]]
    _verify_chain(source,run,rows,days,short)
    return run,months


def _delta(x):
    return f"{x:+.3e}" if x and abs(x) < .0000005 else view.delta(x)


def _prob(x):
    return f"{x:.3e}" if x and x < .00005 else ui.fmt(x,4)


def _headline(summary):
    data = summary["all"]
    return ui.tiles([("已核交易日",data["days"]),("已核预测格",data["scored"]),
                     ("波动率改动 · 对原组合",_delta(data["contrasts"]["without"])),
                     ("均值贡献 · 对同尺度零",_delta(data["contrasts"]["matched"]))])


def _stats(summary):
    rows = []
    for name,label in _LABELS.items():
        s = summary["all"]["sides"][name]
        rows.append([label,ui.fmt(s["log"],6),ui.fmt(s["mae"],4),ui.fmt(s["rmse"],4),
                     view.pct(s["hit"]),s["votes"],view.pct(s["gaussian80"]),view.pct(s["gaussian90"]),
                     view.pct(s.get("aci80")),view.pct(s.get("aci90")),s.get("intervals","—")])
    six = summary["six"]
    return ('<section><h2>同格对照 · 两分钟步长</h2>'+
            ui.table(["方案","对数分","MAE · bp","RMSE · bp","方向命中","方向分母","高斯 80","高斯 90",
                      "ACI 80","ACI 90","ACI 分母"],rows)+
            '<p>分组校准减原价格组合，只看波动率改动。减同尺度零，衡量相同风险下的均值贡献。'
            '原尺度零沿用原零预测的风险。分差为正代表改善，单位 nat，按已核交易日等权。'
            '误差与高斯覆盖按已核格，方向要求实际和预测都非零，ACI 仅计有结果的区间。无分母显示 —。</p>'
            f'<p>每六分钟固定取样，不重叠。共 {six["days"]} 日、{six["scored"]} 格，'
            f'对原组合 {_delta(six["contrasts"]["without"])}，对同尺度零 {_delta(six["contrasts"]["matched"])}，'
            f'对原尺度零 {_delta(six["contrasts"]["zero"])}。</p></section>')


def _curves(rows,daily):
    dates = [r["day"] for r in rows]

    def lines(keys,field,percent=False):
        return [(_LABELS[k],[v*100 if percent and v is not None else v
                              for v in (a["sides"][k][field] for a in daily)]) for k in keys]

    paths = [(label+"组",[r["multipliers"][i] if r["multipliers"] else None for r in rows])
             for i,label in enumerate(_GROUPS)]
    return ('<section><h2>逐日诊断</h2><div class="plots">'+
            ui.chart("三组波动率倍率 · 1 为原值",dates,paths,rules=[1.])+
            ui.chart("校准减各对照 · nat",dates,
                     [(_LABELS[k],[a["contrasts"][k] for a in daily]) for k in late_factor.CONTRASTS],rules=[0.])+
            ui.chart("对数分 · nat",dates,lines(_LABELS,"log"))+
            ui.chart("平均绝对误差 · bp",dates,lines(("with","matched"),"mae"))+
            ui.chart("ACI 80% 实际覆盖",dates,lines(risk.BANDS,"aci80",True),percent=True,rules=[80.])+
            ui.chart("ACI 90% 实际覆盖",dates,lines(risk.BANDS,"aci90",True),percent=True,rules=[90.])+
            '</div><p>参考线 1 表示沿用原波动率。已拟合但当天缺行情时仍保留开盘前的倍率。'
            '两种价格方案的 MAE 相同，两种零预测的 MAE 也相同，各绘一条。缺结果不连线。</p></section>')


def _details(rows,daily):
    fitting, scores = [], []
    for r,a in zip(rows,daily):
        s = a["sides"]["with"]
        scales = r["multipliers"] or [None]*3
        fitting.append([r["day"],_GAPS[r["reason"]],r["cutoff"] or "—",r["train_days"],
                        (r["version"] or "—")[:12],*[ui.fmt(x,5) for x in scales],
                        " / ".join(map(str,r["groups"])), "是" if r["refit"] else "否",
                        "是" if r["change"] else "否",r["applied"],"复核" if r["alert"] else "—"])
        scores.append([r["day"],r["base_issued"],r["base_n"],r["issued"],a["scored"],r["missing"],ui.fmt(s["log"],6),
                       *[_delta(a["contrasts"][k]) for k in late_factor.CONTRASTS],
                       ui.fmt(s["mae"],4),view.pct(s["hit"]),s["votes"],view.pct(s["gaussian80"]),
                       view.pct(s["gaussian90"]),view.pct(s["aci80"]),view.pct(s["aci90"]),s["intervals"]])
    return ('<section><h2>参数与反馈</h2><p>仅用前两个交易日及以前的成熟结果。回看 60 个交易日，'
            '至少 30 个完整配对日，半衰期 20 日。倍率限制为 0.75 至 1.50。缺档仍占窗口。'
            '重估按拟合版本计，变化只计相邻两次均启用且倍率发生变化。组别数量按发出格计。</p>'+
            ui.table(["交易日","状态","训练上界","配对日","版本","低组","中组","高组","低 / 中 / 高",
                      "重估","变化","纳入反馈格","夜间告警"],fitting)+'</section>'+
            '<section><h2>逐日结果 · 分组校准</h2><p>早收整日排除。中断前发出的预测保留，缺标签不计分。'
            '只有完整日用于学习及更新区间。底模预热与风险分组预热分列。</p>'+
            ui.table(["交易日","底模发出","底模已核","校准发出","已核","缺结果","对数分","对原组合","对同尺度零",
                      "对原尺度零","MAE · bp","方向","分母","高斯 80","高斯 90","ACI 80","ACI 90","区间数"],
                     scores)+'</section>')


def _registry(run):
    tests = run["tests"]
    family = tests["family"]
    primary = tests["reports"][tests["primary"]]
    s = run["all"]
    return ('<section><h2>预先登记的主检验 · 2026 年至 8 月 27 日</h2>'
            '<p>两分钟步长，分组校准与原价格组合比较。此前年度仅作诊断。'
            '相邻六分钟收益存在重叠，按交易日聚类，单侧检验。'
            f'十个年份、两种步长、三种对照共登记 {family["registered"]} 项，'
            f'其中 {family["test_count"]} 项可检验并进入 BY 校正。缺少标准误的项目不填 p 或 q。</p>'+
            ui.table(["配对日","日均分差","t","单侧 p","BY q","统计筛查"],
                     [[primary["paired_sessions"],_delta(primary["mean"]),ui.fmt(primary.get("t"),3),
                       _prob(primary.get("p_raw")),_prob(primary["q"]),_screen(primary)]])+
            '<p>全部月份只作描述，不能逐月选取最佳组别。统计筛查不构成模型批准。</p></section>'
            '<section><h2>学习记录 · 一项登记规则</h2>'
            f'<p>全段 {s["sessions"]} 个交易日，底模重估 {s["base_refits"]} 次，风险重估 {s["refits"]} 次，'
            f'倍率变化 {s["parameter_changes"]} 次。纳入 {s["trained_pairs"]} 个成熟配对日，'
            f'反馈 {s["feedback"]} 格，夜间检查 {s["nightly"]} 次，触发复核 {s["alerts"]} 日。'
            f'三周周期 {s["cycles"]} 次，新闻检查点 {s["checkpoints"]} 个。'
            '夜间只做规则复核，未运行正式学习提案流程。没有同期签件，不补新闻方向，不产生因子晋级或淘汰。</p></section>')


def _screen(t):
    return "不可检验" if t["q"] is None else "通过" if t["screen"] else "未通过"


def pages(run,months):
    order, files = sorted(months), {}
    for i,m in enumerate(order):
        part = months[m]
        rows,s = part["rows"],part["summary"]
        daily = [late_factor.summary([r]) for r in rows]
        intro = f'第 {i+1} / {len(order)} 月 · {s["sessions"]} 个交易日。'+_ABOUT
        files[m+".html"] = ui.page(m+"　风险分组校准",intro,
            _headline(s)+_stats(s)+_curves(rows,daily)+_details(rows,daily),_LIMIT,ui.links(order,i))
    sections = [_headline(run["years"]["2026"]),_registry(run)]
    for y,s in sorted(run["years"].items(),reverse=True):
        checks,links = [],[]
        for grid in ("all","six"):
            for k in late_factor.CONTRASTS:
                t = run["tests"]["reports"][y+"_"+grid+"_"+k]
                checks.append(["两分钟" if grid=="all" else "六分钟",_LABELS[k],t["paired_sessions"],
                               _delta(t["mean"]),ui.fmt(t.get("t"),3),_prob(t.get("p_raw")),_prob(t["q"]),_screen(t)])
        for m in (m for m in order if m.startswith(y+"-")):
            v = months[m]["summary"]
            a = v["all"]
            links.append([ui._link(m),v["sessions"],v["refits"],v["parameter_changes"],v["issued"],
                          a["scored"],v["missing"],*[_delta(a["contrasts"][k]) for k in late_factor.CONTRASTS],
                          v["alerts"]])
        label = "主检验所在期间" if y == "2026" else "历史诊断"
        sections.append(f'<section><h2>{y}　{label} · {s["all"]["days"]} 个已核日</h2>'+
            ui.table(["步长","对照","配对日","分差","t","单侧 p","BY q","统计筛查"],checks)+'</section>'+
            _stats(s)+'<section><h2>逐月记录</h2>'+
            ui.table(["月份","交易日","重估","变化","发出","已核","缺结果","对原组合","对同尺度零",
                      "对原尺度零","告警日"],links)+'</section>')
    files["index.html"] = ui.page("六分钟风险分组 · 2026 年主检验",_ABOUT,"".join(sections),_LIMIT)
    return files


def render(*,source,summary_pin,output,verify=False):
    """Seal HTML pages in a separate private directory, or verify the original bytes read-only."""
    root,dest = private_dir(source),private_dir(output)
    check(type(verify) is bool and root != dest and root not in dest.parents and dest not in root.parents,
          "RISK_REPORT_PATH")
    try:
        files = pages(*_load(root,summary_pin))
    except (KeyError,TypeError,IndexError,ArithmeticError,AttributeError) as exc:
        raise ValueError("RISK_REPORT_FORMAT") from exc
    return ui.seal(dest,files,verify)
