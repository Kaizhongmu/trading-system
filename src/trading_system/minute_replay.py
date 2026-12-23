"""Private historical event-clock replay. No live availability, signal or shadow credit."""
from __future__ import annotations

from collections import Counter
from math import fsum, sqrt
from pathlib import Path

from . import historical_factors, history_fit, training
from .calibration import log_score
from .core import ET, canonical, check, digest, instant
from .history_calendar import evaluation_sessions
from .history_sample import load_sample
from .observations import log_bps
from .shadow_exchange import private_dir, private_read, store_new, timestamp
from .slots import HORIZON, MINUTE, slot_schedule

_COUNTS = ("issued", "scored", "missing_labels", "short_window", "gap_slots")
_SCHEMA = "MINUTE-REPLAY-1"


def _prefix(bars, opening, grid):
    """Yield only the four original raw inputs. A first outage stops this tape for the day."""
    stream = iter(bars)
    prefix, stopped = [], False
    for t in grid:
        for end in ((instant(t)-MINUTE).astimezone(ET).isoformat(), t):
            if stopped:
                break
            bar = next(stream, None)
            if bar is None or bar["end_at"] != end or bar.get("halt_status", "trading") != "trading":
                stopped = True
                break
            check(instant(bar["start_at"]) == opening + len(prefix)*MINUTE, "REPLAY_ORDER")
            prefix.append(bar)
        if stopped:
            yield t, "gap_slots", None
        elif len(prefix) < 30:
            yield t, "short_window", None
        else:
            # The 2-minute block ends exactly here. Do not calculate unused candle patterns.
            x = (log_bps(prefix[-2]["open"], prefix[-1]["close"]),
                 *(historical_factors._momentum(prefix, w) for w in (5, 15, 30)))
            yield t, "issued", x


def _freeze(sample, session, state):
    day = session["session_date"]
    grid = slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    opening = instant(session["open_at"])
    close = instant(session["close_at"]).astimezone(ET).strftime("%H:%M")
    tapes, records = [], []
    for i, symbol in enumerate(sample.symbols):
        tape = sample.minutes(symbol, day, close=close)
        tapes.append(tape)
        for t, status, x in _prefix(tape["bars"], opening, grid):
            record = dict(slot_end=t, member=i, status=status)
            if x is not None:
                record["features"] = x
                if state is not None:
                    model = state["model"]
                    record.update(mean_bps=history_fit._predict(model, x), sigma_bps=model["sigma_bps"],
                                  zero_bps=0, zero_sigma_bps=model["zero_sigma_bps"])
            records.append(record)
    records.sort(key=lambda r: (r["slot_end"], r["member"]))
    return tapes, records


def _score(row, y):
    candidate = row["mean_bps"], row["sigma_bps"]
    zero = row["zero_bps"], row["zero_sigma_bps"]
    controls = dict(zero_prediction=zero, market_beta=None, ofi_only=None, g_equal_one=None)
    delta = training.score_deltas(y, candidate, controls, ofi_mode="MISSING")["zero_prediction"]
    def side(values):
        mu, sigma = values
        return dict(error_bps=y-mu, log_score=log_score(y, mu, sigma),
                    hit=None if y == 0 else y*mu > 0)
    return dict(actual_bps=y, model=side(candidate), zero=side(zero), delta=delta)


def _reveal(session, tapes, records, *, train, score):
    """Only called after forecasts have been sealed, except for the training-only prefix."""
    day = session["session_date"]
    close = instant(session["close_at"]).astimezone(ET).strftime("%H:%M")
    labels = [historical_factors.historical_labels(t["bars"], day=day, close=close) for t in tapes]
    complete = [t["complete"] and not t["missing"] and all(
        b.get("halt_status", "trading") == "trading" for b in t["bars"]) for t in tapes]
    updates, results = [], []
    for row in records:
        if row["status"] != "issued":
            continue
        i, t = row["member"], row["slot_end"]
        label = labels[i].get(t)
        entry = dict(member=i, slot_end=t)
        if not label:
            check(not complete[i], "REPLAY_UNEXPECTED_GAP")
            entry["reason"] = "MISSING_SIX_MINUTES"
        else:
            y = label["return_bps"]
            check(instant(label["horizon_end"]) == instant(t) + HORIZON <= instant(session["close_at"]),
                  "REPLAY_LABEL")
            if score:
                entry.update(horizon_end=label["horizon_end"], **_score(row, y))
            if train and complete[i]:
                updates.append((day, t, i, row["features"], y))
        if score:
            results.append(entry)
    coverage = dict(complete_members=sum(complete), absent_members=sum(not t["bars"] for t in tapes),
                    incomplete_members=sum(bool(t["bars"]) and not ok for t, ok in zip(tapes, complete)))
    return updates, results, coverage


