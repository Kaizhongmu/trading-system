"""Audit sealed forecasts from observed prices. Never fit or issue forecasts here."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from math import fsum, hypot, isclose, log, pi, sqrt
from statistics import NormalDist, mean

from ..core import ET, canonical, check, digest, instant
from .book import Book
from .clock import calendar, et
from .inputs import Feed
from .workspace import child, read_report, save

NAMES = dict(intraday="开盘至收盘", overnight="前收至开盘", close="前收至收盘", six_minutes="未来六分钟")
CONTROLS = dict(
    zero="零收益", market="市场 β", yesterday="昨日波动率", ofi="仅真实 OFI", unit_gate="固定门控 1", frozen="冻结初始版"
)


def _same(value, expected, name):
    if expected is None:
        check(value is None, name)
    elif isinstance(expected, float):
        check(
            type(value) in (int, float) and isclose(value, expected, abs_tol=1.0e-8, rel_tol=1.0e-9), name
        )
    else:
        check(value == expected, name)


def _recompute(values):
    """Use an independent calculation of reported natural-log densities, votes and bins."""
    dist = NormalDist()
    err, density, votes, brier, coverage = [], [], [], [], []
    bins = defaultdict(list)
    for y, m, s in values:
        e = y - m
        err.append(e)
        density.append(-log(s * sqrt(2 * pi)) - (e / s) ** 2 / 2)
        coverage.append(abs(e / s) <= dist.inv_cdf(0.95))
        if m and y:
            votes.append(m * y > 0)
        if y:
            p = dist.cdf(m / s)
            brier.append((int(y > 0) - p) ** 2)
            bins[min(int(p * 10), 9)].append(p - int(y > 0))
    avg = lambda a: mean(a) if a else None
    return dict(
        n=len(values),
        votes=len(votes),
        hits=sum(votes),
        direction=avg(votes),
        log_score=avg(density),
        bias_bps=avg(err),
        mae_bps=avg([abs(e) for e in err]),
        rmse_bps=sqrt(fsum(x**2 for x in err) / len(err)) if err else None,
        gaussian90=avg(coverage),
        brier=avg(brier),
        probability_n=len(brier),
        ece=fsum(abs(fsum(xs)) for xs in bins.values()) / len(brier) if brier else None,
    )


def _crosscheck(block, observations):
    def verify(points, record):
        a = _recompute(points)
        for key, val in a.items():
            _same(record[key], val, "AUDIT_" + key.upper())
        return a["log_score"]

    verify([(y, m, s) for y, m, s, _ in observations], block["model"])
    for name, pair in block["paired"].items():
        xs = [(y, m, s, c[name]) for y, m, s, c in observations if c.get(name) is not None]
        check(len(xs) == pair["n"], "AUDIT_PAIR")
        a = verify([(y, m, s) for y, m, s, _ in xs], pair["model"])
        b = verify([(y, m, s) for y, _, _, (m, s) in xs], pair["control"])
        _same(pair["delta_log_score"], a - b if xs else None, "AUDIT_DIFFERENCE")


def _value(initial, final):
    return 10000 * log(final / initial)


def _daily_point(card, key):
    if not card or not card.get("sigma_day"):
        return None
    sigma = {
        "id": card["sigma_day"],
        "on": card["sigma_on"],
        "close": hypot(card["sigma_on"], card["sigma_day"]),
    }[key]
    return card["mu_" + key], sigma


def _daily(feed, book, row, label, session, values):
    cutoff = label.get("input_cutoff", label["available_at"])
    card = row["card"]
    cp = row["checkpoint"]
    check(
        row["issued"]
        and instant(card["at"]) <= instant(row["at"]) < instant(session["open_at"])
        and instant(session["close_at"]) <= instant(cutoff) <= instant(label["available_at"]),
        "AUDIT_DAILY_CLOCK",
    )
    check(
        card == book.read("prior", cp["card"])
        and digest(canonical(card)) == cp["card"]
        and book.read("baseline", cp["baseline"])["version"] == card["baseline_version"],
        "AUDIT_DAILY_BINDING",
    )
    for tag in ("baseline", "model", "research"):
        check(digest(canonical(book.read(tag, cp[tag]))) == cp[tag], "AUDIT_COMPONENT")
    if cp["frozen_card"]:
        check(
            digest(canonical(row["frozen"])) == cp["frozen_card"]
            and row["frozen"] == book.read("prior", cp["frozen_card"]),
            "AUDIT_FROZEN_CARD",
        )
    day = row["day"]
    bar = feed.price(row["symbol"], day, cutoff)
    old = feed.price(row["symbol"], session["previous_session"], cutoff)
    from .integrity import price_scope, scope_ok
    from .restrictions import crosses, trade_spans

    check(
        not crosses(
            trade_spans(feed, row["symbol"], day, cutoff, row["settings"]["peers"]),
            instant(session["open_at"]),
            instant(session["close_at"]),
        ),
        "AUDIT_DAILY_HALT",
    )
    check(
        scope_ok(bar, row["symbol"], day)
        and ("price_scope" not in row or row["price_scope"] == price_scope(bar))
        and label["source"] == digest(canonical([old, bar])),
        "AUDIT_LABEL_ORIGIN",
    )
    if label["on"] is not None or label["close"] is not None:
        check(
            scope_ok(old, row["symbol"], session["previous_session"])
            and price_scope(old) == price_scope(bar),
            "AUDIT_PAIR_SCOPE",
        )
    for key, field in (("id", "intraday"), ("on", "overnight"), ("close", "close")):
        if label[key] is None:
            continue
        y = _value(
            bar["open"] if key == "id" else old["close"], bar["open"] if key == "on" else bar["close"]
        )
        _same(label[key], y, "AUDIT_DAILY_VALUE")
        m, s = _daily_point(card, key)
        beta = card["market_on"] + card["market_id"] if key == "close" else card["market_" + key]
        yesterday = card.get("sigma_yesterday")
        controls = dict(
            zero=(0.0, s),
            market=(beta, s),
            yesterday=(0.0, yesterday) if yesterday else None,
            frozen=_daily_point(row["frozen"], key),
        )
        values[field].append((y, m, s, controls))


def _minute(feed, book, row, label, values):
    """Whole-book evaluation additionally requires the trial to share the issue clock."""
    p = row["prediction"]
    check(
        not p.get("shadow")
        or instant(p["shadow"].get("issued_at", p["issued_at"])) == instant(row["at"]),
        "AUDIT_SLOT_CLOCK",
    )
    return _primary_minute(feed, book, row, label, values)


def _primary_minute(feed, book, row, label, values):
    """Validate the primary and its label independently from optional comparisons."""
    cutoff = label.get("input_cutoff", label["available_at"])
    p, z = row["prediction"], row["features"]
    t = instant(row["end"])
    check(
        t <= instant(p["issued_at"]) == instant(row["at"]) <= t + timedelta(seconds=10)
        and t <= instant(row.get("input_cutoff", row["at"])) <= instant(row["at"])
        and p["digest"] == digest(canonical({k: v for k, v in p.items() if k != "digest"}))
        and (
            not row.get("frozen")
            or not row["frozen"].get("issued_at")
            or instant(row["frozen"]["issued_at"]) == instant(row["at"])
        )
        and t + timedelta(minutes=6) <= instant(cutoff) <= instant(label["available_at"]),
        "AUDIT_SLOT_CLOCK",
    )
    check(
        p["features_digest"]
        == z["digest"]
        == digest(canonical({k: v for k, v in z.items() if k != "digest"}))
        and p["card_version"] == book.read("daily", row["day"])["card"]["version"],
        "AUDIT_FEATURE",
    )
    bars = [
        feed.price(row["symbol"], row["day"], cutoff, end=(t + timedelta(minutes=n)).isoformat())
        for n in range(1, 7)
    ]
    from .integrity import basis, scope_ok
    from .restrictions import crosses, intervals

    check(
        not crosses(
            intervals(
                feed,
                row["symbol"],
                cutoff,
                book.read("daily", row["day"])["settings"]["peers"],
            ),
            t,
            t + timedelta(minutes=6),
        ),
        "AUDIT_MINUTE_HALT",
    )
    reference = z["quality"]["feeds"]["symbol"]
    check(all(bars) and label["source"] == digest(canonical(bars)), "AUDIT_MINUTE_LABEL")
    check(
        all(
            scope_ok(b, row["symbol"], row["day"])
            and b["source"] == reference["source"]
            and list(basis(b))[: len(reference["basis"])] == reference["basis"]
            and instant(b["end"]) == t + timedelta(minutes=i)
            for i, b in enumerate(bars, 1)
        ),
        "AUDIT_SLOT_SCOPE",
    )
    cutoff = row.get("input_cutoff", row["at"])
    last = feed.price(row["symbol"], row["day"], cutoff, end=t.isoformat())
    # Price revisions known before issue may supersede the first print.
    if not last or last["close"] != z["close"]:
        current = feed.minutes(book.read("daily", row["day"])["settings"], cutoff, row["day"], row["end"])
        check(
            current.get(row["symbol"]) and current[row["symbol"]][-1].get("close") == z["close"],
            "AUDIT_BASE",
        )
    y = _value(z["close"], bars[-1]["close"])
    _same(label["actual_bps"], y, "AUDIT_SLOT_VALUE")
    s = p["sigma_bps"]
    controls = {k: ((v, s) if v is not None else None) for k, v in p["controls"].items()}
    controls["unit_gate"] = p["g_equal_one"], s
    f = row.get("frozen")
    if p.get("model_used") == "WARMUP_DRIFT":
        _same(p["mean_bps"], p["drift"], "AUDIT_WARMUP_DRIFT")
        check(
            not p.get("contributions")
            and p.get("factor_applicable") is False
            and p["slot"] < p["first_factor_slot"],
            "AUDIT_WARMUP",
        )
        return
    if f and f.get("mean_bps") is not None and f.get("model_used") != "WARMUP_DRIFT":
        controls["frozen"] = f["mean_bps"], f["sigma_bps"]
    values["six_minutes"].append((y, p["mean_bps"], s, controls))


def audit(book, result):
    start, end, at = (result[k] for k in ("first", "last", "as_of"))
    after = et(start, "00:00").isoformat()
    limit = min(instant(at), et(end, "23:59:59.999999")).isoformat()
    check(
        book.mode == result["mode"]
        and book.mode in ("replay", "fixture")
        and not result["orders"]
        and not result["production"]
        and result["live_shadow_days"] == 0,
        "AUDIT_MODE",
    )
    dates = {s["session_date"]: s for s in calendar(start, end) if start <= s["session_date"] <= end}
    feed = Feed(book)
    values = defaultdict(list)
    jobs, failures, gaps = Counter(), Counter(), Counter()
    for _, task, _ in book.rows("task", limit, after=after):
        jobs[task["task"]] += 1
        if task.get("status") in ("FAULT", "MISSED"):
            failures[task["status"]] += 1
    for _, r, y in book.rows("daily", at, labeled=True, after=after):
        if r["day"] in dates:
            _daily(feed, book, r, y, dates[r["day"]], values)
    for _, r, y in book.rows("slot", at, labeled=True, after=after):
        if r["day"] in dates:
            _minute(feed, book, r, y, values)
    for k in NAMES:
        _crosscheck(result[k], values[k])
    times = sorted(
        row["seconds"] for _, row, _ in book.rows("timing", limit, after=after) if row["task"] == "slot"
    )
    for row in result["days"]:
        gaps.update(row["reasons"])
    messages = {
        k: sum(1 for _ in book.rows(k, limit, after=after))
        for k in (
            "learning",
            "training",
            "agent3_review",
            "fit_review",
            "review",
            "event",
            "part1_trial_error",
        )
    }
    return dict(
        jobs=dict(jobs),
        failures=dict(failures),
        messages=messages,
        gaps=dict(gaps),
        pairs={k: len(values[k]) for k in NAMES},
        p95_ms=times[int(0.95 * (len(times) - 1))] * 1000 if times else None,
        max_ms=times[-1] * 1000 if times else None,
    )


def number(v, precision=4):
    return "—" if v is None else f"{v:.{precision}f}"


def percent(v):
    return "—" if v is None else number(v * 100, 2) + "%"


def timestamp(v):
    return instant(v).astimezone(ET).strftime("%m-%d %H:%M:%S") if v else "—"


def table(head, rows):
    def cells(values):
        return "| " + " | ".join(str(v).replace("|", "／").replace("\n", " ") for v in values) + " |"

    return "\n".join([cells(head), cells(["---"] * len(head)), *(cells(r) for r in rows)])


def _metrics(name, m):
    direction = f"{m['hits']} / {m['votes']} · " + percent(m["direction"]) if m["votes"] else "—"
    return [
        name,
        m["n"],
        direction,
        number(m["log_score"], 6),
        number(m["mae_bps"], 3),
        number(m["rmse_bps"], 3),
        number(m["brier"]),
        percent(m["ece"]),
        percent(m["gaussian90"]),
    ]


def _shortfalls(row):
    if row["session"] == "closed":
        return "休市"
    if "LIST_NOT_AVAILABLE_YET" in row["gaps"]:
        return "日卡截止时名单尚未核验"
    if "LIST_EXPIRED" in row["gaps"]:
        return "研究名单已过期"
    results = []
    if not row["daily"]:
        results.append("无可用日卡")
    elif "DAY_INTERRUPTED" in row["gaps"]:
        results.append("窗口有交易中断，日标签不计分")
    elif not row["settled"]:
        results.append("日标签未齐")
    if "LAGGED_DAILY" in row["gaps"]:
        results.append("日线晚到")
    if "RAW_PRICES" in row["gaps"]:
        results.append("原价")
    if row["missing_sources"]:
        results.append(f"缺源 {row['missing_sources']} 格")
    if row.get("clock_warmup"):
        results.append(f"开盘纯漂移 {row['clock_warmup']} 格")
    if row["halted_warmup"]:
        results.append(f"停复牌 {row['halted_warmup']} 格")
    if row["checked"] < row["planned"]:
        results.append("错过时格")
    if row["checked"] and row["issued"] < row["checked"] and not row["missing_sources"]:
        results.append("存在停报")
    if not row["minute_scheduled"]:
        results.append("只评日线")
    return "、".join(results) or "见原账质量项"


def render(r, context, plan):
    settings = plan["settings"]
    c, w = r["counts"], r["initialization"]
    progress = context["messages"]
    study = w.get("price_study")
    parts = [
        f"# {settings['symbol']} · 隔离历史评估",
        f"{r['first']} 至 {r['last']}，美国东部时间。收件与标签核验截至 {timestamp(r['as_of'])}。"
        f"市场输入 {settings['market']}，板块输入 {settings['sector']}，固定同业 {', '.join(settings['peers']) or '未指定'}。"
        "这组设置固定用于诊断，不表示在部署日前已完成择股或交易资格复核。"
        + (
            f"本次只研究日线。名单 {study['version']} 核验于 {timestamp(study['available_at'])}，"
            "不使用试阅评分或事件增量，未安排六分钟预测。"
            if study
            else ""
        ),
        f"**{c['sessions']} 个交易日中有 {c['daily']} 张可用研究卡，{c['settled']} 张有结果。** "
        + (
            f"已检查 {c['checked']} / {c['planned']} 个完整六分钟窗口，停报 {c['no_prediction']} 格，"
            f"错过 {c['missed']} 格，发出 {c['issued']} 格，成熟 {c['labeled']} 格。"
            f"开盘因子预热的纯漂移 {c.get('clock_warmup',0)} 格，单列且不计因子成绩。"
            if not study
            else ""
        )
        + "历史回放的实钟连续有效影子日为 0。属初步诊断，无交易指令。",
        "## 可用历史与运行记录",
        f"初始化起点 {w['first'] or '无可用前缀'}。可追溯 {w['eligible_sessions']} 个交易日，"
        f"配置所需窗口 {w['required_sessions']} 日。日期跨度不说明每路有数据，初始化不计分。",
        table(
            ["部署前接收版本", "日线", "分钟", "盘前", "新闻"],
            [["按当时可见时间", *(w["receipts"].get(k, 0) for k in ("daily", "minute", "pre", "news"))]],
        ),
        f"评估期 Agent 3 复核 {progress['agent3_review']} 次，基线估计检查 {progress['fit_review']} 次，"
        f"学习 {progress['learning']} 次，训练或记录拒因 {progress['training']} 次，"
        f"收盘复核 {progress['review']} 次。新增事件版本 {progress['event']} 条。"
        f"工程故障 {context['failures'].get('FAULT',0)}，错过任务 {context['failures'].get('MISSED',0)}，"
        f"隔离候选错误 {progress['part1_trial_error']}。输入不足引起的停报分列。",
        f"盘中任务体耗时 P95 为 {number(context['p95_ms'],2)} ms，最大 {number(context['max_ms'],2)} ms。"
        "含缺源早停，不含原始行情传输和最终落盘，不可据此推断实连延迟。",
        "## 预测与校准",
        table(
            ["目标", "样本", "方向命中", "平均 log score", "MAE", "RMSE", "Brier", "ECE", "正态 90% 覆盖"],
            [_metrics(name, r[k]["model"]) for k, name in NAMES.items()],
        ),
        "误差使用对数基点。log score 为以基点计的高斯对数密度，越高越好。"
        "方向统计排除真实或预测为零的样本。Brier 与按十等分概率箱加权的绝对校准误差 ECE 越小越好。"
        "空项没有有效分母。正态参考区间与基于历史误差的校准区间分开统计。",
    ]
    rows = []
    for k, label in NAMES.items():
        for level, data in r[k].get("conformal", {}).items():
            rows.append(
                [label, level + "%", data["n"], percent(data["coverage"]), number(data["width"], 2)]
            )
    parts.extend([table(["目标", "校准区间", "样本", "实测覆盖", "平均宽度 bp"], rows), "## 相同样本的配对比较"])
    rows = []
    for k, label in NAMES.items():
        for name in CONTROLS:
            pair = r[k]["paired"].get(name)
            if not pair:
                continue
            m, b = pair["model"], pair["control"]
            rows.append(
                [
                    label,
                    CONTROLS[name],
                    pair["n"],
                    number(m["log_score"], 6),
                    number(b["log_score"], 6),
                    number(pair["delta_log_score"], 6),
                    number(m["mae_bps"], 3),
                    number(b["mae_bps"], 3),
                ]
            )
    parts.append(table(["目标", "对照", "配对数", "更新版", "对照分", "分差", "更新 MAE", "对照 MAE"], rows))
    fixed = next((d.get("initial_at") for d in r["days"] if d.get("initial_at")), None)
    parts.append(
        "分差为更新版减对照。每行只比较同一目标、同一时点双方均有预测且已知结果的样本。"
        + ("冻结参数从 " + timestamp(fixed) + " 的首个可用版本开始，之前留缺。" if fixed else "本期没有可冻结的模型。")
        + "冻结版和更新版使用同一时点可知的行情及事件。昨日波动率对照均值为零，必须有前一交易日的可用风险。"
    )
    parts += [
        "## 每日输入和版本",
        table(
            ["日期", "标的", "状态", "日线截止", "日内预测 bp", "实际 bp", "已用反馈", "发出 / 计划", "情况"],
            [
                [
                    d["day"],
                    d.get("symbol", "—"),
                    d.get("revision") if d["daily"] else "—",
                    d.get("window_end", "—"),
                    number(d.get("mu_id"), 3),
                    number(d.get("actual_id"), 3),
                    d.get("errors_used", "—"),
                    str(d["issued"]) + " / " + str(d["planned"]),
                    _shortfalls(d),
                ]
                for d in r["days"]
            ],
        ),
    ]
    issues = [d for d in r["days"] if d.get("card")]
    if issues:
        parts += [
            table(
                ["目标日", "发卡截止 ET", "日卡版本", "基线版本", "盘中模型摘要", "收盘实收 ET", "结果结算 ET"],
                [
                    [
                        d["day"],
                        timestamp(d["cutoff"]),
                        d["card"][:12],
                        d["baseline"][:12],
                        d["model"][:12],
                        timestamp(d.get("observed")),
                        timestamp(d.get("label_at")),
                    ]
                    for d in issues
                ],
            )
        ]
    if len(issues) > 1:
        a, b = issues[-2:]
        timely = a.get("label_at") and instant(a["label_at"]) <= instant(b["cutoff"])
        parts.append(
            f"{a['day']} 的结果" + ("在" if timely else "未能在") + f" {b['day']} 的制卡截止前结算。"
            f"后一张卡采用了 {b['errors_used']} 条已成熟日内误差。"
            + ("两次基线相同。每日输入与风险仍可变化。" if a["baseline"] == b["baseline"] else "两次基线版本不同。")
        )
    if context["gaps"]:
        parts += [
            "## 盘中停报与标签缺口",
            "同一格可能有多项原因，各项次数不可相加。",
            table(["原因代码", "涉及格数"], sorted(context["gaps"].items(), key=lambda x: (-x[1], x[0]))),
        ]
    parts.extend(
        [
            "## 成交与核算",
            (
                "无完整可核验的模拟成交和成本。扣费收益留空。"
                if r["net_return"] is None
                else "扣费后模拟收益 "
                + percent(r["net_return"])
                + "，压力成本下 "
                + percent(r["execution"]["stress_return"])
                + "。"
            )
            + "采用单仓不重叠规则，预测绝对幅度须超过历史往返成本。签发后首个可成交点入场，持有满六分钟后取首个可成交点，禁止隔夜。"
            "缺报价、双边滑点、成交证据或可执行窗口，不推算收益。",
            "已从封存账逐项重查可用日卡、分钟记录、标签来源、预测时序及全部可核配对的误差、方向和概率分数。" "此核对不能证明外部来源完整或未来能够盈利。",
            f"运行 `{r['run']}`　计划 `{r['plan']}`　代码 `{r['code']}`。",
        ]
    )
    return "\n\n".join(parts) + "\n"


def export(home, run=None):
    r = read_report(home, run)
    check(r, "NO_REPLAY")
    folder = child(home / "replays", r["run"])
    b = Book(folder, "replay", readonly=True)
    try:
        b.conn.execute("BEGIN")
        b.verify()
        check(b.read("result", "final")["report"] == digest(canonical(r)), "AUDIT_REPORT")
        plan = b.read("plan", "plan")
        result = audit(b, r)
        raw = render(r, result, plan).encode()
        path = folder / "evaluation.md"
        if path.exists():
            check(not path.is_symlink() and path.read_bytes() == raw, "EVALUATION_CHANGED")
        else:
            save(path, raw)
        return dict(run=r["run"], file=str(path), digest=digest(raw), **result)
    finally:
        b.close()
