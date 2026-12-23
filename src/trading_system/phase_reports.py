"""Offline read of an independently replayed phase study and its immutable file inventory."""
from itertools import groupby

from . import phase_metrics as metrics, phase_replay as replay, phase_scale as model
from . import replay_candidate, replay_reports as ui, replay_terminal, risk_reports as risk
from .core import canonical,check,decode,digest,instant
from .shadow_exchange import private_dir,private_read,timestamp

_TITLES = dict(primary="主方案",base="原尺度",zero="同尺度零",time="仅时段",
               level="仅波动等级",fast="较弱收缩",slow="较强收缩",**{"global":"整体修正"})


def inventory(source):
    """The trusted replay witness must commit to every file, not just the last state."""
    root = private_dir(source)
    return {p.name:digest(private_read(p)) for p in sorted(root.iterdir())}


def _pin(raw):
    return digest(canonical(raw))


def _equal(a,b):
    check(canonical(a)==canonical(b),"PHASE_REPORT_MISMATCH")


def _verify_proof(proof,plan,summary,state,clock,origin,doc,assets):
    expected = dict(schema="HIST-27/checked",checked=proof["checked"],plan=plan,summary=summary,
                    state=state,clock=clock,origin=origin,files=3*model.METHOD["days"]+model.METHOD["months"]+3,
                    inventory=_pin(assets),verified=True,days=model.METHOD["days"],last=model.METHOD["end"],
                    ordered=model.METHOD["days"],events=8*model.METHOD["days"],start=risk._pin(proof["start"]),
                    run=risk._pin(proof["run"]),modules=risk._pin(proof["modules"]),**replay.LIMITS)
    _equal(proof,expected)
    check(instant(doc["registered_at"])<=instant(proof["checked"])<=instant(timestamp()) and
          len(assets)==proof["files"],"PHASE_REPORT_PROOF")


def read(refs):
    """Check the full independent replay commitment, then sealed days and the terminal handoff."""
    args,sp,st,path,pin = refs
    folder = private_dir(args["output"])
    proof = decode(private_read(path,risk._pin(pin)))
    market,index,_,_,origin,_,_ = replay._context(**args)
    plan = replay_candidate.read_locked(args["plan"],args["pin"])
    assets = inventory(folder)
    _verify_proof(proof,args["pin"],risk._pin(sp),risk._pin(st),args["clock_pin"],
                  origin,plan,assets)
    def load(name,expected=None):
        key = assets[name]
        check(expected is None or key==expected,"PHASE_REPORT_ITEM")
        obj = decode(private_read(folder/name,key))
        replay_terminal.limits(obj,replay.LIMITS)
        return obj
    summary = load("summary.json",sp)
    seed = load("origin.json",summary["seed"])
    _equal(seed,dict(pin=args["pin"],clock=args["clock_pin"],parent=origin,rule=model.rule(),**replay.LIMITS))
    state = load("state.json",st)
    rows = []
    head = summary["seed"]
    for i,(day,ip,cp) in enumerate(index):
        name = day+".close.json"
        close = load(name)
        item = load(day+".issue.json",close["issue"])
        fit = load(day+".model.json",item["fit"])
        cap = index[i-2][0] if i>=2 else None
        check(fit["previous"]==head and fit["cap"]==close["cap"]==cap
              and item["day"]==fit["day"]==close["day"]==day
              and item["price"]==ip and close["price"]==cp
              and fit["model"]["version"]==close["version"]
              and fit["model"]["active"] is close["active"]
              and _pin(item["points"])==item["seal"]
              and len(item["points"])==close["grids"]["all"]["issued"],"PHASE_REPORT_CHAIN")
        head = assets[name]
        rows.append(dict(close,receipt=head))
    check(summary["head"]==head and summary["state"]==st and summary["pin"]==state["pin"]==args["pin"]
          and summary["schema"]==model.METHOD["schema"]
          and summary["tests"]["primary"]==model.METHOD["primary"],"PHASE_REPORT_HEAD")
    _equal([summary["promotions"],summary["eliminations"]],[0,0])
    replay._terminal(state,rows)
    replay._window(len(rows)-1,market,state["history"])
    for stamp,part in groupby(rows,key=lambda r:r["day"][:7]):
        group = list(part)
        recap = load(stamp+".month.json",summary["months"][stamp])
        _equal(recap,dict(month=stamp,head=group[-1]["receipt"],days=[[r["day"],r["receipt"]] for r in group],
                           results=metrics.summary(group),**replay.LIMITS))
    _equal(summary["results"],metrics.summary(rows))
    _equal(summary["tests"],metrics.inference(rows))
    return summary,rows,proof

