"""HIST-22. Static study pages from the sealed replay. No tape or event text."""
from itertools import groupby

from . import policy_replay, policy_windows as w, replay_reports as ui, risk_reports
from .core import check
from .shadow_exchange import private_dir

_INTRO = ("纽约时间 14:00 预定声明。13:56、13:58 和 14:00 各预测随后六分钟的市场中间报价收益。"
          "仅依据事前日程，未确认实际发布时刻，不读事后内容，不含 14:30 记者会。")
_LIMIT = ("已阅历史研究。无同期实收凭据、独立盲测或前瞻验证。缺个股、独立市场 β 和真实 OFI，"
          "不估事件 h，不调整 g。报价无法证明成交或扣费收益。不晋级、无订单，正式影子计日为 0。")
_METHOD = ("只调整波动率，均值和方向保持不变。学习方案只用前两个交易日及更早的完整预定日，"
           "最近最多 60 次，向固定 1.5 倍收缩。未满 15 次回退至 1.5 倍。普通日沿用原风险。")
_GROUPS = {"announced":"预定日","active":"其中学习已启用","advance":"提前 4 或 2 分钟",
           "boundary":"14:00 整点","ordinary":"同钟普通日"}
_NAMES = {"control":"原风险","fixed":"固定 1.5×","adaptive":"学习方案"}
_TESTS = dict(fixed_vs_control="固定 − 原风险 · 主项",adaptive_vs_control="学习 − 原风险",
              adaptive_vs_fixed="学习 − 固定",fixed_vs_zero="固定 − 原尺度零",
              fixed_vs_matched="固定 − 同尺度零",adaptive_vs_matched="学习 − 同尺度零",
              earlier_fixed="只看提前 · 固定 − 原风险",at_boundary="只看整点 · 固定 − 原风险",
              lower_fixed="固定 1.25× − 原风险",higher_fixed="固定 2× − 原风险",
              adaptive_active="启用后 · 学习 − 固定",active_vs_control="启用后 · 学习 − 原风险")


def _diff(value):
    if value is None:
        return "—"
    label = f"{value:+.2e}" if 0 < abs(value) < 5e-7 else ui.fmt(value,6,signed=True)
    return '<span class="'+("pos" if value>0 else "neg" if value<0 else "")+'">'+label+'</span>'


def _days(stats,key):
    return (stats["groups"][key] or {}).get("days",0)


def _coverage(stats,k,mode):
    b = stats["bands"][k][mode]
    return " / ".join(ui.pct(b[q]["coverage"],1) for q in ("80","90")) if b else "—"


def _summary(s):
    rows = []
    for key,name in _GROUPS.items():
        g = s["groups"][key]
        if not g:
            rows.append([name,0,0,"—","—","—","—","—"])
            continue
        rows.append([name,g["days"],g["n"],_diff(g["delta"]),_diff(g["adaptive"]),_diff(g["learned"]),
                     ui.fmt(g["mae"]),ui.pct(g["hits"],g["votes"])])
    return ('<section><h2>按日程分组</h2><p>预定日下的启用、提前和整点是子集，不能相加。'
            '对数分差按有结果日等权，正值表示左侧较好。MAE 按已核格，方向排除任一为零的格。'
            '隔离日不参与比较。</p>'+ui.table(["范围","可核日","格","固定 − 原","学习 − 原","学习 − 固定",
                                             "MAE · bp","方向命中"],rows)+'</section>')