def _metrics(scores, daily):
    n = len(scores)
    def side(name):
        values = [r[name] for r in scores]
        votes = [v["hit"] for v in values if v["hit"] is not None]
        return dict(mae_bps=fsum(abs(v["error_bps"]) for v in values)/n if n else None,
                    rmse_bps=sqrt(fsum(v["error_bps"]**2 for v in values)/n) if n else None,
                    mean_log_score=fsum(v["log_score"] for v in values)/n if n else None,
                    direction_hits=sum(votes), direction_total=len(votes),
                    hit_rate=sum(votes)/len(votes) if votes else None)
    return dict(model=side("model"), zero=side("zero"), evaluated_days=len(daily),
                positive_days=sum(v > 0 for v in daily),
                mean_daily_log_gain_nats=fsum(daily)/len(daily) if daily else None)


def _fit_window(rows, sessions, cutoff):
    """Use the Training Agent calendar partition before every expanding fit.

    All examples in a complete session have matured by its close. Block the
    whole following open day in advance without reading that day's tape.
    """
    scheduled = sessions[:cutoff+3]
    days = [s["session_date"] for s in scheduled]
    groups = {s["session_date"]: [(s["session_date"], instant(s["open_at"]),
                                    instant(s["close_at"]), instant(s["close_at"]))]
              for s in scheduled[:-1]}
    origin = instant(scheduled[-3]["close_at"])
    test = scheduled[-1]
    training._check_fit(origin, instant(test["open_at"]))
    selected = training._partition(groups, days, len(days)-1, origin,
                                   instant(test["open_at"]), instant(test["close_at"]), 1)
    allowed = set(selected["train"])
    check(selected["embargoed"] == (days[-2],) and not selected["purged"]
          and not selected["immature"] and all(r[0] in allowed for r in rows), "MINUTE_SPLIT")
    return history_fit._fit_terms(rows)


def _version(rows, sessions, cutoff, previous=None):
    model = _fit_window(rows, sessions, cutoff)[0]
    return dict(model=model, version=digest(canonical(model)), fit_rows=len(rows),
                through=rows[-1][0], parent=previous["version"] if previous else None)


def _period(sample, sessions, start, stop, history, states, save, *, frozen):
    reports, scores, daily = [], [], []
    phase = "frozen" if frozen else "development"
    for n in range(start, stop):
        session = sessions[n]
        day = session["session_date"]
        state = states[history_fit._TRAIN-1 if frozen else n-2]
        check(state["through"] <= sessions[n-2]["session_date"], "REPLAY_EMBARGO")
        training._check_fit(instant(sessions[n-2]["close_at"]), instant(session["open_at"]))
        tapes, records = _freeze(sample, session, state)
        identity = dict(day=day, phase=phase, version=state["version"],
                        through=state["through"], fit_rows=state["fit_rows"])
        pin = save(day+".forecast.json", dict(identity, records=records))
        rows, results, coverage = _reveal(session, tapes, records, train=not frozen, score=True)
        values = [r for r in results if "actual_bps" in r]
        gain = [fsum(r["delta"] for r in values)/len(values)] if values else []
        scores.extend(values)
        daily.extend(gain)
        counts = Counter(r["status"] for r in records)
        summary = dict(identity, **coverage, issued=counts["issued"], scored=len(values),
                       missing_labels=len(results)-len(values), short_window=counts["short_window"],
                       gap_slots=counts["gap_slots"], forecast_sha256=pin, metrics=_metrics(values, gain))
        update = None
        if not frozen:
            history.extend(rows)
            states[n] = _version(history, sessions, n, states[n-1]) if rows else states[n-1]
            update = states[n]
        summary.update(added_rows=len(rows), updated_version=update["version"] if update else None)
        review = save(day+".review.json", dict(summary, results=results, update=update))
        reports.append(dict(summary, review_sha256=review))
    return dict(days=reports, metrics=_metrics(scores, daily),
                **{k: sum(r[k] for r in reports) for k in _COUNTS})


