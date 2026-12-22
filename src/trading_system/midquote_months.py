"""Reconcile sealed historical midpoint forecasts to same-date news observations."""
from __future__ import annotations

from bisect import bisect_right
from html import escape

from . import midquote_fit as fit, replay_reports as report
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_read

_REASON = {None: "完整", "NO_ARCHIVE": "当日缺档", "SHORT_TAPE": "记录提前结束",
           "SOURCE_TRUNCATED": "原档截断", "TIME_DISCONTINUITY": "时点断档",
           "INVALID_MIDPOINT": "报价无效", "ABRUPT_MIDPOINT": "报价突变",
           "EXTREME_SPREAD": "价差异常", "UNVERIFIED_DEPTH": "深度缺失",
           "UNVERIFIED_SPREAD": "价差缺失", "EMBARGO_METADATA_ONLY": "只核元数据",
           "HALT_OR_UNKNOWN": "停牌状态", "DEPTH_TRUNCATED": "深度截断"}


def annotations(*, news, session, forecast, review):
    """A news observation can be noted only after its receipt. It is not a feature."""
    start, stop = instant(session["open_at"]), instant(session["close_at"])
    keyed = {x["slot_end"]: "actual_bps" in x for x in review["results"]}
    issued = [instant(r["slot_end"]) for r in forecast["records"] if r["status"] == "issued"]
    check(issued == sorted(set(issued)) == [instant(k) for k in keyed], "MID_NEWS_ORDER")
    check(all(start < t < stop for t in issued), "MID_NEWS_TIME")
    mapping = {}
    seen, late = [], []
    for stamp, row in news.rows:
        if stamp > stop:
            break
        if stamp < start or row["evidence_level"] != "headline":
            continue
        seen.append(row["source_sha256"])
        n = bisect_right(issued, stamp)
        if n == len(issued):
            late.append(row["source_sha256"])
            continue
        check(stamp < issued[n], "MID_NEWS_LEAK")
        mapping.setdefault(issued[n].isoformat(), []).append(row["source_sha256"])
    paired = {instant(k) for k, v in keyed.items() if v}
    return dict(observations=len(seen), unusable=len(late), assigned=len(seen)-len(late),
                first_later_window={k: len(v) for k, v in mapping.items()},
                paired_windows=sum(instant(k) in paired for k in mapping),
                audit=digest(canonical([seen, mapping, late])), used_for_features=False)


def reconcile(*, folder, summary_pin, schedule, news, previous, previous_pin, load_day):
    trial = decode(private_read(folder/"summary.json", summary_pin))
    check(trial["quality_revision"] == "S57" and not trial["independent_test"] and
          not trial["eligible"] and not trial["released"] and trial["day_credit"] == 0 and
          digest(canonical(previous)) == previous_pin and not previous["issued"]
          and not previous["eligible"] and not previous["day_credit"], "MID_MONTH_SCOPE")
    sessions = {i["session"]["session_date"]: i for i in schedule}
    references = {r["day"]: r["pin"] for r in previous["days"]}
    days = trial["days"]
    check(len(days) == 225 and [d["day"] for d in days] == sorted({d["day"] for d in days}),
          "MID_MONTH_INDEX")
    dates, by_month, history = {}, {}, {}
    for item in days:
        day = item["day"]
        cal = sessions[day]
        evidence = load_day(day, references[day])
        check(evidence["day"] == day and evidence["issued"] == 0, "MID_EQUITY_SCOPE")
        point, = [p for p in cal["checkpoints"] if p["version"] == "v1"]
        check(instant(point["cutoff_at"]) < instant(cal["session"]["open_at"]), "MID_CUTOFF")
        forecast = decode(private_read(folder/(day+".forecast.json"),item["forecast_sha256"]))
        review = decode(private_read(folder/(day+".review.json"),item["review_sha256"]))
        check(forecast["day"] == review["day"] == day and
              review["forecast_sha256"] == item["forecast_sha256"], "MID_MONTH_PAIR")
        alerts, factors = [], {}
        if item["factors_sha256"]:
            f = decode(private_read(folder/(day+".factors.json"),item["factors_sha256"]))
            check(f["day"] == day and f["forecast_sha256"] == item["forecast_sha256"],
                  "MID_MONTH_FACTOR")
            factors = f["factors"]
            alerts = [k for k in factors if factors[k]["diagnostic"]["shadow_alert"]]
        tags = annotations(news=news, session=cal["session"], forecast=forecast, review=review)
        values = [r for r in review["results"] if "actual_bps" in r]
        daily = fit._day(values, item["phase"] == "development")
        check(canonical(fit._metrics({day:daily})) == canonical(item["metrics"]), "MID_DAY_SCORE")
        history[day] = daily
        dates[day] = dict(item, prior_cutoff=point["cutoff_at"], prior_titles=evidence["titles"],
                          prior_bodies=evidence["source_evidence"], prior_events=evidence["approved_events"],
                          cycles=evidence["cycles"], actual_news=tags, alerts=alerts, cumulative_factors=factors)
        by_month.setdefault(day[:7], []).append(day)
    months = {}
    for m, ds in by_month.items():
        groups = {}
        for phase in ("development", "frozen"):
            rows = {d:history[d] for d in ds if dates[d]["phase"] == phase}
            if rows:
                groups[phase] = fit._metrics(rows)
        months[m] = dict(days=[dates[d] for d in ds], scores=groups, source=summary_pin, audit=previous_pin,
                         issuer_forecasts=0, formal=False, day_credit=0, published=False)
    return trial, months


