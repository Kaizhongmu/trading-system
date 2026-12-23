"""HIST-17 anonymous local reports after the caller has restored the sealed run.

Only the pinned summary and monthly packets are opened. Each embedded close
receipt is rehashed here. Verification of original issues, labels and feedback
state belongs to daily_tuning.restore, not this rendering pass.
"""
from datetime import date
from math import isfinite
from re import fullmatch

from . import daily_tuning as trial, replay_reports as ui, trading_clock
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read, timestamp

_MONTHS = tuple(f"{2025+i//12}-{i%12+1:02}" for i in range(20))
_STAGES = {"2025":"预热与开发", "2026":"已阅开发后段"}
_ARMS = (("base","原方案"),("joint","组合"),("scale","仅调波动"),("mean","仅调均值"),
         ("zero","原尺度零"),("beta","原尺度 β"),("matched","同尺度零"),("matched_beta","同尺度 β"),
         ("fixed","固定斜率 0.25"),("short","40 日窗"),("long","120 日窗"))
_CONTROLS = _ARMS[4:8]
_INTRO = ("个股日频原价研究，组合相对原方案为主比较。每个交易日先固定预测，再用收盘结果核分。"
          "仅纳入截至前两个交易日的结果，跨年沿用已有状态，分年报告。两段均已查看，不作独立验证。")
_LIMITS = ("仅供历史研究。没有真实前瞻收件与成交验证，不能据此交易。事件响应 h、正式先验和因子晋级均不适用。"
           "未更改生产模型，不发订单，不计真实影子日。破折号表示无分母或不适用。")


def _pin(value):
    check(type(value) is str and fullmatch("[0-9a-f]{64}",value),"DAILY_REPORT_PIN")
    return value


def _read(path,pin):
    return decode(private_read(path,_pin(pin)))


def _equal(a,b):
    check(canonical(a)==canonical(b),"DAILY_REPORT_DRIFT")


def _number(x):
    return type(x) in (int,float) and isfinite(x)


def _count(x):
    return type(x) is int and x>=0


def _metrics(r):
    n, sides, bands = r["n"],r["side"],r["bands"]
    check(set(sides)==set(trial.ARMS) and set(bands)=={*trial.TRACKED,"native"},"DAILY_REPORT_ARMS")
    for s in sides.values():
        check(set(s)=={"log_sum","abs_sum","square_sum","hits","votes"}
              and all(_number(s[k]) for k in ("log_sum","abs_sum","square_sum"))
              and _count(s["hits"]) and _count(s["votes"]) and s["hits"]<=s["votes"]<=n
              and 0<=s["abs_sum"] and 0<=s["square_sum"]
              and s["abs_sum"]**2<=n*s["square_sum"]*(1+1e-12)
              and (n or not any(s.values())),"DAILY_REPORT_SCORE")
    for a,b in (("base","scale"),("mean","joint"),("zero","matched"),("beta","matched_beta")):
        check(all(sides[a][k]==sides[b][k] for k in ("abs_sum","square_sum","votes","hits")),
              "DAILY_REPORT_MEAN")
    check(sides["zero"]["votes"]==0 and all(
        (sides[k]["hits"],sides[k]["votes"])==(sides["base"]["hits"],sides["base"]["votes"])
        for k in ("joint","fixed","short","long")),"DAILY_REPORT_DIRECTION")
    if not r["trained"]:
        for k in ("scale","mean","joint","fixed","short","long"):
            _equal(sides[k],sides["base"])
    for b in bands.values():
        check(set(b)=={"n","h80","h90","w80","w90"} and all(_count(b[k]) for k in ("n","h80","h90"))
              and b["h80"]<=b["h90"]<=b["n"]<=n and _number(b["w80"]) and _number(b["w90"])
              and 0<=b["w80"]<=b["w90"] and (b["n"] or not b["w90"]),"DAILY_REPORT_BAND")
    check(bands["base"]["n"]==bands["joint"]["n"],"DAILY_REPORT_PAIRED")


