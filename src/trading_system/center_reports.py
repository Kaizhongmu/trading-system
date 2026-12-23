"""HIST-24. Local research summaries from authenticated anonymous day records."""
from datetime import date
from itertools import groupby

from . import center_study as study, replay_reports as ui, risk_reports as risk
from .core import canonical, check
from .policy_intervals import LIMITS
from .shadow_exchange import private_dir

_ABOUT = ("纽约时间 10:02 至 15:54，每两分钟估计随后六分钟的市场中间报价收益。"
          "六种均值共用已发波动率。主方案先对原预测按同一尺度限幅，再乘收缩斜率并加截距，时段方案再加半小时偏移。")
_LIMIT = ("已阅开发历史，缺少当时实收版本。2026 年截至 8 月 27 日，属于开发期内的非独立子集。"
          "市场自身不适用独立 β。没有真实 OFI 或完整事件依据，h、g 不变。未计费用，无成交或净收益结论。"
          "不晋级、不淘汰、无订单，正式影子计日为 0。")
_NAMES = dict(center="主方案",zero="同尺度零",old="原预测",clock="加时段",slope="仅斜率",drift="仅漂移")
_GRIDS = {"all":"两分钟","six":"六分钟"}
_ALERTS = ("center_zero","center_old","clock_center")


def _label(key):
    return " − ".join(_NAMES[k] for k in study.METHOD["contrasts"][key])


def _diff(g,k):
    return risk._delta(g["delta"][k] if g else None)


def _cards(s):
    all_days,six = (s["grids"][k] for k in _GRIDS)
    scored = all_days["days"] if all_days else 0
    return ui.tiles([("未启用日",s["days"]-s["refits"]),("已启用但无核分日",s["refits"]-scored),
                     ("已核日 / 已核格",
                     f'{all_days["days"]} / {all_days["n"]}' if all_days else "0 / 0"),
                     ("主方案减零 · nat",_diff(all_days,"center_zero")),
                     ("非重叠 · 主方案减零",_diff(six,"center_zero")),
                     ("加时段减主方案",_diff(all_days,"clock_center"))])


def _stats(summary):
    scores,bands = [],[]
    for grid,title in _GRIDS.items():
        g = summary["grids"][grid]
        if not g:
            continue
        for k,name in _NAMES.items():
            a = g["side"][k]
            scores.append([title,name,g["days"],g["n"],ui.fmt(a["score"],6),ui.fmt(a["mae"],4),
                           ui.fmt(a["rmse"],4),ui.pct(a["hits"],a["votes"]),a["votes"],
                           ui.pct(a["h80"],g["n"]),ui.pct(a["h90"],g["n"])])
        for k in study.BANDS:
            a,p = g["aci"][k],g["paired"][k]
            width = [ui.fmt(a["w"+q]/a["n"],3) if a["n"] else "—" for q in study.LEVELS]
            bands.append([title,_NAMES[k],p["n"],ui.pct(p["old"],p["n"]),ui.pct(p["new"],p["n"]),
                          a["n"],ui.pct(a["h80"],a["n"]),ui.pct(a["h90"],a["n"]),*width])
    if not scores:
        return '<section><h2>暂无配对结果</h2><p>未启用或没有可核标签，不计胜负。</p></section>'
    return ('<section><h2>同风险收益预测 · 六种均值</h2><p>对数分按有结果日等权，越高越好。'
            '六分钟步长从 10:02 固定取每第三格，预测区间不重叠。误差与高斯覆盖按已核格，方向排除实际或预测为零。'
            '误差和宽度单位为 bp，破折号表示没有可用分母。</p>'+
            ui.table(["步长","均值","日","格","对数分 · nat","MAE","RMSE","方向命中","方向格","高斯 80%","高斯 90%"],scores)+
            '</section><section><h2>相同非零样本的方向对照与自适应区间</h2>'
            '<p>方向只比较实际、原预测与本方案均非零的同格。ACI 另按已发且已核区间统计。</p>'+
            ui.table(["步长","方案","共同方向格","原命中","本方案命中","ACI 格","覆盖 80%","覆盖 90%","宽 80%","宽 90%"],bands)+'</section>')