def _side_stats(q):
    if not q["observations"]:
        return ["—"]*9
    side = q["model"]
    zero = q["differences"]["zero"]
    other = q["differences"]["intercept"]
    return [q["observations"], report.fmt(side["mean_log_score"], 4),
            report.fmt(zero["mean_daily_log_gain_nats"], 6, signed=True),
            report.fmt(other["mean_daily_log_gain_nats"], 6, signed=True),
            report.fmt(side["mae_bps"], 4), report.fmt(zero["mae_bps"], 5, signed=True),
            report.pct(side["direction_hits"], side["direction_total"]),
            report.pct(side["covered_80"], q["observations"]),
            report.pct(side["covered_90"], q["observations"])]


_HEAD = ["配对格", "对数分", "Δ 零", "Δ 截距", "MAE", "Δ 零", "方向", "80% 实际", "90% 实际"]
_INTRO = ("市场 ETF 中间价，2 分钟格末预测随后 6 分钟合计对数收益。仅作隔离异常后的复算。"
          "此价格不能替代真实成交、个股或板块，市场自身 β 对照不适用。历史预测不计入真实影子。")
_NOTE = ("Δ 为模型减基准。对数分按日等权，越高越好。MAE 按格汇总，单位为基点，越低越好。"
         "零收益和仅截距基准各用自己的训练残差尺度。区间为高斯区间，未作 ACI。")
_FOOT = ("来源为 Stefan Voigt 发布的市场 ETF 五秒汇总档，数据卡标注 MIT。"
         "仅供本机研究。图表按纽约时钟。缺值留空，未经实时接收或成交验证。")
_DEFECT = ("S57　首轮未拦截正数异常报价，训练尺度受影响。原件与原结果保留并隔离。"
           "复算从价差达到 10,000 bp 或相邻五秒中间价跳变达到 20% 的首个时点起停用。"
           "保留此前预测，后六分钟不完整则不评分。缺损日整日不进入训练。"
           "这些是研究质量阈值，不证明某笔交易有误。该段已经看过，不能当成新的独立检验。")


def _factor_table(factors):
    if not factors:
        return "<p>本期没有开发日因子复检。冻结期保持权重不变。</p>"
    rows = []
    for width in fit._WIDTHS:
        v = factors[f"midquote_log_bps_{width}"]
        rows.append([str(width)+" 分钟", v["paired_sessions"], report.fmt(v["mean_log_gain_nats"],6),
                     report.fmt(v["t"],3), report.fmt(v["q_adjusted"], 4),
                     "通过" if v["factor_screen"] else "未通过"])
    return report.table(["中间价变化","配对日","含因子减移除","t","BY q","统计筛选"],rows)

def _page(key, by_month, index, i):
    info = by_month[key]
    rows = info["days"]
    dates = [d["day"] for d in rows]
    def total(k):
        return sum(r[k] for r in rows)
    def series(k, percent=False):
        return [(label, [r["metrics"][name][k]*(100 if percent else 1) if r["scored"] else None
                         for r in rows]) for name,label in (("model","模型"),("zero","零收益"),
                                                          ("intercept","仅截距"))]
    deltas = [(label,[d["metrics"]["differences"][k]["mean_daily_log_gain_nats"] for d in rows])
              for label,k in (("减零收益","zero"),("减仅截距","intercept"))]
    body = report.tiles([("应开交易日",len(rows)),("新拟合",sum(bool(r["updated"]) for r in rows)),
                         ("研究预测", total("issued")),("有标签",total("scored")),
                         ("格后缺标签",total("missing_labels"))])
    body += '<article><h2>月内评估</h2><p>'+_NOTE+'</p>'
    body += report.table(["阶段",*_HEAD], [[report._PHASE[p],*_side_stats(v)]
                                       for p,v in info["scores"].items()]) if info["scores"] else "<p>本月仅作热身或隔离。</p>"
    body += '</article><section class="plots">'
    body += report.chart("每日对数分 · nat", dates, series("mean_log_score"))
    body += report.chart("相对对数分 · nat", dates, deltas, rules=(0,))
    for level in (80,90):
        body += report.chart(str(level)+"% 区间实际覆盖", dates, series("coverage_"+str(level), True),
                             rules=(level,), percent=True)
    body += '</section><article><h2>逐日核分</h2>'
    body += report.table(["日期","阶段","已发",*_HEAD,"在用版本","训练至"],
                         [[r["day"],report._PHASE[r["phase"]],r["issued"],*_side_stats(r["metrics"]),
                           escape((r["version"] or "—")[:10]),r["through"] or "—"] for r in rows])
    body += ('</article><article><h2>行情与当时的新闻记录</h2>'
             '<p>按 v1 截止前的近三个交易日窗口汇总，跨日可能重复。盘中列只计当天新见标题。'
             '相邻标题归到系统看到它们之后的首个可用预测格。每格只算一个时点。标题不用于定向或训练。</p>')
    body += report.table(["日期","盘前标题","盘前正文","盘中标题","可注格数","可核格数","有效五秒前缀","未核预测","状态"],
                         [[r["day"],r["prior_titles"],r["prior_bodies"],r["actual_news"]["observations"],
                           len(r["actual_news"]["first_later_window"]),r["actual_news"]["paired_windows"],
                           r["prefix_count"] if r["reason"]!="EMBARGO_METADATA_ONLY" else "—",r["missing_labels"],
                           _REASON[r["reason"]]] for r in rows])
    factors = next((r["cumulative_factors"] for r in reversed(rows) if r["cumulative_factors"]),{})
    body += ('</article><section><h2>截至月末的开发期因子复检</h2>'+_factor_table(factors)+
             '<p>按天聚类。逐日检验同批四个因子，BY 校正只适用于当批。10 个回放日和至少 60 个配对日均为必要条件。'
             '缺少真实成本与订单流，晋级 0、淘汰 0。没有审定事件标签，h 无法估计，g 缺可核状态。'
             f'本月劣化复核标记 {sum(len(r["alerts"]) for r in rows)} 个，未修改正式版本。</p>'
             '<details><summary>质量修复与边界</summary><p>'+_DEFECT+'</p></details></section>')
    return report.page(key+"　市场中间价复核",_INTRO,body,_FOOT,report.links(index,i))


