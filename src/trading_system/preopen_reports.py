"""HIST-26 anonymous monthly HTML. The sealed replay owns source and test verification."""
from datetime import date
from math import fsum, isclose, isfinite, sqrt
from re import fullmatch
from statistics import fmean

from . import replay_reports as ui
from .core import check
from .shadow_exchange import private_dir

_MODES = {"recent":"T−2", "delay":"T−82"}
_ARMS = {"signal":"共同斜率", "zero":"同风险零", "alpha":"原日内 α", "weak":"岭 15", "strong":"岭 60"}
_REF = tuple(_ARMS)[1:]
_INTRO = ("条件历史研究。两组都用 T−1 的开盘至收盘对数收益，缺少当时实收时刻证据。"
          "T−2 和 T−82 指斜率拟合与 S22 区间校准可用的最后交易日。原 R04 日内 α 对照始终按 T−2 取值。"
          "四个标的共用斜率，主方案岭参数 30。至少积累 60 对相邻交易日后拟合，最多取最近 120 对。已阅开发期，不能当作新的独立检验。")
_LIMIT = ("使用未复权原价。缺少同口径市场 β 和已核先验。没有成交或净收益验证，不下单、不晋级，正式影子计日为 0。"
          "破折号表示没有分母或不适用。")
_BANDS = ("h80","h90","w80","w90")


def _number(x):
    return type(x) in (int,float) and isfinite(x)


def _scope(summary,rows):
    check(summary["schema"]=="HIST-26" and set(summary["results"])==set(_MODES) and rows,"PREOPEN_SCOPE")
    check(all(summary.get(k,False) is False for k in ("eligible","orders","independent_test"))
          and all(type(summary.get(k,0)) is int and summary.get(k,0)==0 for k in ("day_credit","promotions")),
          "PREOPEN_LIMITS")
    prev = ""
    for r in rows:
        day = r["day"]
        check(date.fromisoformat(day).isoformat()==day and day>prev and set(r["modes"])==set(_MODES),"PREOPEN_DAY")
        prev = day
        for p in r["modes"].values():
            if p is None:
                continue
            t = p["through"]
            check(date.fromisoformat(t).isoformat()==t and t<day and fullmatch("[0-9a-f]{64}",p["version"])
                  and _number(p["slope"]) and abs(p["slope"])<=.25 and type(p["n"]) is int and p["n"]==4
                  and set(p["side"])==set(_ARMS),"PREOPEN_VERSION")
            for k,v in p["side"].items():
                check(type(v["hits"]) is type(v["votes"]) is int and 0<=v["hits"]<=v["votes"]<=p["n"]
                      and (k!="zero" or not v["votes"]) and _number(v["log_sum"])
                      and all(_number(v[f]) and v[f]>=0 for f in ("abs_sum","square_sum")),"PREOPEN_SIDE")
            for k,b in (*p["side"].items(),("aci",p["aci"])):
                n = b["n"] if k=="aci" else p["n"]
                check(type(n) is int and 0<=n<=p["n"] and type(b["h80"]) is type(b["h90"]) is int
                      and 0<=b["h80"]<=b["h90"]<=n and _number(b["w80"]) and _number(b["w90"])
                      and 0<=b["w80"]<=b["w90"] and (n or not b["w90"]),"PREOPEN_BAND")
                if k!="aci":
                    check(all(b[f]==p["side"]["signal"][f] for f in ("w80","w90")),"PREOPEN_RISK")


def _aggregate(points):
    scored = [p for p in points if p is not None]
    if not scored:
        return None
    n = sum(p["n"] for p in scored)
    metrics = {}
    for k in _ARMS:
        sides = [p["side"][k] for p in scored]
        hits,votes = (sum(v[f] for v in sides) for f in ("hits","votes"))
        metrics[k] = dict(log_score=fmean(p["side"][k]["log_sum"]/p["n"] for p in scored),
                          mae=fsum(v["abs_sum"] for v in sides)/n,
                          rmse=sqrt(fsum(v["square_sum"] for v in sides)/n),
                          hits=hits,votes=votes,accuracy=hits/votes if votes else None,
                          **{f:fsum(v[f] for v in sides)/n for f in _BANDS})
    diff = {k:dict(mean=fmean((p["side"]["signal"]["log_sum"]-p["side"][k]["log_sum"])/p["n"]
                              for p in scored)) for k in _REF}
    return dict(days=len(scored),n=n,metrics=metrics,differences=diff)


