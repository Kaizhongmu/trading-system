"""Reconcile past, uncredited observation days without recreating a missing close.

The offline builder authenticates the original forward book, the pinned refresh,
the journal and the observation chain. Only the signed-off projection and public
counts are used by the loopback reader. No capture, training or book append.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
import re

from trading_system.core import ET, canonical, check, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read, timestamp
from trading_system.trading_clock import calendar_rows

VERSION = "closed-observation-1"
HASH = re.compile("[a-f0-9]{64}")
REVISABLE = {"open","high","low","close","volume","vwap","trade_count","timestamp"}


def _no_credit(row):
    check(type(row["day_credit"]) is int and row["day_credit"] == 0, "RECEIPT_CREDIT")


def _basis(snapshot):
    return {k: v for k,v in snapshot.items() if k != "runtime"}


def _day(t):
    return instant(t).astimezone(ET).date()


def _kind(session):
    return {"closed":"closed", "early_close":"early", "regular":"regular"}[session["session_type"]]


def _interval(first, as_of, target):
    start = date.fromisoformat(first)
    opened, = calendar_rows(start, start, available_at=as_of)
    dates = calendar_rows(date.fromisoformat(opened["previous_session"]), _day(as_of), available_at=as_of)
    traded = [s for s in dates if s["close_at"]]
    check(len(traded) >= 2 and traded[1]["session_date"] == first and traded[-1]["session_date"] == target
          and instant(traded[-1]["close_at"]) <= instant(as_of), "RECEIPT_CALENDAR")
    return dates


def _check_day(s, row, size, startup):
    # The existing observation writer only supports two-minute bars.
    n = 0
    if s["close_at"]:
        seconds = int((instant(s["close_at"]) - instant(s["open_at"])).total_seconds())
        n = (seconds - 360) // 120
    check(set(row) == {"date","type","slots","expected","withheld","missing","issued","close_witness"}
          and all(type(row[k]) is int and row[k] >= 0
                  for k in ("slots","expected","withheld","missing","issued"))
          and row["date"] == s["session_date"] and row["type"] == _kind(s)
          and row["slots"] == n and row["withheld"] + row["missing"] == row["expected"] == n * size
          and row["issued"] == 0 and row["close_witness"] is startup, "RECEIPT_COUNTS")


def verify_summary(summary, runtime, now):
    from trading_system.market_feed import daily_gate
    check(set(summary) == {"as_of","target","latest_received","received","expected",
                           "directory","days","prior_revision","credit"}
          and type(summary["credit"]) is int and summary["credit"] == 0
          and summary["directory"] in ("screened","unknown")
          and type(summary["expected"]) is int and type(summary["received"]) is int
          and summary["expected"] == summary["received"] > 0, "RECEIPT_FORMAT")
    companies = runtime["companies"]
    check(type(companies) is dict and len(companies) == 4 and len(companies) <= summary["expected"]
          and runtime["mode"] == "shadow" and type(runtime["effective_sessions"]) is int
          and runtime["effective_sessions"] == 0, "RECEIPT_SCOPE")
    rev = summary["prior_revision"]
    check(set(rev) == {"date","affected","volume_only","fields"}
          and type(rev["affected"]) is type(rev["volume_only"]) is int
          and 0 <= rev["volume_only"] <= rev["affected"] == len(companies)
          and type(rev["fields"]) is list and rev["fields"] == sorted(set(rev["fields"]))
          and set(rev["fields"]) <= REVISABLE and set(rev["fields"]) & {"open","high","low","close","volume"}
          and (not rev["volume_only"] or "volume" in rev["fields"])
          and (rev["volume_only"] == len(companies)) == (rev["fields"] == ["volume"]),
          "RECEIPT_FIELDS")
    days = summary["days"]
    expected = _interval(rev["date"], summary["as_of"], summary["target"])
    check(type(days) is list and len(days) == len(expected), "RECEIPT_DATES")
    for i, (session, row) in enumerate(zip(expected, days)):
        _check_day(session, row, len(companies), i == 0)
    end = next(s["close_at"] for s in expected if s["session_date"] == summary["target"])
    gate = max(instant(end),daily_gate(summary["target"]))
    check(gate <= instant(summary["latest_received"]) <= instant(runtime["as_of"])
          <= instant(summary["as_of"]) <= instant(now), "RECEIPT_TIME")
    for item in companies.values():
        check(item["forecast"] is None and item["adjusted"] is False
              and item["daily"] and item["daily"][-1]["date"] == summary["target"]
              and gate <= instant(item["observed_at"]) <= instant(summary["latest_received"]),
              "RECEIPT_COMPANY")


def _read_bar(folder, receipt):
    name, suffix = receipt["receipt_id"].rsplit("-", 1)
    check(HASH.fullmatch(suffix) and re.fullmatch("[A-Z.\\-]+-[0-9]+", name), "RECEIPT_ID")
    return private_read(folder/(name+".raw"), receipt["sha256"])


def _source_times(prices, refresh):
    from trading_system import daily_capture as dc
    times = []
    for symbol, entry in refresh["daily"].items():
        receipt = dc._load(prices, symbol, refresh["finished_at"])
        check(entry["status"] == "ok" and entry["error"] is None
              and entry["receipt_id"] == receipt["receipt_id"]
              and entry["available_at"] == receipt["available_at"]
              and receipt["bars"][-1]["date"] == entry["latest_session"] == refresh["target_session"],
              "RECEIPT_DAILY")
        times.append(receipt["observed_at"])
    return times


def _revision(prices, frozen, outcome, refresh):
    from trading_system import daily_capture as dc, daily_revision
    from trading_system.daily_benchmark import reconcile_daily
    check(outcome["target"] == frozen["target"] and outcome["phase"] == "reconcile"
          and outcome["frozen_sha256"] == digest(canonical(frozen))
          and set(outcome["entries"]) == set(frozen["entries"])
          and instant(frozen["close_at"]) <= instant(outcome["as_of"])
          <= instant(outcome["finished_at"]), "RECEIPT_GAP")
    _no_credit(frozen)
    _no_credit(outcome)
    plan = dc._plan(frozen["codes"], frozen["exchange"], frozen["target"], frozen["market"],
                    frozen["calendar_available_at"], frozen["as_of"])
    proxy, issue = dc._proxy(prices, plan)
    check(canonical(frozen) == canonical(dict(plan, entries=frozen["entries"], market_issue=issue,
                                             finished_at=frozen["finished_at"]))
          and canonical(outcome) == canonical(dict(plan, phase="reconcile", entries=outcome["entries"],
              market_issue=issue, as_of=outcome["as_of"], finished_at=outcome["finished_at"],
              frozen_sha256=digest(canonical(frozen)))), "RECEIPT_PLAN")
    fields, only = set(), 0
    for symbol, entry in frozen["entries"].items():
        after = outcome["entries"][symbol]
        check(entry["status"] == "ok" and canonical(entry) == canonical(dc._freeze_one(prices,plan,symbol,proxy))
              and after == dc._entry(frozen, symbol, "PREVIOUS_BAR_REVISED"),
              "RECEIPT_CAUSE")
        original = dc._load(prices, symbol, frozen["as_of"])
        newer = dc._load(prices, symbol, outcome["as_of"])
        point = entry["result"]
        check(point["symbol"] == symbol and point["target"] == frozen["target"]
              and digest(canonical(original)) == point["source"]["receipt_digest"]
              and point["previous_bar_digest"] == digest(canonical(original["bars"][-1]))
              and newer["receipt_id"] == refresh["daily"][symbol]["receipt_id"]
              and instant(newer["observed_at"]) >= instant(frozen["close_at"]), "RECEIPT_PAIR")
        try:
            reconcile_daily(point, newer, as_of=outcome["as_of"], frozen_sha256=digest(canonical(point)))
        except ValueError as exc:
            check(str(exc) == "PREVIOUS_BAR_REVISED", "RECEIPT_REPLAY")
        else:
            raise ValueError("RECEIPT_NOT_REVISED")
        delta = daily_revision.compare(_read_bar(prices, original), _read_bar(prices, newer),
            symbol=symbol, previous=point["previous_session"], target=frozen["target"])
        check(delta["changed"] == [dict(date=point["previous_session"], fields=delta["previous_fields"])]
              and delta["previous_fields"], "RECEIPT_OTHER_REVISIONS")
        fields.update(delta["previous_fields"])
        only += int(delta["volume_only"])
    return dict(date=frozen["target"], affected=len(frozen["entries"]),
                volume_only=only, fields=sorted(fields))


def _book_scope(book, seals, anchor, registration, gap, refreshed):
    from trading_system import live_book, forward_session
    from .forward_projection import _draft
    rows = live_book.read(book, anchor=anchor)
    values = []
    for confirm, kind in ((registration,"daily_anchor"), (gap,"daily_gap")):
        item = forward_session.verified_seal(seals, confirmation=confirm, book=book)
        seq = item["seq"]
        check(0 < seq <= len(rows) and canonical(item) == canonical(rows[seq-1])
              and item["kind"] == kind and confirm["in_time"] is True, "RECEIPT_PROOF")
        _no_credit(item["data"])
        values.append(item["data"])
    before, after = values
    frozen = before["frozen"]
    outcome = after["outcome"]
    drafts = [r for r in rows if r["kind"] == "registration"]
    check(len(drafts) == 1 and drafts[0]["seq"] < registration["anchor"]["count"], "RECEIPT_DRAFT")
    params, symbols = _draft(drafts[0])
    check(params["first_day"] == frozen["target"] and symbols == set(frozen["codes"]), "RECEIPT_MEMBERS")
    check(registration["anchor"]["count"] < gap["anchor"]["count"]
          and after["freeze_ref"] == registration["anchor"]["head"]
          and before["frozen_sha256"] == digest(canonical(frozen))
          and type(after["mature_keys"]) is list and not after["mature_keys"]
          and set(frozen["entries"]) == set(outcome["entries"]) == set(frozen["codes"])
          and len(frozen["codes"]) == 4
          and instant(frozen["as_of"]) <= instant(frozen["finished_at"])
          <= instant(registration["synced_at"]) < instant(frozen["open_at"])
          and instant(refreshed["finished_at"]) <= instant(outcome["as_of"])
          and instant(outcome["finished_at"]) <= instant(gap["synced_at"]), "RECEIPT_PREFIX")
    for row in rows:
        if row["kind"] == "close_receipt":
            check(row["data"]["audit"]["target_session"] < frozen["target"], "RECEIPT_HAS_CLOSE")
        if row["kind"] == "daily_outcome":
            check(row["data"]["outcome"]["target"] < frozen["target"], "RECEIPT_HAS_OUTCOME")
    return frozen, outcome, before["plan_pin"]


def _opening(book, seals, anchor, prior, home, refresh, members, first):
    """Revalidate the last pre-registration close. A second refresh is not a second day."""
    from trading_system import live_book, forward_session
    from trading_system.desk_inputs import inside
    from . import close_log
    rows = live_book.read(book, anchor=anchor)
    closes = [r for r in rows if r["kind"] == "close_receipt"]
    check(closes and prior["anchor"]["count"] == closes[-1]["seq"], "RECEIPT_PREVIOUS")
    old = forward_session.verified_seal(seals, confirmation=prior, book=book)
    name, key = old["data"]["update"]
    update = decode(private_read(inside(home,name),key))
    plan_name, pin = update["plan"]
    prior_day = close_log.verify_close(book,seals,anchor=anchor,confirmation=prior,
                                      path=inside(home,plan_name),pin=pin)
    audit = prior_day["audit"]
    check(audit["origin_pin"] == refresh["origin"][1] and audit["target_session"] == first
          and {s for s,item in audit["rows"].items() if item["kind"]=="equity"} == set(members)
          and set(audit["rows"]) == set(refresh["daily"]) and prior_day["slots"]["observed"] == 0
          and prior_day["slots"]["anomalous"] == 0, "RECEIPT_OPENING")
    return rows[prior_day["safety"]["anchor"]["count"]-1]["data"]["journal"]


def _classify(session, grid, members, journal, opening=None):
    day = session["session_date"]
    expected = [(symbol,slot) for symbol in sorted(members) for slot in grid]
    result = dict(date=day, type=_kind(session), slots=len(grid), expected=len(expected),
                  withheld=0, missing=0, issued=0, close_witness=opening is not None)
    if opening is not None:
        check(grid and opening["session"] == day, "RECEIPT_OPENING_DATE")
    if grid:
        status = journal.reconcile(day, expected)
        if opening is not None:
            check(all(canonical(status[k]) == canonical(opening[k]) for k in ("missing","withheld")),
                  "RECEIPT_OPENING_GRID")
        result.update(withheld=len(status["withheld"]), missing=len(status["missing"]))
        check(not status["unexpected"] and status["counts"]["predictions.forecast"] == result["withheld"]
              and status["expected_count"] == result["expected"], "RECEIPT_JOURNAL")
    _check_day(session, result, len(members), opening is not None)
    return result


def _stops(journal, members, scope):
    """Withheld alone can also mean late/backfilled. Require explicit live refusals."""
    from trading_system import slots
    days = {row["session_date"]: set(slots.slot_schedule(row,slot_minutes=2,as_of=row["available_at"]))
            for row in scope}
    stops, views = {}, {}
    with journal._open() as db:
        for raw, in db.execute("SELECT body FROM receipts ORDER BY seq"):
            packet = decode(raw)
            e, p = packet["envelope"], packet["payload"]
            run = e["run_id"]
            if e["message_type"] == "communicate.view":
                check(run not in views, "RECEIPT_DUPLICATE_VIEW")
                views[run] = e["as_of"]
            if e["message_type"] != "predictions.forecast":
                continue
            day, slot, code = p["target_session"], p["slot_end"], p["instrument_id"]
            check(day in days and slot in days[day] and code in members
                  and p["kind"] == e["status"] == "NO_PREDICTION"
                  and e["is_shadow"] is True and e["is_backfill"] is False
                  and p["observed_at"] == e["as_of"] and p["slot_minutes"] == 2
                  and instant(slot) <= instant(p["observed_at"]), "RECEIPT_STOP")
            group = stops.setdefault(slot, {})
            check(code not in group, "RECEIPT_DUPLICATE")
            group[code] = packet
    return stops, views


def _align(row, packets, views, members, pin):
    if row["status"] != "STOPPED":
        check(not packets, "RECEIPT_FALSE_GAP")
        return
    check(set(packets) == set(members) and views.get(row["run"]) == row["posted"], "RECEIPT_RUN_GRID")
    codes = Counter()
    for packet in packets.values():
        e, p = packet["envelope"], packet["payload"]
        check(e["run_id"] == row["run"] and e["versions"]["data"] == pin
              and instant(row["at"]) <= instant(p["observed_at"]) <= instant(row["posted"]),
              "RECEIPT_STOP_CLOCK")
        codes.update(p["reason_codes"])
    check(canonical(dict(codes)) == canonical(row["codes"]), "RECEIPT_STOP_REASONS")


def _match_clock(folder, origin, terminal, data, output, grid, registration, basis, stops, views, members):
    from .browser_desk import read_clock
    current = read_clock(folder, origin, instant(timestamp()))
    start = decode(private_read(folder/"起点-01.json", origin))
    end = decode(private_read(folder/"末端-01.json", terminal))
    first_plan, expected_pin = start["plans"]["plan"]
    from trading_system.desk_inputs import inside
    plan = decode(private_read(inside(output.parent, first_plan),expected_pin))
    check(start["initial"] == registration["anchor"] and plan["refresh"]["origin"] == basis
          and instant(registration["synced_at"]) <= instant(start["at"]) <= instant(grid[0]),
          "RECEIPT_ORIGIN")
    check(current["state"] == "closed" and current["session"] == data["date"]
          and current["planned"] == current["checked"] == data["slots"]
          and current["held"] == data["withheld"] and current["missing"] * 4 == data["missing"]
          and start["grid"] == list(grid)
          and end["start"] == origin and type(end["slots"]) is type(end["calls"]) is int
          and end["slots"] == len(grid) and end["last_grid"] == grid[-1],
          "RECEIPT_CLOCK")
    _no_credit(end)
    previous = origin
    runs = set()
    for i, slot in enumerate(grid, 1):
        raw = private_read(folder/"逐格"/f"{i:03d}.json")
        row = decode(raw)
        check(row["previous"] == previous and row["slot"] == slot, "RECEIPT_CHAIN")
        _align(row,stops.get(slot,{}),views,members,expected_pin)
        previous = digest(raw)
        if row["status"] != "STOPPED":
            continue
        check(re.fullmatch("run-[a-f0-9]{32}",row["run"]) and row["run"] not in runs, "RECEIPT_RUN")
        runs.add(row["run"])
        receipt = decode(private_read(output/row["run"]/"receipt.json", row["pin"]))
        check(receipt["run_id"] == row["run"] and receipt["started"] == row["at"]
              and receipt["sealed"] == row["sealed"] and receipt["versions"]["data"] == expected_pin
              and type(receipt["withheld_now"]) is type(receipt["previously_withheld"]) is int
              and receipt["withheld_now"] == 4 and receipt["previously_withheld"] == 0
              and receipt["session"] == data["date"] and receipt["journal"]["head"] == row["head"]
              and instant(row["audited"]) <= instant(end["at"]), "RECEIPT_RUN_CLOCK")
    check(end["head"] == previous and len(runs) == end["calls"]
          and instant(grid[-1]) <= instant(end["at"]) <= instant(timestamp()),
          "RECEIPT_TERMINAL")
    return current


def build(*, update, update_pin, book, seals, anchor, prior, registration, registration_plan, gap,
          clock, origin, terminal):
    """Current, uncredited after-close audit. Requires the last sealed journal run."""
    from trading_system import desk_refresh, desk_audit, slots
    from trading_system.desk_inputs import inside, load_plan
    check(all(HASH.fullmatch(x) for x in (origin,terminal,update_pin)), "RECEIPT_EXTERNAL")
    home = private_dir(update.parent)
    verified = decode(private_read(update, update_pin))
    plan_name, plan_pin = verified["plan"]
    plan_path = inside(home,plan_name)
    plan = decode(private_read(plan_path,plan_pin))
    refreshed = plan["refresh"]
    frozen, outcome, pre_pin = _book_scope(book,seals,anchor,registration,gap,refreshed)
    locked = decode(private_read(inside(home,registration_plan),pre_pin))
    check(locked["refresh"]["origin"] == refreshed["origin"]
          and instant(locked["refresh"]["finished_at"]) <= instant(frozen["as_of"]), "RECEIPT_PREPLAN")
    desk_refresh.verify_update(update,update_pin)
    inputs = load_plan(plan_path,plan_pin,verified["verified_at"])
    members = inputs["groups"]
    output, prices = inputs["output"], inputs["prices"]
    check(set(members) == set(frozen["codes"]) and inputs["params"]["slot_minutes"] == 2
          and set(refreshed["daily"]) == set(members) | set(inputs["funds"]), "RECEIPT_UNIVERSE")
    folder = inside(output,verified["run_id"])
    receipt = decode(private_read(folder/"receipt.json",verified["receipt"]))
    raw = private_read(folder/"review.json",verified["projection"])
    review = decode(raw)
    times = _source_times(prices,refreshed)
    revision = _revision(prices,frozen,outcome,refreshed)
    as_of = timestamp()
    scope = _interval(frozen["target"],as_of,refreshed["target_session"])
    opening = _opening(book,seals,anchor,prior,home,refreshed,members,scope[0]["session_date"])
    days = []
    with desk_audit.exclusive(output) as journal:
        check(journal.verify()["head"] == receipt["journal"]["head"], "RECEIPT_MOVED")
        stops, views = _stops(journal,members,scope)
        for session in scope:
            grid = slots.slot_schedule(session,slot_minutes=2,as_of=as_of)
            days.append(_classify(session,grid,members,journal,opening if not days else None))
            check(days[-1]["withheld"] == sum(len(stops.get(t,{})) for t in grid), "RECEIPT_STOP_TOTAL")
            if session["session_date"] == frozen["target"]:
                _match_clock(clock,origin,terminal,days[-1],output,grid,registration,refreshed["origin"],
                             stops,views,members)
    from trading_system import live_book
    live_book.read(book, anchor=anchor)
    summary = dict(as_of=timestamp(), target=refreshed["target_session"], latest_received=max(times,key=instant),
                   received=len(times), expected=len(refreshed["daily"]), directory=inputs["screen"]["status"],
                   days=days, prior_revision=revision, credit=0)
    verify_summary(summary,review["runtime"],timestamp())
    return dict(schema=VERSION, book=anchor, update=update_pin, journal=receipt["journal"]["head"],
                clock=origin, terminal=terminal, projection=verified["projection"], review=review, summary=summary)


def bind(assets, valid, config, reference, origin):
    """Bind one externally pinned pair at startup. Never serve the evidence envelope."""
    check(type(reference) is list and len(reference) == 2, "RECEIPT_REFERENCE")
    name, pin = reference
    check(type(name) is str and Path(name).name == name and name.endswith(".json")
          and type(pin) is str and HASH.fullmatch(pin), "RECEIPT_FILE")
    envelope = decode(private_read(config.parent/name, pin))
    check(set(envelope) == {"schema","book","update","journal","clock","terminal","projection","review","summary"}
          and envelope["schema"] == VERSION and envelope["clock"] == origin
          and all(HASH.fullmatch(envelope[k]) for k in ("update","journal","clock","terminal","projection")),
          "RECEIPT_SOURCE")
    anchor = envelope["book"]
    check(set(anchor) == {"head","count"} and HASH.fullmatch(anchor["head"])
          and type(anchor["count"]) is int and anchor["count"] > 0, "RECEIPT_BOOK")
    fresh = envelope["review"]
    original = decode(assets["/research.json"])
    check(digest(canonical(fresh)) == envelope["projection"]
          and canonical(_basis(fresh)) == canonical(_basis(original))
          and set(fresh["runtime"]["companies"]) == set(original["runtime"]["companies"]),
          "RECEIPT_BASIS")
    summary = envelope["summary"]
    now = timestamp()
    verify_summary(summary, fresh["runtime"], now)
    check(valid[0] <= instant(fresh["runtime"]["as_of"]) <= instant(summary["as_of"])
          <= instant(now) < valid[1], "RECEIPT_EXPIRY")
    assets["/research.json"] = canonical(fresh)
    assets["/sessions.json"] = canonical(summary)


def export(request, pin, name):
    """Create a new private result beside a pinned request. Do not activate it."""
    from trading_system.desk_inputs import inside
    from trading_system.shadow_exchange import store_new
    check(type(pin) is str and HASH.fullmatch(pin) and type(name) is str
          and Path(name).name == name and name.endswith(".json"), "RECEIPT_DESTINATION")
    home = private_dir(request.parent.parent)
    params = decode(private_read(request,pin))
    paths = ("update","book","seals","clock")
    check(set(params) == set(paths) | {"update_pin","anchor","prior","registration","registration_plan",
                                        "gap","origin","terminal"}, "RECEIPT_REQUEST")
    for key in paths:
        params[key] = inside(home,params[key])
    envelope = build(**params)
    return store_new(request.parent/name,canonical(envelope))


def main():
    import sys
    from trading_system.core import SafeParser
    parser = SafeParser(description=__doc__)
    parser.add_argument("request",type=Path)
    parser.add_argument("name")
    args = parser.parse_args()
    try:
        print(export(args.request,sys.stdin.readline(67).strip(),args.name))
        return 0
    except (OSError,KeyError,ValueError,TypeError,IndexError,ArithmeticError,AttributeError):
        print("RECEIPT_BLOCKED",file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
