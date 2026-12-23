"""Read and present the independently replayed, anonymous amplitude study."""
from itertools import groupby

from . import amplitude as model, amplitude_replay as replay
from . import phase_reports, replay_reports as ui, replay_terminal, risk_reports
from .core import canonical, check, decode, instant
from .shadow_exchange import private_dir, private_read, timestamp

_NAMES = dict(primary="主方案", old="原预测", zero="同尺度零", weak="弱收缩", strong="强收缩")
_ABOUT = "按每个交易日前已成熟的完整历史调整预测幅度。原预测、零收益和校准方案使用相同风险。两个步长来自同一历史。"
_LIMIT = ("已阅市场中间报价。没有完整同步个股、新闻、成交成本、市场自身独立 β 或真实订单流。"
          "不计真实影子日，不晋级，不交易。没有新 h、g、因子或名单。")


def _same(a,b):
    check(canonical(a)==canonical(b),"AMP_REPORT_MISMATCH")


def read(refs):
    args,summary,state,proof_path,proof_pin = refs
    folder = private_dir(args["output"])
    proof = decode(private_read(proof_path,risk_reports._pin(proof_pin)))
    assets = phase_reports.inventory(folder)
    plan = replay.replay_candidate.read_locked(args["protocol"],args["pin"])
    expected = dict(checked=proof["checked"],plan=args["pin"],summary=risk_reports._pin(summary),
        state=risk_reports._pin(state),inventory=replay._pin(assets),scope="development",verified=True,
        days=replay.phase_scale.METHOD["days"],statistics=24,**replay.LIMITS)
    _same({k:proof[k] for k in expected},expected)
    for k in ("start","run","module_digest"):
        risk_reports._pin(proof[k])
    check(instant(plan["registered_at"])<=instant(proof["checked"])<=instant(timestamp()),
          "AMP_REPORT_TIME")

    def load(name,pin=None):
        key = assets[name]
        check(pin is None or pin==key,"AMP_REPORT_FILE")
        obj = decode(private_read(folder/name,key))
        replay_terminal.limits(obj,replay.LIMITS)
        return obj

    days,pins,_ = replay._catalog(**args)
    head = assets["origin.json"]
    _same(load("origin.json"),dict(plan=args["pin"],rule=model.rule(),inputs=replay._pin(pins),
                                    **replay.LIMITS))
    rows,history = [],[]
    for i,(ip,cp) in enumerate(pins):
        day = days[i]["session_date"]
        row = load(day+".close.json")
        issue = load(day+".issue.json",row["issue"])
        fit = load(day+".fit.json",issue["fit"])
        through = days[i-2]["session_date"] if i>=2 else None
        check(day==row["day"]==issue["day"]==fit["day"] and fit["previous"]==head
              and issue["parent"]==ip and row["parent"]==cp and row["through"]==through
              and replay._pin(issue["forecasts"])==issue["seal"]
              and len(issue["forecasts"])==row["grids"]["all"]["issued"],"AMP_REPORT_LINK")
        _same(fit["model"],{k:row[k] for k in ("through","n","weights","active","version")})
        if i>=2:
            history.append(rows[-2]["full"])
            del history[:-model.METHOD["window"]]
        _same([row["mature"],row["n"],row["active"]],
              [bool(history and history[-1]),sum(history),sum(history)>=model.METHOD["minimum"]])
        head = assets[day+".close.json"]
        rows.append(dict(row,receipt=head))
    doc = load("summary.json",summary)
    final = load("state.json",state)
    replay._terminal(final,rows)
    months = {}
    for month,group in groupby(rows,key=lambda r:r["day"][:7]):
        batch = list(group)
        name = month+".month.json"
        _same(load(name),dict(month=month,head=batch[-1]["receipt"],**replay.LIMITS,
            receipts=[[r["day"],r["receipt"]] for r in batch],results=model.stats(batch)))
        months[month] = assets[name]
    _same(doc,dict(schema=model.METHOD["schema"],plan=args["pin"],head=head,months=months,
                   state=state,results=model.summary(rows),promotions=0,eliminations=0,**replay.LIMITS))
    check(len(assets)==3*len(rows)+len(months)+3 and final["plan"]==args["pin"],"AMP_REPORT_END")
    return doc,rows,proof

def _diff(g,k):
    side = g["side"]
    return side["primary"]["log_score"]-side[k]["log_score"] if g["n"] else None


def _d(x):
    return ui.fmt(x,7,signed=True)


def _cards(t):
    g = t["all"]
    return ui.tiles([("可核日 / 总日数",f'{g["days"]} / {t["days"]}'),
                     ("有效估计 / 权重变化",f'{t["estimates"]} / {t["updates"]}'),
                     ("倍率为零的估计日",t["silent"]),("配对格 / 缺结果",f'{g["n"]:,} / {g["missing"]:,}'),
                     ("减原预测 · nat",_d(_diff(g,"old"))),("减零预测 · nat",_d(_diff(g,"zero")))])


