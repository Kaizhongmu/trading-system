"""HIST-04. One verified index archive, ordered rows only, no intraday clock claims.

slot_end and horizon_end count closed rows within a date, starting at one.
The preflight pin, provenance and rights check belong to the private caller.
"""
from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
from math import fsum
import os
from pathlib import Path
import stat
import zipfile
import zlib

from . import history_fit, intraday, minute_replay, training
from .core import canonical, check, digest
from .observations import log_bps, range_position
from .shadow_exchange import private_dir, private_read, store_new

_SCHEMA = "ORDINAL-REPLAY-1"
_SCOPE = "INDEX_PRICE_ONLY"
_WINDOW, _STOP = 252, 643
_HEADER = b'"Date","Time","Open","High","Low","Close","Volume"\r\n'
_CLOSED = set("""
2017-01-16 2017-02-20 2017-04-14 2017-05-29 2017-07-04 2017-09-04 2017-11-23 2017-12-25
2018-01-01 2018-01-15 2018-02-19 2018-03-30 2018-05-28 2018-07-04 2018-09-03 2018-11-22
2018-12-05 2018-12-25 2019-01-01 2019-01-21 2019-02-18 2019-04-19 2019-05-27 2019-07-04
2019-09-02
""".split())
_SHORT = {"2017-07-03", "2017-11-24", "2018-07-03", "2018-11-23", "2018-12-24", "2019-07-03"}


def _calendar():
    """Private sample boundary only. Do not update live session definitions."""
    day = date(2017, 1, 3)
    expected = {}
    while day <= date(2019, 10, 18):
        key = day.isoformat()
        if day.weekday() < 5 and key not in _CLOSED:
            expected[key] = 210 if key in _SHORT else 390
        day += timedelta(days=1)
    check(len(expected) == 704 and sum(expected.values()) == 273480, "ORDINAL_CALENDAR")
    return expected


def _read_rows(source, calendar):
    check(source.readline(256) == _HEADER, "ORDINAL_HEADER")
    # Original strings are checked for omissions and repeats, never converted to instants.
    labels = [("%02d%02d" % divmod(i, 60)).encode() for i in range(570, 960)]
    line = source.readline(256)
    while len(line) < 256 and len(line) > 10 and line[6:10].isdigit() and line[6:10] < b"2017":
        line = source.readline(256)
    tapes = {}
    for day, size in calendar.items():
        key = date.fromisoformat(day).strftime("%m/%d/%Y").encode()
        tape = tapes[day] = []
        for i in range(size):
            fields = line.split(b",")
            check(len(line) < 256 and len(fields) == 7 and fields[0] == key and fields[1] == labels[i]
                  and fields[-1] == b"0\r\n", "ORDINAL_ROW")
            try:
                opening, high, low, closing = map(float, fields[2:6])
            except ValueError:
                raise ValueError("ORDINAL_PRICE") from None
            range_position(opening, low, high)
            range_position(closing, low, high)
            tape.append(dict(open=opening, close=closing))
            line = source.readline(256)
    check(line == b"", "ORDINAL_EXTRA_ROWS")
    return tapes


def _load(path, pin):
    path = Path(path)
    private_dir(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
              and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 32*1024**2, "ORDINAL_INPUT")
        raw = source.read(info.st_size+1)
    check(len(raw) == info.st_size and digest(raw) == pin, "ORDINAL_PIN")
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            check(len(entries) == 1, "ORDINAL_MEMBERS")
            item = entries[0]
            check(item.filename == "S&P 500 Index/SPX.txt" and item.orig_filename == item.filename
                  and not item.flag_bits & 1 and item.compress_type == zipfile.ZIP_DEFLATED
                  and 0 < item.file_size <= 170_000_000, "ORDINAL_MEMBER")
            with archive.open(item) as source:
                return _read_rows(source, _calendar())
    except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error):
        raise ValueError("ORDINAL_ARCHIVE") from None


def _freeze(tape, state):
    prefix, records = [], []
    for t in range(2, len(tape)-5, 2):
        prefix.extend(tape[t-2:t])
        row = dict(member=0, slot_end=t, status="short_window" if t < 30 else "issued")
        if t >= 30:
            x = (log_bps(prefix[-2]["open"], prefix[-1]["close"]),
                 *(intraday._momentum(prefix, w) for w in (5, 15, 30)))
            row["features"] = x
            if state is not None:
                model = state["model"]
                row.update(mean_bps=history_fit._predict(model, x), sigma_bps=model["sigma_bps"],
                           zero_bps=0, zero_sigma_bps=model["zero_sigma_bps"])
        records.append(row)
    return records


def _reveal(day, tape, records, *, score, train):
    updates, results = [], []
    for row in records:
        if row["status"] == "issued":
            t = row["slot_end"]
            check(30 <= t <= len(tape)-6 and t % 2 == 0, "ORDINAL_HORIZON")
            y = log_bps(tape[t-1]["close"], tape[t+5]["close"])
            if train:
                updates.append((day, t, 0, row["features"], y))
            if score:
                results.append(dict(member=0, slot_end=t, horizon_end=t+6, **minute_replay._score(row, y)))
    return updates, results


