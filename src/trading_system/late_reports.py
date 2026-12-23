"""Local day-by-day history pages, pinned to one prior replay and its pre-registered contrasts."""
from __future__ import annotations

from html import escape

from . import early_archive, late_archive, late_factor, late_replay, late_state
from . import replay_reports as ui, transfer_study
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read


LABELS = {"with":"加入因子","without":"去掉因子","matched":"同尺度零","zero":"原尺度零"}
GAPS = {"SHORT_SESSION_EXCLUDED":"早收","PREVIOUS_CLOSE_GAP":"相邻日收盘缺口","OPENING_GAP":"早盘缺口",
        "BASE_WARMUP":"底模预热","FACTOR_WARMUP":"因子预热","INTERRUPTED":"时序中断"}
ABOUT = ("以昨天收盘至今天 10:00 的中间价变化，检验尾盘每两分钟预测随后六分钟的增量。"
         "加入因子和去掉因子使用完全相同的风险估计。按交易日配对，每日等权。")
LIMIT = ("研究回放，不计实盘影子。缺正文时间链、历史名单与先验，h 无成熟事件，g 固定为 1。"
         "以市场自身为对象，缺可比的市场 β、真实 OFI、复权和成交成本。无晋级、淘汰或交易指令。")


def delta(v):
    return ui.fmt(v,6,signed=True)


def pct(value):
    return ui.pct(value,1) if value is not None else "—"


def _load(source,pin):
    calendar = transfer_study.dates()+late_archive.dates()+early_archive.dates()
    return _verified(source,pin,calendar,late_factor,"HIST-18",GAPS)


def _verified(source,pin,calendar,study,schema,gaps):
    root = private_dir(source)
    run = decode(private_read(root/"summary.json",pin))
    check(run["schema"]==schema and late_state.no_credit(run) and run["production_changed"] is
          run["orders"] is run["eligible"] is run["independent"] is False,"LATE_REPORT_SCOPE")
    dates = sorted(set(d[:7] for d in calendar))
    check(sorted(run["months"])==dates,"LATE_REPORT_CALENDAR")
    packs,series = {},[]
    for m in dates:
        obj = decode(private_read(root/(m+".month.json"),run["months"][m]))
        rows = obj["rows"]
        check(obj["month"]==m and [r["day"] for r in rows]==[d for d in calendar if d[:7]==m]
              and obj["head"]==rows[-1]["receipt"],"LATE_MONTH_ORDER")
        for r in rows:
            i = len(series)
            check(r["receipt"]==digest(canonical({k:v for k,v in r.items() if k!="receipt"}))
                  and r["eligible"] is False and late_state.no_credit(r)
                  and r["cutoff"]==(calendar[i-2] if i>=2 else None)
                  and r["reason"] in (None,*gaps) and 0<=r["six"]["n"]<=len(study.GRIDS["six"])
                  and r["six"]["n"]<=r["all"]["n"]==r["issued"]-r["missing"]<=len(study.SLOTS)
                  and 0<=r["missing"]<=r["issued"]<=len(study.SLOTS)
                  and (r["slope"] is None or 0<=r["slope"]<=study.METHOD["slope_limit"]),
                  "LATE_MONTH_ROW")
            series.append(r)
        check(canonical(late_replay._aggregate(rows,study.SLOTS))==canonical(obj["summary"]),"LATE_MONTH_SCORE")
        packs[m] = obj
    years = {str(y):late_replay._aggregate([r for r in series if r["day"][:4]==str(y)],study.SLOTS)
             for y in study.METHOD["sequence"]}
    check(run["head"]==series[-1]["receipt"] and canonical(years)==canonical(run["years"])
          and canonical(late_replay._aggregate(series,study.SLOTS))==canonical(run["all"]) and
          canonical(study.tests(series))==canonical(run["tests"]),"LATE_REPORT_TOTAL")
    return run,packs


def stats(summary):
    a = summary["all"]
    rows = []
    for k,lbl in LABELS.items():
        v = a["sides"][k]
        rows.append([lbl,ui.fmt(v["log"],6),ui.fmt(v["mae"]),ui.fmt(v["rmse"]),pct(v["hit"]),v["votes"],
                     pct(v["gaussian80"]),pct(v["gaussian90"]),pct(v.get("aci80")),pct(v.get("aci90")),
                     v.get("intervals","—")])
    b = summary["six"]
    return ('<section><h2>六分钟预测</h2>'+ui.table(
            ["方案","对数分","MAE · bp","RMSE · bp","方向","可判数","高斯 80","高斯 90","ACI 80","ACI 90","区间数"],
            rows)+f'<p>隔六分钟再发一次的敏感性检验有 {b["scored"]} 个结果。加入因子相对去掉因子的日均分差为 '
            +delta(b["contrasts"]["without"])+'。空白表示没有可用分母。</p></section>')


