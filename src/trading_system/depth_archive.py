"""HIST-07. Read the locked market-only idea and the approved pre-holdout partition.

Both manifest pins and the plan pin must come from the caller's external ledger.
The original root contains other experiments. Open only this experiment's files.
"""
from __future__ import annotations

import csv
from datetime import date, timedelta

from . import learning, midquote_archive as source, replay_candidate, trading_clock
from .core import _validator, canonical, check, decode, digest, instant
from .live_policy import live_settings
from .run_policy import overlay
from .shadow_exchange import private_dir, private_read, timestamp

NAME = "queue_side_5s"
FORMULA = "int(depth0_bid>depth0_ask)-E20h10(int(depth0_bid>depth0_ask))"
POLICY = dict(scope="market_midpoint_only", widths=[2, 5, 15, 30], factor="binary_center_only",
              tested="central", ridge=0.1, slot=2, horizon=6, prefix="S57", regular="390 min",
              train_sessions=252, lag=2, complete_min=60, paired_training="complete_quote_day_with_any_valid_row",
              normalization="20_same_length_strict_ewma_half_10",
              aci="per_step_side_120_mature_T_minus_2_clean_only_iv_off_once", short="exclude",
              comparison="candidate_minus_four_prices", control="zero_own_scale",
              test="one terminal one-sided day_test BY 1, nightly descriptive, count all checks",
              minimum=60, replay_shadow=10)


def _idea(plan):
    card = plan["candidate"]
    schema = _validator("predictions.candidates")
    check(schema.evolve(schema=schema.schema["$defs"]["candidate"]).is_valid(card)
          and card["candidate_id"] == NAME and card["formula"] == FORMULA
          and card["thresholds"]["status"] == "DEFINED"
          and learning._rule_key(card) == plan["learning_key"], "QUEUE_IDEA")
    learning._thresholds("new_factors", card["thresholds"], False)


def _scope(plan, sessions):
    dates = plan["dates"]
    params, rule = overlay(), live_settings()["R02"]
    check(plan["study"] == "HIST-07" and plan["version"] == 1 and plan["policy"] == POLICY
          and plan["point_in_time"] is plan["orders"] is plan["eligible"] is plan["independent_test"] is False
          and plan["day_credit"] == 0 and plan["settings"] == {k: params[k] for k in ("T09", "S22", "T14")}
          and rule["sessions"] == 20 and rule["half_life_sessions"] == 10, "QUEUE_POLICY")
    check([s["session_date"] for s in sessions] == dates and digest(canonical(sessions)) == plan["calendar"]
          and plan["exclude_from"] == "2026-08-28" and sessions[-1]["next_session"] == plan["exclude_from"]
          and dates[0] == "2025-01-02" and dates[-1] < plan["exclude_from"]
          and instant(sessions[-1]["close_at"]) <= instant(plan["registered_at"]) <= instant(timestamp()),
          "QUEUE_DATES")
    calendar = trading_clock.calendar_rows(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]),
                                            available_at=sessions[0]["available_at"])
    check(list(sessions) == [s for s in calendar if s["open_at"]], "QUEUE_EXCHANGE")
    _idea(plan)


def _flag(point):
    check(all(source._valid(point.get(key)) and point[key] >= 0
              for key in ("depth0_bid", "depth0_ask")), "QUEUE_SIDE")
    return point["depth0_bid"] > point["depth0_ask"]


def _complete(tape, opening, data_end):
    """A sufficient check for the common undamaged archive. Otherwise use safe_prefix."""
    if data_end or tape.num_rows != 4680:
        return None
    if (str(tape["ts"].type) != "timestamp[us, tz=UTC]" or
            any(str(tape[name].type) != "bool" for name in ("halted", "depth5_truncated")) or
            any(str(tape[name].type) != "double" for name in _NUMERIC) or
            any(tape[name].null_count for name in _COLUMNS)):
        return None
    try:
        import numpy as np
    except ImportError:
        return None
    from datetime import datetime
    from .core import ET
    # The UTC tag encodes NY wall time. Check each integer microsecond.
    local = instant(opening).astimezone(ET).replace(tzinfo=None)
    if local.time().isoformat() != "09:30:00":
        return None
    offset = (local - datetime(1970, 1, 1)).days * 86_400_000_000 + 34_200_000_000
    def values(k):
        return tape[k].to_numpy()
    expected = offset + np.arange(1, 4681, dtype="int64") * 5000000
    if not np.array_equal(tape["ts"].cast("int64").to_numpy(), expected):
        return None
    if values("halted").any() or values("depth5_truncated").any():
        return None
    series = {k: values(k) for k in _NUMERIC}
    if any(not np.isfinite(x).all() or (x < 0).any() for x in series.values()):
        return None
    mid = series["midquote"]
    # Strict interior only. Every value near the 20% decimal boundary is checked
    # with the original Decimal path. These guards never define a new rejection.
    if ((series["spread"] >= 10000).any() or (mid < 1e-8).any() or (mid > 1e10).any() or
            (np.abs(mid[1:] - mid[:-1]) >= .19 * mid[:-1]).any()):
        return None
    side = series["depth0_bid"] > series["depth0_ask"]
    return mid.tolist(), {t: bool(side[t-1]) for t in range(384, 4609, 24)}


