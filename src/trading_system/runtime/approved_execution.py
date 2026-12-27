"""Q31 post-issue research fills. No customer account or order interface."""
from __future__ import annotations

from collections import Counter

from .. import fills, slot_opening
from ..core import instant, check
from ..slots import HORIZON, MINUTE, slot_schedule
from . import approved_source as src, approved_settlement as outcome, restrictions, review_io
from .approved_shadow import SLOT, DAY
from .clock import et
from .inputs import names
from .net import ExecutionAudit
from .outcomes import bind
from . import flow_switch as switch

TRADE = "approved_execution"
SUMMARY = "approved_execution_review"


def _unpack(row, rec, original, session, seen, proof, spans):
    """An ad hoc verified_ref or a local signal's execution is not an approved fill."""
    f = rec["forecast"]
    cost = rec["cost_proof"]
    symbol = rec["symbol"]
    equity = rec["anchors"]["equity"]
    venue, source = row["controls"]["execution"]
    day = row["day"]
    check(
        original["instrument_id"] == original["symbol"] == symbol == row["symbol"]
        and original["slot"] == rec["slot"]
        and original["day"] == day
        and original["venue_scope"] == venue
        and original["source_ref"] == source
        and original["adjustment_version"] == equity["adjustment_version"]
        and original["adjustment"] == equity["price_basis"] == "adjusted"
        and original["currency"] == equity["currency"]
        and original["minute_ref"] == cost["minute_ref"] == equity["bar_hash"]
        and original["forecast_id"] == f["forecast_id"]
        and original["issued_at"] == f["issued_at"]
        and original["opening_pin"] == row["opening_pin"]
        and original["verified_ref"] == proof["review_ref"]
        and bind(original) == proof["payload"]
        and bind([original["costs"], original["samples"]]) == cost["digest"]
        and instant(original["available_at"]) <= instant(seen)
        and instant(original["available_at"]) <= instant(proof["verified_at"]),
        "SHADOW_EXECUTION_SCOPE",
    )
    tape = {
        k: original[k]
        for k in (
            "instrument_id",
            "source_ref",
            "adjustment_version",
            "corporate_action_as_of",
            "complete_through",
            "available_at",
            "interruptions",
            "points",
        )
    }
    tape.update(price_basis=original["adjustment"], session_date=day)
    times = [instant(x["at"]) for x in tape["points"]]
    check(
        all(type(x["adjusted_price"]) in (int, float) and x["adjusted_price"] > 0 for x in tape["points"])
        and all(a < b for a, b in zip(times, times[1:])),
        "SHADOW_EXECUTION_ORDER",
    )
    pair, reason = fills._first_pair(times, instant(rec["at"]), instant(session["close_at"]))
    check(pair, reason or "NO_EXECUTION")
    check(
        not restrictions.crosses(spans, instant(rec["end"]), times[pair[1]])
        and review_io.continuous_execution(
            original, instant(rec["at"]), instant(session["close_at"]), spans
        )
        and original["interruptions"] == [],
        "SHADOW_EXECUTION_INTERRUPTED",
    )
    result = fills.execution(
        f,
        session=session,
        tape=tape,
        costs=original["costs"],
        samples=original["samples"],
        time_bucket=str(rec["slot"]),
        p75_method="linear",
        as_of=proof["verified_at"],
        verified_digest=proof["execution_digest"],
    )
    check(
        result["status"] == "MEASURED" or result.get("reason") == "NO_DIRECTION",
        "SHADOW_EXECUTION_MISSING",
    )
    return result


def _records(feed, symbol, day, at):
    admitted = review_io.executions(feed, symbol, at, reviewed=True)
    ready = {}
    for t, item in feed.envelopes("execution", at):
        key = (item.get("day"), item.get("slot"))
        if key[0] == day and key in admitted and admitted[key] == item:
            ready.setdefault(key[1], (t, item))
    return ready


def _spans(e, row, at):
    return tuple(
        interval
        for symbol in names(row["settings"])[:3]
        for interval in restrictions.trade_spans(e.feed, symbol, row["day"], at, row["settings"]["peers"])
    )


