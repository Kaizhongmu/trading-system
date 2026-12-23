"""Project sealed LIVE-01 pre-open evidence only. No writer, scheduler or credit path."""
from datetime import date
from math import isfinite
from pathlib import Path
import re
import stat

from trading_system import forward_session, history_panel, live_book, live_streak, news_routes
from trading_system import daily_benchmark as benchmark, daily_capture as capture, market_feed
from trading_system.news_receipts import assess_run
from trading_system.core import ET, canonical, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read, timestamp
from trading_system.slots import slot_schedule
from trading_system.trading_clock import calendar_rows


_DAILY = {"daily_plan", "daily_anchor", "daily_gap", "daily_outcome"}
_ALLOWED = _DAILY | {"registration", "minute_gap", "safety", "source_run", "news_run",
            "checkpoint", "backup_audit", "defect", "call_start", "call_finish",
            "call_gap", "meter_note", "close_receipt"}


def _require(ok):
    if not ok:
        raise ValueError("PROJECTION")


def _count(n):
    _require(type(n) is int and 0 <= n <= 2**53 - 1)
    return n


def _sha(value):
    _require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value))
    return value


def _same(a, b):
    _require(canonical(a) == canonical(b))


def _number(value):
    _require(type(value) in (int, float) and isfinite(value))
    return value


def _source(src, symbol, batch):
    """Check the logged receipt metadata only. Raw bytes remain outside this view."""
    _require(set(src) == {"symbol", "receipt_id", "sha256", "receipt_digest", "available_at",
                          "last_session", "first_session", "count"} and src["symbol"] == symbol
             and re.fullmatch(re.escape(symbol) + "-[0-9]+-[0-9a-f]{64}", src["receipt_id"])
             and 1 <= _count(src["count"]) <= 100)
    _sha(src["sha256"])
    _sha(src["receipt_digest"])
    sessions = calendar_rows(benchmark._day(src["first_session"]), benchmark._day(src["last_session"]),
                             available_at=batch["calendar_available_at"])
    days = [r["session_date"] for r in sessions if r["open_at"]]
    _require(len(days) == src["count"] and days[0] == src["first_session"]
             and days[-1] == src["last_session"]
             and max(instant(sessions[-1]["close_at"]), market_feed.daily_gate(days[-1]))
             <= instant(src["available_at"]) <= instant(batch["as_of"]))
    return days


def _freeze_result(batch, code, result):
    target = benchmark._day(batch["target"])
    session, = calendar_rows(target, target, available_at=batch["calendar_available_at"],
                             exchange=batch["exchange"][code])
    previous = session["previous_session"]
    src, market = result["source"], result["market"]
    days = _source(src, code, batch)
    _require(days[-1] <= previous and (market is None) == (batch["market_issue"] is not None))
    if market is not None:
        _require(_source(market, batch["market"], batch)[-1] <= previous)
    ready = previous in days
    issues = ["RAW_UNADJUSTED", "HALT_STATUS_UNKNOWN", "VENUE_UNKNOWN"]
    if ready:
        _require(_number(result["previous_close"]) > 0)
        _sha(result["previous_bar_digest"])
    else:
        issues.append("MISSING_PREVIOUS_CLOSE")
    # capture_daily never supplies sigma or a market forecast.
    controls = benchmark._controls(dict(previous_session=previous), src, {}, market, None, set(), batch["as_of"])
    _same(result, dict(version=benchmark._VERSION, symbol=code, target=batch["target"], as_of=batch["as_of"],
                       previous_session=previous, previous_close=result["previous_close"] if ready else None,
                       previous_bar_digest=result["previous_bar_digest"] if ready else None, session=session,
                       source=src, market=market, horizons=dict(open=controls, close=controls), issues=issues,
                       eligible=False, price_basis="raw", currency="USD", mode="diagnostic"))
    return None if ready else "MISSING_PREVIOUS_CLOSE"