def _curves(rows,days):
    dates = [r["day"] for r in rows]
    data = [s["grids"]["all"] for s in days]
    def series(f,keys=("center","clock","old")):
        return [(_NAMES[k],[f(g,k) if g else None for g in data]) for k in keys]
    def fraction(a,q):
        return 100*a["h"+q]/a["n"] if a["n"] else None
    lines = [(_label(k),[g["delta"][k] if g else None for g in data]) for k in _ALERTS]
    lines.append(("非重叠 · 主方案减零",[s["grids"]["six"]["delta"]["center_zero"]
                                      if s["grids"]["six"] else None for s in days]))
    plots = [ui.chart("对数分差 · nat",dates,lines,rules=(0,)),
             ui.chart("对数分 · nat",dates,series(lambda g,k:g["side"][k]["score"],("center","zero","clock","old"))),
             ui.chart("平均绝对误差 · bp",dates,series(lambda g,k:g["side"][k]["mae"])),
             ui.chart("方向命中率",dates,series(lambda g,k:100*g["side"][k]["hits"]/g["side"][k]["votes"]
                                        if g["side"][k]["votes"] else None),percent=True)]
    for q in study.LEVELS:
        plots.append(ui.chart(q+"% 区间实际覆盖",dates,
                     series(lambda g,k:fraction(g["aci"][k],q),study.BANDS)+
                     [("主方案高斯",[100*g["side"]["center"]["h"+q]/g["n"] if g else None for g in data])],
                     percent=True,rules=(int(q),)))
    return ('<section><h2>逐日变化</h2><p>除非注明，均为两分钟步长。正分差有利于左侧方案。'
            '覆盖图中两方案使用各自的 ACI，另列主方案高斯区间，虚线为目标。缺项留空。</p><div class="plots">'+
            "".join(plots)+'</div></section>')


def _month(rows,s):
    daily = [study.summary([r]) for r in rows]
    values,training,offsets = [],[],[]
    for r,day in zip(rows,daily):
        d,p = r["day"],r["params"]
        g = day["grids"]["all"]
        alerts = "、".join(_label(k) for k in _ALERTS if r["alarms"][k])
        values.append([d,risk._GAPS[r["reason"]],"已启用" if r["active"] else "未启用",r["issued"],len(r["missing"]),g["n"] if g else 0,
                       ui.fmt(g["side"]["center"]["score"],6) if g else "—",*[_diff(g,k) for k in _ALERTS],
                       _diff(day["grids"]["six"],"center_zero"),alerts or "—"])
        training.append([d,r["cap"] or "—",r["n"],"是" if r["matured"] else "否",
                         "完整" if r["full"] else "不纳入","未启用" if not r["active"] else
                         "参数变化" if r["changed"] else "已启用",risk._pin(r["version"])[:12] if p else "—",
                         *[ui.fmt(p[k] if p else None,5) for k in ("beta","alpha","drift")]])
        if p:
            offsets.append([d,*[ui.fmt(v,5,signed=True) for v in p["local"]]])
    controls = ('<section><h2>反馈与拟合</h2><p>回看 252 个交易日，反馈最晚到前两个交易日，'
                '只用完整日拟合。满 60 个完整日才启用。部分日可核分但不反馈。斜率只校准原预测。截距、漂移和时段偏移为波动率倍数。</p>'+
                ui.table(["日期","反馈截至","成熟日","新纳入","当日样本","状态","版本","斜率","截距","仅漂移"],training))
    if offsets:
        times = [f'{10+i//2}:{30*(i%2):02}' for i in study.BUCKETS]
        controls += ('<details><summary>逐日时段偏移 · 按预测起点归入半小时</summary>'+
                     ui.table(["日期",*times],offsets)+'</details>')
    return (_cards(s)+_stats(s)+_curves(rows,daily)+'<section><h2>日历与缺口</h2>'
            '<p>缺标签仅计已发未核。S39 沿用此前已核日，不在月初清零。</p>'+
            ui.table(["日期","行情","模型","发出","缺标签","已核","主对数分",*map(_label,_ALERTS),"非重叠主减零","S39 警示"],values)+
            '</section>'+controls+'</section>')


def _checks(tests):
    family = tests["family"]
    check(family["registered"]==32 and family["adjustment"]=="BY","CENTER_REPORT_TESTS")
    lines = []
    for epoch,label in (("development","全开发期"),("2026","2026 子集")):
        for grid,step in _GRIDS.items():
            for key in study.METHOD["contrasts"]:
                name = "_".join((epoch,grid,key))
                t = tests["reports"][name]
                screen = tests["screens"].get(name)
                lines.append([label,step,_label(key)+(" · 主项" if name==study.METHOD["primary"] else ""),
                              t["paired_sessions"],risk._delta(t["mean"]),ui.fmt(t.get("t"),3),
                              ui.fmt(tests["hac"][name],3),risk._prob(t.get("p_raw")),
                              risk._prob(family["q_adjusted"].get(name)),
                              "不可检验" if screen is None else "通过" if screen else "未通过"])
    return (f'<section><h2>登记 32 项 · {family["test_count"]} 项可检验</h2>'
            '<p>主项取全开发期两分钟步长的主方案减同尺度零。加时段减主方案衡量时段信息的增量。'
            '按日做单侧配对检验，统一 BY 校正。另列滞后五个交易日的 Bartlett HAC t，保留日期缺口。'
            '统计筛查不授予晋级资格。2026 子集与全期重叠。</p>'+
            ui.table(["期间","步长","比较","配对日","日均分差","t","HAC t","单侧 p","BY q","筛查"],lines)+'</section>')