def _audit(r,i,dates,members):
    check(set(r)=={"day","n","side","bands","issue","original","trained","through","params",
                   "version","feedback","eligible","day_credit","receipt"},"DAILY_REPORT_FIELDS")
    check(digest(canonical({k:v for k,v in r.items() if k!="receipt"}))==r["receipt"],"DAILY_REPORT_CLOSE")
    for k in ("issue","original","feedback"):
        _pin(r[k])
    check(r["eligible"] is False and _count(r["day_credit"]) and r["day_credit"]==0
          and type(r["trained"]) is bool and _count(r["n"]) and r["n"]==(0 if i<23 else 4)
          and r["through"]==(dates[i-2] if i>=2 else None),"DAILY_REPORT_SCOPE")
    _metrics(r)
    p = r["params"]
    if not r["n"]:
        check(r["version"] is p is None and not r["trained"],"DAILY_REPORT_WARMUP")
        return
    _pin(r["version"])
    width = trial.DAILY_METHOD["window"]
    usable = min(width,max(0,i-24))  # 23 pre-model days; previous session is embargoed.
    check(set(p)=={"n","width","slope","weights","active"} and p["width"]==width
          and _count(p["n"]) and p["n"]==usable and p["active"] is r["trained"]
          and r["trained"]==(usable>=trial.DAILY_METHOD["minimum"])
          and _number(p["slope"]) and 0<p["slope"]<=1 and len(p["weights"])==4
          and all(_number(w) and .7<=w<=1.5 for w in p["weights"].values()),"DAILY_REPORT_PARAMS")
    if not r["trained"]:
        check(p["slope"]==1 and all(w==1 for w in p["weights"].values()),"DAILY_REPORT_FALLBACK")
    if not members:
        members.update(p["weights"])
    check(members==set(p["weights"]),"DAILY_REPORT_MEMBERS")


def _load(root,pin):
    doc = _read(root/"summary.json",pin)
    check(set(doc)=={"schema","origin","head","state","months","pin","days","updates","scored",
                     "development","later","independent","eligible","production_changed","day_credit","orders"}
          and doc["schema"]=="HIST-17" and doc["orders"] is doc["independent"] is
          doc["production_changed"] is doc["eligible"] is False
          and tuple(sorted(doc["months"]))==_MONTHS,"DAILY_REPORT_PROTOCOL")
    for k in ("origin","head","state","pin"):
        _pin(doc[k])
    spec = trial.DAILY_METHOD
    calendar = trading_clock.calendar_rows(date.fromisoformat(spec["first"]),date.fromisoformat(spec["last"]),
                                           available_at=timestamp())
    dates = [s["session_date"] for s in calendar if s["open_at"]]
    check(len(dates)==spec["length"]==414,"DAILY_REPORT_DATES")
    segments,rows,members = {},[],set()
    for key in _MONTHS:
        packet = _read(root/(key+".month.json"),doc["months"][key])
        part = packet["rows"]
        check(set(packet)=={"month","rows","head","metrics"} and packet["month"]==key and
              type(part) is list and [r["day"] for r in part]==[d for d in dates if d[:7]==key],
              "DAILY_REPORT_MONTH")
        for r in part:
            _audit(r,len(rows),dates,members)
            rows.append(r)
        check(packet["head"]==part[-1]["receipt"],"DAILY_REPORT_MONTH_HEAD")
        _equal(packet["metrics"],trial.summary(part,False))
        segments[key] = packet
    check(rows[-1]["receipt"]==doc["head"],"DAILY_REPORT_HEAD")
    _equal([doc[k] for k in ("days","updates","scored","day_credit")],
           [len(rows),sum(r["trained"] for r in rows),sum(r["n"] for r in rows),0])
    years = {}
    for year,k in (("2025","development"),("2026","later")):
        years[year] = trial.summary([r for r in rows if r["day"].startswith(year)])
        _equal(doc[k],years[year])
    return segments,years


def _delta(s,key="joint_vs_base"):
    if not s:
        return "—"
    x = s["differences"][key]["mean"]
    return f"{x:+.2e}" if 0<abs(x)<5e-7 else ui.fmt(x,6,signed=True)


def _rate(x):
    return "—" if x is None else f"{100*x:.1f}%"


