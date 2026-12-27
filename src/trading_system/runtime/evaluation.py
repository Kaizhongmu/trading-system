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
from .metrics import accuracy, minute_point, report
from .workspace import child, private, read_report, report_view, save

NAMES = dict(intraday="开盘至收盘", overnight="前收至开盘", close="前收至收盘", six_minutes="未来六分钟")
CONTROLS = dict(
    zero="零收益", market="市场 β", yesterday="昨日波动率", ofi="仅真实 OFI", unit_gate="固定门控 1", frozen="冻结初始版"
)


def _same(value, expected, name):
    if expected is None:
        check(value is None, name)
    elif isinstance(expected, float):
        check(
            type(value) in (int, float) and isclose(value, expected, abs_tol=1.0e-8, rel_tol=1.0e-9),
            name,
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
    old, bar = feed.daily_pair(row, session["previous_session"], cutoff, label=label)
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
    from .outcomes import close_anchor_mismatch

    if "close_gap" in label:
        check(
            label["close_gap"] == "CLOSE_ANCHOR_MISMATCH"
            and label["on"] is None
            and label["close"] is None
            and old
            and price_scope(old) == price_scope(bar)
            and close_anchor_mismatch(row, old),
            "AUDIT_CLOSE_ANCHOR",
        )
    if "day_slot" in card:
        from .day_slot import settle

        check(
            settle(card, bar, session, label["close"])["day_slot"] == label.get("day_slot"),
            "DAY_SLOT_OUTCOME",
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
        # Check legacy returns against their original prices even when ineligible.
        if key != "id" and close_anchor_mismatch(row, old):
            continue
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
    trial = p.get("shadow")
    if trial is not None:
        check(type(trial) is dict and trial, "AUDIT_SLOT_CLOCK")
        if "issued_at" not in trial:
            # Only pre-plan archives lacked a separate issue timestamp.
            daily = book.read("daily", row["day"])
            model = book.read("model", daily["checkpoint"]["model"])
            check(model and not (model.get("shadow") or {}).get("comparison_plan"), "AUDIT_SLOT_CLOCK")
        else:
            check(instant(trial["issued_at"]) == instant(row["at"]), "AUDIT_SLOT_CLOCK")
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
    from .integrity import BASIS_FIELDS, basis, scope_ok
    from .outcomes import minute_targets

    peers = book.read("daily", row["day"])["settings"]["peers"]
    legacy = len(z["quality"]["feeds"]["symbol"]["basis"]) < len(BASIS_FIELDS)
    bars, reason = minute_targets(feed, row, peers, cutoff, legacy=legacy)
    check(reason not in ("ANCHOR_INTERRUPTED", "WINDOW_INTERRUPTED"), "AUDIT_MINUTE_HALT")
    check(reason != "LABEL_BASIS_MISMATCH", "AUDIT_SLOT_SCOPE")
    reference = z["quality"]["feeds"]["symbol"]
    check(bars and label["source"] == digest(canonical(bars)), "AUDIT_MINUTE_LABEL")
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


def _audit_drift(book, row):
    """The historical drift comparator is consumed only by the full paired report."""
    p = row["prediction"]
    s = p["sigma_bps"]
    trial = row.get("drift_comparison")
    if trial is not None:
        card = book.read("daily", row["day"])["card"]
        check(
            book.mode in ("fixture", "replay")
            and trial["version"] == "SV120-D1"
            and trial["primary"] == p["digest"]
            and trial["issued_at"] == row["at"]
            and trial["card"] == p["card_version"]
            and trial["sigma_bps"] == s
            and p.get("model_used") != "WARMUP_DRIFT",
            "AUDIT_DRIFT_BINDING",
        )
        v = card["mu_id"] * s * s / (card["sigma_day"] ** 2)
        drift = min(s / 2, max(-s / 2, v))
        mu = (p["mean_bps"] - p["drift"]) + drift
        _same(trial["drift"], drift, "AUDIT_DRIFT")
        _same(trial["mean_bps"], mu, "AUDIT_DRIFT")
        _same(trial["p_up"], NormalDist().cdf(mu / s), "AUDIT_DRIFT")


def _audit_shrink(book, records, rows, block):
    """Replay the locked as-of prefix, then independently verify the four-way Brier."""
    from . import minute_shrink

    active = {d: r for d, r in records.items() if r.get("minute_shrink_fit")}
    for daily in active.values():
        check(
            canonical(minute_shrink.freeze(book, daily)) == canonical(daily["minute_shrink_fit"]),
            "AUDIT_SHRINK_PREFIX",
        )
    losses = defaultdict(list)
    for day, y, original, window, trial in rows:
        state = active[day]["minute_shrink_fit"]
        weight = state["coefficient"]
        mu, sigma = original["mean_bps"], original["sigma_bps"]
        expected = mu if weight is None or window is None else (1 - weight) * mu + weight * window
        _same(trial["mean_bps"], expected, "AUDIT_SHRINK_MEAN")
        _same(trial["p_up"], NormalDist().cdf(expected / sigma), "AUDIT_SHRINK_PROBABILITY")
        prior = state["prior_up"]
        if y and prior is not None and window is not None:
            probs = dict(
                model=NormalDist().cdf(mu / sigma),
                window=NormalDist().cdf(window / sigma),
                shrink=NormalDist().cdf(expected / sigma),
                prior=prior,
            )
            losses[day].append({k: (v - (y > 0)) ** 2 for k, v in probs.items()})
    for line in block["days"]:
        common = line["common"]
        sample = losses[line["day"]]
        check(common["probability_n"] == len(sample), "AUDIT_SHRINK_COUNT")
        for key in ("model", "window", "shrink", "prior"):
            loss = mean(r[key] for r in sample) if sample else None
            _same(common["brier"][key], loss, "AUDIT_SHRINK_BRIER")


def _denominators(book, result):
    """Replay coverage from the book, including withheld slots and pending labels."""
    rebuilt = report(book, result["first"], result["last"], result["as_of"])
    fields = (
        "day session initialization symbol minute_scheduled planned checked issued labeled residual_issued "
        "residual_gated window_issued window_gated window_gaps shrink_counts daily settled clock_warmup clock_warmup_labeled comparison_planned missing_sources "
        "halted_warmup observed_slots observed_complete paired_complete minute_modes "
        "minute_controls reasons"
    ).split()

    def projection(rows):
        return [[row.get(k) for k in fields] for row in rows]

    check(
        canonical(result.get("counts")) == canonical(rebuilt["counts"])
        and isinstance(result.get("days"), list)
        and all(isinstance(day, dict) for day in result["days"])
        and canonical(projection(result["days"])) == canonical(projection(rebuilt["days"])),
        "AUDIT_COUNTS",
    )
    return rebuilt["counts"], rebuilt["days"]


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
    counts, lines = _denominators(book, result)
    active = {row["day"] for row in lines if not row.get("initialization")}
    feed = Feed(book)
    values = defaultdict(list)
    jobs, failures, gaps = Counter(), Counter(), Counter()
    for _, task, _ in book.rows("task", limit, after=after):
        jobs[task["task"]] += 1
        if task.get("status") in ("FAULT", "MISSED"):
            failures[task["status"]] += 1
    records = {day: r for day, r, _ in book.rows("daily", at, after=after) if day in active}
    labels, minutes, shrink_rows = {}, [], []
    for _, r, y in book.rows("daily", at, labeled=True, after=after):
        if r["day"] in active:
            _daily(feed, book, r, y, dates[r["day"]], values)
            labels[r["day"]] = y
    for _, r, y in book.rows("slot", at, labeled=True, after=after):
        if r["day"] in active:
            _minute(feed, book, r, y, values)
            _audit_drift(book, r)
            if r["prediction"].get("model_used") != "WARMUP_DRIFT":
                _, mu, sigma, controls = values["six_minutes"][-1]
                minutes.append(minute_point(r, y["actual_bps"], mu, sigma, controls))
                if trial := r.get("shrink_comparison"):
                    window = (r.get("window_comparison") or {}).get("mean_bps")
                    shrink_rows.append((r["day"], y["actual_bps"], r["prediction"], window, trial))
    for k in NAMES:
        _crosscheck(result[k], values[k])
    supplement = accuracy(feed, counts, dates, records, labels, minutes, lines)
    if block := supplement["six_minutes"].get("shrink_comparison"):
        _audit_shrink(book, records, shrink_rows, block)
    if "accuracy" in result:
        check(canonical(result["accuracy"]) == canonical(supplement), "AUDIT_ACCURACY")
    times = sorted(
        row["seconds"] for _, row, _ in book.rows("timing", limit, after=after) if row["task"] == "slot"
    )
    for row in lines:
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
        accuracy=supplement,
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
    if "CLOSE_ANCHOR_MISMATCH" in row["gaps"]:
        results.append("前收价不一致，隔夜和收盘不计分")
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


def _accuracy_tables(data):
    names = dict(close="次日收盘", up="次日上涨概率", heat="次日放量概率", six_minutes="未来六分钟")
    control = dict(CONTROLS, pooled="未分状态历史频率", model="更新版")
    counts, pairs, common = [], [], []
    for key, title in names.items():
        info = data[key]
        m = info["model"]
        counts.append(
            [
                title,
                info["planned"],
                info["issued"],
                info["labeled"],
                m["n"],
                info["paired"],
                percent(info["issued"] / info["planned"] if info["planned"] else None),
                number(m["brier"]),
                percent(m["ece"]),
            ]
        )
        for code, pair in info["pairs"].items():
            all_pair = info["common_deltas"][code]
            pairs.append(
                [
                    title,
                    control[code],
                    pair["n"],
                    pair["days"],
                    number(pair["delta"], 6),
                    number(pair["se"], 6),
                    all_pair["days"],
                    number(all_pair["delta"], 6),
                    number(all_pair["se"], 6),
                ]
            )
        if info["paired"]:
            for code, stats in info["common"].items():
                common.append(
                    [
                        title,
                        control[code],
                        stats["n"],
                        percent(stats.get("direction")),
                        stats.get("votes", "—"),
                        number(stats.get("mae_bps"), 3),
                        number(stats.get("log_score"), 6),
                        stats.get("probability_n", stats["n"]),
                        number(stats["brier"]),
                        percent(stats["ece"]),
                    ]
                )
    parts = [
        "## 准确性与覆盖",
        table(["目标", "应发", "实发", "有标签", "可评分", "全对照交集", "发出率", "Brier", "ECE"], counts),
        "日频按目标交易日计，缺前收或缺量各自留空。收盘点估计按前收与对数收益换算，"
        f"价格绝对误差均值为 {number(data['close']['mae_price'])}（报价单位）。"
        "上涨概率按日卡的严格上涨事件结算，平盘计未涨。收益分布表沿用排除平盘的概率口径。"
        f"盘中实发含预热纯漂移 {data['six_minutes']['warmup']} 格，其中已成熟 "
        f"{data['six_minutes']['warmup_labeled']} 格，均不计因子成绩。",
        table(
            ["目标", "对照", "逐项配对", "日数", "日均改善", "标准误", "交集日数", "交集日均改善", "交集标准误"],
            pairs,
        ),
        "收盘与六分钟报告 log score 的增加，上涨与放量概率报告 Brier 的降低。"
        "先按同一交易日内配对样本平均，再对交易日等权。标准误用日均差的样本标准差除以日数平方根，"
        "少于两日留空，未校正跨日相关，仅作描述。逐项比较与全交集分开，缺真实 OFI 时仍可核其他对照。"
        "空交集不能判定共同胜负。已阅回放不构成新的独立留出。",
    ]
    if common:
        parts += [
            "### 全部适用对照共同可用的样本",
            table(
                ["目标", "版本", "样本", "方向命中", "方向票数", "MAE bp", "log score", "概率数", "Brier", "ECE"],
                common,
            ),
        ]
    target_rows = []
    comparison = data["six_minutes"].get("drift_comparison")
    candidates = [
        (x["version"], x)
        for name in ("close", "six_minutes")
        if (x := data[name].get("residual_comparison"))
    ]
    if candidates:
        parts += [
            "### 隔离残差候选",
            table(
                ["候选", "应发", "实发", "有标签", "概率数", "Brier", "对原版配对", "日均 Brier 改善", "日数", "启用门控格数"],
                [
                    [
                        name,
                        block["planned"],
                        block["issued"],
                        block["labeled"],
                        block["probability"]["model"]["n"],
                        number(block["probability"]["model"]["brier"], 6),
                        pair["n"],
                        number(pair["delta"], 6),
                        pair["days"],
                        block.get("gated", "—"),
                    ]
                    for name, block in candidates
                    for pair in (block["probability"]["pairs"]["original"],)
                ],
            ),
            "仅比较同一时点保存的候选。次日平盘计未涨，六分钟平盘不计概率。启用门控格数只计签发时具备波动分位且原模型 g ≠ 1 的实发格。候选不替换已生效模型。",
        ]
    for block in (data["close"].get("segment_comparison"), data["six_minutes"].get("window_comparison")):
        if not block:
            continue
        keys = ("model", "residual", "alternative")
        parts += [
            "### " + block["version"] + " 同时点对照",
            "三版依次为原模型、上一残差候选、本次候选。方向票须三版均非中性且实际非平盘。"
            "概率按共同样本结算，次日平盘计未涨，六分钟平盘不计。合计 Brier 按有样本的交易日等权，越低越好。",
            table(
                ["交易日", "应发", "三版实发", "新发出率", "有标签", "共同票", "三版命中", "恒跌命中", "概率数", "三版 Brier"],
                [
                    [
                        row.get("day", "合计"),
                        row["planned"],
                        " / ".join(str(row[k]) for k in ("original_issued", "previous_issued", "issued")),
                        percent(row["issued"] / row["planned"]) if row["planned"] else "—",
                        row["labeled"],
                        row["votes"],
                        " / ".join(str(row["hits"][k]) for k in keys) if row["votes"] else "—",
                        row["always_down"] if row["votes"] else "—",
                        row["probability_n"],
                        " / ".join(number(row["brier"][k], 6) for k in keys),
                    ]
                    for row in [*block["days"], block]
                ],
            ),
            f"实际平盘 {block['flat']}，至少一版中性且实际非平盘 {block['neutral']}，"
            f"概率覆盖 {block['probability_days']} 日。"
            + (f"新窗启用门控 {block['gated']} 格。" if "gated" in block else ""),
        ]
    if shrink := data["six_minutes"].get("shrink_comparison"):
        names = dict(model="原版", window="W6", shrink="S6 含回退", prior="训练方向先验")
        delta = shrink["deltas"]["window"]
        parts += [
            "### SV138-S6 六分钟隔离研究",
            "仅用较早交易日的成熟标签。拟合不足两日或本格缺 W6 时 S6 沿用原版。"
            "原版发出与成熟含预热，预热与平盘不计概率或方向，中性仅不投票。"
            "Brier 按有效日等权，越低越好。缺方向先验时留空。",
            table(
                ["版本", "应发", "发出", "成熟", "平盘", "可评", "中性", "命中 / 票", "Brier", "平均预测上涨", "实际上涨"],
                [
                    [
                        title,
                        shrink["totals"]["planned"],
                        v["issued"],
                        v["labeled"],
                        v["flat"],
                        v["probability_n"],
                        v["neutral"],
                        f"{v['hits']} / {v['votes']}",
                        number(v["brier"], 6),
                        percent(v["p_up"]),
                        percent(v["up_rate"]),
                    ]
                    for k, title in names.items()
                    for v in [shrink["totals"]["full"][k]]
                ],
            ),
            table(
                [
                    "交易日",
                    "预热",
                    "先验上涨",
                    "权重",
                    "拟合 / 改变 / 回退",
                    "原版与 W6 可评",
                    "W6 覆盖项 / 同窗项 / 原版覆盖项",
                    "四版可评",
                    "四版命中 / 共同票",
                    "S6 减 W6",
                ],
                [
                    [
                        r["day"],
                        r["warmup"],
                        percent(f.get("prior_up")),
                        number(f.get("coefficient")),
                        " / ".join(str(r[k]) for k in ("fitted", "changed", "fallback")),
                        r["pair"]["probability_n"],
                        " / ".join(
                            number(r["coverage"]["brier"][k], 6)
                            for k in ("window_selection", "paired", "model_selection")
                        ),
                        c["probability_n"],
                        " / ".join(str(c["hits"][k]) for k in names) + f" · {c['votes']} 票",
                        number(c["delta"]["window"], 6),
                    ]
                    for r in shrink["days"]
                    for f, c in [(r["fit"] or {}, r["common"])]
                ],
            ),
            "覆盖分解以 W6 减原版的 Brier 计算。四版命中按上表顺序列示。"
            f"四版共同样本中 S6 减 W6 的日均 Brier 差 {number(delta['mean'],6)}，"
            f"有效 {delta['days']} 日，日均标准误 {number(delta['se'],6)}。不计真实影子日。",
        ]
    for name, block in [
        ("次日收盘", data["close"]),
        ("未来六分钟", data["six_minutes"]),
        ("六分钟漂移候选", comparison),
        *candidates,
    ]:
        if not block or "direction_stats" not in block:
            continue
        group, stats = block["direction_stats"], block["model"]
        target_rows.append(
            [
                name,
                stats["n"],
                stats["hits"],
                stats["votes"],
                percent(stats["direction"]),
                group["flat"],
                group["neutral"],
                group["predicted_up"],
                group["predicted_down"],
                group["always_up"],
                group["always_down"],
                group["days"],
                percent(group["daily"]),
                percent(group["se"]),
            ]
        )
    if target_rows:
        parts += [
            "### 方向票与对照",
            table(
                [
                    "目标",
                    "可评分",
                    "命中",
                    "票数",
                    "命中率",
                    "实平",
                    "预测中性",
                    "看涨票",
                    "看跌票",
                    "恒涨命中",
                    "恒跌命中",
                    "日数",
                    "日均命中",
                    "日均标准误",
                ],
                target_rows,
            ),
            "实际为零先归平盘。其余预测均值为零归中性。两类均不投票。恒涨、恒跌在相同投票行比较。" "按有票交易日等权平均。日均标准误未校正跨日相关，不足两日留空。",
        ]
    if comparison:
        table_names = dict(control, original="原模型")
        votes = comparison["direction_stats"]
        one_way = comparison["model"]["votes"] > 0 and not (
            votes["predicted_up"] and votes["predicted_down"]
        )
        parts += [
            "### 隔离对照 " + comparison["version"],
            "只替换漂移，与主预测一同封存。以原格实发时间、同一到期标签复算，预热纯漂移不计。没有改变正在使用的模型。",
            table(
                ["对照", "配对数", "交易日", "日均 log score 改善", "标准误"],
                [
                    [
                        table_names[code],
                        pair["n"],
                        pair["days"],
                        number(pair["delta"], 6),
                        number(pair["se"], 6),
                    ]
                    for code, pair in comparison["pairs"].items()
                ],
            ),
            f"全对照交集 {comparison['paired']} 格。已阅模拟只作开发诊断。"
            + ("候选所有方向票相同，等同单向基准，不能据此认定有择向能力。" if one_way else ""),
        ]
    slices = data["six_minutes"]["slices"]
    if slices:
        labels = dict(open="开盘", middle="日中", close="尾盘", low="低波动", high="高波动", unknown="风险分位未知")
        parts += [
            "### 六分钟预测分组",
            table(
                ["分组", "应发", "可评分", "方向命中", "MAE bp", "Brier", "对零配对格", "对零日均改善", "标准误"],
                [
                    [
                        label,
                        row["planned"],
                        row["model"]["n"],
                        percent(row["model"]["direction"]),
                        number(row["model"]["mae_bps"], 3),
                        number(row["model"]["brier"]),
                        row["zero"]["n"],
                        number(row["zero"]["delta"], 6),
                        number(row["zero"]["se"], 6),
                    ]
                    for key, label in labels.items()
                    if (row := slices.get(key))
                ],
            ),
            "时段按预测格末划分，11 点前为开盘，距实际收盘一小时内为尾盘。"
            "按已发日卡的历史波动分位分组，低于中位为低波动，其余已知分位为高波动。"
            "时段与波动分组分别统计，不可相加。分组只用于诊断。",
        ]
    if data["daily"]:
        parts += [
            "### 次日预测与成熟标签",
            table(
                [
                    "目标日",
                    "日卡",
                    "收盘估计",
                    "实收",
                    "上涨概率",
                    "上涨 Brier",
                    "放量概率",
                    "同状态 / 全部",
                    "实际量比",
                    "放量 Brier",
                    "标签时间 ET",
                ],
                [
                    [
                        d["day"],
                        d["version"][:12],
                        number(d["price"]),
                        number(d.get("actual_price")),
                        percent(d["p_up"]),
                        number(d["up_brier"]),
                        percent(d["heat"]),
                        f"{d['heat_samples']} / {d['heat_all']}"
                        if d["heat_samples"] is not None
                        else "—",
                        number(d["ratio"]),
                        number(d["heat_brier"]),
                        timestamp(d["label_at"]),
                    ]
                    for d in data["daily"]
                ],
            ),
            "量比按交易时长折算。同状态样本与全部样本是发卡前的历史转移次数，另按成熟目标日计算放量分数。",
        ]
    return parts


def render(r, context, plan):
    settings = plan["settings"]
    c, w = r["counts"], r["initialization"]
    progress = context["messages"]
    study = w.get("price_study")
    bars = w.get("bar_study")
    parts = [
        f"# {settings['symbol']} · 隔离历史评估",
        f"{r['first']} 至 {r['last']}，美国东部时间。收件与标签核验截至 {timestamp(r['as_of'])}。"
        f"市场输入 {settings['market']}，板块输入 {settings['sector']}，固定同业 {', '.join(settings['peers']) or '未指定'}。"
        "这组设置固定用于诊断，不表示在部署日前已完成择股或交易资格复核。"
        + ("按历史 K 线闭合后 1 秒模拟可见。真实收件较晚，缺当时发布延迟与版本链，不能证明实钟表现。日线为原价，分钟仅作拆股调整，不计算跨口径隔夜缺口。" if bars else "")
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
        + "历史回放的实钟连续有效影子日为 0。属初步诊断，无交易指令。"
        + (
            f"复核原报告 `{r['original_report']}` 时发现前收价不一致，"
            f"已排除 {'、'.join(r['anchor_exclusions'])} 的隔夜和收盘评分。日内和放量结果保留。"
            if r.get("anchor_exclusions")
            else ""
        ),
        "## 可用历史与运行记录",
        f"初始化起点 {w['first'] or '无可用前缀'}。可追溯 {w['eligible_sessions']} 个交易日，"
        f"配置所需窗口 {w['required_sessions']} 日。日期跨度不说明每路有数据，初始化不计分。",
        table(
            ["部署前接收版本", "日线", "分钟", "盘前", "新闻"],
            [
                [
                    "按闭合时间模拟" if bars else "按当时可见时间",
                    *(w["receipts"].get(k, 0) for k in ("daily", "minute", "pre", "news")),
                ]
            ],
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
    if "accuracy" in r:
        parts.extend(_accuracy_tables(context["accuracy"]))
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
        r = report_view(home, r, opened=b)
        result = audit(b, r)
        raw = render(r, result, plan).encode()
        # Keep the immutable archive layout, including any prior evaluation.
        path = (
            private(home / "evaluations") / f"{r['run']}-{digest(raw)[:16]}.md"
            if r.get("anchor_exclusions")
            else folder / "evaluation.md"
        )
        if path.exists():
            check(not path.is_symlink() and path.read_bytes() == raw, "EVALUATION_CHANGED")
        else:
            save(path, raw)
        return dict(run=r["run"], file=str(path), digest=digest(raw), **result)
    finally:
        b.close()