def _match(actual,expected):
    if type(expected) is dict:
        check(type(actual) is dict and actual.keys()>=expected.keys(),"PREOPEN_DRIFT")
        for key,value in expected.items():
            _match(actual[key],value)
    elif type(expected) is float:
        check(_number(actual) and isclose(actual,expected,abs_tol=1e-10,rel_tol=1e-10),"PREOPEN_DRIFT")
    else:
        check(type(actual) is type(expected) and actual==expected,"PREOPEN_DRIFT")


def _direction(m):
    return f'{m["hits"]}/{m["votes"]} · '+ui.pct(m["hits"],m["votes"])


def _delta(s,k):
    return ui.fmt(s["differences"][k]["mean"],6,signed=True) if s else "—"


def _band(b,n):
    return [ui.pct(b[k],n) for k in _BANDS[:2]]+[ui.fmt(b[k]/n if n else None,2) for k in _BANDS[2:]]


def _stats(label,points,s,result=None):
    title = f'<section><h2>{label} · 拟合与区间截止</h2>'
    if not s:
        return title+'<p>预热或缺口，本段无可评分样本。</p></section>'
    lines = []
    for k,name in _ARMS.items():
        m = s["metrics"][k]
        lines.append([name,s["n"],ui.fmt(m["log_score"],6),_delta(s,k) if k!="signal" else "—",
                      _direction(m),ui.fmt(m["mae"],3),ui.fmt(m["rmse"],3),*_band(m,1)])
    aci = [p["aci"] for p in points if p]
    n = sum(b["n"] for b in aci)
    totals = {k:fsum(b[k] for b in aci) for k in _BANDS}
    if result and "aci" in result:
        _match(result["aci"],dict(n=n,**{k:v/n if n else None for k,v in totals.items()}))
    lines.append(["共同斜率 · S22 ACI",n,*(["—"]*5),*_band(totals,n)])
    text = (title+f'<p>已评分 {s["days"]} 日，预热或缺口 {len(points)-s["days"]} 日。'
            '前五行共用风险尺度，列高斯区间。最后一行仅计已校准的区间。方向只计实际和预测均非零的样本。误差与全宽单位为 bp。</p>'+
            ui.table(["方案","样本","日均对数分","共同斜率减本项","方向命中","MAE","RMSE",
                      "80% 覆盖","90% 覆盖","80% 全宽","90% 全宽"],lines))
    if result is not None:
        contrasts = []
        for k in _REF:
            d = result["differences"][k]
            check(all(d[f] is None or _number(d[f]) for f in ("t","q","nw5"))
                  and (d["q"] is None or 0<=d["q"]<=1),"PREOPEN_TEST")
            contrasts.append([_ARMS[k],_delta(s,k),ui.fmt(d["t"],3),ui.fmt(d["nw5"],3),
                              format(d["q"],".5g") if d["q"] is not None else "—"])
        text += ui.table(["对照","日均分差","按日 t","滞后 5 日修正 t","BY q"],contrasts)
    return text+"</section>"


