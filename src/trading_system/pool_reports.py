"""HIST-21 local study pages. Only read_results may open the sealed replay.

The report accepts no individual observations. All charts use anonymous daily totals,
and monthly pages have no access to later parameter values or annual test results.
"""
from math import fsum, isclose

from . import daily_tuning_reports as daily, replay_reports as ui, trading_clock
from .core import canonical, check, digest
from .shadow_exchange import private_dir

_LABELS = {"mix":"滚动组合","matched":"同尺度零","matched_beta":"同尺度 β","joint":"原联合",
           "fixed":"四路等权","drift":"历史漂移","zero":"原尺度零","beta":"原尺度 β","base":"原方案"}
_CONTROLS = tuple(k for k in _LABELS if k != "mix")
_INPUTS = ("matched","matched_beta","joint","drift")
_BANDS = {"mix":"滚动组合","joint":"原联合","native":"原有区间"}
_INTRO = ("个股日频原价研究。四路均值共用原联合模型的波动率。每个交易日先固定预测，再用收盘结果核分。"
          "反馈只到前两个交易日，跨年延续参数，成绩分年统计。")
_LIMIT = ("已阅开发历史复验，截止 2026 年 8 月 27 日。没有独立新留出、实时收件或成交验证，未计交易成本。"
          "缺少同期事件凭据，h 不估，g 固定为 1。不晋级、不发订单，正式影子计日为 0。")
_METHOD = ("按最近 120 个交易日各路相对同尺度零的日均分差分配权重，半衰期 60 日。"
           "用 softmax 转换后留出千分之一在四路间均分。历史漂移取标准化收益，向零收缩后限制在 ±0.1。"
           "未满 30 个成熟结果日时沿用原联合。")


def _read(source,pin):
    from . import daily_pool, daily_pool_replay
    summary,rows = daily_pool_replay.read_results(source,pin)
    check(tuple(daily_pool.SIDES)==tuple(_LABELS) and tuple(daily_pool.COMPONENTS)==_INPUTS,
          "POOL_REPORT_METHOD")
    return summary,rows,daily_pool.aggregate


def _scope(summary,rows):
    """Reject out-of-prefix dates and non-numeric values before building any markup."""
    days = [d.isoformat() for d in trading_clock._OPEN if "2025-01-02" <= d.isoformat() <= "2026-08-27"]
    check(len(days)==414 and [r["day"] for r in rows]==days and set(summary["years"])==set(daily._STAGES),
          "POOL_REPORT_DATES")
    check(all(summary.get(k,False) is False for k in ("eligible","independent","orders","production_changed",
                                                     "production","holdout_access","promoted"))
          and daily._count(summary.get("day_credit",0)) and not summary.get("day_credit"),
          "POOL_REPORT_SCOPE")
    for i,r in enumerate(rows):
        p = r["params"]
        w = p["weights"]
        check(type(r["trained"]) is bool and daily._count(r["n"]) and r["n"]==(0 if i<23 else 4)
              and r["through"]==(days[i-2] if i>=2 else None)
              and daily._count(p["n"]) and p["n"]==min(120,max(0,i-24))
              and p["active"] is (p["n"]>=30) and p["active"] is r["trained"]
              and set(w)==set(_INPUTS) and all(daily._number(v) and 0<v<=1 for v in w.values())
              and isclose(fsum(w.values()),1.,abs_tol=1e-12,rel_tol=0.)
              and daily._number(p["drift"]) and abs(p["drift"])<=.1
              and r["version"]==digest(canonical(p)), "POOL_REPORT_PARAMS")
        check(set(r["bands"])==set(_BANDS) and set(r["side"])==set(_LABELS)
              and r["bands"]["mix"]["n"]==r["bands"]["joint"]["n"]
              and (p["active"] or r["side"]["mix"]==r["side"]["joint"]), "POOL_REPORT_PAIR")
        for k,b in r["bands"].items():
            check(k in _BANDS and all(daily._count(b[x]) for x in ("h80","h90","n"))
                  and b["h80"]<=b["h90"]<=b["n"]<=r["n"],"POOL_REPORT_BANDS")
        for k,s in r["side"].items():
            check(k in _LABELS and daily._count(s["hits"]) and daily._count(s["votes"])
                  and s["hits"]<=s["votes"]<=r["n"],"POOL_REPORT_VOTES")


def _cards(rows,s):
    return ui.tiles([("已核日 / 交易日",f'{s["graded"] if s else 0} / {len(rows)}'),
                     ("已核样本",sum(r["n"] for r in rows)),
                     *[("组合减"+_LABELS[k],daily._delta(s,k)) for k in _INPUTS[:3]]])


