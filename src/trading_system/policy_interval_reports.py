"""Evaluate coverage, tail cost and width without comparing unlike samples."""
from itertools import groupby

from . import policy_intervals as bands, policy_reports as base, replay_reports as ui, replay_terminal
from .core import check
from .shadow_exchange import private_dir

_NAMES = dict(reference="全日校准 · 原对照",control="原尺度 · 只用预定日",adaptive="学习尺度 · 只用预定日")
_ABOUT = ("仅比较预定声明日、同一格、同一已实现结果。分别积累 40 个完整预定日，按格末独立滚动。"
          "参考区间为原学习倍率下的全日校准。无新均值、方向或高斯分，前期回退不并入。")
_LIMIT = ("比较单位为基点，区间分越小越好。分数等于区间宽度加超出边界距离的 10 倍（80%）或 20 倍（90%）。"
          "正改善表示参考分减候选分大于零。覆盖和平均宽度按格，推断在日内取均后按日。"+base._LIMIT)


def _bands(stats):
    metrics = stats["metrics"]
    if not metrics:
        return "<section><h2>区间比较</h2><p>本期无可用配对，未以全日对照填补。</p></section>"
    rows = []
    for k in ("90","80"):
        for name in bands.TRACK:
            v = metrics[name][k]
            rows.append([_NAMES[name],k+"%",f'{v["hit"]} / {stats["n"]}',ui.pct(v["hit"],stats["n"]),
                         ui.fmt(v["width"]),v["below"],v["above"],ui.fmt(v["score"])])
    return "<section><h2>同格比较</h2>"+ui.table(
        ["方法","目标","区间内","实际覆盖","宽度","低于下界","高于上界","区间分"],rows)+"</section>"


def _test(stats,tests):
    reports = tests["reports"]
    q = tests["family"]["q_adjusted"]
    count = stats["paired"]
    check(set(reports)==set(bands.METHOD["tests"]) and tests["family"]["registered"]==4
          and tests["family"]["adjustment"]=="BY" and all(t["paired_sessions"]==count for t in reports.values()),
          "EVENT_TESTS")
    lines = []
    for key in bands.METHOD["tests"]:
        name,level = key.split("_")
        t = reports[key]
        lines.append([_NAMES[name],level+"%"+(" · 主项" if key==bands.METHOD["primary"] else ""),
                      count,ui.fmt(t["mean"],3,signed=True),ui.fmt(t.get("t"),3),ui.fmt(q.get(key),4)])
    msg = ("不足 60 个事件日，禁止晋级。" if count<60 else "仅达到样本数量，未获独立验证。")
    return f"<section><h2>配对检验</h2><p>{msg} 四项合并校正，同日三格合为一天。</p>"+ui.table(
        ["方法","区间","日","平均改善","单侧 t","BY q"],lines)+"</section>"


def _period(k,stats,link=False):
    def measure(name,field):
        return (stats["metrics"][name]["90"][field] if stats["n"] else None)
    def coverage(name):
        return ui.pct(measure(name,"hit"),stats["n"])
    return [ui._link(k) if link else k,stats["scheduled"],stats["available"],stats["paired"],stats["n"],
            coverage("reference"),coverage("control"),ui.fmt(measure("reference","width")),
            ui.fmt(measure("control","width")),ui.fmt(stats["gain"],2,signed=True)]


def _comparison(title,lines):
    return '<section><h2>'+title+'</h2>'+ui.table(
        ["期间","预定","有结果","配对日","格","对照覆盖","主项覆盖","对照宽度","主项宽度","分数改善"],lines)+'</section>'


def _daily(rows):
    lines = []
    for r in rows:
        if r["status"]=="quarantine":
            state = "隔离"
        elif r["status"]!="scheduled":
            state = "非预定"
        elif not r["scored"]:
            state = "缺结果"
        elif not r["active"]:
            state = "积累中"
        else:
            state = "有配对"
        lines.append([r["day"],state,r["n"],len(r["grades"]),"是" if r["full"] else "—",
                      "已更新" if r["matured"] else "—",r["through"] or "—",r["version"][:10]])
    return ("<section><h2>逐日处理</h2><p>完整日收盘后进入队列，最早隔一个交易日用于重估。"
            "不完整日只计已知结果。更新列记在实际释放日。</p>"+ui.table(
                ["交易日","用途","已成熟","配对格","入队","滞后更新","历史截至","版本"],lines)+"</section>")


def _plots(rows):
    scheduled = [r for r in rows if r["status"]=="scheduled" and r["active"]]
    if not scheduled:
        return ""
    dates = [r["day"] for r in scheduled]
    metrics = [bands.aggregate(r["grades"]) for r in scheduled]
    def values(name,field):
        return [(m[name]["90"][field]*(100 if field=="coverage" else 1)) if m else None for m in metrics]
    charts = []
    for title,field in (("覆盖率 · 90%","coverage"),("平均宽度 · bp","width"),("平均区间分 · bp","score")):
        charts.append(ui.chart(title,dates,[(_NAMES[n],values(n,field)) for n in ("reference","control")],
                      percent=field=="coverage",rules=(90.,) if field=="coverage" else ()))
    return ('<section><h2>启用后的预定日</h2><p>横轴只列预定日。缺结果处断开。单日最多三格。</p>'
            '<div class="plots">'+"".join(charts)+'</div></section>')


def _pages(doc,rows):
    replay_terminal.limits(doc,bands.LIMITS)
    check(doc["schema"]==bands.METHOD["schema"] and doc["primary"]==bands.METHOD["primary"] and
          all(type(doc[k]) is int and doc[k]==0 for k in ("promotions","eliminations")),"EVENT_SCOPE")
    def groups(n):
        return {k:list(g) for k,g in groupby(rows,key=lambda r:r["day"][:n])}
    months,years = groups(7),groups(4)
    keys = list(months)
    check(keys==sorted(doc["months"]) and bool(keys),"EVENT_MONTHS")
    pages = {}
    for i,(month,part) in enumerate(months.items()):
        summary = bands.summary(part)
        events = [_period(r["day"],bands.summary([r])) for r in part if r["status"]=="scheduled"]
        content = _bands(summary)+(_comparison("逐日 · 90%",events) if events else "")+_daily(part)
        pages[month+".html"] = ui.page(month+"　事件条件区间",_ABOUT,content,_LIMIT,ui.links(keys,i))
    stats = doc["results"]
    header = ui.tiles([("预定日",stats["scheduled"]),("满窗前预定日",stats["warmup"]),
                       ("有区间配对的日",stats["paired"]),("六分钟配对",stats["n"])])
    content = header+_bands(stats)+_test(stats,doc["tests"])+_plots(rows)
    content += _comparison("逐年 · 90% · 描述性",[_period(k,bands.summary(v)) for k,v in years.items()])
    content += _comparison("逐月 · 90% · 点击进入",[_period(k,bands.summary(v),True) for k,v in months.items()])
    pages["index.html"] = ui.page("声明窗口的区间校准",_ABOUT,content,_LIMIT)
    return pages


def render(*,source,summary_pin,output,verify=False):
    source,output = private_dir(source),private_dir(output)
    check(output!=source and output not in source.parents and source not in output.parents and type(verify) is bool
          and (verify or not any(output.iterdir())),"EVENT_OUTPUT")
    return ui.seal(output,_pages(*bands.read_results(source,summary_pin)),verify)
