"""HIST-03. Accelerated exchange clock. Isolated research only, never a live exchange."""
from __future__ import annotations

from datetime import date
from fractions import Fraction
from pathlib import Path

from . import calibration, closed_training, prior, replay_context, segment_research, segment_testbed, training
from .core import ET, canonical, check, decode, digest, instant
from .live_book import read
from .minute_replay import _metrics
from .run_policy import overlay
from .shadow_exchange import private_dir, private_read, store_new, timestamp
from .trading_clock import calendar_rows

_WINDOW = 22
_HOLD = 60
_BASIS = "RAW_DAILY_POOL"
_LIMITS = ["NO_HISTORICAL_NEWS_AS_RECEIVED", "NO_POINT_IN_TIME_UNIVERSE", "NO_HALT_FEED",
           "NO_TARGET_PREMARKET", "NO_TARGET_MINUTES", "PARTIAL_VOLATILITY_ONLY",
           "RAW_PRICES", "NO_COSTS", "NO_HISTORICAL_IV_OR_DEPTH", "NO_LIVE_STREAK"]
_TARGETS = (80, 90)


def _rates():
    return {t: Fraction(100-t, 100) for t in _TARGETS}


def _feedback(state, predicted, label, settings):
    """Advance S22 once, only after a completed training-side prediction has matured."""
    state["errors"].append(abs(label["error_bps"]))
    del state["errors"][:-settings["S22"]["window_sessions"]]
    if predicted is None:
        return
    for t in _TARGETS:
        state["rates"][t], clipped = calibration.next_error_rate(
            state["rates"][t], target=t, missed=not label["hits"][str(t)],
            gamma=settings["T14"]["aci_gamma"], window=settings["S22"]["window_sessions"])
        state["clipped"][t] += int(clipped)


def _intervals(state, mean, settings):
    errors, window = sorted(state["errors"]), settings["S22"]["window_sessions"]
    if len(errors) < window:
        return None
    # Same quantile and IV-off widening as calibration.calibrate. Before the
    # first real interval only collect errors. There are no imputed hits.
    widths = {t: errors[calibration.rank(window, state["rates"][t])-1] for t in _TARGETS}
    widths[90] = max(widths.values())
    return {str(t): [mean-r, mean+r] for t in _TARGETS
            for r in (widths[t]*settings["T09"]["iv_off_width"],)}


def _version(frame, sessions, groups, market, sectors, settings, feedback, scales, parent):
    """Fit on 22 observed closes, plus two schedule rows with no future prices."""
    check(len(sessions) == _WINDOW+2, "REPLAY_WINDOW")
    ds = [s["session_date"] for s in sessions]
    past, gap, target = ds[:-2], ds[-2], ds[-1]
    times = {s["session_date"]: s["close_at"] for s in sessions}
    t = [instant(times[d]) for d in ds]
    training._check_fit(t[-3], instant(sessions[-1]["open_at"]))
    index = {ds[i]: [(ds[i], t[i-1], t[i], t[i])] for i in range(1, len(ds)-1)}
    selected = training._partition(index, ds[1:], _WINDOW, t[-3], t[-2], t[-1], 1)
    check(list(selected["train"]) == past[1:] and selected["embargoed"] == (gap,)
          and not selected["purged"] and not selected["immature"], "REPLAY_SPLIT")
    check(all(sorted(rows) == past for rows in frame.values()), "REPLAY_FRAME")
    closes = {s: {d: frame[s][d]["close"] for d in past} for s in frame}
    daily = closed_training._model(closes, groups, market, sectors, past, times, times[past[-1]])
    segments = segment_research.fit_window(frame, groups, market, sectors, past,
                                          calendar_available_at=sessions[0]["available_at"])
    features = {}
    for symbol in sorted(groups):
        estimate = daily["estimates"][symbol]
        sigma = estimate["sigma_bps"]
        history = scales[symbol]
        days = [r["trading_date"] for r in history] + [target]
        rank = prior.sigma_rank(sigma, history, days=days, instrument=symbol,
                                basis=_BASIS, cutoff=t[-3])
        history.append(dict(trading_date=target, instrument_id=symbol, rv_basis=_BASIS,
                            available_at=times[past[-1]], sigma_day_bps=sigma))
        del history[:-252]
        features[symbol] = dict(
            sigma_rank=rank,
            high=None if rank is None else rank >= settings["T11"]["high_volatility"],
            intervals=_intervals(feedback[symbol], estimate["mean_bps"], settings))
    model = dict(daily=daily, segments=segments, features=features, effective_from=target)
    return dict(model=model, version=digest(canonical(model)), parent=parent,
                through=past[-1], effective_from=target, gap=gap, train_returns=len(selected["train"]))


