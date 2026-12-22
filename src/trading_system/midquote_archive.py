"""Read-only midpoint archive. No endpoints are called, no trade prices inferred."""
from __future__ import annotations

import csv
from datetime import timedelta
from decimal import Decimal
from math import isfinite

from . import midquote_fit, replay_session, trading_clock
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp


def _valid(x):
    return type(x) in (int, float) and isfinite(x)


def _break(row):
    if row["halted"] is not False:
        return "HALT_OR_UNKNOWN"
    if not _valid(row["midquote"]) or row["midquote"] <= 0:
        return "INVALID_MIDPOINT"
    if not _valid(row["spread"]) or row["spread"] < 0:
        return "UNVERIFIED_SPREAD"
    if row["depth5_truncated"] is not False:
        return "DEPTH_TRUNCATED"
    for k in ("depth0_ask", "depth0_bid", "depth5_ask", "depth5_bid"):
        if not _valid(row[k]) or row[k] < 0:
            return "UNVERIFIED_DEPTH"
    return None


def _quality_break(value, previous, spread):
    # A conservative data-quality gate. A halt or an erroneous trade is not inferred.
    if spread >= 10000:
        return "EXTREME_SPREAD"
    if previous is not None:
        prior = Decimal(str(previous))
        if abs(Decimal(str(value)) - prior)*5 >= prior:
            return "ABRUPT_MIDPOINT"
    return None


def safe_prefix(rows, opening, data_end, *, enhanced=True):
    """The archive declares a UTC label on an ET wall clock. Never convert the hour."""
    cursor = instant(opening).astimezone(ET)
    prefix = []
    for row in rows:
        cursor += timedelta(seconds=5)
        t = row["ts"]
        if data_end and cursor.strftime("%H:%M:%S") > data_end:
            return prefix, "SOURCE_TRUNCATED"
        if t is None or t.utcoffset() != timedelta(0) or t.replace(tzinfo=ET) != cursor:
            return prefix, "TIME_DISCONTINUITY"
        reason = _break(row)
        if reason is None and enhanced:
            reason = _quality_break(row["midquote"], prefix[-1] if prefix else None, row["spread"])
        if reason:
            return prefix, reason
        prefix.append(row["midquote"])
    return prefix, None if len(prefix) == 4680 else "SHORT_TAPE"


def _read(root, name, pin, *, url, receipt_pin):
    data = private_read(root/name, pin)
    receipt = decode(private_read(root/(name+".json"), receipt_pin))
    check(receipt["url"] == url and receipt["exit"] == 0 and receipt.get("http_status", "200") == "200"
          and receipt["sha256"] == pin and receipt["size"] == len(data)
          and instant(receipt["started_at"]) <= instant(receipt["finished_at"])
          <= instant(receipt["stored_at"]) <= instant(timestamp()), "MIDPOINT_RECEIPT")
    return data


