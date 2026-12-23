"""Private stock calibration report. Verify by re-execution before reading any aggregate."""
from html import escape
from pathlib import Path

from . import replay_reports as ui, stock_scale_replay as run
from .core import check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp


def read(refs):
    """Caller supplies independent witness, summary and terminal pins, never from the report."""
    args,summary,state,path,receipt = refs
    check(set(args)=={"plan","pin","source","output"},"STOCK_ARGS")
    proof = decode(private_read(path,run._pin(receipt)))
    plan,dates = run._bind(**args)
    code = {m.__name__:digest(Path(m.__file__).read_bytes()) for m in (run,run.scale,run.metrics,run.beta)}
    check(instant(plan["registered_at"])<=instant(proof["checked"])<=instant(timestamp()),
          "STOCK_WITNESS_TIME")
    run._same(proof,dict(checked=proof["checked"],seconds=proof["seconds"],cpu_seconds=proof["cpu_seconds"],
                    dates=dates[61:],days_prior_to_labels=39,restricted_files=119,code=code,plan=args["pin"],
                    scope=run.LIMITS,model_version=run._pin(proof["model_version"]),summary=run._pin(summary),
                    state=run._pin(state),first_run=run._pin(proof["first_run"])))
    last = run.restore(summary_pin=summary,state_pin=state,**args)
    check(last["version"]==proof["model_version"], "STOCK_WITNESS")
    root = args["output"]
    doc = decode(private_read(root/"summary.json",summary))
    books = [decode(private_read(root/(month+".month.json"),pin))
             for month,pin in sorted(doc["months"].items())]
    rows = [r for b in books for r in b["rows"]]
    check([r["day"] for r in rows]==dates[61:] and [r["through"] for r in rows]==dates[59:98],
          "STOCK_WITNESS_DATES")
    return doc,books,proof


_ARMS = dict(primary="主方案",base="原预测",matched_zero="同风险零",matched_beta="同风险市场 β",
             fast="收缩较弱",slow="收缩较强",base_zero="旧风险零",base_beta="旧风险市场 β",zero_native="旧零原尺度")
_INTRO = ("先封存各股的六分钟预测，再核收盘结果。研究只调整波动率，不改变预测方向。"
          "每个点使用前两交易日及以前的分钟历史。历史开发段已阅，不计入真实影子或独立验证。")
_FOOT = ("HistoricalData.net 免费评估样件。仅限本人本机评估。按纽约交易时钟，采用未复权原价。"
         "缺当时名单、完整新闻、板块分钟、真实订单流和成本证据。无事件曲线或权重表更新，未晋级或淘汰因子。"
         "未满 120 日，仅报高斯区间。")


def _pct(r):
    return "—" if r is None else f"{r:.2%}"


def _diff(row,k):
    s = row["side"]
    return s["primary"]["log_score"]-s[k]["log_score"]


def _cells(row):
    if not row:
        return ["—"]*9
    p = row["side"]["primary"]
    return [row["n"],row["active_n"],ui.fmt(p["log_score"],5),
            *(ui.fmt(_diff(row,k),6,signed=True) for k in ("base","matched_zero","matched_beta")),
            ui.fmt(p["mae"]),_pct(p["coverage80"]),_pct(p["coverage90"])]


_HEADER = ["核对格","生效格","对数分","Δ 原","Δ 同风险零","Δ 同风险 β","MAE","80% 实际","90% 实际"]


def _tables(totals):
    out = []
    for grid,label in (("all","两分钟格末"),("fixed6","每六分钟一次")):
        value = totals[grid]
        if not value:
            out.append(f"<section><h2>{label}</h2><p>缺少配对。</p></section>")
            continue
        cells = []
        for key,name in _ARMS.items():
            s = value["side"][key]
            cells.append([name,ui.fmt(s["log_score"],6),ui.fmt(s["mae"],4),ui.fmt(s["rmse"],4),
                          _pct(s["hit_rate"]),f'{s["hits"]:,} / {s["votes"]:,}' if s["votes"] else "—",
                          *(_pct(s["coverage"+q]) for q in ("80","90")),
                          *(ui.fmt(s[k+q]) for k in ("width","score") for q in ("80","90"))])
        out.append(f'<section><h2>{label}　{value["days"]} 日 · {value["n"]:,} 格</h2>'
                   '<p>对数分越高越好。误差、宽度与区间分用基点，区间分越低越好。先日内平均，再按日等权。'
                   '方向按实际与预测都不为零的格汇总。缺数据不计，六分钟抽格从纽约 10:00 起按时钟对齐。</p>'
                   +ui.table(["方案","对数分","MAE","RMSE","方向","命中 / 有效","80% 实际","90% 实际",
                              "80% 宽","90% 宽","80% 区间分","90% 区间分"],cells)+'</section>')
    return "".join(out)