def _grade(state, previous, day, observed, market, sectors):
    """Only two closes are visible here. Realized proxy moves are ex-post labels."""
    model = state["model"]
    closes = {s: {d: v["close"] for d, v in rows.items()} for s, rows in observed.items()}
    values = closed_training._score(model["daily"], closes, previous, day)
    labels = values["labels"]
    segments = segment_testbed._labels(observed, market, sectors, previous, day, model["segments"])
    scores = []
    for symbol, label in labels.items():
        y = label["actual_bps"]
        mu = model["daily"]["estimates"][symbol]["mean_bps"]
        bands = model["features"][symbol]["intervals"]
        label["hits"] = {k: lo <= y <= hi for k, (lo, hi) in bands.items()} if bands else None
        scores.append(dict(model=dict(error_bps=label["error_bps"], log_score=label["candidate"],
                                      hit=None if y == 0 else y*mu > 0),
                           zero=dict(error_bps=y, log_score=label["baseline"],
                                     hit=None if y == 0 else False)))
    return labels, segments, scores, values["delta"]


def _summarize(rows, scores, deltas, segments):
    return dict(days=len(rows), scored=len(scores), metrics=_metrics(scores, deltas),
                segments=segment_testbed._summary(segments),
                intervals={str(t): dict(total=sum(d["scored"] for d in rows if d["p90"] is not None),
                                        hits=sum(d["p"+str(t)] or 0 for d in rows)) for t in _TARGETS},
                first=rows[0]["day"], last=rows[-1]["day"])


def _snapshot(feedback, scales, frame, queued):
    return dict(aci={s: dict(errors=v["errors"], clipped={str(k): n for k, n in v["clipped"].items()},
                             rates={str(k): str(r) for k, r in v["rates"].items()})
                     for s, v in feedback.items()}, scales=scales, frame=frame, queued=queued)


def _roll(sessions, bars, groups, market, sectors, settings, context, save, source_pin):
    """One ordered training loop. Changes to future values cannot change an earlier model."""
    ds = [s["session_date"] for s in sessions]
    split = len(ds)-_HOLD
    check(ds == sorted(set(ds)) and split >= 25 and groups.keys() == sectors.keys()
          and set(context) <= set(ds), "REPLAY_INDEX")
    scales = {s: [] for s in groups}
    feedback = {s: dict(errors=[], rates=_rates(), clipped=dict.fromkeys(_TARGETS, 0))
                for s in groups}
    versions, frame, trail = [], {s: {} for s in bars}, []
    reports = []
    totals = {phase: ([], [], [], []) for phase in ("development", "frozen")}
    head = source_pin
    for i, session in enumerate(sessions):
        day = ds[i]
        if i < 23:
            phase = "warmup"
        elif i < split-1:
            phase = "development"
        elif i == split-1:
            phase = "embargo"
        else:
            phase = "frozen"
        chosen = None
        if phase in totals:
            chosen = versions[-1 if phase == "frozen" else -2]
            check(chosen["through"] <= ds[i-2] and chosen["effective_from"] <= day,
                  "REPLAY_LOOKAHEAD")
        identity = dict(day=day, phase=phase, version=chosen["version"] if chosen else None,
                        through=chosen["through"] if chosen else None)
        # The historical market-only sample was received later. Never put it
        # or today's actual overnight or full-day return in the feature set.
        pre = dict(identity, parent=head, open_at=session["open_at"], close_at=session["close_at"],
                   simulated=True, point_in_time=False, news="NO_VERIFIED_AS_OF", day_credit=0,
                   premarket="NO_TARGET_TAPE", intraday="NO_ALIGNED_MINUTE_PANEL",
                   regime="PARTIAL_VOLATILITY_ONLY" if chosen else None,
                   model=chosen["model"] if chosen else None)
        issued_pin = save(day+".forecast.json", pre)
        labels, segments, scores, gain = {}, {}, [], None
        diagnostic, update = None, None
        if chosen:
            pair = {s: {d: bars[s][d] for d in ds[i-1:i+1]} for s in bars}
            labels, segments, scores, gain = _grade(chosen, ds[i-1], day, pair, market, sectors)
            trail.append((day, gain))
            diagnostic = training.shadow_deterioration(trail[-10:])
            diagnostic = dict(alert=diagnostic["shadow_alert"], measured=diagnostic["eligible"])
            features = chosen["model"]["features"]
            if phase == "development":
                for s in groups:
                    _feedback(feedback[s], features[s]["intervals"], labels[s], settings)
        if i < split-1:
            # Only this close advances this state. Nothing is appended during
            # the embargo or validation, including the interval calibration.
            for s, values in frame.items():
                values[day] = bars[s][day]
                if len(values) > _WINDOW:
                    del values[ds[i-_WINDOW]]
            if i >= _WINDOW-1:
                update = _version(frame, sessions[i-_WINDOW+1:i+3], groups, market, sectors,
                                  settings, feedback, scales, versions[-1]["version"] if versions else None)
                versions.append(update)
            if i == split-2:
                state_pin = save("training-state.json", dict(
                    schema="HIST-03", source_pin=source_pin, through=day, effective_from=ds[split],
                    version=versions[-1]["version"], mode="research_only", day_credit=0,
                    eligible=False, orders=False, parameters=settings, groups=groups, market=market,
                    sectors=sectors, **_snapshot(feedback, scales, frame, versions[-2:])))
        interval = bool(labels) and all(l["hits"] is not None for l in labels.values())
        high = None
        if chosen and all(v["high"] is not None for v in features.values()):
            high = sum(v["high"] for v in features.values())
        summary = dict(identity, issued=len(scores), scored=len(scores), unavailable=0,
                       metrics=_metrics(scores, [gain] if scores else []), high=high,
                       updated=update["version"] if update else None,
                       pre=(context[day]["pre"]["premarket_coverage"]["observed"]
                            if day in context else None), diagnostic=diagnostic,
                       forecast_sha256=issued_pin,
                       **{"p"+str(t): sum(l["hits"][str(t)] for l in labels.values())
                          if interval else None for t in _TARGETS})
        review = dict(summary, labels=labels, segments=segments, training=update,
                      market_coverage_audit=context.get(day),
                      state_pin=state_pin if i == split-2 else None)
        head = save(day+".review.json", review)
        reports.append(dict(summary, review_sha256=head))
        if chosen:
            rows, errors, changes, pieces = totals[phase]
            rows.append(summary)
            errors.extend(scores)
            changes.append(gain)
            pieces.append(dict(day=day, labels=segments))
        if i == split-1:
            trail.clear()
    return dict(days=reports, state_sha256=state_pin, head=head,
                warmup_days=ds[:23], embargo_days=[ds[split-1]], updates=len(versions),
                initial_version=versions[0]["version"], final_version=versions[-1]["version"],
                development=_summarize(*totals["development"]),
                frozen_evaluation=_summarize(*totals["frozen"]))