def _period(rows):
    """Month boundaries are enforced by the caller. Return only this period's figures."""
    s = w.summary(rows)
    daily = [(r,w.aggregate([r],"announced" if r["status"]=="scheduled" else "ordinary")) for r in rows]
    cards = ui.tiles([("预定日 · 可核 / 日程",f'{_days(s,"announced")} / {s["scheduled"]}'),
                      ("学习启用且可核",_days(s,"active")),("同钟普通日 · 可核",_days(s,"ordinary")),
                      ("隔离日",s["censored"]),("反馈纳入 / 倍率变化",f'{s["updates"]} / {s["changes"]}')])
    tables = []
    for status,name in (("scheduled","预定日"),("ordinary","同钟普通日")):
        part = [(r,g) for r,g in daily if r["status"]==status]
        if not part:
            continue
        lines = []
        for r,g in part:
            if not g:
                lines.append([r["day"],"无配对",0,"—","—","—","—","—","—"])
                continue
            for k,arm in _NAMES.items():
                logs = g["logs"]
                match = {"control":"zero","fixed":"matched","adaptive":"matched_adaptive"}[k]
                lines.append([r["day"],arm,g["n"],ui.fmt(logs[k],6),
                              _diff(w.difference(r["grades"],k,"control")) if k!="control" else "基准",
                              _diff(w.difference(r["grades"],k,match)),
                              _coverage(g,k,"gaussian"),g["calibrated"],_coverage(g,k,"aci")])
        tables.append('<section><h2>'+name+' · 逐日核分</h2><p>同尺度零保留本行波动率并将收益均值设为零。'
                      '高斯覆盖按已核格，ACI 按实际有区间的格。破折号表示无分母。</p>'+
                      ui.table(["日期","方案","已核格","对数分 · nat","减原风险","减同尺度零",
                                "高斯 80 / 90","ACI 格","ACI 80 / 90"],lines)+'</section>')
    ledger = []
    for r in rows:
        state = {"ordinary":"普通","scheduled":"预定","quarantine":"隔离"}[r["status"]]
        if state=="预定":
            state += " · "+("学习" if r["active"] else "回退")
        ledger.append([r["day"],state,risk_reports._GAPS[r["reason"]],r["issued"],len(r["missing"]),
                       len(r["grades"]),r["n"],ui.fmt(r["scale"],4) if r["status"]=="scheduled" else "—",
                       "是" if r["matured"] else "否","是" if r["changed"] else "否","是" if r["alarm"] else "否"])
    history = ('<section><h2>全部交易日 · 时钟与缺口</h2><p>缺标签只计已发未核。隔离日仅列原始计数，'
               '日程证据冲突，不计入预定或普通组。倍率是当日预定方案参数，未发出不算有效。</p>'+
               ui.table(["日期","状态","行情","发出","缺标签","已核","成熟日","倍率","新增反馈","倍率变化","警示"],ledger)+'</section>')
    return cards+_summary(s)+_plots(daily)+history+"".join(tables)


def _plots(daily):
    plots = []
    years = len({r["day"][:4] for r,_ in daily})>1
    for status,label in (("scheduled","预定日"),("ordinary","同钟普通日")):
        part = [(r,g) for r,g in daily if r["status"]==status]
        if not part:
            continue
        dates = [r["day"][2:7] if years else r["day"] for r,_ in part]
        series = [(title,[g["logs"][k] if g else None for _,g in part]) for k,title in _NAMES.items()]
        plots.append(ui.chart(label+" · 日均对数分（nat）",dates,series))
        if status=="scheduled":
            scales = [(name,[({"control":1.,"fixed":1.5,"adaptive":r["scale"]}[k] if r["issued"] else None)
                             for r,_ in part]) for k,name in _NAMES.items()]
            plots.append(ui.chart("预定日 · 已发波动倍率",dates,scales))
    return ('<section><h2>逐日对照</h2><p>'+_METHOD+'横轴按组内日期排列，重合的数值仅见一条线。</p>'
            '<div class="plots">'+"".join(plots)+'</div></section>') if plots else ""