_ABOUT = ("按实际交易日核验六分钟市场中间报价。只调整原预测的波动尺度。主方案与原预测的方向、"
          "绝对误差和可比较时格保持一致。对数分差为正表示改善，不能推算交易收益。")
_LIMIT = ("已阅历史。没有历史实收、独立市场 β、个股同步行情、交易成本、真 OFI 或完整新闻。"
          "h 不新估，g 不变。未晋级或淘汰，未发订单，真实计日为 0。")


def _gap(grid,a="primary",b="base"):
    s = grid["side"]
    return None if not grid["n"] else s[a]["log_score"]-s[b]["log_score"]


def _d(v):
    return ui.fmt(v,6,signed=True)


def _percent(x):
    return 100*x if x is not None else None


def _stats(grids):
    data = []
    for key,scope in (("all","两分钟"),("six","固定六分钟")):
        g = grids[key]
        for name in metrics.ARM:
            s = g["side"][name]
            data.append([scope,_TITLES[name],g["n"],ui.fmt(s["log_score"],7),
                         ui.fmt(s["mae"],4),ui.fmt(s["rmse"],4),
                         ui.pct(s["hits"],s["votes"]),s["votes"],
                         *[ui.pct(s["h"+q],g["n"]) for q in ("80","90")],
                         *[ui.fmt(s[k]) for k in ("w80","w90","score80","score90")]])
        aci = g["aci"]
        data.append([scope,"主方案 ACI",aci["n"],*(["—"]*5),
                     *[ui.pct(aci["h"+q],aci["n"]) for q in ("80","90")],
                     *[ui.fmt(aci[k]) for k in ("w80","w90","score80","score90")]])
    return ('<section><h2>同格分布与误差</h2><p>对数分先按日均分，再对可核交易日等权。'
            '其余指标按格。方向仅分母内预测与实际都非零时计算。区间分越低越好，误差和宽度以基点计。</p>'+
            ui.table(["步长","方案","已核格","日均对数分","MAE","RMSE","方向命中","方向票",
                      "覆盖 80","覆盖 90","宽 80","宽 90","区间分 80","区间分 90"],data)+'</section>')


def _cards(rows,totals):
    g = totals["all"]
    return ui.tiles([("交易日 / 核分日",f'{len(rows)} / {g["days"]}'),
                     ("有效拟合 / 版本变化",f'{sum(r["active"] for r in rows)} / {sum(r["changed"] for r in rows)}'),
                     ("已核 / 已发",f'{g["n"]:,} / {g["issued"]:,}'),
                     ("主减原 · nat",_d(_gap(g))),("主减同尺度零",_d(_gap(g,b="zero"))),
                     ("非重叠主减原",_d(_gap(totals["six"])))])


def _period(rows,totals):
    days = [r["day"] for r in rows]
    grids = [r["grids"]["all"] for r in rows]
    charts = [
        ui.chart("对数分 · 越高越好",days,[(_TITLES[k],[g["side"][k]["log_score"] for g in grids])
                                           for k in ("primary","base","zero")]),
        ui.chart("主方案日均分差 · nat",days,[("减"+_TITLES[k],[_gap(g,b=k) for g in grids])
                                           for k in ("base","zero")],rules=(0.,))]
    for key in ("80","90"):
        series = [(_TITLES[k],[_percent(g["side"][k]["coverage"+key]) for g in grids])
                  for k in ("primary","base")]
        series.append(("自适应",[_percent(g["aci"]["coverage"+key]) for g in grids]))
        charts.append(ui.chart("目标 "+key+"% · 核分格实际覆盖",days,series,percent=True,rules=(int(key),)))
    data = []
    for r,g in zip(rows,grids):
        status = "完整" if r["full"] else ("部分" if g["n"] else "上游缺口或预热")
        data.append([r["day"],status,r["cap"] or "—",r["n"],(r["version"] or "—")[:10],
                     g["issued"],g["missing"],g["n"],ui.fmt(g["side"]["primary"]["log_score"],6),
                     _d(_gap(g)),_d(_gap(g,b="zero")),_d(_gap(r["grids"]["six"])),
                     " / ".join("警示" if r["alarms"][k] else "—" for k in ("base","zero"))])
    return (_cards(rows,totals)+'<section class="plots">'+"".join(charts)+'</section>'+
            '<section><h2>逐日参数与缺口</h2><p>拟合样本为完整并已成熟且当时有同格参照的天数。'
            '部分日仅核可用格。警示按主减原、主减同尺度零排序。每月承接历史，缺值不连线。</p>'+
            ui.table(["交易日","父预测","训练截止","样本日","参数版本","已发","缺标签","已核",
                      "主对数分","减原","减零","非重叠减原","S39"],data)+'</section>'+_stats(totals))