def _cards(rows,s):
    return ui.tiles([("已核日 / 交易日",f'{s["graded"] if s else 0} / {len(rows)}'),
                     ("已核配对样本",sum(r["n"] for r in rows)),
                     ("主项 · 组合减原方案",_delta(s)),("组合减同尺度零",_delta(s,"joint_vs_matched")),
                     ("组合减同尺度 β",_delta(s,"joint_vs_matched_beta"))])


def _stats(s):
    if not s:
        return '<section><h2>模型预热</h2>当月尚无可核样本，分差、方向和覆盖率均无分母。</section>'
    metrics,intervals = [],[]
    for k,label in _ARMS:
        x = s["metrics"][k]
        metrics.append([label,ui.fmt(x["log_score"],6),ui.fmt(x["mae"],3),ui.fmt(x["rmse"],3),
                        ui.pct(x["hits"],x["votes"]),x["votes"]])
    for k,label in (("base","原方案 · 同步校准"),("joint","组合 · 同步校准"),("native","原有区间 · 单列")):
        b = s["bands"][k]
        intervals.append([label,b["n"],_rate(b["h80"]),_rate(b["h90"]),ui.fmt(b["w80"]),ui.fmt(b["w90"])])
    return ('<section><h2>预测与对照</h2><p>对数分按有结果的交易日等权，越高越好。MAE 和 RMSE 按已核样本计算，越低越好。'
            '方向只计预测与实现均非零的样本。均值乘数为正，方向不变。</p>'
            +ui.table(["方案","对数分 · nat","MAE · bp","RMSE · bp","方向命中","方向分母"],metrics)
            +'<h3>自适应区间 · ACI</h3><p>同步校准按同一标的积累 120 个成熟误差，分母只含已发区间且有结果的样本。'
             '原有区间使用自身分母。</p>'
            +ui.table(["校准路径","区间样本","80% 覆盖","90% 覆盖","80% 宽度 · bp","90% 宽度 · bp"],intervals)
            +'</section>')


def _comparisons(s):
    labels = dict(_ARMS)
    lines = []
    for key,(a,b) in trial.DAILY_FAMILY.items():
        d = s["differences"][key]
        test = s["reports"][key]
        q = s["family"]["q_adjusted"].get(key)
        name = ("主项 · " if key=="joint_vs_base" else "")+labels[a]+" − "+labels[b]
        tone = "pos" if d["mean"]>0 else "neg" if d["mean"]<0 else "note"
        lines.append([name,f'<span class="{tone}">{_delta(s,key)}</span>',f'{d["improved"]} / {s["graded"]}',
                      ui.fmt(test.get("t"),3),ui.fmt(d["nw5"],3),ui.fmt(test.get("p_raw"),6),ui.fmt(q,6)])
    return ('<section><h2>组合与基准的逐日配对</h2><p>正分差表示前者对数分较高。原尺度零和原尺度 β 用原预测的波动率，'
            '同尺度对照改用组合的波动率，便于单独判断均值。每年单独核验十项比较，单侧检验按 BY 校正，'
            '另列五阶滞后修正的 t。改善日只计严格正分差。</p>'
            +ui.table(["比较","日均分差 · nat","改善日 / 已核日","按日 t","修正 t","单侧 p","BY q"],lines)
            +'</section>')


def _plots(rows,daily):
    dates = [r["day"] for r in rows]
    def draw(title,keys,get,**opts):
        return ui.chart(title,dates,[(label,[get(x,k) if x else None for x in daily])
                                     for k,label in keys],**opts)
    def diff(x,k):
        return x["differences"]["joint_vs_"+k]["mean"]
    def coverage(x,k,q):
        ratio = x["bands"][k]["h"+q]
        return 100*ratio if ratio is not None else None
    charts = [
        draw("日均对数分 · nat",_ARMS[:4],lambda x,k:x["metrics"][k]["log_score"]),
        draw("组合减原方案 · 主项",[("base","分差 · nat")],diff,rules=[0]),
        draw("组合减原尺度对照 · nat",_CONTROLS[:2],diff,rules=[0]),
        draw("组合减同尺度对照 · nat",_CONTROLS[2:],diff,rules=[0]),
        draw("平均绝对误差 · bp",_ARMS[:2]+_CONTROLS[:2],lambda x,k:x["metrics"][k]["mae"]),
        draw("方向命中率",(_ARMS[1],_CONTROLS[1]),lambda x,k:(
            100*x["metrics"][k]["accuracy"] if x["metrics"][k]["votes"] else None),percent=True)]
    for q in ("80","90"):
        charts.append(draw(q+"% 实际覆盖",_ARMS[:2],lambda x,k:coverage(x,k,q),percent=True,rules=[int(q)]))
    return '<section><h2>逐日曲线</h2><div class="plots">'+"".join(charts)+'</div></section>'