def _outcome_result(batch, code, result, prior):
    frozen = prior["result"]
    src = result["source"]
    days = _source(src, code, batch)
    previous = frozen["previous_session"]
    issues = list(frozen["issues"])
    if batch["target"] not in days:
        issues.append("MISSING_TARGET_BAR")
    if previous not in days:
        issues.append("MISSING_OUTCOME_ANCHOR")
    mature = previous in days and batch["target"] in days
    price = result["previous_close"] if previous in days else None
    if previous in days:
        _require(_number(price) > 0)
        if frozen["previous_close"] is not None:
            _same(price, frozen["previous_close"])
    horizons = {}
    for key, controls in frozen["horizons"].items():
        actual = _number(result["horizons"][key]["actual_bps"]) if mature else None
        values = dict(actual_bps=actual)
        for name, control in controls.items():
            residual = actual if mature and name == "zero_return" else None
            values[name] = dict(control, residual_bps=residual, log_score=None,
                                absolute_error_bps=abs(residual) if residual is not None else None,
                                squared_error_bps2=residual**2 if residual is not None else None)
        horizons[key] = values
    _same(result, dict(version=benchmark._VERSION, symbol=code, target=batch["target"], as_of=batch["as_of"],
                       frozen_sha256=capture._pin(frozen), source=src, previous_session=previous,
                       previous_close=price, issues=issues, horizons=horizons, mature=mature,
                       eligible=False, price_basis="raw", currency="USD", mode="diagnostic"))
    return prior["reason"] if mature else issues[-1]


def _entries(batch, receipts, frozen=None):
    _require(set(batch["entries"]) == set(batch["codes"])
             and instant(batch["as_of"]) <= instant(batch["finished_at"]))
    proxy = []
    for code in batch["codes"]:
        entry = batch["entries"][code]
        result, reason = entry["result"], entry["reason"]
        if result is None:
            _require(re.fullmatch("[A-Z_0-9]{1,60}", reason))
        elif frozen is None:
            reason = _freeze_result(batch, code, result)
            proxy.append(result["market"])
        else:
            reason = _outcome_result(batch, code, result, frozen["entries"][code])
        if result is not None:
            for src in (result["source"], result.get("market")):
                if src is not None:
                    _same(receipts.setdefault(src["receipt_id"], src), src)
        _same(entry, capture._entry(batch, code, reason, result))
    _require(not proxy or all(p == proxy[0] for p in proxy))


def _freeze(row, existing, scopes, receipts):
    data = row["data"]
    _require(set(data) == {"scope", "frozen", "frozen_sha256", "changed_keys", "plan_pin", "screening", "day_credit"})
    batch, scope, screen = data["frozen"], _sha(data["scope"]), data["screening"]
    _sha(data["plan_pin"])
    plan = capture._plan(batch["codes"], batch["exchange"], batch["target"], batch["market"],
                         batch["calendar_available_at"], batch["as_of"])
    issue = batch["market_issue"]
    # list_version is external. The visible members of a scope must still agree.
    visible = (scope, canonical([batch[k] for k in ("codes", "exchange", "market", "version")]))
    _require(batch["codes"] == sorted(batch["codes"]) and data["frozen_sha256"] == capture._pin(batch)
             and scopes.setdefault(batch["target"], visible) == visible
             and (issue == "NO_PROXY_SELECTED" if batch["market"] is None else
                  issue is None or re.fullmatch("[A-Z_0-9]{1,60}", issue)))
    _same(batch, dict(plan, entries=batch["entries"], market_issue=issue, finished_at=batch["finished_at"]))
    _require(set(screen) == {"directory", "issues", "source_sealed_at", "status"}
             and _sha(screen["directory"]) and screen["status"] in ("screened", "unknown")
             and type(screen["issues"]) is list and all(type(x) is str and x for x in screen["issues"])
             and instant(screen["source_sealed_at"]) <= instant(batch["as_of"]))
    _entries(batch, receipts)
    changed = []
    for code in batch["codes"]:
        item = batch["entries"][code]
        key = item["day_key"]
        old = existing.get(key)
        if old is None or (item["status"] == "ok" and old["status"] != "ok"):
            changed.append(key)
            existing[key] = item
        elif item["status"] == old["status"] == "ok":
            for field in ("previous_bar_digest", "previous_close"):
                _same(old["result"][field], item["result"][field])
    anchored = any(e["status"] == "ok" for e in batch["entries"].values())
    _require(changed and changed == data["changed_keys"] and anchored == (row["kind"] == "daily_anchor"))
    return capture._pin([scope, changed])


