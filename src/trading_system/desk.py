"""One real Mac shadow sweep. No input time override, service, orders or backdating."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from .closed_session import make_observation, market_rows
from .core import ET, SafeParser, canonical, check, digest, instant, validate
from .desk_audit import audit, exclusive
from .desk_inputs import code_version, load_plan
from .health import Signal, stopped
from .hierarchical import fit_daily
from .market_feed import load_latest
from .refresh_sources import selected_daily
from .shadow_exchange import Exchange, private_dir, store_new, timestamp
from .slots import slot_schedule
from .trading_clock import calendar_rows

_MODEL = ("effective_sessions", "weight", "mean_bps", "sigma_bps", "beta_market",
          "beta_sector", "status", "reason", "warnings")
_OHLCV = ("open", "high", "low", "close", "volume")
_STOPS = ("NO_FREE_MINUTE_SOURCE", "NO_REVIEWED_PRIOR", "NO_VALIDATED_SLOT_MODEL")


def _copy(row, fields):
    return {key: row.get(key) for key in fields}


def _calendars(bus, stamp):
    day = instant(stamp).astimezone(ET).date()
    rows = calendar_rows(day - timedelta(days=170), day, available_at=stamp)
    calendars = {}
    for role in ("data", "agent3", "part1", "part2"):
        result = []
        for row in (rows[-1:] if role == "part2" else rows):
            mid = bus.send("calendar", role, "markets.session", row,
                           as_of=stamp, key=row["session_date"])
            result.append(bus.receive(mid, role, "markets.session"))
        calendars[role] = result
    return calendars


def _prices(bus, data, calendars, stamp):
    """No source fallback across instruments, intervals or adjustment bases."""
    companies, prices = data["groups"], data["prices"]
    refs, errors = {}, {}
    for symbol in (*companies, *data["funds"]):
        receipt = selected_daily(symbol, prices, stamp, data.get("refresh"))
        check(load_latest(symbol, "1m", prices, as_of=stamp)["error"]
              == "NO_FREE_MINUTE_SOURCE", "UPDATE_MINUTE_ROUTE")
        if receipt["status"] != "ok":
            errors[symbol] = receipt["error"]
            continue
        try:
            rows = market_rows(receipt, calendars["data"], as_of=stamp,
                               kind="equity" if symbol in companies else "etf")
        except ValueError:
            errors[symbol] = "INVALID_DAILY_BATCH"
            continue
        for role in (("part1", "agent3") if symbol in companies else ("part1",)):
            refs[role, symbol] = [
                bus.send("data", role, "markets.bar", bar, key=symbol + "/" + bar["session_date"],
                         as_of=stamp, status="DEGRADED", reasons=("RAW_CLOSE",),
                         inputs=(bar["source_ref"],), missing=bar["missing_fields"]) for bar in rows]
    return refs, errors


def _article_links(bus, data, stamp):
    links = {symbol: [] for symbol in data["groups"]}
    for article, symbols, entry in data["articles"]:
        ref = bus.send("skill1", "agent3", "news.article", article, as_of=stamp,
                       key=article["article_id"], inputs=(entry["sha256"],),
                       status="REVIEW_REQUIRED", missing=article["missing_fields"],
                       reasons=("NEWS_NOT_SCORED",))
        for symbol in symbols:
            links[symbol].append(ref)
    return links


def _observations(bus, data, calendars, refs, stamp):
    links = _article_links(bus, data, stamp)
    result = {}
    for symbol, group in data["groups"].items():
        bars = refs.get(("agent3", symbol), [])
        rows = [bus.receive(mid, "agent3", "markets.bar") for mid in bars]
        news, articles = [], []
        for ref in links[symbol]:
            r = bus.receive(ref, "agent3", "news.article")
            articles.append(dict(article_ref=ref, credibility=r["credibility"],
                                 available_at=r["available_at"]))
            news.append(dict(title=r["translated_title"] or r["title"], url=r["source_url"],
                             source=r["channel"], observed_at=r["first_seen_at"]))
        payload = make_observation(symbol, group, data["plan"]["list_version"], rows,
                                   sessions=calendars["agent3"], as_of=stamp, links=articles)
        mid = bus.send("agent3", "review", "news.observation", payload, as_of=stamp,
                       key=symbol, reasons=("OBSERVATION_ONLY",), status="DEGRADED",
                       dependencies=(*bars, *links[symbol]), missing=payload["missing_fields"])
        note = bus.notice(dict(symbol=symbol, kind="daily", news=news,
                               observed_at=rows[-1]["received_at"] if rows else None,
                               daily=[dict(date=r["session_date"], **_copy(r, _OHLCV)) for r in rows],
                               refs=bars))
        result[symbol] = (mid, note)
    return result


def _models(bus, data, calendars, refs, stamp):
    plan, groups = data["plan"], data["groups"]
    completed = {s["session_date"]: s["close_at"] for s in calendars["part1"]
                 if s["close_at"] and instant(s["close_at"]) <= instant(stamp)}
    closes, sources = {}, {}
    for (role, symbol), messages in refs.items():
        if role == "part1":
            rows = [bus.receive(mid, role, "markets.bar") for mid in messages]
            closes[symbol] = {r["session_date"]: r["close"] for r in rows}
            sources[symbol] = messages[-22:]
    result = {}
    for symbol, group in groups.items():
        peers = [s for s, g in groups.items() if g == group and s != symbol]
        sector = plan["sector"][group]
        fit = fit_daily(closes, instrument_id=symbol, peers=peers, market=plan["market"],
                        sector=sector, as_of=stamp, dates=list(completed),
                        close_times=completed, adjusted=False)
        inputs = (symbol, *peers, plan["market"], sector)
        result[symbol] = bus.notice(dict(symbol=symbol, kind="diagnostic", fit=fit,
                                         refs={s: sources.get(s, []) for s in inputs}))
    return result


def _scores(bus, data, stamp):
    result = {}
    for row in data["scores"]:
        mid = bus.send("agent2", "review", "news.score", row, as_of=stamp,
                       key=row["instrument_id"], status="DEGRADED", reasons=("PROVISIONAL",),
                       inputs=(row["company_snapshot_ref"], data["plan"]["evidence"][1]),
                       missing=row["missing_fields"])
        read = bus.receive(mid, "review", "news.score")
        result[read["instrument_id"]] = mid
    return result

def _quality(bus, data, day, count, errors):
    gap = list(_STOPS)
    if errors:
        gap.append("DAILY_GAP")
    now = timestamp()
    fault = dict(incident_id="fault-" + bus.run_id, scope="all",
                 affected_refs=["minute", "prior", "training"], reason_codes=gap,
                 detected_at=now, notified_at=None, last_valid_at=None, state="gap",
                 was_tripped=False, latency_ms=None, recovery_ref=None, mu_approval_ref=None)
    mid = bus.send("monitor", "coordinator", "communicate.fault", fault, as_of=now,
                   key=day, reasons=gap, status="BLOCKED")
    codes = bus.receive(mid, "coordinator", "communicate.fault")["reason_codes"]
    coverage = [
        dict(source_id="market-daily", channel="1d", count=count,
             state="partial" if count else "unavailable", gap="RAW_CLOSE"),
        dict(source_id="market-minute", channel="1m", count=0,
             state="unavailable", gap=codes[0]),
        dict(source_id="news", channel="skill1", count=len(data["articles"]),
             state="partial" if data["articles"] else "unavailable", gap="NEWS_NOT_SCORED")]
    screen = data["screen"]
    coverage.append(dict(source_id="listing-halts", channel="nasdaqtrader",
                         count=len(screen["rows"]), state="partial" if screen["rows"] else "unavailable",
                         gap="STATUS_NOT_CERTIFIED"))
    missing = ["adjustment", "minute", "prior", "training", "depth", "iv", "cost",
               "verified_backup", "market_status"]
    quality = dict(report_id="quality-" + bus.run_id, session_date=day, missing_fields=missing,
                   source_coverage=coverage, deduplicated=0, merged=0, backfilled=0, revisions=0,
                   age_slots=None, latency_report_ref=None, usage_ref=None, mature_event_days=0,
                   h_state="NO_LABELS", g_state="UNVALIDATED", shadow_days=0,
                   rv_mode="UNAVAILABLE", iv_status="OFF", ofi_mode="UNAVAILABLE",
                   alerts=codes)
    return {role: bus.send("coordinator", role, "communicate.quality", quality,
                           as_of=timestamp(), key=day, dependencies=(mid,), reasons=codes,
                           status="DEGRADED", missing=missing) for role in ("part2", "review")}


def _live_grid(session, minutes, now):
    """Compare elapsed slots only. A missed slot is never assigned a newer receipt."""
    t = instant(now)
    grid = [s for s in slot_schedule(session, slot_minutes=minutes, as_of=now) if instant(s) <= t]
    current = grid[-1] if grid and t - instant(grid[-1]) < timedelta(minutes=minutes) else None
    return grid, current


def _stop_codes(alerts, lag):
    codes = list(alerts)
    if lag > timedelta(seconds=10):
        codes.append("OBSERVED_AFTER_TIMEOUT" if lag > timedelta(seconds=20)
                     else "OBSERVED_AFTER_SLA")
    return codes


class ReviewedSlot:
    """Calculate after the independent receipt, issue only at the scheduler tick."""

    def __init__(self, signal, reviewed, inputs, guard):
        check(reviewed._review is not None and inputs.get("delivery")
              and signal.slot_minutes == 2, "UNREVIEWED_SLOT")
        self.signal = signal
        self.model = reviewed.model_digest
        self.prior = reviewed.prior_id
        self.feature = inputs["features"]["feature_snapshot_id"]
        self.receipt = inputs["receipt"]
        self.as_of = inputs["at"]
        self.stop, self.values = reviewed._compute(signal, guard=guard, **inputs)
        self.used = False


def dispatch_slot(signal, *, clock, reasons=(), prepared=None, cost_proof=None):
    """Observe without authorization or consume a single checked slot."""
    if prepared is None:
        check(bool(reasons), "UNREVIEWED_SLOT")
        return stopped(signal, clock(), *reasons, scope="ALL")
    check(not reasons and type(prepared) is ReviewedSlot and prepared.signal == signal
          and not prepared.used, "UNREVIEWED_SLOT")
    prepared.used = True
    issued = clock()
    if prepared.stop:
        return dict(prepared.stop, observed_at=issued)
    lag = instant(issued) - instant(signal.slot_end)
    check(instant(prepared.as_of) <= instant(issued), "UNRECEIVED_SLOT")
    if lag > timedelta(seconds=10):
        return stopped(signal, issued, "LATE_COMPUTE")
    identity = [prepared.model, vars(signal), prepared.receipt, issued]
    result = dict(vars(signal), **prepared.values, kind="PREDICTION", forecast_id=digest(canonical(identity)),
                  prior_card_id=prepared.prior, feature_snapshot_id=prepared.feature,
                  issued_at=issued, latency_ms=lag.total_seconds() * 1000)
    if result["cost"]["outcome"] != "UNKNOWN":
        from .costs import cost_display

        receipt = cost_proof or {}
        if not (receipt and receipt["instrument_id"] == signal.instrument_id
                and receipt["verified_ref"] == result["cost"]["cost_ref"]
                and receipt["round_trip_bps"] == result["cost"]["round_trip_cost_bps"]
                and instant(receipt["available_at"]) <= instant(receipt["cutoff"])
                <= instant(prepared.as_of) <= instant(issued) < instant(receipt["valid_until"])):
            result["cost"] = cost_display(result["r_hat_bps"], None, None)
    validate("predictions.forecast", result)
    return result


def _withhold(bus, journal, data, session, quality):
    day, minutes = session["session_date"], data["params"]["slot_minutes"]
    report = bus.receive(quality, "part2", "communicate.quality")
    now = timestamp()
    check(day == report["session_date"] == instant(now).astimezone(ET).date().isoformat(),
          "RUN_DAY_CHANGED")
    grid, current = _live_grid(session, minutes, now)
    expected = [(symbol, slot) for symbol in data["groups"] for slot in grid]
    messages, prior = {}, []
    if current:
        audit_result = journal.reconcile(day, expected)
        pending = set(audit_result["missing"])
        for symbol in data["groups"]:
            pair = (symbol, instant(current).isoformat())
            if pair not in pending:
                check(pair in audit_result["withheld"], "PRIOR_SIGNAL_FOUND")
                prior.append(symbol)
                continue
            signal = Signal(symbol, day, minutes, current, quality)
            lag = instant(now) - instant(current)
            codes = _stop_codes(report["alerts"], lag)
            packet = dispatch_slot(signal, clock=lambda: now, reasons=codes)
            messages[symbol] = bus.send(
                "part2", "review", "predictions.forecast", packet, as_of=now,
                key=symbol + "/" + current, reasons=packet["reason_codes"],
                quality=quality, status="NO_PREDICTION", dependencies=(quality,))
    return messages, expected, prior


def company_issues(symbol, target, errors, prior, forecast, screen, fit, daily):
    issues = ["日线未复权，隔夜和收盘收益只作原价观察。", "新闻覆盖不全，留空不代表无事件。"]
    if target:
        if symbol in errors:
            issues.insert(0, target + " 日线本轮未通过，保留空白。")
        else:
            issues.insert(0, "本轮已核至 " + target + " 收盘。")
    if forecast and any(code.startswith("OBSERVED_AFTER_") for code in forecast["reason_codes"]):
        issues.append("本次观察时间已过十秒时限，仅登记缺口。")
    if symbol in prior:
        issues.insert(0, "本格已在先前批次记录停报，本轮未重复写入。")
    row = next((r for r in screen["rows"] if r["symbol"] == symbol), None) if screen else None
    if row and row["status"] == "observed":
        issues.append("目录与停复牌核查于美东 " + screen["generated_at"]["halts"][:19].replace("T", " ")
                      + " 未见冲突，仅代表当次快照。")
    elif row:
        issues.append("证券状态存在疑点，保留研究记录并暂停预测。")
    elif screen is not None:
        issues.append("证券目录或停复牌回执过期或缺失，当前状态未知。")
    if symbol in errors:
        issues.append("日线缺失或回执校验失败，本次不计算。")
    elif fit["mean_bps"] is None:
        issues.append("共同样本不足或估计不稳定，日线模型留空。")
    if "SINGLE_PEER" in fit["warnings"]:
        issues.append("同类仅一家公司可供比较，估计只供研究。")
    if daily["news"]:
        issues.append("新闻尚待核实，未给方向，也未进入预测。")
    return issues


def run_notices(target, errors):
    notices = ["本次为本机影子检查，展示封存时的研究结果，未接入连续报价。",
               "缺少已验证的分钟行情、先验卡和盘中模型，暂停六分钟预测。",
               "仅有本机日志，独立加密副本尚未核实。该日不计入有效日。"]
    if target:
        notices.append("手动核验至 " + target
                       + " 收盘，新闻和评分的封存截止未更新。")
    if errors:
        notices.append("存在日线缺口，涉及公司或参照指数。")
    return notices


def _review(bus, data, scores, observations, models, quality, messages, errors, prior):
    binding, notices = [], []
    qid = quality["review"]
    report = bus.receive(qid, "review", "communicate.quality")
    for symbol in data["groups"]:
        obs, daily = observations[symbol]
        binding.extend((scores[symbol], obs))
        notices.extend((daily, models[symbol]))
        if symbol in messages:
            binding.append(messages[symbol])
    notices.append(bus.notice(dict(kind="directory", symbol=None, result=data["screen"])))
    publish = timestamp()
    view = dict(page="page_2", published_at=publish, bindings=binding,
                quality_ref=qid, list_version=data["plan"]["list_version"],
                weight_preview_ref=None, mode="degraded", forecast_ref=None, notice_refs=notices)
    vid = bus.send("review", "local_desk", "communicate.view", view, as_of=publish, key="desk",
                   reasons=report["alerts"], status="DEGRADED", quality=qid,
                   dependencies=(*binding, qid))
    notes = {(n["symbol"], n["kind"]): n for n in bus.projection(vid)}
    screen = notes[None, "directory"]["result"]
    target = data["refresh"]["target_session"] if data.get("refresh") else None
    companies = {}
    for symbol in data["groups"]:
        daily = notes[symbol, "daily"]
        fit = notes[symbol, "diagnostic"]["fit"]
        record = bus.receive(observations[symbol][0], "review", "news.observation")
        forecast = None
        if symbol in messages:
            packet = bus.receive(messages[symbol], "review", "predictions.forecast")
            forecast = _copy(packet, ("kind", "slot_end", "reason_codes"))
        issues = company_issues(symbol, target, errors, prior, forecast, screen, fit, daily)
        companies[symbol] = dict(
            daily=daily["daily"], adjusted=False, observed_at=daily["observed_at"],
            observations=record["observations"], news=daily["news"], issues=issues,
            model=_copy(fit, _MODEL) if daily["daily"] else None, forecast=forecast)
    notices = run_notices(target, errors)
    return dict(run_id=bus.run_id, as_of=publish, mode="shadow", version=data["params"]["version"],
                effective_sessions=report["shadow_days"], required_sessions=data["params"]["shadow_minimum"],
                source="Market History", notices=notices, companies=companies)


@contextmanager
def foreground_slots(path: Path, pin: str):
    """One explicit foreground session. No timer, backfill, feed refresh or new clock.

    Each call consumes one current closed slot. Call reconcile_slots with the usual
    book evidence as needed. Exit the context before an independent audit or close.
    """
    import os
    from threading import current_thread
    from .core import _desk_validation
    from .shadow_journal import audit_window

    started = timestamp()
    inputs = load_plan(path, pin, started)
    day = instant(started).astimezone(ET).date()
    session, = calendar_rows(day, day, available_at=started)
    minutes = inputs["params"]["slot_minutes"]
    grid = slot_schedule(session, slot_minutes=minutes, as_of=started)
    check(grid and instant(started) < instant(grid[-1])+timedelta(minutes=minutes),
          "WINDOW_SESSION")
    code = code_version()
    owner = os.getpid(), current_thread()
    previous = None
    ready = True

    def observe_once():
        nonlocal previous
        stamp = timestamp()
        check(instant(started) <= instant(stamp) and code_version() == code, "WINDOW_CHANGED")
        _, current = _live_grid(session, minutes, stamp)
        check(current is not None and (previous is None or instant(previous) < instant(current)),
              "WINDOW_SLOT")
        # sweep reloads the pinned plan and all input validity at the actual observation.
        with _desk_validation():
            folder, receipt = sweep(path, pin)
        counts = receipt["journal"]
        check(receipt["versions"]["data"] == pin and receipt["versions"]["code"] == code
              and code_version() == code and folder.parent == inputs["output"]
              and instant(stamp) <= instant(receipt["started"]) <= instant(receipt["sealed"])
              < instant(current)+timedelta(minutes=minutes)
              and receipt["session"] == session["session_date"]
              and counts.get("expected_count") == len(inputs["groups"])*(grid.index(current)+1)
              and not counts["unexpected"] and counts["effective_sessions"] == 0, "WINDOW_SWEEP")
        previous = current
        return folder, receipt

    def observe():
        nonlocal ready
        check(ready and owner == (os.getpid(), current_thread()), "WINDOW_CLOSED")
        ready = False
        try:
            result = observe_once()
        except BaseException:
            invalidate()
            raise
        ready = True
        return result

    with audit_window(inputs["output"] / "journal", pin, code, active=lambda: not ready) as invalidate:
        try:
            yield observe
        finally:
            ready = False


def sweep(path: Path, pin: str):
    stamp = timestamp()
    data = load_plan(path, pin, stamp)
    output = data["output"]
    private_dir(output, create=not output.exists())
    with exclusive(output) as journal:
        return _execute(data, journal, pin, stamp, output)


def _execute(data, journal, pin, stamp, output):
    params = data["params"]
    versions = dict(data=pin, code=code_version(), prompt=None, model="close-to-close",
                    factor=None, parameter=params["version"], rules="desk-refresh-v3" if data.get("refresh") else "desk-shadow-v3")
    bus = Exchange(run_id="run-" + uuid4().hex, calendar_version=params["calendar_version"],
                   versions=versions, journal=journal)
    calendars = _calendars(bus, stamp)
    session = calendars["part2"][0]
    check(session["calendar_version"] == params["calendar_version"], "CALENDAR_VERSION")
    scores = _scores(bus, data, stamp)
    refs, errors = _prices(bus, data, calendars, stamp)
    observations = _observations(bus, data, calendars, refs, stamp)
    models = _models(bus, data, calendars, refs, stamp)
    count = sum(len(v) for (role, _), v in refs.items() if role == "part1")
    day = session["session_date"]
    quality = _quality(bus, data, day, count, errors)
    messages, expected, prior = _withhold(bus, journal, data, session, quality["part2"])
    run = _review(bus, data, scores, observations, models, quality, messages, errors, prior)
    check(instant(timestamp()) < instant(data["review"]["valid_until"]), "STALE_RESEARCH")
    destination = private_dir(output / bus.run_id, create=True)
    archive = store_new(destination / "messages.json", bus.export())
    review = store_new(destination / "review.json", canonical(dict(data["review"], runtime=run)))
    audit = journal.reconcile(day, expected) if expected else journal.verify()
    receipt = dict(run_id=bus.run_id, started=stamp, sealed=timestamp(), versions=versions,
                   archive=archive, projection=review, records=count, failures=errors,
                   withheld_now=len(messages), previously_withheld=len(prior), session=day, journal=audit)
    store_new(destination / "receipt.json", canonical(receipt))
    return destination, receipt


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="absolute private manifest or sealed run, SHA-256 on stdin")
    parser.add_argument("--verify", action="store_true", help="check a sealed run using its receipt digest")
    args = parser.parse_args()
    try:
        pin = sys.stdin.readline(67).strip()
        if args.verify:
            audit(args.plan, pin)
            print("VERIFIED", "SHADOW", "NO_SESSION_CREDIT")
            return 0
        _, receipt = sweep(args.plan, pin)
        print("SEALED", receipt["run_id"], "SHADOW", "NO_PREDICTION")
        return 0
    except (ValueError, KeyError, OSError, TypeError, IndexError, AttributeError, OverflowError,
            sqlite3.Error, ImportError, RuntimeError):
        print("DESK_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