def _pinned(output, verify):
    output = private_dir(output)
    check(type(verify) is bool, "REPLAY_MODE")
    remaining, checked = {p.name for p in output.iterdir()}, {}

    def save(name, data):
        raw = canonical(data)
        pin = digest(raw)
        if name in remaining:
            check(private_read(output/name, pin) == raw, "REPLAY_CONFLICT")
            remaining.remove(name)
        else:
            check(not verify and not remaining, "REPLAY_MISSING_OR_EXTRA")
            store_new(output/name, raw)
        checked[name] = pin
        return pin

    def finish():
        check(not remaining and {p.name for p in output.iterdir()} == checked.keys(),
              "REPLAY_DIRECTORY_CHANGED")
        for name, pin in checked.items():
            private_read(output/name, pin)
    return save, finish


def _history_prefix(rows, bound):
    """Verify the original prefix against a separately verified current chain."""
    n = bound["count"]
    check(set(bound) == {"count", "head"} and type(n) is int and 0 < n <= len(rows)
          and digest(canonical(rows[n-1])) == bound["head"], "REPLAY_ANCHOR")
    return rows[:n]


def _check_plan(plan, rows, params, sessions, context, reserve):
    """Bind the original split and independent receipt, not just a requested stop date."""
    stop = instant(plan["as_of"])
    check(instant(rows[-1]["recorded_at"]) <= stop <= instant(timestamp())
          and instant(params["as_of"]) <= stop, "REPLAY_WALL_CLOCK")
    dates = [s["session_date"] for s in sessions]
    series = calendar_rows(date.fromisoformat(plan["start"]), stop.astimezone(ET).date(),
                           available_at=params["calendar_available_at"])
    closed = [s for s in series if s["open_at"] and instant(s["close_at"]) <= stop]
    check(len(dates) >= 85 and sessions == closed[:-1] and closed[-1]["session_date"]
          == plan["last_complete"] and sessions[-1]["next_session"] == plan["last_complete"],
          "REPLAY_CLOSED_CALENDAR")
    last = rows[-1]
    audit = last["data"]["audit"]
    check(last["kind"] == "close_receipt" and audit["target_session"] == plan["last_complete"]
          and instant(audit["close_at"]) == instant(closed[-1]["close_at"]) <= instant(last["recorded_at"])
          and audit["counts"]["stale"] == audit["counts"]["total"] == len(params["history_ids"])
          and audit["counts"]["arrived"] == 0, "REPLAY_GAP_EVIDENCE")
    check(reserve["eligible"] is False and reserve["release"] is False and reserve["day_credit"] == 0
          and reserve["awaiting"] == closed[-1]["next_session"], "REPLAY_RESERVATION")
    check(plan["minute_days"] == [60, 1, 39, 1, 26]
          and type(plan["archive_pin"]) is str and len(plan["archive_pin"]) == 64
          and plan["fitness"] == "t_minus_2_rolling_21_close_and_split"
          and plan["direction"] == "nonzero_actual"
          and plan["coverage"] == "trailing_absolute_errors_then_ACI"
          and plan["benchmark"] == "zero_mean_same_scale_daily_and_empirical_zero_minute"
          and plan["history_isolation"] == "no_carry_into_training_after_final_update",
          "REPLAY_METHOD")
    check(plan["schema"] == "HIST-03" and plan["mode"] == "offline_replay"
          and plan["market_source"] == params["market"] and plan["day_credit"] == 0
          and plan["selection"] is plan["released"] is plan["point_in_time"] is False
          and plan["first_simulation"] == dates[23] and plan["final_update"] == dates[-_HOLD-2]
          and plan["gap"] == dates[-_HOLD-1] and plan["frozen_first"] == dates[-_HOLD]
          and plan["through"] == dates[-1], "REPLAY_FENCE")
    policy = overlay()
    check(canonical(plan["parameters"]) == canonical({k: policy[k] for k in ("T14", "T09", "S22", "T11")}),
          "REPLAY_SETTINGS")
    check(context, "REPLAY_CONTEXT")
    for d, sides in context.items():
        check(d in dates and all(s["eligible"] is s["point_in_time"] is False and
              instant(s["received_at"]) <= instant(s["stored_at"]) <= instant(s["verified_at"]) <= stop
              for s in (sides["pre"], sides["after_close"])), "REPLAY_AUDIT_ONLY")
    return closed[-1]