def _reader(root, plan, pins, sessions):
    from pyarrow import BufferReader
    import pyarrow.parquet as pq
    base = plan["source"]+"/resolve/"+plan["commit"]+"/"
    docs = plan["docs"]
    card = _read(root, "reviewed.md", docs["reviewed.md"], url=base+"README.md",
                 receipt_pin=pins["reviewed.md.json"])
    check(b"license: mit" in card and b"New York time" in card, "MIDPOINT_CARD")
    raw = _read(root, "reviewed.csv", docs["reviewed.csv"], url=base+"manifest.csv",
                receipt_pin=pins["reviewed.csv.json"])
    days = {s["session_date"]: s for s in sessions}
    rows = [r for r in csv.DictReader(raw.decode().splitlines()) if r["date"] in days]
    files = {r["date"]: r for r in rows}
    check(len(files) == len(rows) and set(days)-files.keys() == {"2026-07-31"}, "MIDPOINT_COVERAGE")
    names = {d+".parquet" for d in files}
    check(set(pins) == names | {k+".json" for k in names | docs.keys()} and
          {f.name for f in root.iterdir()} == set(pins) | docs.keys(), "MIDPOINT_FILES")

    def read(day):
        if day not in files:
            return dict(prefix=[], reason="NO_ARCHIVE", complete=False, source_pin=None)
        r = files[day]
        name = day+".parquet"
        check(r["path"] == f"year={day[:4]}/date={day}/part-0.parquet"
              and pins[name] == r["sha256"] and r["truncated"] in ("true", "false")
              and (r["truncated"] == "true") == bool(r["data_end"]), "MIDPOINT_MANIFEST")
        blob = _read(root, name, r["sha256"], url=base+r["path"], receipt_pin=pins[name+".json"])
        check(len(blob) == int(r["bytes"]), "MIDPOINT_SIZE")
        metadata_only = day == plan["dates"][164]
        table = pq.ParquetFile(BufferReader(blob))
        check(table.metadata.num_rows == int(r["rows"]) == 4680, "MIDPOINT_LENGTH")
        if metadata_only:
            # Preserve coverage checks for the blank day without decoding a single price.
            ts = table.read(columns=["ts", "halted", "depth5_truncated"], use_threads=False).to_pylist()
            start = instant(days[day]["open_at"]).astimezone(ET)
            check(all(r["ts"].utcoffset() == timedelta(0) and
                      r["ts"].replace(tzinfo=ET) == start+timedelta(seconds=5*i)
                      and not r["halted"] and not r["depth5_truncated"]
                      for i, r in enumerate(ts, 1)) and not r["data_end"], "EMBARGO_CLOCK")
            return dict(prefix=[], reason="EMBARGO_METADATA_ONLY", complete=False, source_pin=r["sha256"])
        data = table.read(columns=["ts", "halted", "depth5_truncated", "midquote", "spread",
                                   "depth0_bid", "depth0_ask", "depth5_bid", "depth5_ask"],
                          use_threads=False)
        prefix, reason = safe_prefix(data.to_pylist(), days[day]["open_at"], r["data_end"],
                                     enhanced=plan["revision"] == 2)
        return dict(prefix=prefix, complete=reason is None, reason=reason, source_pin=r["sha256"])

    return read


def replay(*, root, protocol, pin, receipts, receipt_pin, sessions, output, verify=False):
    """The two private external pins and the actual download clock are required."""
    from datetime import date
    plan = decode(private_read(protocol, pin))
    pins = decode(private_read(receipts, receipt_pin))
    check((plan["revision"] == 1 and verify is True) or
          (plan["revision"] == 2 and plan["policy"] == "S57" and plan["sensitivity"] is True
           and plan["independent_test"] is False and plan["quality_stops"] == dict(
               spread_bps_at_least=10000, adjacent_jump_numerator=1, adjacent_jump_denominator=5,
               break_before_current_row=True, retire_entire_day_for_training=True)),
          "MIDPOINT_QUALITY_VERSION")
    check(plan["study"] == "HIST-06"
          and plan["scope"] == "MARKET_MIDQUOTE_ONLY" and plan["day_credit"] == 0
          and plan["eligible"] is plan["orders"] is plan["publication"] is plan["selection"] is False
          and plan["slot"] == 2 and plan["horizon"] == 6 and plan["horizon_before_update"] == 2
          and plan["partition"] == [60,1,103,1,60] and plan["features"] == list(midquote_fit._NAMES)
          and plan["expected_slots"] == 192 and plan["eligible_slots"] == 177, "MIDPOINT_POLICY")
    dates = plan["dates"]
    check(instant(sessions[-1]["close_at"]) <= instant(plan["locked_at"]) <= instant(timestamp())
          and [s["session_date"] for s in sessions] == dates, "MIDPOINT_DATES")
    cal = trading_clock.calendar_rows(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]),
                                      available_at=sessions[0]["available_at"])
    check(list(sessions) == [s for s in cal if s["open_at"]], "MIDPOINT_EXCHANGE")
    read = _reader(private_dir(root), plan, pins, sessions)
    save, finish = replay_session._pinned(output, verify)
    scope = save("protocol.json", dict(plan=pin, receipts=receipt_pin, calendar=digest(canonical(sessions))))
    result = midquote_fit.run(sessions, read, save)
    result["protocol"] = scope
    if plan["revision"] == 2:
        result["quality_revision"] = "S57"
        result["independent_test"] = False
        result["original_quarantined"] = plan["previous_run"]
    save("summary.json", result)
    finish()
    return result