def _charts(rows):
    days = [r["day"] for r in rows]
    series = ("primary","base","matched_zero","matched_beta")
    def chart(title,key,*,pct=0,arms=series):
        values = [(_ARMS[k],[(100 if pct else 1)*r["all"]["side"][k][key] if r["all"] else None
                            for r in rows]) for k in arms]
        return ui.chart(title,days,values,percent=bool(pct),rules=(pct,) if pct else ())
    def gain(title,keys):
        return ui.chart(title,days,[("相对"+_ARMS[k],[_diff(r["all"],k) if r["all"] else None for r in rows])
                                   for k in keys],rules=(0,))
    return ('<section class="plots">'+chart("逐日对数分","log_score")
            +gain("相对原风险的分差",("base",))+gain("同风险对照的分差",("matched_zero","matched_beta"))
            +chart("MAE · bp","mae",arms=("primary","matched_zero","matched_beta"))
            +chart("80% 覆盖","coverage80",pct=80,arms=series[:2])
            +chart("90% 覆盖","coverage90",pct=90,arms=series[:2])
            +chart("90% 宽度 · bp","width90",arms=series[:2])
            +chart("90% 区间分 · bp","score90",arms=series[:2])+'</section>')

def _pages(doc,books):
    keys = [r["month"] for r in books]
    rows = [r for b in books for r in b["rows"]]
    files = {}
    for i,book in enumerate(books):
        details = []
        for r in book["rows"]:
            c = r["counts"]
            details.append([r["day"],escape(r["version"][:12]),r["through"],r["active"],
                           *(c[k] for k in ("short_window","gap_slots","issued","unmatched","labels_missing")),
                           *_cells(r["all"])])
        main = (_charts(book["rows"])+_tables(book["totals"])
                +'<section><h2>逐日对账</h2><p>版本随历史变化。缺窗、数据断档与缺标签分别统计。'
                '不足十个完整参考日的成员回退旧风险，不增加生效格。</p>'
                +ui.table(["日期","版本","训练截止","启用成员","缺窗","中断","签发","未配对","缺结果",*_HEADER],
                          details)+'</section>')
        files[keys[i]+".html"] = ui.page(keys[i]+"　个股波动",_INTRO,main,_FOOT,ui.links(keys,i))
    total = doc["totals"]
    a = total["all"]
    family = doc["family"]
    month = [[ui._link(b["month"]),b["totals"]["days"],*_cells(b["totals"]["all"])] for b in books]
    tests = []
    for key,r in doc["comparisons"].items():
        grid,side,k = key.split("_",2)
        q = family["q_adjusted"].get(key)
        tests.append(["两分钟" if grid=="all" else "六分钟",_ARMS[side],_ARMS[k],r["paired_sessions"],
                      ui.fmt(r.get("mean"),6,signed=True),ui.fmt(r.get("t"),3),
                      "—" if q is None else f"{q:.5g}"])
    headlines = ui.tiles([("开发交易日",total["days"]),("风险重估",doc["reestimates"]),
                          ("已核对",f'{a["n"]:,} 格' if a else "—"),("影子计日","0")])
    body = (headlines+'<section><h2>按月回看</h2><p>点击月份看逐日曲线和缺口。Δ 表示主方案减对照。'
            '同风险对照使用主方案的区间尺度，用来判断收益均值是否有用。</p>'
            +ui.table(["月份","日数",*_HEADER],month)+'</section>'+_charts(rows)+_tables(total)
            +'<section><h2>按交易日配对检验</h2><p>主检验固定为两分钟格末主方案对原预测。'
            f'登记 {family["registered"]} 项，{family["test_count"]} 项可计算。两种网格共同作 BY 校正。'
            '已阅开发期少于 60 个样本外交易日，不满足晋级条件。</p>'
            +ui.table(["时钟","方案","对照","配对日","分差","t","校正 q"],tests)+'</section>')
    files["index.html"] = ui.page("个股波动与六分钟预测",_INTRO,body,_FOOT)
    return files


def render(refs,output,*,verify=False):
    dest = private_dir(output)
    args = refs[0]
    for root in (args["output"],*(args["source"][k] for k in ("factors","minute","output"))):
        check(dest!=root and dest not in root.parents and root not in dest.parents,"STOCK_REPORT_PATH")
    check(type(verify) is bool and (verify or not any(dest.iterdir())),"STOCK_REPORT_EXISTS")
    doc,books,_ = read(refs)
    return ui.seal(dest,_pages(doc,books),verify)