def _stats(t):
    rows = []
    for key,title in (("all","全格"),("six","固定六分钟")):
        g = t[key]
        for k,a in _NAMES.items():
            s = g["side"][k]
            rows.append([title,a,g["days"],g["n"],ui.fmt(s["log_score"],7),ui.fmt(s["mae"],5),
                         ui.pct(s["hits"],s["votes"]),s["votes"],ui.pct(s["h80"],g["n"]),
                         ui.pct(s["h90"],g["n"])])
    return ('<section><h2>相同风险与相同时格的配对结果</h2>'
            '<p>分数按可核日等权。绝对误差按格，单位为基点。实际或预测为零时无方向票。倍率为零仍承担零预测分数。'
            '表内区间为高斯原始值，下表另列自适应覆盖。</p>'+
            ui.table(["步长","预测","天","格","对数分","MAE","命中","方向票","80%","90%"],rows)+
            ui.table(["主方案","已核 ACI 格","实测 80%","实测 90%"],
                [[label,r["n"],ui.pct(r["h80"],r["n"]),ui.pct(r["h90"],r["n"])]
                 for label,r in (("全格",t["all"]["aci"]),("固定六分钟",t["six"]["aci"]))])+'</section>')


def _month(rows,totals):
    days = [r["day"] for r in rows]
    grids = [r["grids"]["all"] for r in rows]
    curves = [
        ui.chart("幅度倍率",days,[(_NAMES[k],[r["weights"][k] if r["active"] else None
                                         for r in rows]) for k in ("primary","weak","strong")]),
        ui.chart("对数分 · 越高越好",days,[(_NAMES[k],[g["side"][k]["log_score"] for g in grids])
                                             for k in ("primary","old","zero")]),
        ui.chart("主方案对照差 · nat",days,[("减"+_NAMES[k],[_diff(g,k) for g in grids])
                                               for k in ("old","zero")],rules=(0.,)),
        ui.chart("方向票占可核格比例",days,[(a,[100*g["side"][k]["votes"]/g["n"] if g["n"] else None
                                  for g in grids]) for a,k in (("主方案","primary"),("原预测","old"))],percent=True)]
    for target in (80,90):
        k = "h"+str(target)
        curves.append(ui.chart("目标覆盖 "+str(target)+"%",days,[
            ("高斯",[100*g["side"]["primary"][k]/g["n"] if g["n"] else None for g in grids]),
            ("自适应",[100*g["aci"][k]/g["aci"]["n"] if g["aci"]["n"] else None for g in grids])],
            percent=True,rules=(target,)))
    values = []
    for r,g in zip(rows,grids):
        status = ("预热" if not r["active"] else "无可核值" if not g["n"] else
                  "部分" if not r["full"] else "完整")
        values.append([r["day"],status,r["through"] or "—",r["n"],(r["version"] or "—")[:10],
                       ui.fmt(r["weights"]["primary"],5) if r["active"] else "—",g["issued"],g["missing"],
                       g["n"],g["side"]["primary"]["votes"],_d(_diff(g,"old")),_d(_diff(g,"zero")),
                       " / ".join("警示" if r["alarm"][k] else "—" for k in ("old","zero"))])
    return (_cards(totals)+'<section class="plots">'+"".join(curves)+'</section>'+_stats(totals)+
            '<section><h2>逐日训练与缺口</h2><p>每晚仅更新已成熟完整日。无可核格的日期留空。警示按原预测和零收益排列。</p>'+
            ui.table(["交易日","核分","估计截止","训练日","版本","倍率","已发","缺结果","已核","方向票",
                      "减原","减零","S39"],values)+'</section>')


def pages(doc,rows):
    groups = {k:list(g) for k,g in groupby(rows,key=lambda r:r["day"][:7])}
    order = list(groups)
    check(order==sorted(doc["months"]) and len(groups)==replay.phase_scale.METHOD["months"],"AMP_MONTHS")
    out,lines = {},[]
    for j,(month,batch) in enumerate(groups.items()):
        t = model.stats(batch)
        out[month+".html"] = ui.page(month+"　预测幅度",_ABOUT,_month(batch,t),_LIMIT,ui.links(order,j))
        lines.append([ui._link(month),t["estimates"],t["updates"],t["silent"],t["all"]["days"],
                      t["all"]["n"],t["all"]["missing"],_d(_diff(t["all"],"old")),_d(_diff(t["all"],"zero"))])
    results = doc["results"]
    tests = []
    for name,row in sorted(results["tests"].items()):
        period,step,new,base = name.split("_")
        title = _NAMES[new]+" − "+_NAMES[base]+(" · 主项" if name==results["primary"] else "")
        tests.append(["全期" if period=="full" else period,"全格" if step=="all" else "固定六分钟",
                      title,row["paired_sessions"],_d(row["mean"]),ui.fmt(row.get("t"),3),
                      ui.fmt(row["nw5"],3),risk_reports._prob(row["q"])])
    body = ""
    for period,label in (("2026","2026 年至 8 月 27 日"),("full","全部已阅开发期")):
        t = results["spans"][period]
        body += '<section><h2>'+label+'</h2></section>'+_cards(t)+_stats(t)
    body += ('<section><h2>日配对与多重校正</h2><p>预先指定 2026 年全格主方案对同风险零预测。'
             '24 项一并登记。标准误为零时无法计算 t 和校正概率，留空。不可把相同预测当作胜出。</p>'+
             ui.table(["期间","间隔","比较","配对日","分差","t","HAC5","BY q"],tests)+'</section>'+
             '<section><h2>逐月训练与误差曲线</h2>'+
             ui.table(["月份","估计日","变化","零倍率","核分日","核分格","缺结果","减原","减零"],lines)+'</section>')
    out["index.html"] = ui.page("六分钟预测幅度校准",_ABOUT,body,_LIMIT)
    return out