def _stats(s):
    if not s:
        return '<section><h2>底模预热</h2><p>本月尚未发出预测。分差、误差、方向与覆盖率均无分母。</p></section>'
    metrics, coverage = [], []
    for key,name in _LABELS.items():
        v = s["metrics"][key]
        metrics.append([name,ui.fmt(v["log_score"],6),daily._delta(s,key) if key!="mix" else "—",
                        ui.fmt(v["mae"],3),ui.fmt(v["rmse"],3),ui.pct(v["hits"],v["votes"]),v["votes"]])
    for key,name in _BANDS.items():
        b = s["bands"][key]
        coverage.append([name,b["n"],daily._rate(b["h80"]),daily._rate(b["h90"]),
                         ui.fmt(b["w80"],2),ui.fmt(b["w90"],2)])
    return ('<section><h2>均值与风险对照</h2><p>对数分按已核日等权。正分差表示滚动组合高于该行。'
            '同尺度零、市场 β、原联合、漂移及四路等权都使用联合模型的风险尺度。'
            '原尺度零、原尺度 β 和原方案保留原波动率。误差按样本统计，方向排除任一为零的结果。</p>'+
            ui.table(["方案","对数分 · nat","组合减本行","MAE · bp","RMSE · bp","方向命中","方向分母"],metrics)+
            '<h3>自适应区间 · ACI</h3><p>仅统计已发区间且有结果的样本。原有区间分母单列，无分母显示 —。</p>'+
            ui.table(["路径","区间样本","80% 覆盖","90% 覆盖","80% 宽度 · bp","90% 宽度 · bp"],coverage)+'</section>')


def _plots(rows,points):
    days = [r["day"] for r in rows]

    def draw(title,keys,get,**options):
        paths = [(_LABELS[k],[get(a,k) if a else None for a in points]) for k in keys]
        return ui.chart(title,days,paths,**options)

    def diff(a,k):
        return a["differences"][k]["mean"]

    def percent(v):
        return 100*v if v is not None else None

    weights = [(_LABELS[k],[100*r["params"]["weights"][k] if r["trained"] else None for r in rows])
               for k in _INPUTS]
    plots = [draw("日均对数分 · nat",("mix","joint","matched","matched_beta"),
                  lambda a,k:a["metrics"][k]["log_score"]),
             ui.chart("四路均值权重 · 仅生效日",days,weights,percent=True,rules=[25]),
             draw("组合减同尺度基准 · nat",_INPUTS,diff,rules=[0]),
             draw("组合减等权与原尺度对照 · nat",("fixed","zero","beta","base"),diff,rules=[0]),
             draw("平均绝对误差 · bp",("mix","joint","matched","matched_beta"),lambda a,k:a["metrics"][k]["mae"]),
             draw("方向命中率",("mix","joint","matched_beta"),lambda a,k:percent(a["metrics"][k]["accuracy"]),
                  percent=True)]
    for q in ("80","90"):
        series = [(name,[percent(a["bands"][k]["h"+q]) if a else None for a in points])
                  for k,name in _BANDS.items()]
        plots.append(ui.chart(q+"% 区间实际覆盖",days,series,percent=True,rules=[int(q)]))
    return '<section><h2>逐日曲线</h2><p>缺少有效分母的日期断开显示。权重虚线为等权参考。</p><div class="plots">'+"".join(plots)+'</div></section>'


def _details(rows,points,before):
    params,results = [],[]
    for r,a in zip(rows,points):
        p = r["params"]
        before += r["trained"]
        state = "底模预热" if a is None else "滚动组合" if p["active"] else "沿用联合"
        params.append([r["day"],state,(r["version"] or "—")[:12],r["through"] or "—",p["n"],
                       *[f'{p["weights"][k]:.3%}' if p["active"] else "—" for k in _INPUTS],
                       ui.fmt(p["drift"],5) if a else "—","是" if r["trained"] else "否",before])
        m = a["metrics"]["mix"] if a else {}
        b = r["bands"]["mix"]
        results.append([r["day"],r["n"],ui.fmt(m.get("log_score"),6),
                        *[daily._delta(a,key) for key in _CONTROLS],
                        ui.fmt(m.get("mae"),3),daily._rate(m.get("accuracy")),m.get("votes",0),
                        ui.pct(b["h80"],b["n"]),ui.pct(b["h90"],b["n"]),b["n"]])
    return ('<section><h2>权重与训练进度</h2><p>'+_METHOD+
            '前 23 日只供底模预热。表中权重仅列生效日，沿用期间也计算漂移供比较。'
            '生效日跨年累计，重复复验不增加天数，重估也不一定改变权重。</p>'+
            ui.table(["交易日","状态","版本","训练上界","成熟日","零预测权重","β 权重","联合权重","漂移权重",
                      "漂移 · 标准化","生效","累计生效日"],params)+
            '</section><section><h2>逐日核分与缺口</h2><p>分差一律为滚动组合减对应方案。向右滚动查看其余对照及分母。</p>'+
            ui.table(["交易日","样本","对数分",*["减"+_LABELS[k] for k in _CONTROLS],
                      "MAE · bp","方向","方向分母","ACI 80","ACI 90","区间数"],results)+'</section>')


def _prob(x):
    return f"{x:.3e}" if x and x<.0000005 else ui.fmt(x,6)