def _on_file(b, key, at):
    doc = b.read(TRADE, key)
    if doc and instant(doc["at"]) <= instant(at):
        check(
            doc["version"] == bind({k: v for k, v in doc.items() if k != "version"}),
            "SHADOW_EXECUTION_CHANGED",
        )
        return doc


def active(e, day, when):
    close = e.dates[day].get("close_at")
    return bool(close and instant(close) <= when <= et(day, "23:59"))


def poll(e, current, changed=False):
    """Observe fills after the close, including a reviewer receipt delivered later.

    Never backdate verification to the payload time or wait for the midnight job.
    """
    from .clock import date_at

    day = date_at(current.isoformat())
    if not e.shadow or not active(e, day, current):
        return
    previous = e.shadow.last_execution_poll
    remaining = et(day, "23:59") - current
    interval = 1 if remaining.total_seconds() <= 30 else 30
    if not changed and previous and 0 <= (current - previous).total_seconds() < interval:
        return
    e.shadow.last_execution_poll = current
    row = e.b.read(DAY, day)
    if row and row["slot_ready"] and "execution" in row.get("controls", {}):
        return capture(e, row, current.isoformat())


def _witness(book, row, slot, original, at):
    _, verifier, pin, _ = src._profile(book.root.parent, row["day"], book.mode)
    check(pin == row["opening_pin"], "SHADOW_APPROVAL_CHANGED")
    return src.control_proof(
        row, verifier, book.mode, "execution", slot, original, original["verified_ref"], at
    )


def capture(e, row, at):
    """Capture independent settlement proofs by the review cutoff, before nightly use."""
    if not row or "execution" not in row.get("controls", {}):
        return {}
    day = row["day"]
    deadline = et(day, "23:59")
    if not active(e, day, instant(at)):
        return {}
    b = e.b
    sources = _records(e.feed, row["symbol"], day, at)
    gaps = {}
    if not sources:
        return gaps
    limits = _spans(e, row, at)
    for slot, (ready, original) in sources.items():
        ident = day + "/" + str(slot)
        doc = b.read(TRADE, ident)
        if doc:
            try:
                check(_witness(b, row, slot, original, at) == doc["proof"], "SHADOW_EXECUTION_CHANGED")
            except src.ERRORS as exc:
                gaps[str(slot)] = src.reason(exc)
            continue
        rec = b.read(SLOT, ident)
        if not rec or not rec.get("cost_proof") or slot_opening.warming(rec):
            continue
        try:
            check(outcome.checked(row, rec), "SHADOW_UNISSUED")
            switch.verify_record(b, ident, rec)
            src.check_review_flow(e.feed, rec, at)
            src.verify_cost(e.feed, row, rec, at)
            proof = _witness(b, row, slot, original, at)
            result = _unpack(row, rec, original, e.dates[day], ready, proof, limits)
            finish = e.clock().isoformat() if e.clock else at
            check(instant(at) <= instant(finish) <= deadline, "SHADOW_EXECUTION_LATE")
            item = dict(
                day=day,
                slot=slot,
                at=finish,
                record=bind(original),
                received_at=ready,
                symbol=row["symbol"],
                forecast=rec["forecast"]["forecast_id"],
                **switch.sample_fields(switch.selected(row, rec), rec),
                cost_ref=rec["cost_proof"]["digest"],
                verified_ref=original["verified_ref"],
                source=original["source_ref"],
                venue=original["venue_scope"],
                proof=proof,
                outcome=result,
                orders=False,
                production=False,
            )
            item["version"] = bind(item)

            def save():
                b.send(TRADE, ident, item)

            if b.job:
                b.advance(finish)
                save()
            else:
                b.once(TRADE + "/" + ident, finish, save)
        except src.ERRORS as exc:
            gaps[str(slot)] = src.reason(exc)
    return gaps