def _monthly(label,dates,points,s):
    series = [_aggregate([p]) for p in points]
    def values(f):
        return [f(a) if a else None for a in series]
    def compare(field):
        return [(_ARMS[k],values(lambda a:a["metrics"][k][field])) for k in ("signal","zero","alpha")]
    charts = [ui.chart("对数分 · nat",dates,compare("log_score")),
              ui.chart("共同斜率减各对照 · nat",dates,
                       [(_ARMS[k],values(lambda a:a["differences"][k]["mean"])) for k in _REF],rules=(0,)),
              ui.chart("平均绝对误差 · bp",dates,compare("mae")),
              ui.chart("共同斜率 · 实际覆盖率",dates,
                       [("高斯 "+q,values(lambda a:100*a["metrics"]["signal"]["h"+q])) for q in ("80","90")]+
                       [("ACI "+q,[100*p["aci"]["h"+q]/p["aci"]["n"] if p and p["aci"]["n"] else None
                                   for p in points]) for q in ("80","90")],percent=True,rules=(80,90))]
    lines = []
    for day,p,a in zip(dates,points,series):
        if not p:
            lines.append([day,"预热或缺口",*(["—"]*15)])
            continue
        m,b = a["metrics"]["signal"],p["aci"]
        lines.append([day,p["through"],p["version"][:12],ui.fmt(p["slope"],6),p["n"],ui.fmt(m["log_score"],6),
                      *[_delta(a,k) for k in _REF],ui.fmt(m["mae"],3),_direction(m),*_band(m,1)[:2],
                      b["n"],*_band(b,b["n"])[:2]])
    return (_stats(label,points,s)+'<section><h2>'+label+' · 逐日走势与版本</h2>'
            '<p>缺配对或缺区间的日期断线。差值以共同斜率减各对照，正值表示对数分较高。</p>'
            '<div class="plots">'+"".join(charts)+'</div>'+
            ui.table(["日期","拟合截至","版本","斜率","样本","对数分",*["减"+_ARMS[k] for k in _REF],
                      "MAE","方向","高斯 80","高斯 90","ACI 数","ACI 80","ACI 90"],lines)+'</section>')


def _pages(summary,rows):
    _scope(summary,rows)
    months = sorted({r["day"][:7] for r in rows})
    files,monthly,overview,stats = {},[],[],[]
    for mode,label in _MODES.items():
        points = [r["modes"][mode] for r in rows]
        s = _aggregate(points)
        result = summary["results"][mode]
        _match(result,s)
        m = s["metrics"]["signal"] if s else None
        overview.append([label,s["days"] if s else 0,s["n"] if s else 0,_delta(s,"zero"),
                         _direction(m) if m else "—",*(_band(m,1)[:2] if m else ["—","—"])])
        stats.append(_stats(label,points,s,result))
    for i,key in enumerate(months):
        group = [r for r in rows if r["day"].startswith(key)]
        line = [ui._link(key),len(group)]
        sections = []
        for mode,label in _MODES.items():
            points = [r["modes"][mode] for r in group]
            s = _aggregate(points)
            line.extend([s["days"] if s else 0,_delta(s,"zero")])
            sections.append(_monthly(label,[r["day"] for r in group],points,s))
        monthly.append(line)
        files[key+".html"] = ui.page(key+" · 盘前研究",_INTRO,"".join(sections),_LIMIT,ui.links(months,i))
    body = ('<section><h2>共同斜率与同风险零预测</h2><p>按有结果的交易日等权比较对数分，单位为 nat。'
            '两组有效日期可能不同，分差只在各组内部配对。误差和区间全宽单位为 bp。两组对照统一做 BY 校正。</p>'+
            ui.table(["拟合截至","评分日","配对数","减同风险零","方向命中","高斯 80","高斯 90"],overview)+
            '</section><section><h2>按月查看</h2>'+
            ui.table(["月份","交易日","T−2 评分日","减同风险零","T−82 评分日","减同风险零"],monthly)+'</section>')
    files["index.html"] = ui.page("盘前研究 · 日内收益",_INTRO,body+"".join(stats),_LIMIT)
    return files


def render(*,source,summary_pin,output,verify=False):
    """Read the verified history once. Require a separate empty directory or exact byte verification."""
    root,dest = private_dir(source),private_dir(output)
    check(type(verify) is bool and root!=dest and root not in dest.parents and dest not in root.parents
          and (verify or not any(dest.iterdir())) and type(summary_pin) is str and fullmatch("[0-9a-f]{64}",summary_pin),
          "PREOPEN_REPORT_PATH")
    from . import preopen_replay
    try:
        files = _pages(*preopen_replay.read_results(root,summary_pin))
    except (KeyError,TypeError,IndexError,AttributeError,ArithmeticError) as exc:
        raise ValueError("PREOPEN_REPORT_SHAPE") from exc
    return ui.seal(dest,files,verify)
