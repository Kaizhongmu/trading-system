"""Pair issue/label IDs first. All numerical scoring is in log basis points."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import erfc, hypot, sqrt
from statistics import mean

from ..calibration import log_score
from ..core import instant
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
    return result