def replay(*, book, anchor, pre_path, pre_pin, plan_path, history_root, protocol, protocol_pin,
           market_context, context_pin, context_source, reservation, output, verify=False):
    """Replay an authenticated closed panel plus the separate no-data close receipt.

    The old training results and independent outcomes are never model inputs.
    The manifest binds their boundaries. A terminal missing close remains unscored.
    """
    check(all(type(p) is str and len(p) == 64 for p in (protocol_pin, context_pin, pre_pin)),
          "REPLAY_PINS")
    plan = decode(private_read(protocol, protocol_pin))
    check(plan["training_pin"] == pre_pin, "REPLAY_INPUTS")
    rows = _history_prefix(read(book, anchor=anchor), plan["anchor"])
    reserve = decode(private_read(reservation, plan["reserve_sha256"]))
    context = decode(private_read(market_context, context_pin))
    pre, params, panel, groups, sessions, bars = closed_training._panel(
        book=book, anchor=anchor, pre_path=pre_path, pre_pin=pre_pin,
        plan_path=plan_path, history_root=history_root)
    missing = _check_plan(plan, rows, params, sessions, context, reserve)
    audited = replay_context.context(context_source, plan["market_pins"], symbol=params["market"],
                                     calendar_available_at=plan["context_calendar"], as_of=plan["as_of"])
    check(canonical(audited) == canonical(context), "REPLAY_MARKET_SOURCE")
    save, finish = _pinned(output, verify)
    ledger = dict(schema="HIST-03", eligible=False, day_credit=0, released=False,
                  point_in_time=False, production_changed=False, limits=_LIMITS,
                  protocol_sha256=protocol_pin, context_sha256=context_pin,
                  panel_sha256=digest(canonical(panel)), reference_sha256=pre["history_reference"],
                  calendar_version=sessions[0]["calendar_version"], observed_at=params["as_of"],
                  as_of=plan["as_of"], last_complete=plan["last_complete"])
    source = save("protocol.json", ledger)
    run = _roll(sessions, bars, groups, params["market"], params["sectors"],
                plan["parameters"], context, save, source)
    gap = dict(day=missing["session_date"], phase="missing", close_at=missing["close_at"],
               reason="SOURCE_STALE_RESERVED", day_credit=0, parent=run["head"],
               receipt=digest(canonical(rows[-1])), issued=0, scored=0, unavailable=len(groups),
               version=None, through=None, updated=None, pre=None, high=None, p80=None, p90=None,
               metrics=_metrics([], []))
    run["head"] = save(gap["day"]+".review.json", gap)
    run["days"].append(dict(gap, review_sha256=run["head"]))
    result = dict(ledger, **run)
    save("summary.json", result)
    finish()
    return result