def summarize(e, row, at, revision, errors):
    """Freeze the single-position ledger separately from the six-minute price labels."""
    b = e.b
    if not row or "execution" not in row.get("controls", {}):
        return None
    day = row["day"]
    key = day + "/" + revision
    if b.read(SUMMARY, key):
        return None
    session = e.dates[day]
    close = instant(session["close_at"])
    check(close <= instant(at) <= et(day, "23:59"), "SHADOW_EXECUTION_CLOCK")
    ledger = ExecutionAudit(b, e.dates, at)
    admitted = {}
    symbol = row["symbol"]
    ledger.fills[symbol] = admitted
    sources = _records(e.feed, symbol, day, at)
    limits = _spans(e, row, at)
    reasons = Counter()
    excluded_tapes = {}
    slots = {}
    skipped = {}
    issues = 0
    for ident, rec, _ in b.rows(SLOT, at, after=et(day, "00:00").isoformat()):
        if rec["day"] != day or not rec.get("cost_proof") and rec["forecast"]["kind"] != "PREDICTION":
            continue
        i, f, proof = rec["slot"], rec["forecast"], rec.get("cost_proof")
        try:
            check(outcome.checked(row, rec), "SHADOW_UNISSUED")
            switch.verify_record(b, ident, rec)
            issues += 1
            src.check_review_flow(e.feed, rec, at)
            if slot_opening.warming(rec):
                if proof:
                    src.verify_cost(e.feed, row, rec, rec["input_cutoff"])
                skipped[str(i)] = slot_opening.DRIFT
                ledger.record(
                    dict(prediction=dict(mean_bps=f["r_hat_bps"], model_used=slot_opening.DRIFT))
                )
                continue
            if instant(rec["at"]) + HORIZON >= close:
                reasons["NO_EXIT_WINDOW"] += 1
                skipped[str(i)] = "NO_EXIT_WINDOW"
                continue
            overlap = ledger.until and instant(rec["at"]) <= ledger.until
            if overlap:
                skipped[str(i)] = "OVERLAP"
            if proof:
                try:
                    src.verify_cost(e.feed, row, rec, at)
                    doc = _on_file(b, ident, at)
                    if doc:
                        check(i in sources, "SHADOW_EXECUTION_CONFLICT")
                        ready, original = sources[i]
                        check(
                            _witness(b, row, i, original, at) == doc["proof"]
                            and doc["record"] == bind(original)
                            and doc["received_at"] == ready
                            and doc["forecast"] == f["forecast_id"]
                            and doc["cost_ref"] == proof["digest"]
                            and doc["outcome"]
                            == _unpack(row, rec, original, session, ready, doc["proof"], limits),
                            "SHADOW_EXECUTION_CHANGED",
                        )
                        admitted[day, i] = original
                        slots[str(i)] = doc["version"]
                    elif not overlap and f["cost"]["direction"] != "NONE":
                        reasons[errors.get(str(i), "NO_VERIFIED_EXECUTION")] += 1
                except src.ERRORS as exc:
                    # An occupied position cannot open again. Losing that
                    # counterfactual removes its tape only, never an actual fill.
                    if not overlap:
                        raise
                    excluded_tapes[str(i)] = src.reason(exc)
            cost = proof["round_trip_bps"] if proof else None
            data = dict(
                issued_at=rec["at"],
                mean_bps=f["r_hat_bps"],
                direction=f["cost"]["direction"],
                cost_bps=cost,
            )
            feature = dict(
                available_at=rec["at"],
                cost_bps=cost,
                scope=names(row["settings"])[:3],
                quality=dict(
                    cost_receipt=proof,
                    approved_execution=bind(admitted[day, i]) if (day, i) in admitted else None,
                ),
            )
            ledger.record(dict(day=day, symbol=symbol, slot=i, prediction=data, features=feature))
        except src.ERRORS as exc:
            cause = src.reason(exc)
            ledger.gaps[cause] += 1
            reasons[cause] += 1
    planned = len(slot_schedule(session, slot_minutes=2, as_of=at))
    if issues != planned:
        ledger.gaps["INCOMPLETE_DAY"] += abs(planned - issues)
    stats = ledger.result()
    result = dict(
        day=day,
        symbol=symbol,
        at=b.at,
        cutoff=at,
        revision=revision,
        job=b.job,
        excluded_tapes=excluded_tapes,
        opening=row["opening_pin"],
        model=row["model_digest"],
        **(dict(flow_policy=row["flow_pair"]["digest"]) if row.get("flow_pair") else {}),
        issues=issues,
        planned=planned,
        slots=slots,
        skipped=skipped,
        reasons=dict(reasons),
        orders=False,
        production=False,
        **stats,
    )
    result["version"] = bind(result)
    b.send(SUMMARY, key, result)
    return result


