"""Read-only alignment of fully replayed research and its independently pinned price ledger.

The caller verifies the registered method, complete exchange calendar and final replay
witness. This reader checks the daily evidence, never opens external market inputs and
never issues a forecast. Only the sides reconstructible from Prices are rescored.
"""
from datetime import date, datetime, timedelta
from math import log
import re

from trading_system import intraday_tuning as tune, late_factor as factor, midquote_fit
from trading_system.core import ET, canonical, check, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read


_FIELDS = ["step", "start", "end", "joint", "current", "zero", "joint_aci"]
_GRID = range(384, 4609, 24)


def _pin(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "PAIR_DIGEST")
    return value


def _read(root, name, pin):
    raw = private_read(root / (name + ".json"), _pin(pin))
    record = decode(raw)
    check(raw == canonical(record), "PAIR_BYTES")
    return record


def _eq(a, b, tag):
    check(canonical(a) == canonical(b), tag)


def _count(v):
    return type(v) is int and v >= 0


def _scope(obj):
    check(all(obj.get(k, False) is False for k in
              ("orders", "eligible", "production", "production_changed", "independent"))
          and _count(obj["day_credit"]) and not obj["day_credit"], "PAIR_SCOPE")


def _band(band, mu):
    if band is not None:
        check(type(band) is dict and set(band) == {"80", "90"}
              and all(type(b) is list and len(b) == 2 and all(map(factor.finite, b))
                      for b in band.values())
              and band["90"][0] <= band["80"][0] <= mu <= band["80"][1] <= band["90"][1],
              "PAIR_INTERVAL")


def _add(total, y, mu, sigma):
    value = midquote_fit._side(y, (mu, sigma))
    total["log_sum"] += value["log_score"]
    total["abs_sum"] += abs(y-mu)
    total["square_sum"] += (y-mu)**2
    total["qlike_sum"] += 2*log(sigma)+(y/sigma)**2
    if y and mu:
        total["votes"] += 1
        total["hits"] += int(y*mu > 0)
    for q in ("80", "90"):
        total["g"+q] += int(value["covered_"+q])


