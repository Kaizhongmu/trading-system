"""Pair issue/label IDs first. All numerical scoring is in log basis points."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import erfc, fsum, hypot, sqrt
from statistics import mean, stdev

from .. import conditional_gate
from ..calibration import log_score
from ..core import check, instant
from . import daily_coverage
from .clock import calendar, et
from .daily_data import pin
from .daily_review import TARGETS, coverage_monitors
from .guard import thresholds


def scores(triples):
    n = len(triples)
    errors, density, votes, brier, coverage = [], [], [], [], []
    bins = defaultdict(list)
    for y, mu, risk in triples:
        errors.append(y - mu)
        density.append(log_score(y, mu, risk))
        coverage.append(abs(y - mu) <= 1.6448536269514722 * risk)
        if mu and y:
            votes.append((mu > 0) == (y > 0))
        if y:
            p = erfc(-mu / (sqrt(2) * risk)) / 2
            bins[min(int(10 * p), 9)].append((p, int(y > 0)))
            brier.append((p - int(y > 0)) ** 2)
    calibration = []
    for k, records in sorted(bins.items()):
        p, y = zip(*records)
        calibration.append(dict(bin=k, n=len(records), p=mean(p), rate=mean(y)))
    return dict(
        n=n,
        votes=len(votes),
        hits=sum(votes),
        direction=mean(votes) if votes else None,
        log_score=mean(density) if n else None,
        gaussian90=mean(coverage) if n else None,
        bias_bps=mean(errors) if n else None,
        mae_bps=mean(map(abs, errors)) if n else None,
        rmse_bps=sqrt(mean(x * x for x in errors)) if n else None,
        brier=mean(brier) if brier else None,
        probability_n=len(brier),
        bins=calibration,
        ece=sum(c["n"] * abs(c["p"] - c["rate"]) for c in calibration) / len(brier) if brier else None,
    )


def compare(points, controls):
    paired = {}
    for name in controls:
        both = [
            (y, m, s, c[name])
            for y, m, s, c in points
            if c.get(name) and c[name][0] is not None and c[name][1] is not None and c[name][1] > 0
        ]
        a = scores([(y, m, s) for y, m, s, _ in both])
        b = scores([(y, other[0], other[1]) for y, _, _, other in both])
        paired[name] = dict(
            n=len(both),
            model=a,
            control=b,
            delta_log_score=a["log_score"] - b["log_score"] if both else None,
        )
    return dict(model=scores([(y, m, s) for y, m, s, _ in points]), paired=paired)


def _point(card, k):
    if not card or not card["sigma_day"]:
        return None
    if k == "id":
        return card["mu_id"], card["sigma_day"]
    if k == "on":
        return card["mu_on"], card["sigma_on"]
    return card["mu_close"], hypot(card["sigma_day"], card["sigma_on"])


def _binary(samples):
    """Use the stored binary target, including unchanged closes in P(close > prior)."""
    bins = defaultdict(list)
    losses = []
    for outcome, probability in samples:
        error = probability - int(outcome)
        bins[min(int(10 * probability), 9)].append(error)
        losses.append(error**2)
    return dict(
        n=len(samples),
        brier=mean(losses) if losses else None,
        ece=sum(abs(fsum(errors)) for errors in bins.values()) / len(samples) if samples else None,
    )


def _contrast(rows, key, *, binary=False):
    def score(y, forecast):
        return -((forecast - int(y)) ** 2) if binary else log_score(y, *forecast)

    groups = defaultdict(list)
    for day, y, forecasts in rows:
        if forecasts.get(key) is not None:
            groups[day].append(score(y, forecasts["model"]) - score(y, forecasts[key]))
    values = [mean(group) for group in groups.values()]
    return dict(
        n=sum(map(len, groups.values())),
        days=len(values),
        delta=mean(values) if values else None,
        se=stdev(values) / sqrt(len(values)) if len(values) > 1 else None,
    )


def _comparison(points, controls, *, binary=False):
    """Pair within one issue first. Only then average differences within each trading day."""

    def summary(rows, key):
        if binary:
            return _binary([(y, forecasts[key]) for _, y, forecasts in rows])
        return scores([(y, *forecasts[key]) for _, y, forecasts in rows])

    common = [row for row in points if all(row[2].get(key) is not None for key in controls)]
    return dict(
        model=summary(points, "model"),
        paired=len(common),
        pairs={key: _contrast(points, key, binary=binary) for key in controls},
        common={key: summary(common, key) for key in ("model", *controls)},
        common_deltas={key: _contrast(common, key, binary=binary) for key in controls},
    )


def minute_point(row, y, mu, sigma, controls):
    """A proxy or an absent receipt cannot enter the true order-flow comparison."""
    available = {
        key: value
        for key, value in controls.items()
        if value and value[0] is not None and value[1] and value[1] > 0
    }
    feature = row["features"]
    receipt = feature.get("quality", {}).get("flow_receipt") or {}
    if (
        row["prediction"].get("ofi_mode") != "TRUE_OFI"
        or feature.get("ofi_mode") != "TRUE_OFI"
        or not all(receipt.get(k) for k in ("version", "reference", "venue", "source"))
    ):
        available.pop("ofi", None)
    if trial := row.get("drift_comparison"):
        available["d1"] = (trial["mean_bps"], sigma)
    if trial := row.get("residual_comparison"):
        available["residual"] = (trial["mean_bps"], sigma)
        if (alt := row.get("window_comparison")) and alt["status"] == "research":
            available["alternative"] = (alt["mean_bps"], alt["sigma_bps"])
    if trial := row.get("shrink_comparison"):
        available["shrink"] = (trial["mean_bps"], trial["sigma_bps"])
    return row.get("slot"), (row["day"], y, dict(available, model=(mu, sigma)))


def _direction(points):
    votes = defaultdict(list)
    nonzero_up = predicted_up = neutral = flat = 0
    for day, y, forecasts in points:
        mu = forecasts["model"][0]
        if not y:
            flat += 1
        elif not mu:
            neutral += 1
        else:
            votes[day].append(int((mu > 0) == (y > 0)))
            nonzero_up += int(y > 0)
            predicted_up += int(mu > 0)
    rates = [mean(rows) for rows in votes.values()]
    n = sum(map(len, votes.values()))
    return dict(
        flat=flat,
        neutral=neutral,
        days=len(rates),
        daily=mean(rates) if rates else None,
        se=stdev(rates) / sqrt(len(rates)) if len(rates) > 1 else None,
        predicted_up=predicted_up,
        predicted_down=n - predicted_up,
        always_up=nonzero_up,
        always_down=n - nonzero_up,
    )


def _alternative(points):
    """One paired comparator. Cases without a time-of-issue receipt stay missing."""
    trial = []
    for day, y, forecasts in points:
        if "d1" not in forecasts:
            continue
        f = dict(forecasts)
        f["original"], f["model"] = f["model"], f.pop("d1")
        trial.append((day, y, f))
    if not trial:
        return None
    info = _comparison(trial, ("original", "zero", "market", "ofi", "frozen"))
    return dict(info, version="SV120-D1", direction_stats=_direction(trial))


def _gate_active(prediction, card):
    """A real rank and a classified, non-unit incumbent gate at issuance."""
    key, g = prediction.get("gate_branch"), prediction.get("gate")
    return (
        card.get("q_sigma") is not None
        and key in conditional_gate.KEYS
        and key not in conditional_gate.UNIT
        and type(g) in (int, float)
        and 0.5 <= g <= 2
        and g != 1
    )


def _residual(points, *, version, planned, issued, daily_up=None):
    """Only pairs actually issued at the same cutoff enter a comparison."""

    def trial(rows):
        for day, actual, f in rows:
            if f.get("residual") is not None:
                yield day, actual, dict(f, original=f["model"], model=f["residual"])

    pairs = list(trial(points))
    if daily_up is not None:
        probability = list(trial(daily_up))
        controls = ("original", "zero", "market", "frozen", "yesterday")
    else:
        # Like scores(), exclude flat minute labels from the binary sample.
        probability = [
            (day, actual > 0, {k: erfc(-v[0] / (sqrt(2) * v[1])) / 2 for k, v in f.items() if v})
            for day, actual, f in pairs
            if actual
        ]
        controls = ("original", "zero", "market", "frozen", "d1", "ofi")
    matched = _comparison(probability, controls, binary=True)
    return dict(
        version=version,
        planned=planned,
        issued=issued,
        labeled=len(pairs),
        model=scores([(y, *f["model"]) for _, y, f in pairs]),
        direction_stats=_direction(pairs),
        probability=matched,
    )


def _slices(lines, records, minutes):
    """Descriptive splits based only on the opening risk rank and scheduled slot clock."""
    planned, available, risks = Counter(), defaultdict(list), {}
    periods = {}
    for line in lines:
        n, day = line["planned"], line["day"]
        if not n:
            continue
        card = records.get(day, {}).get("card") or {}
        rank = card.get("q_sigma")
        risk = "unknown" if rank is None else "low" if rank < 0.5 else "high"
        risks[day] = risk
        planned[risk] += n
        duration = 210 if line["session"] == "early_close" else 390
        step = (duration - 6) // n
        for slot in range(n):
            offset = (slot + 1) * step
            period = "open" if offset < 90 else "close" if offset >= duration - 60 else "middle"
            periods[day, slot] = period
            planned[period] += 1
    for slot, point in minutes:
        day = point[0]
        if (day, slot) in periods:
            available[periods[day, slot]].append(point)
            available[risks[day]].append(point)
    result = {}
    for key, n in planned.items():
        group = available[key]
        stats = scores([(y, *f["model"]) for _, y, f in group])
        result[key] = dict(planned=n, model=stats, zero=_contrast(group, "zero"))
    return result


def _three_way(points, lines, *, version, activations=None, daily_up=None):
    """Report all scheduled days, but only compare three forecasts on the same issue."""
    keys = ("model", "residual", "alternative")
    daily = activations is not None
    returns, probability = defaultdict(list), defaultdict(list)
    for day, actual, f in points:
        if all(f.get(k) is not None for k in keys):
            returns[day].append((actual, f))
            if not daily and actual:
                probability[day].append(
                    (actual > 0, {k: erfc(-f[k][0] / (sqrt(2) * f[k][1])) / 2 for k in keys})
                )
    for day, up, p in daily_up or ():
        if all(p.get(k) is not None for k in keys):
            probability[day].append((up, p))
    rows = []
    for line in lines:
        day = line["day"]
        if line.get("initialization") or line["session"] == "closed":
            continue
        if daily:
            prior, issued, gaps = activations.get(day, (0, 0, {}))
            planned, original = 1, int(line["daily"])
        else:
            planned, original = line["planned"], line["issued"]
            prior = line.get("residual_issued", 0)
            issued, gaps = line.get("window_issued", 0), line.get("window_gaps", {})
        sample, probs = returns[day], probability[day]
        votes = [(y, f) for y, f in sample if y and all(f[k][0] for k in keys)]
        rows.append(
            dict(
                day=day,
                planned=planned,
                original_issued=original,
                previous_issued=prior,
                issued=issued,
                gaps=gaps,
                labeled=len(sample),
                votes=len(votes),
                flat=sum(y == 0 for y, _ in sample),
                neutral=sum(bool(y) for y, _ in sample) - len(votes),
                hits={k: sum((f[k][0] > 0) == (y > 0) for y, f in votes) for k in keys},
                always_down=sum(y < 0 for y, _ in votes),
                probability_n=len(probs),
                brier={
                    k: mean((p[k] - int(up)) ** 2 for up, p in probs) if probs else None for k in keys
                },
            )
        )
    scored = [r for r in rows if r["probability_n"]]
    return dict(
        version=version,
        days=rows,
        probability_days=len(scored),
        **{
            k: sum(r[k] for r in rows)
            for k in (
                "planned",
                "original_issued",
                "previous_issued",
                "issued",
                "labeled",
                "flat",
                "neutral",
                "votes",
                "always_down",
                "probability_n",
            )
        },
        hits={k: sum(r["hits"][k] for r in rows) for k in keys},
        brier={k: mean(r["brier"][k] for r in scored) if scored else None for k in keys},
    )


def accuracy(feed, counts, sessions, records, labels, minutes, lines):
    """Read-only supplemental statistics. Never enter a model, guard, or live-day ledger."""
    from . import day_residual, day_segments, minute_window

    activations = {}
    issued = Counter()
    points = defaultdict(list)
    daily = []
    controls = ("zero", "market", "yesterday", "frozen")
    for day in sorted(sessions):
        row = records.get(day)
        if not row or not row["issued"]:
            continue
        card = row["card"]
        detail = card.get("day_slot") or {}
        heat = detail.get("heat") or {}
        label = labels.get(day) or {}
        outcome = label.get("day_slot") or {}
        anchor = card.get("previous_close")
        price = card.get("implied_close")
        p = detail.get("p_up")
        h = heat.get("probability") if heat.get("status") == "ready" else None
        issued["close"] += price is not None
        issued["up"] += p is not None
        issued["heat"] += h is not None
        trace = dict(
            day=day,
            symbol=row["symbol"],
            version=card["version"],
            issued_at=row["at"],
            label_at=label.get("available_at"),
            parameters=detail.get("parameters", {}).get("ref"),
            price=price,
            p_up=p,
            up_brier=None,
            heat=h,
            heat_samples=heat.get("samples"),
            heat_events=heat.get("events"),
            heat_all=heat.get("all_samples"),
            pooled=heat.get("pooled_probability"),
            heat_brier=outcome.get("heat_brier"),
            ratio=outcome.get("ratio"),
            hot=outcome.get("hot"),
        )
        trial = day_residual.recorded(row)
        if trial is not None:
            issued["residual"] += 1
        segment, gaps = None, []
        if "segment_comparison" in row:
            segment = day_segments.recorded(feed.book.mode, row)
            gaps = segment["gaps"] if segment else ["SEGMENT_RECEIPT"]
            issued["segments_attempted"] += 1
        activations[day] = (
            int(trial is not None),
            int(bool(segment and segment["status"] == "research")),
            dict(Counter(gaps)),
        )
        daily.append(trace)
        if h is not None and "hot" in outcome:
            points["heat"].append((day, outcome["hot"], dict(model=h, pooled=trace["pooled"])))
        if label.get("close_gap") == "CLOSE_ANCHOR_MISMATCH":
            trace["gap"] = label["close_gap"]
            continue
        if label.get("close") is None or anchor is None:
            continue
        old, bar = feed.daily_pair(
            row,
            sessions[day]["previous_session"],
            label.get("input_cutoff", label["available_at"]),
            label=label,
        )
        # A revision frozen before issue may differ from the first print underlying the label.
        # Do not infer a price from a return on another anchor or silently change the target.
        if not old or not bar or old["close"] != anchor:
            trace["gap"] = "CLOSE_ANCHOR_MISMATCH"
            continue
        trace["actual_price"] = bar["close"]
        frozen = row.get("frozen") or {}
        same = frozen.get("previous_close") == anchor
        mu, sigma = _point(card, "close")
        yesterday = card.get("sigma_yesterday")
        forecasts = dict(
            model=(mu, sigma),
            zero=(0.0, sigma),
            market=(card["market_on"] + card["market_id"], sigma),
            yesterday=(0.0, yesterday) if yesterday else None,
            frozen=_point(frozen, "close") if same else None,
        )
        if trial is not None:
            forecasts["residual"] = (trial["mu_close"], trial["sigma_close"])
        if segment and segment["status"] == "research":
            forecasts["alternative"] = (segment["mu_close"], segment["sigma_close"])
        if price is not None:
            points["close"].append((day, label["close"], forecasts))
            trace["price_error"] = bar["close"] - price
        if p is not None and "up" in outcome:
            trace["up_brier"] = outcome["up_brier"]
            probabilities = {k: erfc(-v[0] / (sqrt(2) * v[1])) / 2 for k, v in forecasts.items() if v}
            probabilities["model"] = p
            if "alternative" in probabilities:
                probabilities["alternative"] = segment["p_up"]
            probabilities["frozen"] = (frozen.get("day_slot") or {}).get("p_up") if same else None
            points["up"].append((day, outcome["up"], probabilities))

    result = dict(daily=daily)
    for key in ("close", "up", "heat"):
        group = _comparison(
            points[key], ("pooled",) if key == "heat" else controls, binary=key != "close"
        )
        result[key] = dict(
            group, planned=counts["sessions"], issued=issued[key], labeled=len(points[key])
        )
    errors = [abs(d["price_error"]) for d in daily if "price_error" in d]
    result["close"]["mae_price"] = mean(errors) if errors else None
    result["close"]["direction_stats"] = _direction(points["close"])
    scored = [point for _, point in minutes]
    result["six_minutes"] = dict(
        _comparison(scored, ("zero", "market", "ofi", "frozen")),
        direction_stats=_direction(scored),
        drift_comparison=_alternative(scored),
        slices=_slices(lines, records, minutes),
        planned=counts["planned"],
        issued=counts["issued"],
        labeled=counts["labeled"],
        warmup=counts.get("clock_warmup", 0),
        warmup_labeled=counts.get("clock_warmup_labeled", 0),
    )
    if issued["residual"]:
        result["close"]["residual_comparison"] = _residual(
            points["close"],
            version=day_residual.VERSION,
            planned=counts["sessions"],
            issued=issued["residual"],
            daily_up=points["up"],
        )
    if n := sum(x.get("residual_issued", 0) for x in lines):
        trial = _residual(scored, version="SV133-R1", planned=counts["planned"], issued=n)
        trial["gated"] = sum(x.get("residual_gated", 0) for x in lines)
        result["six_minutes"]["residual_comparison"] = trial
    if issued["segments_attempted"]:
        result["close"]["segment_comparison"] = _three_way(
            points["close"],
            lines,
            version=day_segments.VERSION,
            activations=activations,
            daily_up=points["up"],
        )
    if any("window_issued" in x for x in lines):
        result["six_minutes"]["window_comparison"] = dict(
            _three_way(scored, lines, version=minute_window.VERSION),
            gated=sum(x.get("window_gated", 0) for x in lines),
        )
    from . import shrink_scores

    if block := shrink_scores.summary(scored, lines, records):
        result["six_minutes"]["shrink_comparison"] = block
    return result


def _coverage_snapshot(book, closed, records, labels, at):
    """Pin the last closed session's selection, not the latest UI selection."""
    settings = locked = source = None
    if closed:
        last = closed[-1]
        locked = last["session_date"]
        if locked in records:
            settings = records[locked]["settings"]
            source = "activation"
        else:
            checkpoints = [
                cp
                for cp in book.history("checkpoint", last["open_at"], 12)
                if cp["target"] == locked and cp["revision"] in ("v1", "initialization")
            ]
            if checkpoints:
                base = next((cp for cp in checkpoints if cp["revision"] == "v1"), checkpoints[0])
                settings, source = base["settings"], base["revision"]
            else:
                settings = book.latest("selection", last["open_at"])
                source = "open" if settings else None
    ref = pin(settings) if settings else None
    scope = daily_coverage.latest([s["session_date"] for s in closed], records, ref)
    days = [
        daily_coverage.matched(
            s, records.get(s["session_date"]), labels.get(s["session_date"]), ref, scope
        )
        for s in closed
    ]
    snapshot = dict(
        as_of=at,
        last=locked,
        selection_ref=ref,
        selection_source=source,
        scope=scope,
        trial=thresholds(settings) if settings else None,
        days=days,
    )
    return dict(snapshot, version=pin(snapshot))