def _tests(stats,tests):
    family = tests["family"]
    active = _days(stats,"active")
    check(set(tests["reports"])==set(w.TESTS)==set(_TESTS) and family["registered"]==12
          and family["adjustment"]=="BY","POLICY_REPORT_TESTS")
    def probability(value):
        return "&lt;0.00001" if value is not None and value<1e-5 else ui.fmt(value,5)
    rows = []
    for k,title in _TESTS.items():
        r = tests["reports"][k]
        days = r["paired_sessions"]
        check(days==_days(stats,w.TESTS[k][0]),"POLICY_REPORT_PAIRED")
        rows.append([title,days,len(r["excluded_sessions"]),_diff(r["mean"]),ui.fmt(r.get("t"),3),
                     probability(r.get("p_raw")),probability(family["q_adjusted"].get(k))])
    msg = f"还差 {60-active} 日。" if active<60 else "只达到样本数量要求，不代表检验通过。"
    return ('<section><h2>学习倍率 · 有效样本门槛</h2>'
            f'<b><em>{active} / 60 个预定日</em></b><p>'+msg+
            f'仅计学习已启用且有配对的预定日。另有 {_days(stats,"announced")-active} 个配对日用固定倍率回退，'
            '只参与全期比较，不能用于补足门槛。'
            '同日三个重叠窗口只算一天。</p></section>'
            f'<section><h2>登记 12 项 · 可检验 {family["test_count"]} 项</h2>'
            '<p>按预定日聚合的单侧配对检验，BY 校正。剔除数以全部预定日为起点。'
            '无标准误时不报告 t、p 或 q。</p>'+
            ui.table(["比较","有效日","剔除日","日均分差","t","单侧 p","BY q"],rows)+'</section>')


def _periods(title,groups,months=False):
    lines = []
    for key,rows in groups.items():
        s = w.summary(rows)
        g = s["groups"]["announced"] or {}
        lines.append([ui._link(key) if months else key,s["scheduled"],_days(s,"announced"),
                      _days(s,"active"),_days(s,"ordinary"),s["censored"],_diff(g.get("delta")),
                      _diff(g.get("adaptive")),_diff(g.get("matched"))])
    return ('<section><h2>'+title+'</h2>'+ui.table(["期间","预定","可核预定","学习可核","可核普通","隔离",
            "固定 − 原","学习 − 原","固定 − 同尺度零"],lines)+'</section>')


def _pages(doc,rows):
    check(doc["schema"]=="HIST-22" and doc["independent"] is False and doc["primary"]=="fixed_vs_control"
          and all(doc[k] is False for k in ("orders","eligible","production","holdout_access"))
          and all(type(doc[k]) is int and doc[k]==0 for k in ("day_credit","promotions","eliminations")),
          "POLICY_REPORT_SCOPE")
    def groups(length):
        return {k:list(g) for k,g in groupby(rows,key=lambda r:r["day"][:length])}
    months,years = groups(7),groups(4)
    keys = list(months)
    check(keys and sorted(doc["months"])==keys,"POLICY_REPORT_MONTHS")
    pages = {k+".html":ui.page(k+"　预定声明与波动率",_INTRO,_period(months[k]),_LIMIT,ui.links(keys,i))
             for i,k in enumerate(keys)}
    events = [(r,w.aggregate([r],"announced")) for r in rows if r["status"]=="scheduled"]
    stats = doc["results"]
    content = (_tests(stats,doc["tests"])+_summary(stats)+_plots(events)+
               _periods("逐年 · 仅作描述",years)+_periods("逐月 · 点击月份查看单日",months,True))
    pages["index.html"] = ui.page("预定声明窗口 · 六分钟波动率",_INTRO,content,_LIMIT)
    return pages


def render(*,source,summary_pin,output,verify=False):
    """Publish to an empty private directory or verify every page in place."""
    root,dest = private_dir(source),private_dir(output)
    check(type(verify) is bool and root!=dest and root not in dest.parents and dest not in root.parents
          and (verify or not any(dest.iterdir())),"POLICY_REPORT_PATH")
    doc,rows = policy_replay.read_results(root,risk_reports._pin(summary_pin))
    return ui.seal(dest,_pages(doc,rows),verify)