def _checks(tests):
    rows = []
    for k,t in sorted(tests["tests"].items()):
        period,grid,l,r = k.split("_")
        rows.append(["2026 子段" if period=="2026" else "全期","两分钟" if grid=="all" else "固定六分钟",
                     _TITLES[l]+" − "+_TITLES[r]+(" · 主项" if k==tests["primary"] else ""),
                     t["paired_sessions"],_d(t["mean"]),ui.fmt(t.get("t"),3),ui.fmt(t["nw5"],3),
                     risk._prob(t.get("p_raw")),risk._prob(t["q"])])
    return ('<section><h2>配对检验</h2><p>两组日期互有重叠。28 项作为同一家族做 BY 校正。'
            '同时报告保留缺口的五阶 HAC。不可检验的统计量留空，统计结果不授予使用资格。</p>'+
            ui.table(["期间","步长","比较","配对日","分差","t","HAC t","单侧 p","BY q"],rows)+'</section>')


def pages(doc,rows):
    part = {m:list(items) for m,items in groupby(rows,key=lambda r:r["day"][:7])}
    order = list(part)
    check(order==sorted(doc["months"]) and len(order)==model.METHOD["months"],"PHASE_REPORT_MONTHS")
    files,lines = {},[]
    for i,(m,batch) in enumerate(part.items()):
        totals = metrics.summary(batch)
        g = totals["all"]
        files[m+".html"] = ui.page(m+"　市场分时风险",_ABOUT,_period(batch,totals),_LIMIT,ui.links(order,i))
        lines.append([ui._link(m),len(batch),sum(r["active"] for r in batch),
                      sum(r["table_update"] for r in batch),g["days"],g["issued"],g["missing"],g["n"],
                      _d(_gap(g)),_d(_gap(g,b="zero")),_d(_gap(totals["six"])),
                      sum(r["alarms"]["base"] for r in batch),sum(r["alarms"]["zero"] for r in batch)])
    focus = [r for r in rows if r["day"].startswith("2026-")]
    active = metrics.summary(focus)
    body = ('<section><h2>主检验 · 2026 年 1 月至 8 月 27 日</h2>'
            '<p>预测从美东 10:02 到 15:54。时段按 11:00 和 15:00 分段，比较当时风险与前期同格水平。'
            '用隔开一日的已成熟残差校正波动。对照使用原风险，均值保持不变。'
            '分开检查同风险零均值，避免把区间变动解读为方向变好。</p></section>'+
            _cards(focus,active)+_stats(active)+'<section><h2>全开发期 · 2017 年起</h2></section>'+
            _cards(rows,doc["results"])+_stats(doc["results"])+_checks(doc["tests"])+
            '<section><h2>按月查看训练、版本与误差</h2>'+
            ui.table(["月份","日数","启用","调表","核分日","发出","缺标签","已核","主减原","主减零",
                      "非重叠减原","警示原","警示零"],lines)+'</section>')
    files["index.html"] = ui.page("六分钟风险 · 时段与波动等级",_ABOUT,body,_LIMIT)
    return files


def render(refs,output,*,verify=False):
    root = private_dir(output)
    base = private_dir(refs[0]["output"])
    check(root!=base and base not in root.parents and root not in base.parents and type(verify) is bool
          and (verify or not any(root.iterdir())),"PHASE_REPORT_PATH")
    doc,rows,_ = read(refs)
    return ui.seal(root,pages(doc,rows),verify)
