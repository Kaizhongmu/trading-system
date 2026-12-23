"""Local HIST-19 monthly pages. Always present the original comparison, including empty periods."""
from __future__ import annotations

from collections import Counter
from html import escape

from . import flow_archive, flow_factor, late_reports as view, replay_reports as ui
from .core import check
from .shadow_exchange import private_dir

ABOUT = ("每两分钟比较未来六分钟的预测。成交方向取刚结束六分钟内，有符号股数按每个五秒末中间价估算的净额符号。"
         "只取已结束的桶，时段均值与拟合参数最晚到前两个交易日。这个代理无法衡量真实委托簿失衡。")
GAPS = dict(view.GAPS,FLOW_OR_HISTORY_GAP="成交信号或同期历史有缺口")
LIMIT = (view.LIMIT+" 成交量只进入研究候选。按月冻结，不根据本月成绩调换方向。"
         "停报保留，拟合和区间只从完整反馈更新。")


def notes(rows,summary):
    counts = Counter()
    for r in rows:
        counts.update(r["flow"])
    valid = sum(v for k,v in counts.items() if k.startswith("VALID_"))
    sessions = summary["sessions"]
    regular = sum(r["regular"] for r in rows)
    messages = [
        ["日历与新闻",f'{sessions} 个交易日，常规日 {regular} 个。检查 {summary["checkpoints"]} 个截止点和 '
                      f'{summary["cycles"]} 个名单及评分周期。同期资料缺失，先验卡与事件曲线未估计。'],
        ["价格底模",f'拟合 {summary["base_refits"]} 次，发出 {summary["base_issued"]} 格，'
                    f'核分 {summary["base_n"]} 格。缺标签的格子不计入误差。'],
        ["信号覆盖",f'常规日 {summary["opportunities"]} 格，读到 {sum(counts.values())} 格，净额可判断 {valid} 格。'
                    f'相抵 {counts["VALID_ZERO"]} 格按规则记非正。完成时段中心化 {sum(r["centered"] for r in rows)} 格。'],
        ["因子与复盘",f'重估 {summary["refits"]} 次，系数数值改变 {summary["parameter_changes"]} 次。'
                     f'入队后可用训练日 {summary["trained_pairs"]} 个，已纳入区间反馈 {summary["feedback"]} 格。'
                     f'警报 {summary["alerts"]} 天，晋级与淘汰均为零。'],
        ["缺口",f'可发格中无结果 {summary["missing"]} 格。成交额空窗 {counts["EMPTY"]} 格，'
                f'全部中点成交 {counts["MIDPOINT_ONLY"]} 格，非法、缺失或溢出 '
                f'{counts["INVALID"]+counts["TRUNCATED"]+counts["OVERFLOW"]} 格。']
    ]
    return '<section><h2>输入与复盘</h2>'+ui.table(["项目","记录"],messages)+'</section>'


def month(m,pack,nav=""):
    rows,s = pack["rows"],pack["summary"]
    check(pack["month"]==m and all(r["day"][:7]==m for r in rows),"FLOW_MONTH_KEY")
    return ui.page(m+"　成交方向增量",ABOUT,view._top(s)+notes(rows,s)+view.charts(rows)+
                   view.stats(s)+view._details(rows,GAPS),LIMIT,nav)


def family_note(family):
    n,k = family["registered"],family["test_count"]
    check(family["adjustment"]=="BY" and type(n) is type(k) is int
          and n==18 and 0<=k<=n and k==len(family["q_adjusted"])
          and len(family["unavailable"])==n-k
          and not (family["q_adjusted"].keys() & family["unavailable"].keys()),"FLOW_FAMILY")
    return (f'按交易日聚类，三年、两种间隔、三种对照共登记 {n} 项。'
            f'其中 {k} 项可检验并进入 BY 校正，{n-k} 项不可检验，校正值留空。')


def pages(run,packs):
    order = sorted(packs)
    result = {m+".html":month(m,packs[m],ui.links(order,i)) for i,m in enumerate(order)}
    allrows = [r for m in order for r in packs[m]["rows"]]
    s = run["all"]
    main = run["tests"]["primary"]
    check(main==flow_factor.METHOD["primary"]=="2019_all_without","FLOW_CONTRAST")
    items = [view._top(s),notes(allrows,s),view.stats(s),
             '<section><h2>事前锁定的比较</h2><p>2017 年预热并开始滚动，2018 年为开发段，'
             '2019 年以加入成交方向减去未加信号的模型为主检验。两组使用相同风险尺度。'
             '另列同尺度零与原尺度零。日均对数分按有配对的交易日等权，误差与覆盖率按格数。'
             +family_note(run["tests"]["family"])+
             '当日点预测不会读取收盘标签。历史资料是事后重建，不能替代实收前瞻。</p></section>']
    for y,a in sorted(run["years"].items()):
        tests = []
        for grid in ("all","six"):
            for k in ("without","matched","zero"):
                v = run["tests"]["reports"][y+"_"+grid+"_"+k]
                tests.append(["两分钟" if grid=="all" else "六分钟",view.LABELS[k],v["paired_sessions"],
                              view.delta(v["mean"]),ui.fmt(v.get("t"),3),ui.fmt(v["q"],4)])
        links = []
        for m in (k for k in order if k[:4]==y):
            b = packs[m]["summary"]
            c = b["all"]
            links.append([ui._link(m),b["sessions"],b["base_n"],b["refits"],b["parameter_changes"],
                          c["scored"],b["missing"],view.delta(c["contrasts"]["without"]),
                          view.delta(c["contrasts"]["matched"]),view.pct(c["sides"]["with"]["aci90"])])
        items += ['<section><h2>'+escape(y)+' 年检验</h2>'+ui.table(
            ["步长","对照","配对日","平均分差","t","校正 q"],tests)+'</section>',view.stats(a),
            '<section><h2>每月账单</h2>'+ui.table(
            ["月份","交易日","底模核分","因子重估","系数变化","配对数","缺标签","信号增量","同尺度零分差","90% 覆盖"],links)+'</section>']
    result["index.html"] = ui.page("成交方向 · 六分钟预测",ABOUT,"".join(items),LIMIT)
    return result


def render(*,source,summary_pin,output,verify=False):
    root,dest = private_dir(source),private_dir(output)
    check(root!=dest and root not in dest.parents and dest not in root.parents,"FLOW_REPORT_PATH")
    data = view._verified(root,summary_pin,flow_archive.dates(),flow_factor,"HIST-19",GAPS)
    return ui.seal(dest,pages(*data),verify)
