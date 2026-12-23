"""HIST-09. Audit an additional benchmark inside an already examined development prefix."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack
import io
from math import fsum, isfinite, sqrt
from pathlib import Path
from statistics import NormalDist, fmean
from zipfile import ZipFile

from . import history_sample as sample, minute_replay, observations, training
from .calibration import log_score
from .core import canonical, check, decode, digest, instant
from .history_calendar import evaluation_sessions
from .replay_session import _pinned
from .shadow_exchange import private_dir, private_read, timestamp
from .slots import HORIZON, slot_schedule

_SCHEMA = "DEVELOPMENT-BETA-1"
_CONTROLS = ("zero_prediction", "market_beta")
_SIDES = ("model", *_CONTROLS, "original_zero")
_Z = {str(p): NormalDist().inv_cdf(.5+p/200) for p in (80, 90)}


def _five_minute(bars):
    """No adjustment, fill or close-to-open price change. Input minutes start at 09:30."""
    if len(bars) != 390:
        return None
    check(tuple(bars) == tuple(range(570, 960)), "BETA_MINUTES")
    previous, series = bars[570][0], []
    for end in range(574, 960, 5):
        close = bars[end][3]
        series.append(observations.log_bps(previous, close))
        previous = close
    return series


def _stream(file, days):
    """Only inspect the next date field before the matching session is requested."""
    header = ["timestamp", *sample._COLUMNS, "session"]
    check(file.readline().rstrip() == ",".join(header).encode(), "BETA_HEADER")
    date_field = file.read(10)
    for day in days:
        expected = day.encode()
        bars, last = {}, -1
        while date_field == expected:
            fields = file.readline().rstrip().split(b",")
            wall = fields[0]
            check(len(fields) == len(header) and len(wall) == 9 and wall[0:1] == b" "
                  and wall[3:4] == b":" and wall[6:] == b":00"
                  and wall[1:3].isdigit() and wall[4:6].isdigit() and int(wall[4:6]) < 60, "BETA_TIME")
            t = int(wall[1:3])*60+int(wall[4:6])
            session = fields[-1]
            check(last < t and ((t < 570 and session == b"pre") or
                  (570 <= t < 960 and session == b"reg") or (960 <= t <= 1200 and session == b"post")),
                  "BETA_SEQUENCE")
            if session == b"reg":
                bars[t] = sample._prices(fields[1:6])
            last, date_field = t, file.read(10)
        check(not date_field or len(date_field) == 10 and date_field > expected, "BETA_DAY")
        yield _five_minute(bars)


def _estimate(history, market, member):
    check(len(history) == 60 and type(member) is type(market) is int and member != market
          and 0 <= member < 4 and 0 <= market < 4, "BETA_WINDOW")
    common = [row for row in history if row[market] is not None and row[member] is not None]
    check(all(len(row[market]) == len(row[member]) == 78 for row in common), "BETA_LENGTH")
    n = len(common)
    result = dict(member=member, common=n, raw=None, beta=None, reason="SHORT_HISTORY")
    if n < 30:
        return result
    den = fsum(x*x for row in common for x in row[market])
    if not isfinite(den) or den <= 0:
        return dict(result, reason="MARKET_VARIANCE")
    raw = fsum(x*y for row in common for x, y in zip(row[market], row[member]))/den
    beta = (2*raw+1)/3
    check(isfinite(beta), "BETA_COEFFICIENT")
    return dict(result, raw=raw, beta=beta, reason=None)


def _before(session, records, estimates, market):
    """No labels or intraday market path are accepted by this step."""
    grid = slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    check(type(market) is int and 0 <= market < 4 and len(records) == 4*len(grid) and set(estimates) == set(range(4))-{market}
          and all(type(e["member"]) is type(i) is int and e["member"] == i for i, e in estimates.items()),
          "BETA_SCOPE")
    counts = Counter(scheduled=3*len(grid), gap_slots=0, short_window=0, issued=0, unmatched=0)
    rows = []
    for i, t in enumerate(grid):
        frame = records[4*i:4*i+4]
        for index, record in enumerate(frame):
            check(record["slot_end"] == t and type(record["member"]) is int and record["member"] == index and
                  record["status"] in ("issued", "gap_slots", "short_window"), "BETA_FRAME")
        reference = frame[market]
        for member, est in estimates.items():
            r = frame[member]
            counts[r["status"]] += 1
            if r["status"] != "issued":
                continue
            check(r["zero_bps"] == 0 and min(r["sigma_bps"], r["zero_sigma_bps"]) > 0, "BETA_SCALE")
            row = dict(member=member, slot_end=t, common=est["common"], model=r["mean_bps"],
                       sigma_bps=r["sigma_bps"], zero_sigma_bps=r["zero_sigma_bps"])
            reason = est["reason"] if reference["status"] == "issued" else "NO_MARKET_FORECAST"
            if reason:
                counts["unmatched"] += 1
                counts[reason] += 1
                row.update(reason=reason)
            else:
                mu = reference["mean_bps"]
                row.update(market_prediction=mu, market_beta=mu*est["beta"], zero_prediction=0.)
            rows.append(row)
    check(counts["issued"]+counts["gap_slots"]+counts["short_window"] == counts["scheduled"],
          "BETA_COUNTS")
    return rows, dict(counts)


def _side(y, mu, sigma):
    error = y-mu
    return dict(log_score=log_score(y, mu, sigma), abs_bps=abs(error), squared=error*error,
                hit=None if y == 0 else mu*y > 0,
                covered={p: abs(error) <= z*sigma for p, z in _Z.items()})


def _after(rows, results, market):
    # Old reviews are already authenticated. No market outcome is used as a filter or regressor.
    check(type(market) is int and 0 <= market < 4 and
          all(type(r["member"]) is int and 0 <= r["member"] < 4 for group in (rows,results) for r in group),
          "BETA_MEMBER")
    targets = [r for r in results if r["member"] != market]
    check(len(targets) == len(rows), "BETA_LABEL_COUNT")
    scored = []
    counts = Counter(labels_missing=0, unmatched_missing=0, paired_missing=0, paired=0)
    for row, result in zip(rows, targets):
        check(all(row[k] == result[k] for k in ("member", "slot_end")), "BETA_LABEL_KEY")
        entry = dict(member=row["member"], slot_end=row["slot_end"], common=row["common"])
        if "actual_bps" not in result:
            check(result["reason"] == "MISSING_SIX_MINUTES", "BETA_MISSING")
            counts["labels_missing"] += 1
            counts["unmatched_missing" if "reason" in row else "paired_missing"] += 1
            continue
        check(instant(result["horizon_end"]) == instant(row["slot_end"])+HORIZON, "BETA_HORIZON")
        if "reason" in row:
            continue
        y, s = result["actual_bps"], row["sigma_bps"]
        check(result["delta"] == minute_replay._score(dict(row, mean_bps=row["model"],
              zero_bps=0), y)["delta"], "BETA_OLD_ZERO")
        controls = dict(zero_prediction=(0, s), market_beta=(row["market_beta"], s),
                        ofi_only=None, g_equal_one=None)
        delta = training.score_deltas(y, (row["model"], s), controls, ofi_mode="MISSING")
        sides = {k: _side(y, row[k], s) for k in ("model", *_CONTROLS)}
        sides["original_zero"] = _side(y, 0, row["zero_sigma_bps"])
        scored.append(dict(entry, actual_bps=y, sides=sides, delta={k: delta[k] for k in _CONTROLS},
                           original_zero_delta=result["delta"]))
        counts["paired"] += 1
    return scored, dict(counts)

def _metrics(scored):
    if not scored:
        return None
    sides = {}
    for k in _SIDES:
        values = [r["sides"][k] for r in scored]
        votes = [r["hit"] for r in values if r["hit"] is not None and k in ("model", "market_beta")]
        sides[k] = dict(log_score=fmean(r["log_score"] for r in values),
                        mae_bps=fmean(r["abs_bps"] for r in values), mse=fmean(r["squared"] for r in values),
                        hit_rate=fmean(votes) if votes else None, votes=len(votes), hits=sum(votes),
                        **{"covered_"+p: fmean(r["covered"][p] for r in values) for p in _Z})
    delta = {k: fmean(r["delta"][k] for r in scored) for k in _CONTROLS}
    delta["original_zero"] = fmean(r["original_zero_delta"] for r in scored)
    return dict(n=len(scored), sides=sides, delta=delta)


def _means(rows, key):
    scored = [r[key] for r in rows if r[key]]
    if not scored:
        return None
    sides = {}
    for k in _SIDES:
        values = [r["sides"][k] for r in scored]
        votes = [r["hit_rate"] for r in values if r["votes"]]
        sides[k] = dict(hit_rate=fmean(votes) if votes else None, voting_days=len(votes),
                        votes=sum(r["votes"] for r in values), hits=sum(r["hits"] for r in values),
                        rmse_bps=sqrt(fmean(r["mse"] for r in values)),
                        **{m: fmean(r[m] for r in values) for m in
                           ("log_score", "mae_bps", "covered_80", "covered_90")})
    return dict(days=len(scored), n=sum(r["n"] for r in scored), sides=sides,
                delta={k: fmean(r["delta"][k] for r in scored) for k in (*_CONTROLS, "original_zero")})


def _summary(rows):
    counts = Counter()
    for row in rows:
        counts.update(row["counts"])
    return dict(days=len(rows), counts=dict(counts), primary=_means(rows, "primary"),
                strict=_means(rows, "strict"), day_credit=0, eligible=False)


def _tests(rows):
    reports = {}
    for key in _CONTROLS:
        groups = {r["day"]: (r["primary"]["delta"][key],) if r["primary"] else () for r in rows}
        reports[key] = training.day_test(groups, aggregation="mean", alternative="greater")
    return dict(reports=reports, family=training.family_tests(_CONTROLS, reports))


def _source(factors, minute, entry, day, cutoff, previous):
    f = decode(private_read(factors/(day+".forecast.json"), entry["forecast_sha256"]))
    p = decode(private_read(minute/(day+".forecast.json"), f["original_sha256"]))
    keys = ("day", "phase", "through", "version", "fit_rows")
    check(p["day"] == day and p["phase"] == "development" and p["through"] <= cutoff
          and f["previous_review_sha256"] == previous and all(p[k] == f[k] == entry[k] for k in keys),
          "BETA_DEVELOPMENT")
    return p, f["original_sha256"]


def _day(index, history, sessions, market, factors, minute, entries, head, save, observer=None):
    session = sessions[index]
    day, cutoff = session["session_date"], sessions[index-2]["session_date"]
    entry = entries[index-61]
    prior = entries[index-62]["review_sha256"] if index > 61 else None
    training._check_fit(instant(sessions[index-2]["close_at"]), instant(session["open_at"]))
    p, original = _source(factors, minute, entry, day, cutoff, prior)
    estimates = {i: _estimate(history, market, i) for i in range(4) if i != market}
    rows, counts = _before(session, p["records"], estimates, market)
    ident = dict(day=day, version=p["version"], through=p["through"], start=sessions[index-61]["session_date"],
                 cutoff=cutoff, original=original, previous=head, estimates=list(estimates.values()))
    pin = save(day+".forecast.json", dict(ident, rows=rows, counts=counts))
    if observer is not None:
        dates = [r["session_date"] for r in sessions[index-21:index-1]]
        # No mutable references to the parent tapes and no access to the outcomes.
        window = tuple((d,tuple(None if x is None else tuple(x) for x in row))
                       for d,row in zip(dates,history[-20:]))
        observer.issue(day, market, window, pin)
    # Only now may the target outcomes become visible.
    verified = entry["source_review_sha256"]
    review = decode(private_read(minute/(day+".review.json"), verified))
    check(review["forecast_sha256"] == original and all(review[k] == p[k] for k in
          ("day", "phase", "through", "version", "fit_rows")), "BETA_FORECAST_LINK")
    scored, labels = _after(rows, review["results"], market)
    counts.update(labels)
    check(counts["issued"] == counts["paired"]+counts["unmatched"]+counts["paired_missing"]
          and counts["labels_missing"] == counts["unmatched_missing"]+counts["paired_missing"], "BETA_TOTAL")
    row = dict(ident, counts=counts, primary=_metrics(scored),
               strict=_metrics([r for r in scored if r["common"] == 60]), forecast=pin, source_review=verified)
    review_pin = save(day+".review.json", dict(row, results=scored))
    if observer is not None:
        observer.close(day, review_pin)
    return dict(row, review=review_pin)


def _inputs(plan, factors, sessions):
    expected = dict(schema=_SCHEMA, first_day=62, last_day=100, last_price_day=98, horizon=6, slots=2,
                    window=60, last_lag=2, regular_minutes=390, common_minimum=30, sensitivity_minimum=60,
                    return_minutes=5, period="development", shrink="(2*raw+1)/3", reports=list(_CONTROLS),
                    adjustment="BY", alternative="greater", center=False, include_overnight=False,
                    first_leg="open_to_first_close", sensitivity="raw beta coefficient only",
                    scope="target members except market, all available frames",
                    same_slot_market="frozen market prediction only",
                    scale="same candidate sigma for each of three, prior zero separately",
                    intervals="gaussian central 80/90", weights="daily average slot then equal day",
                    metric="gaussian log score gain nats",
                    frozen_evaluated=False, promotion=False, effective_sessions=0)
    check(canonical({k: plan[k] for k in expected}) == canonical(expected)
          and instant(plan["created_at"]) <= instant(timestamp()), "BETA_PLAN")
    manifest = decode(private_read(factors/"summary.json", plan["development_pin"]))
    link = decode(private_read(factors/"protocol.json", manifest["protocol_sha256"]))
    dates = [s["session_date"] for s in sessions]
    check(link["period"] == "development" and link["minute_summary_sha256"] == plan["minute_pin"]
          and link["archive_pin"] == plan["archive_pin"] and manifest["schema"] == "REPLAY-FACTORS-1"
          and manifest["scope"] == "SAMPLE_ONLY" and manifest["frozen_evaluated"] is False
          and manifest["eligible"] is False and manifest["day_credit"] == 0, "BETA_BINDING")
    check(len(dates) == 100 and dates[61] == plan["expected_start"] and dates[99] == plan["expected_end"]
          and all(s["calendar_version"] == plan["calendar"] and s["session_type"] == "regular"
                  for s in sessions) and dates[61:] == [r["day"] for r in manifest["days"]], "BETA_DATES")
    return manifest["days"]


def run(plan_path: Path, pin: str, *, archive, factors, minute, output, verify=False, on_month=None, _observer=None):
    """Requires an independently approved plan, archive and development-only audit anchor."""
    check(_observer is None or verify is True, "BETA_OBSERVER_REQUIRES_VERIFIED_SOURCE")
    factors, minute = private_dir(factors), private_dir(minute)
    for path in (archive.parent, factors, minute, plan_path.parent):
        check(output != path and output not in path.parents and
              (path == plan_path.parent or path not in output.parents), "BETA_DIRECTORIES")
    check(type(pin) is str and len(pin) == 64, "BETA_PLAN_PIN")
    plan = decode(private_read(plan_path, pin))
    check(all(type(plan[k]) is str and len(plan[k]) == 64 for k in
              ("development_pin", "archive_pin", "minute_pin")), "BETA_SOURCE_PINS")
    sessions = [s for s in evaluation_sessions(available_at=plan["created_at"]) if s["open_at"]][:100]
    entries = _inputs(plan, factors, sessions)
    raw = sample._read_private(archive, plan["archive_pin"])
    save, finish = _pinned(output, verify)
    history, rows, period, months = [], [], [], {}
    with ZipFile(io.BytesIO(raw)) as data, ExitStack() as resources:
        members = {sample._NAME.fullmatch(e["name"])[2]: e["name"] for e in sample._members(data)
                   if e["name"].startswith("minute_by_symbol/")}
        check(len(members) == 4 and plan["market"] in members, "BETA_MARKET")
        market = sorted(members).index(plan["market"])
        head = save("protocol.json", dict(pin=pin, schema=_SCHEMA, market=market, eligible=False, day_credit=0))
        days = [s["session_date"] for s in sessions[:98]]
        tapes = [_stream(resources.enter_context(data.open(members[k])), days) for k in sorted(members)]
        for j, day in enumerate(days):
            history.append(tuple(next(tape) for tape in tapes))
            if len(history) < 60:
                continue
            n = j+2
            check(day == sessions[n-2]["session_date"], "BETA_LAG")
            row = _day(n, history[-60:], sessions, market, factors, minute, entries, head, save, _observer)
            rows.append(row)
            period.append(row)
            head = row["review"]
            month = row["day"][:7]
            if n == 99 or sessions[n+1]["session_date"][:7] != month:
                report = dict(month=month, rows=period, metrics=_summary(period))
                months[month] = save(month+".month.json", report)
                if on_month is not None:
                    on_month(month, decode(canonical(report["metrics"])))
                period = []
    result = dict(schema=_SCHEMA, protocol=pin, totals=_summary(rows), **_tests(rows), head=head,
                  months=months, point_in_time=False, eligible=False, released=False, day_credit=0,
                  effective_sessions=0, frozen_evaluated=False, production_changed=False,
                  blockers=["DEVELOPMENT_ONLY", "NO_PIT", "S34_SHORT", "NO_OFI", "NO_G", "NO_COST"])
    save("summary.json", result)
    finish()
    return decode(canonical(result))