def _prices(day, row, issue, forecast, close):
    # A six-minute outcome needs three more two-minute observations. Before
    # 15:54 an interrupted tape must therefore leave the final min(3,n) open.
    rows, labels, graded = forecast["rows"], close["actual_bps"], close["base_metrics"]
    n = len(rows)
    check(forecast["fields"] == _FIELDS and forecast["version"] == issue["version"]
          and type(rows) is type(labels) is list and len(labels) == n <= len(_GRID)
          and type(row["regular"]) is bool and (not n or row["regular"] and issue["version"]),
          "PAIR_PRICE_FORMAT")
    missing = [k for k, y in zip(_GRID, labels) if y is None]
    scored = n-len(missing)
    check(missing == list(_GRID[scored:n]) and len(missing) <= 3
          and (n == len(_GRID) or scored == max(0, n-3)), "PAIR_PRICE_PREFIX")
    _eq([row["base_issued"], row["base_n"], close["scored"], close["missing"],
         graded["n"], graded["missing"]], [n, scored, scored, missing, scored, len(missing)],
        "PAIR_PRICE_COUNTS")
    start = datetime.fromisoformat(day+"T09:30:00").replace(tzinfo=ET)
    totals = {k: tune._totals() for k in ("joint", "current", "zero", "matched", "scale", "shrink")}
    coverage = tune._coverage()
    grid = {}
    for k, record, y in zip(_GRID, rows, labels):
        step, t, end, joint, current, zero, band = record
        clock = start + timedelta(seconds=5*k)
        check(type(step) is int and step == k and t == clock.isoformat()
              and end == (clock+timedelta(minutes=6)).isoformat(), "PAIR_PRICE_CLOCK")
        check(all(len(v) == 2 and all(map(factor.finite, v)) and v[1] > 0
                  for v in (joint, current, zero)) and zero[0] == 0
              and joint[0] == .5*current[0] and .6*current[1] <= joint[1] <= 2*current[1],
              "PAIR_PRICE_DIST")
        _band(band, joint[0])
        grid[k] = (t, end, joint, zero, y)
        if y is None:
            continue
        check(factor.finite(y), "PAIR_LABEL")
        for name, side in (("joint", joint), ("current", current), ("zero", zero),
                           ("matched", (0., joint[1])), ("scale", (current[0], joint[1])),
                           ("shrink", (joint[0], current[1]))):
            _add(totals[name], y, *side)
        if band:
            coverage["n"] += 1
            for q, (lo, hi) in band.items():
                coverage["h"+q] += int(lo <= y <= hi)
                coverage["w"+q] += hi-lo
    for key, total in totals.items():
        _eq(total, graded["side"][key], "PAIR_PRICE_SCORE")
    _eq(coverage, graded["bands"]["joint"], "PAIR_PRICE_ACI")
    # Current ACI bounds and the other EWMA paths are not in the compact price issue.
    for name in set(tune.NAMES)-totals.keys():
        values = graded["side"][name]
        a, b, c, d = (values[k] for k in ("hits", "votes", "g80", "g90"))
        check(values.keys() == tune._totals().keys() and all(map(_count, (a,b,c,d)))
              and a <= b <= scored and c <= d <= scored and all(map(factor.finite, values.values()))
              and values["abs_sum"] >= 0 and values["square_sum"] >= 0
              and (scored or values == tune._totals()), "PAIR_OTHER")
    old = graded["bands"]["current"]
    check(all(_count(old[k]) for k in ("n", "h80", "h90"))
          and old["h80"] <= old["h90"] <= old["n"] == coverage["n"]
          and all(factor.finite(old[k]) for k in ("w80", "w90"))
          and 0 <= old["w80"] <= old["w90"] and (old["n"] or old == tune._coverage()),
          "PAIR_OTHER_ACI")
    return grid, graded


def _paired(row, issue, outcome, grid, schema):
    records = issue["forecasts"]
    keys = [item["step"] for item in records]
    first = factor.START if schema == "HIST-18" else _GRID.start
    check(type(records) is list and all(type(k) is int and k >= first and k in grid for k in keys)
          and keys == sorted(set(keys)), "PAIR_STEPS")
    if schema == "HIST-18":
        active = issue["model"]["active"]
        x = issue["x"]
        check(type(active) is bool and (x is None or factor.finite(x))
              and (factor.finite(row["slope"]) and 0 <= row["slope"] <= factor.METHOD["slope_limit"]
                   if active else row["slope"] is None), "PAIR_FACTOR")
        expected = [k for k in grid if k >= first] if x is not None and active else []
        check(keys == expected, "PAIR_TAIL")
    missing, actual = [], []
    for item in records:
        k = item["step"]
        t, end, joint, zero, y = grid[k]
        check(instant(item["start"]) == instant(t) and instant(item["end"]) == instant(end),
              "PAIR_CLOCK")
        sides, bands = item["sides"], item["bands"]
        mu, sigma = sides["with"]
        check(factor.finite(mu) and factor.finite(sigma) and sigma == joint[1]
              and sides["without"] == joint and sides["matched"] == [0., sigma]
              and sides["zero"] == zero and all(all(map(factor.finite, sides[a])) for a in factor.NAMES)
              and bool(bands["with"]) == bool(bands["without"]), "PAIR_CONTROL")
        if schema == "HIST-18":
            check(mu == joint[0]+row["slope"]*issue["x"], "PAIR_MEAN")
        for a in factor.BANDS:
            _band(bands[a], sides[a][0])
        if y is None:
            missing.append(k)
            continue
        scores = {}
        for a in factor.NAMES:
            score = scores[a] = midquote_fit._side(y, sides[a])
            score["voted"] = bool(y) and bool(sides[a][0])
            if a in factor.BANDS:
                band = bands[a]
                score["aci"] = {q: lo <= y <= hi for q, (lo, hi) in band.items()} if band else None
        actual.append(dict(step=k, y=y, scores=scores))
    _eq([row["issued"], row["missing"], outcome["missing"]], [len(keys), len(missing), missing],
        "PAIR_MISSING")
    _eq([{k: a[k] for k in ("step","y","scores")} for a in outcome["actual"]], actual, "PAIR_SCORE")
    _eq(row["all"], factor.total(actual), "PAIR_ALL")
    _eq(row["six"], factor.total([v for v in actual if (v["step"]-first) % 72 == 0]), "PAIR_SIX")