def _version(days, ends, n, history, previous):
    # Each complete day's features and labels are supported by its own rows.
    # The next session is embargoed as a whole, with no read of its values.
    first = n+1-_WINDOW
    span = days[first:n+3]
    support = {days[j]: [(days[j], ends[j], ends[j+1], ends[j+1])] for j in range(first,n+2)}
    split = training._partition(support, span, len(span)-1, ends[n+1], ends[n+2], ends[n+3], 1)
    check(len(span) == _WINDOW+2 and split["train"] == tuple(span[:-2])
          and split["embargoed"] == (span[-2],) and not split["purged"] and not split["immature"],
          "ORDINAL_PARTITION")
    rows = [r for key in split["train"] for r in history[key]]
    check(list(dict.fromkeys(r[0] for r in rows)) == span[:-2], "ORDINAL_TRAINING")
    model = history_fit._fit(rows)
    return dict(model=model, version=digest(canonical(model)), fit_rows=len(rows), through=days[n],
                first_day=days[first], parent=previous["version"] if previous else None)


_COVERAGE = dict(complete_members=1, absent_members=0, incomplete_members=0)


def _run(tapes, save):
    calendar = _calendar()
    days = list(calendar)
    ends = [0]
    for day, size in calendar.items():
        ends.append(ends[-1]+size)
    history, states, warm = {}, {}, []
    for n, day in enumerate(days[:_WINDOW+1]):
        tape = tapes[day]
        rows, _ = _reveal(day, tape, _freeze(tape, None), score=False, train=True)
        history[day] = rows
        if n < _WINDOW:
            warm.append(dict(day=day, rows=len(rows), **_COVERAGE))
        if n == _WINDOW-1:
            initial = states[n] = _version(days, ends, n, history, None)
            initial_pin = save("initial.json", dict(warmup=warm, state=initial))
        if n == _WINDOW:
            states[n] = _version(days, ends, n, history, initial)
            gap_pin = save("preparation.json", dict(day=day, added_rows=len(rows), state=states[n], **_COVERAGE))
            del history[days[0]]

    def period(start, stop, *, frozen):
        reports, scores, daily = [], [], []
        phase = "frozen" if frozen else "development"
        for n in range(start, stop):
            day, state = days[n], states[_STOP-1 if frozen else n-2]
            check(state["through"] <= days[n-2], "ORDINAL_EMBARGO")
            identity = dict(day=day, phase=phase, version=state["version"], through=state["through"],
                            first_day=state["first_day"], fit_rows=state["fit_rows"])
            tape = tapes[day]
            records = _freeze(tape, state)
            pin = save(day+".forecast.json", dict(identity, records=records))
            rows, results = _reveal(day, tape, records, score=True, train=not frozen)
            gain = fsum(r["delta"] for r in results)/len(results)
            daily.append(gain)
            scores.extend(results)
            update = None
            if not frozen:
                history[day] = rows
                update = states[n] = _version(days, ends, n, history, states[n-1])
                del history[days[n-_WINDOW]]
            summary = dict(identity, **_COVERAGE, issued=len(results), scored=len(results), missing_labels=0,
                           short_window=len(records)-len(results), gap_slots=0, forecast_sha256=pin,
                           metrics=minute_replay._metrics(results, [gain]), added_rows=len(rows),
                           updated_version=update["version"] if update else None)
            review = save(day+".review.json", dict(summary, results=results, update=update))
            reports.append(dict(summary, review_sha256=review))
        return dict(days=reports, metrics=minute_replay._metrics(scores, daily),
                    **{k: sum(r[k] for r in reports) for k in minute_replay._COUNTS})

    dev = period(_WINDOW+1, _STOP, frozen=False)
    frozen = period(_STOP+1, len(days), frozen=True)
    return dict(dev, schema=_SCHEMA, scope=_SCOPE, point_in_time=False, eligible=False, day_credit=0,
                effective_sessions=0, released=False, warmup_days=days[:_WINDOW],
                embargo_days=[days[_WINDOW], days[_STOP]], frozen_days=days[_STOP+1:],
                initial_version=initial["version"], final_version=states[_STOP-1]["version"],
                initial_sha256=initial_pin, preparation_sha256=gap_pin, frozen_evaluation=frozen)


def replay(path: Path, pin: str, output: Path, *, verify=False):
    """Recompute every artifact. Only an intact prefix may be extended. verify never writes."""
    path, output = Path(path), private_dir(Path(output))
    check(type(verify) is bool and path.parent != output, "ORDINAL_DIRECTORY")
    tapes = _load(path, pin)
    remaining = {p.name for p in output.iterdir()}
    checked = {}

    def save(name, data):
        raw = canonical(data)
        key = digest(raw)
        if name in remaining:
            check(private_read(output / name, key) == raw, "ORDINAL_CHANGED")
            remaining.remove(name)
        else:
            check(not verify and not remaining, "ORDINAL_MISSING_OR_EXTRA")
            store_new(output / name, raw)
        checked[name] = key
        return key

    protocol = save("protocol.json", dict(schema=_SCHEMA, archive_pin=pin, scope=_SCOPE,
                    calendar_version=digest(canonical(_calendar())), target="return_6rows_bps",
                    slot_rows=2, window_days=_WINDOW, point_in_time=False, day_credit=0))
    result = dict(_run(tapes, save), protocol_sha256=protocol)
    save("summary.json", result)
    check(not remaining and {p.name for p in output.iterdir()} == checked.keys(), "ORDINAL_CONTENTS")
    for name, key in checked.items():
        private_read(output / name, key)
    return result