def _settle(row, sources, settled, receipts):
    data = row["data"]
    _require(set(data) == {"freeze_ref", "outcome", "mature_keys", "day_credit"})
    prior = sources[data["freeze_ref"]]
    frozen, batch = prior["data"]["frozen"], data["outcome"]
    pin = prior["data"]["frozen_sha256"]
    _require(instant(prior["recorded_at"]) < instant(frozen["open_at"]) <= instant(batch["as_of"]))
    _same(batch, dict(frozen, phase="reconcile", as_of=batch["as_of"], finished_at=batch["finished_at"],
                      entries=batch["entries"], frozen_sha256=pin))
    _entries(batch, receipts, frozen)
    changed = [batch["entries"][code] for code in frozen["codes"]
               if frozen["entries"][code]["day_key"] in prior["data"]["changed_keys"]]
    mature = {e["day_key"] for e in changed if e["status"] == "ok" and e["result"]["mature"]}
    new = sorted(mature - settled)
    _require((new or not mature) and data["mature_keys"] == new and bool(new) == (row["kind"] == "daily_outcome"))
    settled.update(new)
    return capture._pin([pin, new, [e["reason"] for e in changed]])


def _latest(rows):
    # Log containment only. No source authentication, new seal, release or day credit.
    last, existing, scopes = {}, {}, {}
    sources, settled, receipts = {}, set(), {}
    for row in rows:
        kind, data = row["kind"], row["data"]
        _require(kind in _ALLOWED and _count(data.get("day_credit", 0)) == 0)
        if kind in _DAILY:
            try:
                if kind in ("daily_plan", "daily_anchor"):
                    identity = _freeze(row, existing, scopes, receipts)
                    sources[capture._pin(row)] = row
                else:
                    identity = _settle(row, sources, settled, receipts)
                _require(row["key"] == capture._pin([kind, identity]))
                forward_session.verify_observation_window(row)
            except (KeyError, IndexError, TypeError, AttributeError, ArithmeticError) as exc:
                raise ValueError("CONTROL_LOG") from exc
            continue
        if kind == "checkpoint":
            _require(data["status"] == "NO_PREDICTION")
        elif kind == "backup_audit":
            _require(data["status"] == "INDEPENDENT_COPY_UNVERIFIED")
        elif kind == "minute_gap":
            _require(data["status"] == "NO_APPROVED_MINUTE_SOURCE"
                     and data["ofi_mode"] == "MISSING" and data.get("released", False) is False)
            if "as_of" in data:
                _require(instant(data["as_of"]) <= instant(row["recorded_at"]))
        elif kind in ("registration", "close_receipt"):
            forward_session.verify_observation_window(row)
        last[kind] = row
    _require({"registration", "source_run", "news_run", "minute_gap", "safety"} <= last.keys())
    return last


def _draft(row):
    """Recompute the original empty report without changing the registered first day."""
    data = row["data"]
    report, plans = data["report"], data["plans"]
    start = report["first_day"]
    earlier = report["as_of"]
    _require(instant(earlier) <= instant(row["recorded_at"])
             and data["registration_digest"] == live_streak.registry_pin(plans))
    args = dict(plans=plans, records={}, first_day=start,
                calendar_available_at=data["calendar_available_at"])
    original = live_streak.summarize(**args, through=report["through"], as_of=earlier)
    _require(canonical(original) == canonical(report))
    masks = {frozenset(p["instrument_ids"]) for p in plans.values()}
    _require(len(masks) == 1)
    return args, masks.pop()


def _scope(row, now):
    args, symbols = _draft(row)
    start = args["first_day"]
    today = instant(now).astimezone(ET).date().isoformat()
    target = date.fromisoformat(start)
    session, = calendar_rows(target, target, available_at=args["calendar_available_at"])
    _require(instant(now) < instant(session["open_at"]))
    current = live_streak.summarize(**args, through=today, as_of=now)
    _require(current["status"] == ("NOT_STARTED" if today < start else "OPEN_SESSION")
             and current["closed"] == [] and current["registry_verified"] is False
             and current["system"]["status"] == "UNVERIFIED_REGISTRY"
             and current["system"]["missing_targets"] == []
             and current["system"]["total"] == current["system"]["current"] == 0)
    return start, symbols, session["open_at"]