def _bands(row, issue, outcome, opening, closing):
    """Recreate the grouping, including the warm-up losses without an issued forecast."""
    from trading_system import risk_bands
    day = row["day"]
    points, values = [], {}
    for raw,y in zip(opening["rows"],closing["actual_bps"]):
        step,_,_,joint,current,zero,_ = raw
        points.append(dict(step=step, sides=dict(joint=joint,current=current,zero=zero)))
        if y is not None:
            values[str(step)] = {name:dict(actual_bps=y) for name in ("zero","without")}
    labels = dict(day=day,clean=row["regular"] and row["market_gap"] is None,
                  scores={},base=values,missing=closing["missing"])
    records = issue["forecasts"]
    for item,raw in zip(records,opening["rows"]):
        check(instant(item["start"])==instant(raw[1]) and instant(item["end"])==instant(raw[2]),
              "PAIR_BAND_CLOCK")
        for name in factor.BANDS:
            _band(item["bands"][name],item["sides"][name][0])
        check(bool(item["bands"]["with"])==bool(item["bands"]["without"]), "PAIR_BAND_COVER")
    marks,gaps,updates = risk_bands.settle(day,records,points,issue["x"],labels,model=issue["model"])
    _eq([marks,gaps,updates],[outcome[k] for k in ("actual","missing","feedback")],"PAIR_BAND_RESULTS")
    _eq([row["all"],row["six"],row["issued"],row["missing"],row["groups"]],
        [factor.total(marks),factor.total(marks[::3]),len(records),len(gaps),
         [sum(x["group"]==j for x in records) for j in range(3)]],"PAIR_BAND_SUMS")


def _monthly_counts(rows, summary, schema):
    # Flow availability can reduce issues but does not resize the regular grid.
    slots = len(factor.SLOTS) if schema == "HIST-18" else len(_GRID)
    counts = {k: sum(r[k] for r in rows) for k in ("issued","missing","base_issued","base_n")}
    counts.update(sessions=len(rows), opportunities=slots*sum(r["regular"] for r in rows))
    _eq({k:summary[k] for k in counts}, counts, "PAIR_MONTH_COUNTS")