def _run(sample, sessions, save):
    days = [s["session_date"] for s in sessions]
    check(len(days) == 127 and days == sorted(set(days)) and len(sample.symbols) == 4
          and history_fit._GAP == 1, "REPLAY_SCOPE")
    history, warm, states = [], [], {}
    for n, session in enumerate(sessions[:history_fit._TRAIN-1]):
        tapes, records = _freeze(sample, session, None)
        rows, _, coverage = _reveal(session, tapes, records, train=True, score=False)
        history.extend(rows)
        warm.append(dict(day=days[n], rows=len(rows), **coverage))
        if sum(r["rows"] > 0 for r in warm) == history_fit._MIN_DAYS:
            break
    check(len(warm) < history_fit._TRAIN-1, "INSUFFICIENT_DEVELOPMENT_DAYS")
    initial = states[n] = _version(history, sessions, n)
    initial_pin = save("initial.json", dict(warmup=warm, state=initial))
    # D+1 is embargoed for D+2. Its post-close update may only be used from D+3.
    gap = n+1
    tapes, records = _freeze(sample, sessions[gap], None)
    added, _, info = _reveal(sessions[gap], tapes, records, train=True, score=False)
    history.extend(added)
    states[gap] = _version(history, sessions, gap, initial) if added else initial
    gap_pin = save("preparation.json", dict(day=days[gap], **info, added_rows=len(added), state=states[gap]))
    stop = history_fit._TRAIN
    development = _period(sample, sessions, gap+1, stop, history, states, save, frozen=False)
    final = states[stop-1]["version"]
    # No tape, features, score or update on the original day 101.
    frozen = _period(sample, sessions, stop+1, len(days), history, states, save, frozen=True)
    return dict(development, schema=_SCHEMA, scope="SAMPLE_ONLY", point_in_time=False,
                eligible=False, day_credit=0, effective_sessions=0, released=False,
                warmup_days=days[:gap], embargo_days=[days[gap], days[stop]], frozen_days=days[stop+1:],
                initial_version=initial["version"], final_version=final, initial_sha256=initial_pin,
                preparation_sha256=gap_pin, frozen_evaluation=frozen)


def replay(path: Path, pin: str, output: Path, *, verify=False):
    """Rebuild the entire chronological prefix before extending any existing daily files."""
    path, output = Path(path), private_dir(Path(output))
    private_dir(path.parent)
    check(type(verify) is bool and path.parent != output, "REPLAY_DIRECTORY")
    sample = load_sample(path, pin)
    calendar = evaluation_sessions(available_at=timestamp())
    sessions = [s for s in calendar if s["open_at"]]
    remaining = {p.name for p in output.iterdir()}
    checked = {}

    def save(name, data):
        raw = canonical(data)
        key = digest(raw)
        if name in remaining:
            check(private_read(output / name, key) == raw, "REPLAY_CHANGED")
            remaining.remove(name)
        else:
            check(not verify and not remaining, "REPLAY_MISSING_OR_EXTRA")
            store_new(output / name, raw)
        checked[name] = key
        return key

    protocol = save("protocol.json", dict(schema=_SCHEMA, archive_pin=pin,
                    calendar_version=calendar[0]["calendar_version"], scope="SAMPLE_ONLY",
                    target="return_6min_bps", slot_minutes=2, point_in_time=False, day_credit=0))
    result = dict(_run(sample, sessions, save), protocol_sha256=protocol)
    save("summary.json", result)
    check(not remaining and {p.name for p in output.iterdir()} == checked.keys(), "REPLAY_CONTENTS")
    for name, key in checked.items():
        private_read(output / name, key)
    return result