def _history(row, history_root, prices_root, symbols):
    data = row["data"]
    result = history_panel.audit_history_panel(history_root, prices_root, **data["params"])
    _require(canonical(data["results"]) == canonical(result)
             and result["eligible"] is False and result["adjusted"] is False
             and result["point_in_time"] is False and result["sectors"].keys() == symbols
             and instant(result["as_of"]) <= instant(row["recorded_at"]))
    rows = result["symbols"].values()
    # A missing file cannot silently reduce the denominator on the dashboard.
    sizes = [r["history"]["count"] for r in rows]
    return dict(symbols=len(sizes), min_days=min(sizes), max_days=max(sizes),
                matched=sum(r["matched"] for r in rows),
                total=sum(r["daily"]["count"] for r in rows))


def _manifest(root, groups):
    root = private_dir(Path(root))
    files = {}
    for group in groups.values():
        for key, pin in group.items():
            path = Path(key)
            _require(key and key not in files and not path.is_absolute() and str(path) == key
                     and ".." not in path.parts and key != "." and "\\" not in key
                     and type(pin) is str and re.fullmatch("[0-9a-f]{64}", pin))
            # lstat every prefix, including nested folders. Do not follow aliases,
            # even if a link happens to point at another registered input.
            folder = root
            for part in path.parts[:-1]:
                folder /= part
                _require(stat.S_ISDIR(folder.lstat().st_mode))
            file = folder / path.name
            _require(stat.S_ISREG(file.lstat().st_mode))
            files[key] = private_read(file, pin)
    return files


def _route(merged, channel, counts, attempts):
    summary = merged["summary"][channel]
    failed = summary["failures"]
    _require(failed <= attempts)
    bodies = [r["item"] for r in merged["routes"][channel]["records"] if r["observation"] == "body"]
    full = sum(item["coverage"] == "complete" for item in bodies)
    return dict(planned=len(counts), covered=sum(n > 0 for n in counts),
                attempts=attempts, failed=failed, full=full, partial=len(bodies) - full,
                leads=summary["leads"], admitted=merged["admitted"])


def _verified_coverage(assessed):
    """Use request-level denominators and current revisions only."""
    def summary(data):
        names = ("planned", "covered", "attempts", "failed", "full", "partial", "leads")
        return dict({k: data[k] for k in names}, admitted=0)
    a, w = assessed["apple"], assessed["web"]
    def ms(value):
        return None if value is None else round(value * 1000)
    span = dict(apple_ms=ms(a["elapsed_seconds"]), web_ms=ms(w["elapsed_seconds"]),
                wall_ms=ms(assessed["wall_seconds"]), overlap_ms=ms(assessed["overlap_seconds"]),
                active_ms=ms(assessed["overlap_active_seconds"]),
                inquiries=w["search"]["attempts"], empty=w["search"]["failed"],
                opens=w["open"]["attempts"], blocked=w["open"]["failed"],
                conflicts=a["timing_conflicts"], bodies=a["body_publishers"])
    return summary(a), summary(w), span


def _news(row, root, apple_key, web_key, merged_key, trace_key=None):
    files = _manifest(root, row["data"]["routes"])
    _require(len({apple_key, web_key, merged_key}) == 3)
    apple, web, merged = (decode(files[k]) for k in (apple_key, web_key, merged_key))
    _require(instant(merged["cutoff"]) <= instant(row["recorded_at"]))
    raw = {digest(v): v for v in files.values()}
    channels = news_routes.APPLE, news_routes.WEB
    routes = [merged["routes"][key] for key in channels]
    replay = news_routes.merge_routes(*(raw[r["sha256"]] for r in routes), cutoff=merged["cutoff"],
                                      failures=[f for route in routes for f in route["failures"]])
    _require(canonical(replay) == canonical(merged) and replay["admitted"] == 0
             and canonical(row["data"]["access"]) == canonical(replay["summary"]))
    if trace_key is not None:
        _require(trace_key not in (apple_key, web_key, merged_key))
        metrics = assess_run(replay, apple=apple, web=web, trace=files[trace_key], at=merged["cutoff"])
        _require(_count(row["data"]["web_attempts"]) == metrics["web"]["attempts"])
        return _verified_coverage(metrics)
    _require(type(apple["first_view"]) is list and len(apple["first_view"]) == 7)
    views = [_count(r["story_cards"]) for r in apple["first_view"]]
    groups = [source["requests"] for source in web.values()]
    _require(all(type(requests) is list for requests in groups))
    hits = [sum(_count(r["url_count"]) for r in requests) for requests in groups]
    return (_route(replay, channels[0], views, _count(apple["body_attempts"])),
            _route(replay, channels[1], hits, sum(map(len, groups))), None)


