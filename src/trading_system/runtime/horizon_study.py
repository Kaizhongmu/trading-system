"""Read-only horizon experiment on one sealed replay. No collection, training jobs or promotion."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date

from ..core import ET, check, decode, instant
from ..observations import log_bps
from ..slots import MINUTE, step
from ..trading_clock import calendar_rows
from . import horizon_bias, horizon_model as model, horizon_offset, horizon_scores
from . import minute_window, minute_residual
from .book import Book
from .clock import SCHEDULE_NOTICE, day_tasks, et
from .inputs import Feed
from .minute_resume import window_veto
from .outcomes import _window_targets, bind
from .signal_factors import number, pin
from .workspace import child, read_report


def _variants(groups, probe):
    """Use identical training observations for each with/without comparison."""
    core = tuple(model._groups(model.DEFAULT_GROUPS if groups is None else groups))
    probes = tuple(model._groups(model.GROUPS if probe is None else probe)) if probe != [] else ()
    pairs = {}
    for group in probes:
        other = tuple(g for g in core if g != group)
        pairs[group] = (tuple(model._groups([*other, group])), other)
    return core, pairs


def _estimate(training, h, day, symbol, cutoff, core, pairs):
    cache = {}

    def fitted(groups, required):
        # Fit once per group and training support. The cutoff stays fixed throughout assessment.
        key = (groups, required)
        if key not in cache:
            cache[key] = model.fit(
                training,
                horizon=h,
                day=day,
                cutoff=cutoff,
                symbol=symbol,
                groups=groups,
                support=required,
            )
        return cache[key]

    base = fitted(core, core)
    pairs = {
        name: (fitted(with_group, with_group), fitted(without, with_group))
        for name, (with_group, without) in pairs.items()
    }
    return base, pairs


def _receipt(book, topic, key):
    stored = book.conn.execute(
        "SELECT at,body FROM messages WHERE topic=? AND id=?", (topic, key)
    ).fetchone()
    if not stored:
        return None
    at, raw = stored
    value = decode(raw)
    check(instant(value["at"]) == instant(at), "HORIZON_RECEIPT")
    return value


def _w6(mode, row, active, prior, spec):
    """Re-evaluate the pinned W6 rule on the then-sealed feature prefix, never write it back."""
    if not spec:
        return None
    launch = dict(active, minute_residual_parameters=spec)
    r1 = minute_residual.residual_comparison(
        mode, row["prediction"], launch["card"], row["features"], at=row["at"], parameters=spec
    )
    if not r1:
        return None
    enriched = dict(row, residual_comparison=r1)
    prior[row["slot"]] = enriched
    n = 6 // launch["settings"]["minutes"]
    prefix = [prior.get(i) for i in range(row["slot"] - n + 1, row["slot"])]
    value = minute_window.comparison(mode, enriched, launch, prefix)
    return value.get("p_up") if value and value["status"] == "research" else None


def _label(feed, key, raw, daily, at, h):
    end = instant(raw["end"])
    target = end + h * MINUTE
    gap = window_veto(feed.book, end, target, at)
    if gap:
        return None, gap
    bars, gap = _window_targets(feed, raw, daily["settings"]["peers"], at, minutes=h)
    if gap:
        return None, gap
    base = raw["features"].get("close")
    check(number(base) and base > 0, "HORIZON_ANCHOR")
    y = log_bps(base, bars[-1]["close"])
    if h == 6:
        # Use a genuine label. Do not manufacture an outcome for a stopped original.
        saved = feed.book.recorded("slot", key, at)
        if not saved:
            return None, "MISSING_SIX_LABEL"
        check(
            instant(saved["end"]) == target <= instant(saved["available_at"]) <= instant(at)
            and saved["source"] == bind(bars)
            and saved["actual_bps"] == y,
            "HORIZON_ORIGINAL_LABEL",
        )
    return y, None


def _forecast(f, fitted):
    base, pairs = fitted
    if base["rule"] == horizon_offset.VERSION:
        return dict(
            p_up=horizon_offset.predict(base, f),
            prior_p_up=base["prior_p_up"],
            shrunk_prior_p_up=base["shrunk_prior_p_up"],
            variants={},
        )
    return dict(
        p_up=model.predict(base, f),
        prior_p_up=base["prior_p_up"],
        variants={group: [model.predict(a, f), model.predict(b, f)] for group, (a, b) in pairs.items()},
    )


def _day(
    book, day, dates, settings, horizons, fits, spec, gaps, *, offset=False, verify_warmup=False
):
    """Freeze the full scheduled grid before asking for any evaluation labels."""
    active = _receipt(book, "daily", day)
    symbol = settings["symbol"]
    close = instant(dates[day]["close_at"])
    width = settings["minutes"]
    issued, prior = [], {}
    opening = instant(dates[day]["open_at"])
    for task in day_tasks(day, dates, width):
        if task.name != "slot":
            continue
        index = int(task.part)
        end = opening + (index + 1) * step(width)
        key = f"{day}/{index}"
        raw = _receipt(book, "slot", key)
        failure, w6 = None, None
        if not active or not active.get("issued"):
            failure = "NO_ACTIVE_CARD"
        elif not raw or (raw.get("prediction") or {}).get("mean_bps") is None:
            failure = "PRIMARY_WITHHELD"
        else:
            warming = raw["prediction"].get("model_used") == "WARMUP_DRIFT"
            if not warming or offset or verify_warmup:
                check(
                    raw["day"] == day
                    and raw["slot"] == index
                    and instant(raw["end"]) == end
                    and raw["symbol"] == symbol
                    and active["settings"] == settings,
                    "HORIZON_GRID_BINDING",
                )
            if warming:
                if offset or verify_warmup:
                    model.verify_warmup(raw, active)
                failure = "WARMUP"
            elif fits:
                w6 = _w6(book.mode, raw, active, prior, spec)
        for h in horizons:
            eligible = end + h * MINUTE <= close
            cell = dict(
                symbol=symbol,
                day=day,
                at=end.astimezone(ET).isoformat(),
                horizon=h,
                eligible=eligible,
                p_up=None,
                prior_p_up=None,
                variants={},
            )
            f = None
            if eligible:
                if offset and fits and failure in (None, "WARMUP"):
                    # Mirror the runtime's issued denominator even if the research variant must abstain.
                    cell.update(original_ref=raw["prediction"]["digest"], original_warmup=failure == "WARMUP")
                    if failure == "WARMUP":
                        cell["original_p_up"] = raw["prediction"].get("p_up")
                if failure:
                    gaps[str(h)][failure] += 1
                else:
                    f = model.features(raw, active, h)
                    if offset:
                        f = horizon_offset.bind(f, raw["prediction"])
                    cell["features_ref"] = f["digest"]
                    cell["missing_groups"] = f["missing"]
                    if fits:
                        cell.update(_forecast(f, fits[h]))
                        if cell["p_up"] is None:
                            base = fits[h][0]
                            reason = base["reason"] or (horizon_offset.missing(f) if offset else None)
                            gaps[str(h)][reason or "MISSING_GROUPS"] += 1
                        if h == 6:
                            original = raw["prediction"].get("p_up")
                            cell.update(original_p_up=original, w6_p_up=w6)
            issued.append((cell, f, raw, key))
    return active, issued


def _mature(feed, active, issued, at, gaps):
    output = []
    for cell, features, raw, key in issued:
        if not features:
            continue
        h = cell["horizon"]
        y, gap = _label(feed, key, raw, active, at, h)
        if gap:
            gaps[str(h)][gap] += 1
        cell["actual_bps"] = y
        cell["halted"] = gap in ("ANCHOR_INTERRUPTED", "WINDOW_INTERRUPTED")
        if y is not None:
            output.append(dict(features=features, actual_bps=y, matured_at=at))
    return output


def _model_summary(fits):
    common = (
        "status",
        "reason",
        "version",
        "training_ref",
        "available_n",
        "missing_counts",
        "n",
        "days",
        "dates",
        "prior_p_up",
    )
    calibrated = (
        "rule",
        "ridge",
        "original_mean_p_up",
        "shrunk_prior_p_up",
        "training_intercept",
        "residual_center",
        "slope",
    )
    result = {}
    for h, (base, controls) in fits.items():
        keys = common + calibrated if base["rule"] == horizon_offset.VERSION else common
        item = {k: base[k] for k in keys}
        item["controls"] = {
            g: dict(
                with_version=a["version"],
                without_version=b["version"],
                n=a["n"],
                available_n=a["available_n"],
                missing_counts=a["missing_counts"],
                days=a["days"],
                status=a["status"],
                reason=a["reason"],
            )
            for g, (a, b) in controls.items()
        }
        result[str(h)] = item
    return result


def _effects(rows, pairs, horizons):
    out = {}
    for name in pairs:
        sample = []
        for row in rows:
            plus, minus = row["variants"].get(name, (None, None))
            sample.append(dict(row, p_up=plus, without_p_up=minus))
        out[name] = horizon_scores.factor_pairs(sample, horizons=horizons)
        for h in horizons:
            offered = [r for r in rows if r["eligible"] and r["horizon"] == h and "features_ref" in r]
            out[name][str(h)].update(
                available=sum(name not in row["missing_groups"] for row in offered),
                input_missing=sum(name in row["missing_groups"] for row in offered),
                core_issued=sum(row["p_up"] is not None for row in offered),
            )
    return out


def _opening_check(book, plan, dates, first, last):
    """Separate from fitting, labels and development-sample selection."""
    from . import horizon_opening

    settings, feed = plan["settings"], Feed(book)
    declaration = dict(
        feature=horizon_opening.VERSION,
        first=first,
        last=last,
        horizons=[6],
        cadence=2,
        assessment_labels=False,
        source=pin(plan),
        selection_ref=pin(settings),
        scheduled="original_six_minute_grid",
        returns="simple",
        window="15:30-16:00 ET",
    )
    results = {}
    for day, session in dates.items():
        if day < first or not session["open_at"]:
            continue
        check(instant(session["close_at"]) + MINUTE <= instant(plan["as_of"]), "HORIZON_NOT_CLOSED")
        active, issued = _day(
            book, day, dates, settings, (6,), None, None, {"6": Counter()}, verify_warmup=True
        )
        results[day] = horizon_opening.summarize(feed, plan, session, active, issued)
    return dict(
        mode=book.mode,
        use="feature_availability_only",
        production=False,
        orders=False,
        published=False,
        live_shadow_days=0,
        promoted=False,
        plan=declaration,
        plan_ref=pin(declaration),
        days=results,
    )


def evaluate(
    book, plan, *, first, last, horizons, groups=None, probe=None, probability_mode=None, opening_market=False
):
    """Training ends before the first assessment day. Never use evaluation outcomes for fitting."""
    check(
        book.mode in ("fixture", "replay") and book.conn.execute("PRAGMA query_only").fetchone()[0],
        "HORIZON_READ_ONLY",
    )
    check(
        type(horizons) is tuple
        and 6 in horizons
        and len(set(horizons)) == len(horizons)
        and all(type(h) is int and h in model.HORIZONS for h in horizons),
        "HORIZON_SET",
    )
    check(plan["first"] <= first <= last <= plan["last"], "HORIZON_DATES")
    settings = plan["settings"]
    if probability_mode is not None or opening_market:
        check(
            (
                (opening_market is True and probability_mode is None)
                or (
                    opening_market is False
                    and probability_mode in ("diagnose", "residual-offset", "residual-profile")
                )
            )
            and type(settings["minutes"]) is int
            and settings["minutes"] == 2
            and horizons == (6,)
            and groups is None
            and probe is None,
            "HORIZON_PROBABILITY_SCOPE",
        )
        probe = []
    diagnose = probability_mode == "diagnose"
    offset = probability_mode == "residual-offset"
    profiled = probability_mode == "residual-profile"
    dates = {
        s["session_date"]: s
        for s in calendar_rows(
            date.fromisoformat(plan["first"]), date.fromisoformat(last), available_at=SCHEDULE_NOTICE
        )
    }
    check(
        first in dates and last in dates and dates[first]["open_at"] and dates[last]["open_at"],
        "HORIZON_DATES",
    )
    if opening_market:
        return _opening_check(book, plan, dates, first, last)
    core, pairs = _variants(("residual",) if offset else groups, probe)
    cutoff = et(first, "09:00").isoformat()
    spec = None if diagnose or profiled else minute_residual.freeze_parameters()
    declaration = dict(
        model=horizon_offset.VERSION if offset else model.VERSION,
        training_cutoff=cutoff,
        first=first,
        last=last,
        horizons=list(horizons),
        cadence=settings["minutes"],
        anchor="closed_slot_end",
        scheduled="original_six_minute_grid",
        groups=list(core),
        probe=list(pairs),
        label_cutoff="session_close_plus_one_minute",
        controls=["half", "earlier_days", "original_6"],
        w6=minute_window.VERSION if spec else None,
        w6_source="recomputed_from_frozen_inputs",
        w6_parameters=pin(spec) if spec else None,
        source=pin(plan),
    )
    if offset:
        declaration.update(
            probability_mode=probability_mode,
            anchor_probability="original_6",
            controls=[*declaration["controls"], "shrunk_prior"],
        )
    if diagnose:
        declaration.update(probability_mode=probability_mode, assessment_labels=False, w6_source=None)
    if profiled:
        from . import horizon_profile

        curves = {}
        declaration.update(
            probability_mode=probability_mode,
            residual_scale=horizon_profile.VERSION,
            controls=[*declaration["controls"], "uniform"],
            w6_source=None,
        )
    feed = Feed(book)
    decomposition = {}
    training, predictions, frozen, decisions, checks = [], [], {}, [], []
    gaps = {str(h): Counter() for h in horizons}
    training_gaps = {str(h): Counter() for h in horizons}
    for day, session in sorted(dates.items()):
        if not session["open_at"]:
            continue
        # Use the original scheduled review. Never advance the information clock into another session.
        at = (instant(session["close_at"]) + MINUTE).astimezone(ET).isoformat()
        check(instant(at) <= instant(plan["as_of"]), "HORIZON_NOT_CLOSED")
        train = day < first
        fits = scale_fits = None
        if not train:
            if profiled:
                scale_fits = horizon_profile.fit(training, day, settings["symbol"], cutoff)
                trial, uniform, full = scale_fits
                frozen[day] = _model_summary({6: (trial, {})})
                for key, control in (("uniform", uniform), ("uniform_all", full)):
                    frozen[day]["6"][key] = _model_summary({6: (control, {})})["6"]
            elif offset:
                base = horizon_offset.fit(training, day=day, symbol=settings["symbol"], cutoff=cutoff)
                fits = {6: (base, {})}
            else:
                fits = {
                    h: _estimate(training, h, day, settings["symbol"], cutoff, core, pairs) for h in horizons
                }
            if fits:
                frozen[day] = _model_summary(fits)
        active, issued = _day(
            book,
            day,
            dates,
            settings,
            horizons,
            fits,
            spec,
            training_gaps if train else gaps,
            offset=offset,
            verify_warmup=profiled,
        )
        if profiled:
            scaled, curves[day] = horizon_profile.apply(
                feed, active, session, issued, _receipt, scale_fits, (training_gaps if train else gaps)["6"]
            )
        if train:
            samples = _mature(feed, active, issued, at, training_gaps)
            if profiled:
                for sample in samples:
                    sample["scaled"] = scaled.get(sample["features"]["digest"])
            training.extend(samples)
        else:
            decisions.append(pin([cell for cell, *_ in issued]))
            if diagnose:
                decomposition[day] = horizon_bias.explain(fits[6][0], training, issued)
            else:
                checks.append((active, issued, at))
    # Commit only information known before outcomes. Diagnostics do not request assessment labels.
    report = dict(
        mode=book.mode,
        use="exploration_only",
        production=False,
        orders=False,
        published=False,
        live_shadow_days=0,
        promoted=False,
        plan=declaration,
        plan_ref=pin(declaration),
        predictions_ref=pin(decisions),
        fits=frozen,
        gaps=gaps,
        training_gaps=training_gaps,
    )
    if diagnose:
        return dict(report, decomposition=decomposition)
    for active, issued, at in checks:
        _mature(feed, active, issued, at, gaps)
        predictions.extend(cell for cell, *_ in issued)
    scores = horizon_scores.summarize(predictions, horizons=horizons, offset=offset)
    if profiled:
        horizon_profile.compare(scores, predictions)
        report["profiles"] = curves
    return dict(
        report,
        scores=scores,
        factors=_effects(predictions, pairs, horizons),
    )


def study(home, run, **parameters):
    """Resolve an explicitly named, sealed replay. The live book is never opened."""
    report = read_report(home, run)
    with closing(Book(child(home / "replays", run), "replay", readonly=True)) as book:
        book.conn.execute("BEGIN")
        final = book.read("result", "final")
        plan = book.read("plan", "plan")
        check(
            final
            and plan
            and final["run"] == run
            and final["report"] == pin(report)
            and final["plan"] == pin(plan),
            "REPORT_CHANGED",
        )
        return evaluate(book, plan, **parameters)