def _contrasts(summary,year,s):
    lines = []
    for k in _CONTROLS:
        key = year+"_"+k
        t = summary["tests"][key]
        d = s["differences"][k]
        q = summary["family"]["q_adjusted"].get(key)
        check(type(t["paired_sessions"]) is int and t["paired_sessions"]==s["graded"]
              and isclose(t["mean"],d["mean"],abs_tol=1e-10)
              and ((t["status"]=="MEASURED" and daily._number(q) and 0<=q<=1)
                   or (t["status"]=="UNAVAILABLE" and q is None)), "POOL_REPORT_TEST")
        label = ("主检验 · " if key=="2026_matched" else "")+_LABELS[k]
        tone = "pos" if d["mean"]>0 else "neg" if d["mean"]<0 else "note"
        lines.append([label,f'<span class="{tone}">{daily._delta(s,k)}</span>',t["paired_sessions"],d["improved"],
                      ui.fmt(t.get("t"),3),ui.fmt(d["nw5"],3),_prob(t.get("p_raw")),_prob(q)])
    return ('<section><h2>'+year+' 年 · 滚动组合减各对照</h2><p>日均分差按交易日配对，严格高于对照才计改善日。'
            '另列五阶滞后修正的 t 作为参考。无标准误时，检验值留空。</p>'+
            ui.table(["对照","日均分差 · nat","配对日","改善日","按日 t","修正 t","单侧 p","BY q"],lines)+'</section>')


def _render(summary,rows,aggregate):
    _scope(summary,rows)
    family = summary["family"]
    check(family["adjustment"]=="BY" and family["registered"]==16 and daily._count(family["test_count"])
          and family["test_count"]==len(family["q_adjusted"])<=16,"POOL_REPORT_FAMILY")
    files,sections = {},[]
    updates = 0
    for year,role in daily._STAGES.items():
        group = [r for r in rows if r["day"][:4]==year]
        stats = aggregate(group)
        check(stats and canonical(stats)==canonical(summary["years"][year]),"POOL_REPORT_YEAR")
        table = []
        for i,key in enumerate(daily._MONTHS):
            if key[:4]!=year:
                continue
            part = [r for r in group if r["day"][:7]==key]
            check(part,"POOL_REPORT_MONTH")
            s = aggregate(part)
            points = [aggregate([r]) for r in part]
            content = _cards(part,s)+_stats(s)+_plots(part,points)+_details(part,points,updates)
            files[key+".html"] = ui.page(key+"　日频均值组合 · "+role,_INTRO,content,_LIMIT,ui.links(daily._MONTHS,i))
            count = sum(r["trained"] for r in part)
            updates += count
            table.append([ui._link(key),len(part),sum(not r["n"] for r in part),sum(r["n"] for r in part),
                          count,updates,*[daily._delta(s,k) for k in _INPUTS[:3]]])
        tiles = _cards(group,stats) if year=="2025" else ""
        sections.append('<section><h2>'+year+'　'+role+'</h2><p>点击月份查看每日权重与核分。月度指标仅作描述。</p>'+
                        ui.table(["月份","交易日","未预测日","样本","生效日","累计生效日","减同尺度零",
                                  "减同尺度 β","减原联合"],table)+'</section>'+
                        tiles+_contrasts(summary,year,stats)+_stats(stats))
    active = [r for r in rows if r["trained"]]
    changes = sum(a["version"]!=b["version"] for a,b in zip(active,active[1:]))
    check(summary.get("updates",updates)==updates and summary.get("changes",changes)==changes
          and summary.get("primary","2026_matched")=="2026_matched","POOL_REPORT_UPDATES")
    primary = summary["years"]["2026"]
    intro = ('<section><h2>主检验 · 2026 年滚动组合减同尺度零</h2><p>'+_METHOD+
             f'全期组合生效 {updates} 日，生效后相邻两日的参数版本共变化 {changes} 次。'
             f'两年各八项对照共登记 16 项，其中 {family["test_count"]} 项可检验，统一进行 BY 校正。'
             '主项仅衡量同等风险下的均值贡献，不能证明交易收益。</p></section>')
    files["index.html"] = ui.page("日频均值组合 · 20 个月",_INTRO,
        intro+_cards([r for r in rows if r["day"][:4]=="2026"],primary)+"".join(reversed(sections)),_LIMIT)
    return files


def render(*,source,summary_pin,output,verify=False):
    """Write to a new private directory, or verify all 21 original files in place."""
    root,dest = private_dir(source),private_dir(output)
    check(type(verify) is bool and root!=dest and root not in dest.parents and dest not in root.parents
          and (verify or not any(dest.iterdir())),"POOL_REPORT_PATH")
    try:
        files = _render(*_read(root,daily._pin(summary_pin)))
    except (KeyError,TypeError,IndexError,AttributeError,ArithmeticError) as exc:
        raise ValueError("POOL_REPORT_SHAPE") from exc
    return ui.seal(dest,files,verify)