def publish(trial, months, *, archive, output, verify=False):
    """Each monthly annex is reconstructible from source-bound, private artifacts."""
    files, overview = {}, []
    index = sorted(months)
    rows = [r for m in index for r in months[m]["days"]]
    check([r["day"] for r in rows] == [r["day"] for r in trial["days"]]
          and len(rows)==225 and not trial["eligible"], "MID_REPORT_SCOPE")
    for i, m in enumerate(index):
        files[m+".html"] = _page(m, months, index, i)
        daily = months[m]["days"]
        groups = list(months[m]["scores"].items()) or [("warmup",{"observations":0})]
        for phase,g in groups:
            overview.append([report._link(m),report._PHASE[phase],sum(r["phase"]==phase for r in daily),
                             *_side_stats(g)])
    def count(fn):
        return sum(bool(fn(r)) for r in rows)
    n = count(lambda r:r["prior_titles"])
    intraday = count(lambda r:r["actual_news"]["observations"])
    paired = count(lambda r:r["actual_news"]["paired_windows"])
    linked = sum(r["actual_news"]["paired_windows"] for r in rows)
    body = report.tiles([("交易日",len(rows)),("拟合版本",count(lambda r:r["updated"])),
                         ("研究预测",f'{sum(r["issued"] for r in rows):,}'),
                         ("已评分",f'{sum(r["scored"] for r in rows):,}'),
                         ("待核结果",sum(r["missing_labels"] for r in rows))])
    body += '<section><h2>相同预测窗口的比较</h2><p>'+_NOTE+'</p>'
    body += report.table(["阶段",*_HEAD], [[label,*_side_stats(trial[k])] for label,k in
                                             (("开发","development"),("冻结复核","frozen_evaluation"))])
    body += ('<p>每个完整日最早 10:02 ET。30 分钟变化需要两个实有端点，'
             '没有将 09:30:05 报价当开盘。末格为 15:54 ET。先封存再核对。</p></section>')
    body += '<section><h2>月报与逐日曲线</h2>'+report.table(["月份","阶段","天",*_HEAD],overview)+'</section>'
    body += ('<section><h2>同日资料覆盖</h2>'
             f'<p>全期有档 {count(lambda r:r["source_pin"])} 日，已解码完整价格 {count(lambda r:r["complete"])} 日。'
             '另有 1 日只核隔离元数据，未读取价格。发生断档或报价异常时，当格起停用，保留此前已封预测。</p>'
             f'<p>近三日盘前窗有标题 {n} 日，当日盘中有标题 {intraday} 日。'
             f'实际能对齐到随后研究预测并评分的是 {paired} 日的 {linked} 个时点。'
             '计数范围有交集。没有可供模型定向的合格事件，不能据此推断新闻对收益的影响。</p></section>')
    body += '<section><h2>因子复核</h2>'+_factor_table(trial["development"]["factors"])+(
        '<p>均为历史研究，未变更正式权重。前瞻天数不增加。</p></section>')
    body += '<section><h2>缺陷与修复</h2><p>'+_DEFECT+'</p></section>'
    files["index.html"] = report.page("市场中间价　"+rows[0]["day"]+" — "+rows[-1]["day"],
                                      _INTRO,body,_FOOT)
    return dict(reports=report.seal(output, files, verify),
                records=report.seal(archive, {k+".json":canonical(v) for k,v in months.items()}, verify))