def _details(rows,daily,before):
    table = []
    for r,x in zip(rows,daily):
        p = r["params"]
        before += r["trained"]
        status = "调参生效" if r["trained"] else "沿用原方案" if p else "预热 · 未预测"
        m = x["metrics"]["joint"] if x else None
        table.append([r["day"],status,r["version"][:12] if r["version"] else "—",r["through"] or "—",
                      p["n"] if p else "—",ui.fmt(p["slope"],4) if p else "—",before,r["n"],
                      _delta(x),*(_delta(x,"joint_vs_"+k) for k,_ in _CONTROLS),
                      ui.fmt(m["mae"],3) if m else "—",ui.pct(m["hits"],m["votes"]) if m else "—",
                      r["bands"]["joint"]["n"]])
    return ('<section><h2>逐日学习与缺口</h2><p>前 23 日只供原模型预热。调参以最近 60 个交易日为窗，'
            '有效历史不足 30 日时沿用原方案。累计更新按组合参数生效的交易日跨年累计，重复复核不增加天数。'
            '表内分差均为组合减对应方案。向右滚动查看误差和覆盖分母。</p>'
            +ui.table(["日期","学习状态","原模型版本","隔离截止","有效历史","均值乘数","累计更新日","已核样本",
                       "主项","原尺度零","原尺度 β","同尺度零","同尺度 β","MAE · bp","方向命中","ACI 样本"],table)
            +'</section>')


def _render(segments,years):
    pages,sections = {},[]
    updates = 0
    for year,role in _STAGES.items():
        listing,year_rows = [],[]
        for i,key in enumerate(_MONTHS):
            if not key.startswith(year):
                continue
            rows = segments[key]["rows"]
            year_rows.extend(rows)
            s = segments[key]["metrics"]
            daily = [trial.summary([r],False) for r in rows]
            body = (_cards(rows,s)+_plots(rows,daily)+_stats(s)+_details(rows,daily,updates))
            pages[key+".html"] = ui.page(key+"　"+role+" · 日频调参",_INTRO,body,_LIMITS,ui.links(_MONTHS,i))
            count = sum(r["trained"] for r in rows)
            updates += count
            listing.append([ui._link(key),len(rows),sum(not r["n"] for r in rows),sum(r["n"] for r in rows),
                            count,updates,_delta(s),*(_delta(s,"joint_vs_"+k) for k,_ in _CONTROLS)])
        s = years[year]
        sections.append(f'<section><h2>{year}　{role}</h2><p>调参生效 {s["trained"]} 日，'
                        f'组合在 {s["differences"]["joint_vs_base"]["improved"]} 个交易日优于原方案。'
                        '点击月份查看每日曲线、训练截止和模型版本。月度指标仅供描述。</p>'
                        +ui.table(["月份","交易日","未预测日","已核样本","生效日","累计更新日","主项",
                                   "减原尺度零","减原尺度 β","减同尺度零","减同尺度 β"],listing)
                        +'</section>'+_cards(year_rows,s)+_comparisons(s)+_stats(s))
    pages["index.html"] = ui.page("日频参数对照 · 20 个月",_INTRO,"".join(sections),_LIMITS)
    return pages


def render(*,source,summary_pin,output,verify=False):
    """Render or byte-verify the 20 anonymous pages and their index."""
    root,pages = private_dir(source),private_dir(output)
    check(type(verify) is bool and root!=pages and root not in pages.parents and pages not in root.parents,
          "DAILY_REPORT_PATH")
    try:
        files = _render(*_load(root,summary_pin))
    except (KeyError,IndexError,TypeError,ArithmeticError,AttributeError) as exc:
        raise ValueError("DAILY_REPORT_SHAPE") from exc
    return ui.seal(pages,files,verify)