def _safety(row, symbols, book, seals, confirmation):
    _require(type(confirmation["seal_pin"]) is str
             and confirmation["before"] is None and confirmation["in_time"] is True
             and _count(confirmation["anchor"]["count"]) == row["seq"])
    sealed = forward_session.verified_seal(private_dir(Path(seals)), confirmation=confirmation, book=book)
    _require(canonical(sealed) == canonical(row))
    return _slot_counts(row, symbols)


def _slot_counts(row, symbols):
    data = row["data"]
    at, journal = data["as_of"], data["journal"]
    end = instant(at)
    day = end.astimezone(ET).date()
    _require(end <= instant(row["recorded_at"]) and journal["session"] == day.isoformat()
             and journal["unexpected"] == [] and journal["backup_verified"] is False
             and _count(journal["effective_sessions"]) == 0)
    session, = calendar_rows(day, day, available_at=at)
    grid = slot_schedule(session, slot_minutes=2, as_of=at)
    pairs = {(s, instant(t).isoformat()) for t in grid if instant(t) <= end for s in symbols}
    missing, withheld = journal["missing"], journal["withheld"]
    _require(pairs and type(missing) is list and type(withheld) is list
             and _count(journal["expected_count"]) == len(pairs) == len(missing) + len(withheld)
             and all(type(pair) is list and len(pair) == 2 for pair in missing + withheld)
             and {tuple(pair) for pair in missing + withheld} == pairs)
    counts = dict(expected=len(pairs), missing=len(missing), withheld=len(withheld),
                  observed=len(withheld))
    _require(canonical(data["counts"]) == canonical(counts))
    return dict(counts, as_of=at, observed=0, anomalous=0)


def project(book, *, anchor, history_root, prices_root, news_root, apple_key, web_key, merged_key,
            seals, confirmation, trace_key=None):
    """Read a draft under an external book anchor and the latest independent safety seal."""
    stage = "BOOK"
    try:
        book = Path(book)
        rows = live_book.read(book, anchor=anchor)
        last = _latest(rows)
        stage = "DRAFT"
        started = timestamp()
        start, symbols, opening = _scope(last["registration"], started)
        stage = "HISTORY"
        history = _history(last["source_run"], history_root, prices_root, symbols)
        stage = "NEWS"
        apple, web, timing = _news(last["news_run"], news_root, apple_key, web_key, merged_key,
                                   trace_key)
        stage = "SAFETY"
        slots = _safety(last["safety"], symbols, book, seals, confirmation)
        stage = "CUTOFF"
        live_book.read(book, anchor=anchor)
        now = timestamp()
        _require(instant(rows[-1]["recorded_at"]) <= instant(started) <= instant(now) < instant(opening)
                 and instant(confirmation["synced_at"]) <= instant(now))
        if instant(started).astimezone(ET).date() != instant(now).astimezone(ET).date():
            _scope(last["registration"], now)
        report = dict(as_of=now, target_day=start, collection_days=0, baseline_days=0,
                      paired_days=0, common_days=0, streak=0, slots=slots, history=history,
                      apple=apple, web=web, gates=dict(minutes=False, ofi=False, prior=False,
                                                      model=False, backup=None))
        if timing is not None:
            report["timing"] = timing
        return report
    except (ValueError, TypeError, KeyError, IndexError, OSError, AttributeError, ArithmeticError,
            RuntimeError):
        raise ValueError("FORWARD_PROJECTION_" + stage) from None