def _calendar(groups,monthly):
    lines = []
    for stamp,s in groups.items():
        a,b = (s["grids"][k] for k in _GRIDS)
        lines.append([ui._link(stamp) if monthly else stamp,s["days"],s["complete"],s["input_days"],s["refits"],
                      s["changes"],s["issued"],s["missing"],a["days"] if a else 0,
                      *[_diff(a,k) for k in _ALERTS],_diff(b,"center_zero"),_diff(b,"clock_center"),
                      " / ".join(str(s["alerts"][k]) for k in _ALERTS)])
    return ('<section><h2>'+("逐月 · 选择月份查看日历" if monthly else "逐年 · 仅作描述")+'</h2>'
            '<p>完整日可用于后续拟合。S39 警示日数依次为主减零、主减原、加时段减主。'
            '最近十个有效配对日均差低于 −0.005 nat 且 t 小于 −2 才警示，无标签不补零。</p>'+
            ui.table(["月份" if monthly else "年份","交易日","完整日","反馈日","启用日","参数变化","发出","缺标签",
                      "已核日",*map(_label,_ALERTS),"非重叠主减零","非重叠时段增量","S39 日数"],lines)+'</section>')


def _pages(doc,rows):
    check(doc["schema"]=="HIST-24" and doc["primary"]==study.METHOD["primary"]
          and all(type(doc[k]) is int and doc[k]==0 for k in ("promotions","eliminations")),"CENTER_REPORT_SCOPE")
    for record in (doc,*rows):
        check(canonical({k:record[k] for k in LIMITS})==canonical(LIMITS),"CENTER_REPORT_LIMITS")
    check(all(date.fromisoformat(r["day"]).isoformat()==r["day"] for r in rows),"CENTER_REPORT_DAY")
    months = {m:list(part) for m,part in groupby(rows,key=lambda r:r["day"][:7])}
    order = list(months)
    check(order and order==sorted(doc["months"]),"CENTER_REPORT_MONTHS")
    monthly = {m:study.summary(part) for m,part in months.items()}
    pages = {m+".html":ui.page(m+"　均值校准",_ABOUT,_month(months[m],monthly[m]),_LIMIT,ui.links(order,i))
             for i,m in enumerate(order)}
    annual = {y:study.summary(list(part)) for y,part in groupby(rows,key=lambda r:r["day"][:4])}
    full = doc["results"]
    first = next((r["day"] for r in rows if r["active"]),None)
    warm = sum(1 for r in rows if first is None or r["day"]<first)
    sections = ['<section><h2>全开发期主项 · 主方案减同尺度零</h2>'
                f'<p>启用前积累 {warm} 个交易日。首次启用日为 {first or "—"}。'
                '正分差表示主方案对数分更高。只有启用后同格配对的结果参与评分，不能推断可交易净收益。</p></section>',
                _cards(full),_stats(full),_calendar(annual,False)]
    if "2026" in annual:
        sections += ['<section><h2>2026 年 · 已阅开发期子集</h2><p>与全期共享训练和核分记录，无独立性。</p></section>',
                     _cards(annual["2026"]),_stats(annual["2026"])]
    sections += [_checks(doc["tests"]),_calendar(monthly,True)]
    pages["index.html"] = ui.page("六分钟收益 · 均值校准",_ABOUT,"".join(sections),_LIMIT)
    return pages


def render(*,source,summary_pin,state_pin,output,verify=False):
    """Read the externally verified archive. Write new pages or byte-check the existing set."""
    from . import center_replay
    root,dest = private_dir(source),private_dir(output)
    check(type(verify) is bool and root!=dest and root not in dest.parents and dest not in root.parents
          and (verify or not any(dest.iterdir())),"CENTER_REPORT_PATH")
    doc,rows = center_replay.read_results(root,risk._pin(summary_pin),state_pin=risk._pin(state_pin))
    return ui.seal(dest,_pages(doc,rows),verify)