def attach_training(book, day, points, cutoff):
    """Carry only a previously admitted original. Local execution evidence cannot fill in."""
    if "execution" not in day.get("controls", {}):
        return
    from .inputs import Feed

    d = day["day"]
    summary = selection(book, d, cutoff, day, training=True)
    if not summary:
        return
    feed = Feed(book)
    raw = _records(feed, day["symbol"], d, summary["cutoff"])
    for point in points:
        i = point["slot"]
        version = summary["slots"].get(str(i))
        if not version or i not in raw:
            continue
        cost = point["row"]["features"]["quality"].get("cost_receipt")
        if not cost:
            continue
        end = (
            instant(day["prior"]["variance_shares"][0]["bucket_start"]) + (i + 1) * 2 * MINUTE
        ).isoformat()
        if feed.changed_supplement(
            "cost_evidence", day["symbol"], d, end, cost["cutoff"], cutoff, minute=cost["minute_ref"]
        ):
            continue
        item = _on_file(book, d + "/" + str(i), summary["cutoff"])
        if (
            item
            and version == item["version"]
            and item["record"] == bind(raw[i][1])
            and item["forecast"] == point["row"]["prediction"]["forecast_id"]
            and item["cost_ref"] == point["row"]["features"]["quality"]["cost_receipt"]["digest"]
            and (
                not day.get("flow_pair")
                or item.get("model_used_digest") == point["row"]["prediction"]["model_version"]
            )
        ):
            point["row"]["execution"] = raw[i][1]
            point["row"]["features"]["quality"]["approved_execution"] = item["record"]


def selection(book, day, at, row, *, training=False):
    for name in ("night", "close"):
        item = book.read(SUMMARY, day + "/" + name)
        if not item:
            continue
        # A scheduled job can start milliseconds after its data cutoff. Its
        # just-written night summary uses that cutoff and is visible inside
        # this transaction only. Historical requests keep their original clock.
        same_job = (
            training
            and book.job
            and name == "night"
            and item.get("job") == book.job
            and item["at"] == book.at
            and instant(item["cutoff"]) == instant(at)
        )
        if same_job or instant(item["at"]) <= instant(at):
            check(
                item["version"] == bind({k: v for k, v in item.items() if k != "version"})
                and item["symbol"] == row["symbol"]
                and item["day"] == day
                and item["opening"] == row["opening_pin"]
                and item["model"] == row["model_digest"]
                and item.get("flow_policy") == row.get("flow_pair", {}).get("digest"),
                "SHADOW_EXECUTION_CHANGED",
            )
            return item


def visible(book, row, at, rec=None):
    summary = selection(book, row["day"], at, row)
    if not summary:
        return {}
    result = dict(
        executions={k: v for k, v in summary.items() if k not in ("slots", "skipped", "excluded_tapes")}
    )
    if rec and str(rec["slot"]) in summary.get("excluded_tapes", {}):
        result["excluded_tape"] = summary["excluded_tapes"][str(rec["slot"])]
    if rec and str(rec["slot"]) in summary.get("skipped", {}):
        result["excluded_execution"] = summary["skipped"][str(rec["slot"])]
    if rec and str(rec["slot"]) in summary["slots"]:
        doc = _on_file(book, row["day"] + "/" + str(rec["slot"]), summary["cutoff"])
        check(
            doc["version"] == summary["slots"][str(rec["slot"])]
            and doc["forecast"] == rec["forecast"]["forecast_id"]
            and all(
                doc.get(k) == v for k, v in switch.sample_fields(switch.selected(row, rec), rec).items()
            ),
            "SHADOW_EXECUTION_CHANGED",
        )
        result["execution"] = doc
    return result