def _ledger(source, price_root, report_pin, price_pin, days, schema):
    check(schema in ("HIST-18", "HIST-19", "HIST-20") and days and all(type(d) is str
          and date.fromisoformat(d).isoformat() == d for d in days)
          and days == tuple(sorted(set(days))), "PAIR_CALENDAR")
    check(private_dir(source) != private_dir(price_root)
          and source not in price_root.parents and price_root not in source.parents, "PAIR_ROOTS")
    run = _read(source, "summary", report_pin)
    book = _read(price_root, "summary", price_pin)
    _scope(run)
    _scope(book)
    check(run["schema"] == schema and run["orders"] is run["eligible"] is run["independent"]
          is run["production_changed"] is False and book["pin"] == _pin(run["pin"])
          and book["history"] == report_pin and book["replay_only"] is True
          and book["orders"] is False and [r[0] for r in book["days"]] == list(days),
          "PAIR_SOURCE")
    origin = _read(source, "origin", run["origin"])
    _scope(origin)
    check(origin["pin"] == run["pin"] and origin["empty"] is True, "PAIR_ORIGIN")
    price_origin = dict(pin=run["pin"], mode="history", eligible=False, day_credit=0)
    price_head = digest(canonical(price_origin))
    _read(price_root, "origin", price_head)
    head = run["origin"]
    by_month = {}
    for d in days:
        by_month.setdefault(d[:7], []).append(d)
    check(run["months"].keys() == by_month.keys() and book["days"][-1][2] == book["head"],
          "PAIR_MONTHS")
    i = issued = scored = 0
    base = version = None
    for month, dates in by_month.items():
        packet = _read(source, month+".month", run["months"][month])
        rows = packet["rows"]
        check(packet["month"] == month and [r["day"] for r in rows] == dates
              and packet["head"] == rows[-1]["receipt"], "PAIR_MONTH")
        _monthly_counts(rows, packet["summary"], schema)
        for row in rows:
            day = days[i]
            cutoff = days[i-2] if i >= 2 else None
            _scope(row)
            close = _read(source, day+".close", row["receipt"])
            _eq(close, {k:v for k,v in row.items() if k != "receipt"}, "PAIR_CLOSE")
            issue = _read(source, day+".issue", row["issue"])
            intake = _read(source, day+".intake", issue["intake"])
            outcome = _read(source, day+".outcome", row["outcome"])
            _scope(issue)
            _scope(intake)
            _pin(issue["base_issue"])
            _pin(outcome["training"])
            _pin(outcome["baseline"])
            if row["base_issued"] or outcome["quote_sha"] is not None:
                _pin(outcome["quote_sha"])
            check(issue["day"] == intake["day"] == outcome["day"] == day
                  and issue["previous"] == intake["previous"] == head and issue["orders"] is
                  issue["eligible"] is row["eligible"] is False and outcome["issue"] == row["issue"]
                  and row["cutoff"] == issue["cutoff"] == cutoff, "PAIR_CHAIN")
            if row["base_refit"] is True:
                fitted = _read(source, day+".base", issue["base"])
                check(cutoff and fitted["through"] in days[:i-1] and fitted["first_use"] == day
                      and fitted["embargo"] == days[i-1] and fitted["parent"] == version
                      and fitted["version"] == digest(canonical(fitted["models"])), "PAIR_MODEL")
                base, version = issue["base"], fitted["version"]
            elif issue["base"] is None:
                base = version = None
            check(type(row["base_refit"]) is bool and issue["base"] == base
                  and issue["version"] == version, "PAIR_BASE")
            _, ip, cp = book["days"][i]
            opening = _read(price_root, day+".issue", ip)
            closing = _read(price_root, day+".close", cp)
            check(opening["day"] == closing["day"] == day and opening["previous"] == price_head
                  and opening["bound_issue"] == row["issue"] and closing["issue"] == ip
                  and closing["bound_close"] == row["receipt"], "PAIR_BINDING")
            grid, graded = _prices(day, row, issue, opening, closing)
            if schema == "HIST-20":
                _bands(row,issue,outcome,opening,closing)
            else:
                _paired(row, issue, outcome, grid, schema)
            head, price_head = row["receipt"], cp
            issued += len(grid)
            scored += graded["n"]
            i += 1
            yield row, issue, outcome, graded
    check(i == len(days) and head == run["head"] and price_head == book["head"], "PAIR_HEAD")
    _eq([book["issued"], book["scored"], book["missing"], run["all"]["sessions"],
         run["all"]["base_issued"], run["all"]["base_n"]],
        [issued, scored, issued-scored, i, issued, scored], "PAIR_TOTALS")


def verified_days(*, source, price_root, report_pin, price_pin, market, schema):
    """Yield (monthly close with receipt, issue, outcome, price base_metrics).

    Exhaust the generator successfully BEFORE using or publishing any results.
    Keep only anonymous projections while iterating. A later bad day or the final
    totals can still invalidate the entire batch. No fallback to an older price.
    """
    try:
        yield from _ledger(source, price_root, report_pin, price_pin, tuple(market), schema)
    except (LookupError, TypeError, AttributeError, ArithmeticError, OSError) as exc:
        raise ValueError("PAIR_INVALID_EVIDENCE") from exc