def charts(rows):
    dates = [r["day"] for r in rows]
    daily = [late_factor.summary([r]) for r in rows]
    def plot(field,pct=False):
        def get(value):
            return value*100 if pct and value is not None else value
        return [(LABELS[k],[get(a["sides"][k][field]) for a in daily]) for k in late_factor.BANDS]
    return ('<section><h2>逐日曲线</h2><div class="plots">'+
            ui.chart("对数分 · nat",dates,plot("log"))+
            ui.chart("绝对误差均值 · bp",dates,plot("mae"))+
            ui.chart("加入因子减对照 · nat",dates,[(LABELS[k],[s["contrasts"][k] for s in daily])
                     for k in late_factor.CONTRASTS],rules=[0.])+
            ui.chart("每日系数",dates,[("收缩后",[r["slope"] for r in rows])],rules=[0.])+
            ui.chart("80% 区间实际覆盖",dates,plot("aci80",True),percent=True,rules=[80.])+
            ui.chart("90% 区间实际覆盖",dates,plot("aci90",True),percent=True,rules=[90.])+
            '</div></section>')


def _details(rows,gaps=GAPS):
    data = []
    for r in rows:
        s = late_factor.summary([r])
        v = s["sides"]["with"]
        data.append([escape(r["day"]),escape(gaps.get(r["reason"],"正常")),escape(r["cutoff"] or "—"),
                     r["train_days"],escape((r["version"] or "—")[:12]),ui.fmt(r["slope"],5),r["issued"],
                     s["scored"],r["missing"],ui.fmt(v["log"],6),delta(s["contrasts"]["without"]),
                     delta(s["contrasts"]["matched"]),ui.fmt(v["mae"]),pct(v["aci80"]),pct(v["aci90"]),
                     "复核" if r["alert"] else "—"])
    return ('<section><h2>逐日模型与缺口</h2><p>训练最晚只使用前两个交易日及以前的已成熟数据。'
            '完整日可进入学习队列，截尾前可核的预测仍评分。未确认的区间留空。</p>'+
            ui.table(["交易日","状态","训练上界","拟合日数","版本","系数","发出","已核","缺结果",
                      "对数分","因子增量","对同尺度零","MAE · bp","覆盖 80","覆盖 90","警报"],data)+'</section>')


def _top(item):
    s = item["all"]
    return ui.tiles([("已核交易日",s["days"]),("核分格",s["scored"]),("加入因子减去掉因子",delta(s["contrasts"]["without"])),
                     ("加入因子减同尺度零",delta(s["contrasts"]["matched"]))])


def pages(run,months):
    order = sorted(months)
    result = {}
    for i,m in enumerate(order):
        r = months[m]
        s = r["summary"]
        result[m+".html"] = ui.page(m+"　尾盘方向检验",ABOUT,_top(s)+charts(r["rows"])+stats(s)+
            _details(r["rows"]),LIMIT,ui.links(order,i))
    totals = run["all"]
    items = [_top(totals),stats(totals)]
    primary = run["tests"]["primary"]
    check(primary=="2022_all_without","LATE_CONTRAST")
    items.append('<section><h2>预先确定的主检验</h2><p>只以中间年份加入因子相对去掉因子的日均对数分差为主。'
                 '两分钟滚动预测有重叠，按交易日聚类。BY 同时校正五年、两种间隔与三种对照。'
                 '月度分数只反映当月，不能逐月选优。较早及较晚的资料曾用于方法开发。</p></section>')
    for y,s in sorted(run["years"].items()):
        name = "主检验" if y+"_" in primary else "预热与历史复算" if int(y)<2022 else "历史延伸"
        table,links = [],[]
        for grid in ("all","six"):
            for k in late_factor.CONTRASTS:
                v = run["tests"]["reports"][y+"_"+grid+"_"+k]
                table.append(["每两分钟" if grid=="all" else "每六分钟",LABELS[k],v["paired_sessions"],
                              delta(v["mean"]),ui.fmt(v.get("t"),3),ui.fmt(v["q"],4)])
        for m in (m for m in order if m[:4]==y):
            a = months[m]["summary"]
            b = a["all"]
            links.append([ui._link(m),a["sessions"],a["base_refits"],a["refits"],a["parameter_changes"],
                          a["issued"],b["scored"],a["missing"],delta(b["contrasts"]["without"]),
                          delta(b["contrasts"]["matched"]),a["alerts"]])
        items.append('<section><h2>'+escape(y+"　"+name)+'</h2>'+
                     ui.table(["频率","对照","配对日","日均分差","t","校正 q"],table)+'</section>'+stats(s)+
                     '<section><h2>月度记录</h2>'+ui.table(["月份","交易日","底模重估","因子重估","系数变化",
                         "发出","已核","缺结果","因子增量","对同尺度零","警报天数"],links)+'</section>')
    result["index.html"] = ui.page("尾盘因子 · 六分钟预测",ABOUT,"".join(items),LIMIT)
    return result


def render(*,source,summary_pin,output,verify=False):
    root,dest = private_dir(source),private_dir(output)
    check(root!=dest and root not in dest.parents and dest not in root.parents,"LATE_REPORT_PATH")
    return ui.seal(dest,pages(*_load(root,summary_pin)),verify)