_NUMERIC = ("midquote", "spread", "depth0_bid", "depth0_ask", "depth5_bid", "depth5_ask")
_COLUMNS = ("ts", "halted", "depth5_truncated", *_NUMERIC)


def _extract(tape, record, session):
    complete = _complete(tape, session["open_at"], record["data_end"])
    if complete is not None:
        mid, flags = complete
        reason = None
    else:
        data = tape.select(list(_COLUMNS)).to_pylist()
        mid, reason = source.safe_prefix(data, session["open_at"], record["data_end"])
        flags = {t: _flag(data[t-1]) for t in range(384, min(4608, len(mid))+1, 24)}
    return dict(mid=mid, flags=flags, reason=reason, complete=reason is None, source_pin=record["sha256"])


def _decode(blob, record, session):
    from pyarrow import BufferReader
    import pyarrow.parquet as pq

    table = pq.ParquetFile(BufferReader(blob))
    check(table.metadata.num_rows == int(record["rows"]) == 4680, "QUEUE_ROWS")
    return _extract(table.read(columns=list(_COLUMNS), use_threads=False), record, session)


def _index(plan, sessions, earlier, original, pins, prior):
    base = plan["sources"]+"/resolve/"+plan["commit"]+"/"
    check(plan["sources"] == "https://huggingface.co/datasets/voigtstefan/sp500"
          and len(plan["commit"]) == 40, "QUEUE_SOURCE")

    def doc(key, file):
        return source._read(original, key, plan["docs"][key], url=base+file, receipt_pin=prior[key+".json"])

    card = doc("reviewed.md", "README.md")
    check(b"license: mit" in card and b"New York time" in card and b"depth0" in card, "QUEUE_CARD")
    listing = csv.DictReader(doc("reviewed.csv", "manifest.csv").decode().splitlines())
    by_day = {s["session_date"]: s for s in sessions}
    rows = [row for row in listing if row["date"] in by_day]
    files = {r["date"]: r for r in rows}
    check(len(files) == len(rows) and by_day.keys()-files.keys() == {"2025-05-01", "2026-07-31"},
          "QUEUE_CALENDAR_GAPS")
    new = sorted(d for d in files if d.startswith("2025-") and by_day[d]["session_type"] == "regular")
    names = {d+".parquet" for d in new}
    check(new == plan["download_only"] and {p.name for p in earlier.iterdir()} == set(pins)
          == names | {name+".json" for name in names}, "QUEUE_FILES")

    def read(day):
        session = by_day[day]
        reason = None
        if session["session_type"] != "regular":
            reason = "SHORT_SESSION_EXCLUDED"
        elif day not in files:
            reason = "NO_ARCHIVE"
        if reason:
            return dict(mid=[], flags={}, reason=reason, complete=False, source_pin=None)
        record, name = files[day], day+".parquet"
        root, keys = (earlier, pins) if day in new else (original, prior)
        check(record["path"] == f"year={day[:4]}/date={day}/part-0.parquet"
              and keys[name] == record["sha256"] and record["truncated"] in ("true", "false")
              and (record["truncated"] == "true") == bool(record["data_end"])
              and instant(session["close_at"])-instant(session["open_at"]) == timedelta(minutes=390),
              "QUEUE_IDENTITY")
        blob = source._read(root, name, keys[name], url=base+record["path"], receipt_pin=keys[name+".json"])
        if day in new:
            receipt = decode(private_read(root/(name+".json"), keys[name+".json"]))
            check(instant(plan["registered_at"]) <= instant(receipt["started_at"]), "QUEUE_LOCK")
        check(len(blob) == int(record["bytes"]), "QUEUE_SIZE")
        return _decode(blob, record, session)

    return read


def prepare(*, protocol, pin, sessions, original, earlier, original_index, new_index, new_pin):
    plan = replay_candidate.read_locked(protocol, pin)
    _scope(plan, sessions)
    prior = decode(private_read(original_index, plan["predecessor_raw"]))
    pins = decode(private_read(new_index, new_pin))
    return plan, _index(plan, sessions, private_dir(earlier), private_dir(original), pins, prior)