def report(book, first, last, at):
    from .net import ExecutionAudit

    schedule = calendar(first, last)
    sessions = {s["session_date"]: s for s in schedule if first <= s["session_date"] <= last}
    plan = book.latest("plan", at) or {}
    floor = plan.get("first") or (plan.get("initialization") or {}).get("through_exclusive")
    cutoff = instant(at)
    closed = [
        s
        for s in schedule
        if s["close_at"]
        and s["session_date"] <= last
        and (not floor or s["session_date"] >= floor)
        and instant(s["close_at"]) <= cutoff
    ][-120:]
    begin = min(first, closed[0]["session_date"]) if closed else first
    daily_records, daily_labels, warm = daily_coverage.history(book, begin, last, at)
    if floor:
        warm.update(day for day in sessions if day < floor)
    if getattr(book, "initializing", False) and first == last:
        # A warm-up job needs its own same-day quality report for the minute guard.
        # Its measurements never enter the deployed rolling coverage or evaluation.
        warm.clear()
        closed = []
    elif warm:
        # A historical prefix is outside evaluation. Never remove a gap in the middle.
        active = min((day for day in daily_records if day not in warm), default=None)
        prefix = [day for day in warm if not active or day < active]
        if prefix:
            bound = max(prefix)
            closed = [s for s in closed if s["session_date"] > bound]
    for day in warm:
        daily_records.pop(day, None)
        daily_labels.pop(day, None)
    snapshot = _coverage_snapshot(book, closed, daily_records, daily_labels, at)
    monitors = coverage_monitors(snapshot, at)
    audit = ExecutionAudit(book, sessions, at)
    rows = {
        s["session_date"]: dict(
            day=s["session_date"],
            session=s["session_type"],
            planned=0,
            minute_scheduled=False,
            checked=0,
            issued=0,
            labeled=0,
            daily=False,
            settled=False,
            gaps=[],
            missing_sources=0,
            halted_warmup=0,
            clock_warmup=0,
            clock_warmup_labeled=0,
            reasons=Counter(),
            observed_slots=0,
            minute_controls=Counter(),
            minute_modes=Counter(),
        )
        for s in sessions.values()
    }
    daily, windows = defaultdict(list), []
    supplement = book.mode in ("fixture", "replay") and not book.job
    minutes = []
    conformal = defaultdict(list)
    after = et(first, "00:00").isoformat()
    for day, line in rows.items():
        if day in warm:
            line["initialization"] = True
            continue
        if line["session"] == "closed":
            continue
        issued = daily_records.get(day)
        selection = (
            issued["settings"] if issued else book.latest("selection", et(day, "09:30").isoformat())
        )
        if selection:
            width = selection["minutes"]
            scheduled = (issued or {}).get("minute_scheduled", True)
            line.update(
                symbol=selection["symbol"],
                minute_scheduled=scheduled,
                planned=((210 if line["session"] == "early_close" else 390) - 6) // width
                if scheduled
                else 0,
            )
        if not issued:
            line["gaps"].append("NO_ACTIVATION")
            continue
        card = issued["card"]
        line.update(daily=issued["issued"], gaps=issued["gaps"], revision=issued["revision"])
        if issued["issued"]:
            cp = issued["checkpoint"]
            line.update(
                card=card["version"],
                model=cp["model"],
                baseline=card["baseline_version"],
                sigma_yesterday=card.get("sigma_yesterday"),
                status=card["status"],
                rv_basis=card.get("rv_basis"),
                iv_mode=card.get("iv_mode"),
                cutoff=card["at"],
                window_end=card["window_end"],
                errors_used=cp["matured_errors"],
                initial_at=(cp.get("initial") or {}).get("at"),
                initial_baseline=(cp.get("initial") or {}).get("baseline"),
                mu_close=card["mu_close"],
                sigma_on=card["sigma_on"],
                frozen_id=(issued.get("frozen") or {}).get("mu_id"),
                mu_id=card["mu_id"],
                sigma_day=card["sigma_day"],
                mu_on=card["mu_on"],
            )
            if day not in daily_labels:
                from .restrictions import interrupted_day
                from .inputs import Feed

                if interrupted_day(Feed(book), issued, sessions[day], at):
                    line["gaps"] = [*line["gaps"], "DAY_INTERRUPTED"]
            for k, bands in card["bands"].items():
                if bands:
                    line.setdefault("bands", {})[k] = bands
    for day, label in daily_labels.items():
        if day not in rows or day in warm:
            continue
        r = daily_records[day]
        c = r["card"]
        if label.get("close_gap") == "CLOSE_ANCHOR_MISMATCH":
            rows[day]["gaps"] = [*rows[day]["gaps"], label["close_gap"]]
        rows[day].update(
            settled=True,
            actual_id=label["id"],
            actual_on=label["on"],
            actual_close=label["close"],
            label_at=label["available_at"],
            observed=label["observed_at"],
            basis=label["basis"],
        )
        for k in ("id", "on", "close"):
            if label[k] is None:
                continue
            mu, s = _point(c, k)
            market = c["market_" + k] if k != "close" else c["market_id"] + c["market_on"]
            daily[k].append(
                (
                    label[k],
                    mu,
                    s,
                    dict(
                        zero=(0, s),
                        market=(market, s),
                        yesterday=(0, c["sigma_yesterday"]) if c.get("sigma_yesterday") else None,
                        frozen=_point(r["frozen"], k),
                    ),
                )
            )
            if c["bands"].get(k):
                for level, (low, high) in c["bands"][k].items():
                    conformal[k, level].append((low <= label[k] <= high, high - low))
    for _, r, _ in book.rows("slot", at, after=after):
        if r["day"] in rows and r["day"] not in warm:
            audit.record(r)
    for labeled in (True, False):
        for _, r, label in book.rows("slot", at, labeled=labeled, after=after, include_rejected=True):
            if r["day"] not in rows or r["day"] in warm:
                continue
            line = rows[r["day"]]
            line["checked"] += 1
            pred = r["prediction"]
            quality = r["features"].get("quality", {})
            if (
                not r["features"].get("gaps")
                and r["features"].get("digest")
                and (instant(r["at"]) - instant(r["end"])).total_seconds() <= 10
                and not set(pred.get("gaps", [])).intersection({"INACTIVE_TARGET", "LATE_COMPUTE"})
                and len(quality.get("feeds", {})) == 3
            ):
                line["observed_slots"] += 1
            line["minute_modes"][pred["status"]] += 1
            if pred["mean_bps"] is None:
                if supplement:
                    check("shrink_comparison" not in r, "SHRINK_RECEIPT")
                if any(
                    x in ("SYMBOL_HALTED_OR_WARMUP", "SYMBOL_OPEN_UNAVAILABLE", "INACTIVE_TARGET")
                    for x in pred["gaps"]
                ):
                    line["halted_warmup"] += 1
                elif any(
                    x.startswith(("MARKET_", "SECTOR_", "SYMBOL_", "SLOT_", "LATE_"))
                    for x in pred["gaps"]
                ):
                    line["missing_sources"] += 1
                line["reasons"].update(pred["gaps"])
                continue
            line["issued"] += 1
            if supplement and r.get("residual_comparison") is not None:
                from .minute_residual import recorded

                activation = daily_records[r["day"]]
                card = activation["card"]
                check(recorded(book.mode, r, activation) is not None, "RESIDUAL_RECEIPT")
                line["residual_issued"] = line.get("residual_issued", 0) + 1
                line["residual_gated"] = line.get("residual_gated", 0) + int(_gate_active(pred, card))
            previous = []
            if supplement and "window_comparison" in r:
                from . import minute_window

                activation = daily_records[r["day"]]
                previous = minute_window.history(book, r, activation)
                window = minute_window.recorded(book.mode, r, activation, previous)
                check(window is not None, "WINDOW_RECEIPT")
                accepted = window["status"] == "research"
                line["window_issued"] = line.get("window_issued", 0) + int(accepted)
                line["window_gated"] = line.get("window_gated", 0) + int(
                    accepted and _gate_active(pred, activation["card"])
                )
                if not accepted:
                    line.setdefault("window_gaps", Counter())[window["gap"]] += 1
            if supplement:
                from . import minute_shrink

                activation = daily_records.get(r["day"], {})
                expected = (
                    bool(activation.get("minute_shrink_fit")) and pred.get("model_used") != "WARMUP_DRIFT"
                )
                check(("shrink_comparison" in r) == expected, "SHRINK_RECEIPT")
                if expected:
                    trial = minute_shrink.recorded(book.mode, r, activation, previous)
                    check(trial is not None, "SHRINK_RECEIPT")
                    info = line.setdefault(
                        "shrink_counts", dict(fitted=0, fallback=0, changed=0, prior=0)
                    )
                    info["fitted" if trial["status"] == "research" else "fallback"] += 1
                    info["changed"] += int(trial["mean_bps"] != pred["mean_bps"])
                    info["prior"] += int(trial["prior_up"] is not None)
            if pred.get("model_used") == "WARMUP_DRIFT":
                line["clock_warmup"] += 1
            if label is None:
                line["reasons"]["LABEL_TIMESTAMP" if labeled else "PENDING_LABEL"] += 1
                continue
            line["labeled"] += 1
            if pred.get("model_used") == "WARMUP_DRIFT":
                line["clock_warmup_labeled"] += 1
                continue
            sigma = pred["sigma_bps"]
            controls = {k: (v, sigma) for k, v in pred["controls"].items()}
            frozen = r["frozen"]
            if (
                frozen
                and frozen.get("mean_bps") is not None
                and frozen.get("model_used") != "WARMUP_DRIFT"
            ):
                controls["frozen"] = (frozen["mean_bps"], frozen["sigma_bps"])
            controls["unit_gate"] = (pred["g_equal_one"], sigma)
            line["minute_controls"].update(k for k, v in controls.items() if v[0] is not None)
            windows.append((label["actual_bps"], pred["mean_bps"], sigma, controls))
            if supplement:
                minutes.append(minute_point(r, *windows[-1]))
    stats = {
        k: sum(x[k] for x in rows.values())
        for k in ("planned", "checked", "issued", "labeled", "daily", "settled")
    }
    stats["clock_warmup"] = sum(x["clock_warmup"] for x in rows.values())
    stats["clock_warmup_labeled"] = sum(x["clock_warmup_labeled"] for x in rows.values())
    stats["sessions"] = sum(x["session"] != "closed" and x["day"] not in warm for x in rows.values())
    stats["missed"] = stats["planned"] - stats["checked"]
    stats["no_prediction"] = stats["checked"] - stats["issued"]
    for line in rows.values():
        line["observed_complete"] = bool(line["planned"] and line["observed_slots"] == line["planned"])
        eligible = line["planned"] - line["clock_warmup"]
        line["comparison_planned"] = eligible
        line["paired_complete"] = bool(
            line["observed_complete"]
            and eligible > 0
            and line["labeled"] == line["planned"]
            and line["clock_warmup_labeled"] == line["clock_warmup"]
            and all(line["minute_controls"][k] == eligible for k in ("zero", "market", "ofi"))
        )
    stats.update(
        observed_slots=sum(line["observed_slots"] for line in rows.values()),
        observed_days=sum(line["observed_complete"] for line in rows.values()),
        paired_days=sum(line["paired_complete"] for line in rows.values()),
    )
    latest = book.latest("training", at) or {}
    reviewed = latest.get("review", {}).get("live_day_credit", 0) if book.mode == "local" else 0
    result = dict(
        mode=book.mode,
        first=first,
        last=last,
        as_of=at,
        days=list(rows.values()),
        counts=stats,
        production=False,
        orders=False,
        live_shadow_days=0,
        candidate_streak=reviewed,
        part1_coverage=snapshot,
        **audit.result(),
        six_minutes=compare(windows, ("zero", "market", "ofi", "unit_gate", "frozen")),
    )
    for k, name in TARGETS:
        result[name] = compare(daily[k], ["zero", "market", "yesterday", "frozen"])
        intervals = {}
        for level in ("80", "90"):
            obs = conformal[k, level]
            intervals[level] = dict(
                n=len(obs),
                coverage=mean(x[0] for x in obs) if obs else None,
                width=mean(x[1] for x in obs) if obs else None,
            )
        result[name]["conformal"] = intervals
        result[name]["T16"] = monitors[name]
    if supplement:
        from .inputs import Feed

        result["accuracy"] = accuracy(
            Feed(book), stats, sessions, daily_records, daily_labels, minutes, result["days"]
        )
    return result
