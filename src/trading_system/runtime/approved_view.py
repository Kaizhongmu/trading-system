"""Read-only checked projection of reviewed M2 and M3 results. No replay or current-selection fallback."""
from __future__ import annotations

from datetime import date
import re

from ..core import check, instant, decode
from .. import slot_momentum
from . import approved_settlement as scoring, approved_source as src, guard, restrictions
from .approved_shadow import DAY, SLOT
from .book import Book, ticker
from .clock import date_at, et
from .inputs import Feed, utc
from .outcomes import bind
from . import flow_switch as switch
from .result import navigation, _label, _session


def _read(b, topic, key, at):
    hit = b.conn.execute(
        "SELECT at,body,version FROM messages WHERE topic=? AND id=? AND at<=?", (topic, key, utc(at))
    ).fetchone()
    if hit:
        stamp, raw, pin = hit
        row = decode(raw)
        check(pin == bind([topic, key, stamp, row]) and stamp == utc(row["at"]), "SHADOW_ROW_CHANGED")
        return row


def _day_view(book, row):
    scoring.check_day(row)
    d = {
        k: row.get(k)
        for k in (
            "day",
            "symbol",
            "issued",
            "slot_ready",
            "at",
            "gaps",
            "valid_until",
            "version",
            "rule_version",
            "ofi_model",
            "model_version",
            "model_digest",
            "model_review",
            "evaluation_id",
            "training_end",
            "samples",
            "decision",
            "disposition",
            "weekly_receipt",
            "reviewed_digest",
            "archive_digest",
            "prior",
            "opening_pin",
        )
    }
    if gate := row.get("frozen_model", {}).get("conditional"):
        d["conditional"] = gate
    if "flow_pair" in row:
        pair = row["flow_pair"]
        d["flow_policy"] = dict(
            digest=pair["digest"],
            method=pair["policy"]["method"],
            primary=pair["primary_model"],
            proxy=pair["backup"]["model_digest"],
            review_ref=pair["policy"]["review_ref"],
            deadline_ms=pair["policy"]["deadline_ms"],
        )
    if "flow_profile" in row:
        profile = row["flow_profile"]
        d["primary_series"] = dict(
            profile=bind(profile),
            method=profile["method"],
            factor_id=profile["factor_id"],
            series_ref=profile["series_ref"],
        )
    if "reversal_profile" in row:
        d["reversal_profile"] = row["reversal_profile"]
    if "residual_basis" in row:
        d["residual_basis"] = row["residual_basis"]
    if "opening_plan" in row:
        d["opening_plan"] = row["opening_plan"]
    if row["issued"]:
        from .prior_poll import released_draft

        s = row["sources"]
        d["draft_origin"] = released_draft(book, row)
        d["release"] = {
            "message_id": row["prior_envelope"]["message_id"],
            "generated_at": row["prior_envelope"]["generated_at"],
            "effective_from": row["effective_from"],
            "received_at": row["received_at"],
        }
        d.update(
            weekly=row["weekly"],
            source={
                k: s[k]
                for k in (
                    "company",
                    "batch",
                    "articles",
                    "records",
                    "premarket",
                    "previous_close",
                    "baseline",
                    "review",
                    "released_ref",
                    "reviewed_at",
                    "prior",
                    "cohort",
                    "panel_ref",
                    "weekly_input_digest",
                )
            },
            prior_ref=row["prior_envelope"]["snapshot_hash"],
        )
    return d


def _slot_view(row, rec):
    result = {
        k: rec.get(k)
        for k in (
            "day",
            "slot",
            "symbol",
            "at",
            "end",
            "input_cutoff",
            "cost_proof",
            "market_control",
            "ofi_control",
            "feature_delivery",
            "forecast",
            "anchors",
            "expires_at",
            "validity",
            "minute_prefix",
            "features",
            "envelope",
            "proof",
        )
    }
    if "flow_choice" in rec:
        result["flow_choice"] = rec["flow_choice"]
    if rec["forecast"]["kind"] == "PREDICTION":
        if "application" in rec:
            result["application"] = rec["application"]
        if "reversals" in rec:
            result["reversals"] = rec["reversals"]
        if "residual" in rec:
            result["residual"] = rec["residual"]
        if "primary_flow" in rec:
            result["primary_flow"] = rec["primary_flow"]
        if "volume" in rec:
            result["volume"] = rec["volume"]
        scales = slot_momentum.reviewed(row, rec["features"], rec["proof"])
        if scales:
            result["momentum"] = scales
    return result


def _gate_links(book, row, at):
    """The only provenance for a load is the reviewed model's explicit reference.
    An opening drift or a valid issue on a different branch cannot be its first use."""
    if not row.get("gate_links"):
        return {}
    from . import gate_handoff

    check(row["slot_ready"] and _read(book, DAY, row["day"], at) == row, "GATE_LINK")
    links = {}
    for model, link in row["gate_links"].items():
        selected = switch.model(row, link["branch"]) if row.get("flow_pair") else row
        key = link["submission"]
        draft, note = gate_handoff._trial(book, key, row["at"])
        check(
            model == selected["model_digest"] == link["model_digest"]
            and link["opening_pin"] == row["opening_pin"]
            and link["prior_card_id"] == row["prior"]["prior_card_id"]
            and link["table_ref"] == bind(draft["fit"]["gate"])
            and link["table_ref"] == selected["frozen_model"]["conditional"]["grant"]["table_ref"]
            and selected["frozen_model"]["coefficients"] == draft["bindings"]["coefficients"]
            and link["series"] == draft["series"]
            and link["origin"] == draft["origin"]["card_ref"]
            and note["source_day"] == link["source_day"]
            and draft["base"] == link["base"]
            and draft["target"] <= row["day"]
            and link["submitted_at"] == draft["at"]
            and instant(link["submitted_at"])
            <= instant(link["fit_at"])
            <= instant(link["reviewed_at"])
            <= instant(link["approved_at"])
            <= instant(row["at"]),
            "GATE_LINK",
        )
        links[key] = dict(
            link,
            day=row["day"],
            loaded_at=row["at"],
            version=selected["model_version"],
            model_review=selected["model_review"],
            first=None,
        )
    inspect = scoring.historical_checker(row)
    for k, rec, _ in _day_slots(book, row, at):
        if not inspect(rec):
            continue
        use = gate_handoff.use(row, rec)
        if not use or links[use["submission"]]["first"]:
            continue
        check(
            k == row["day"] + "/" + str(rec["slot"]) and _read(book, SLOT, k, at) == rec,
            "SHADOW_ROW_CHANGED",
        )
        switch.verify_record(book, k, rec)
        links[use["submission"]]["first"] = use
        if all(v["first"] for v in links.values()):
            break
    return links


def _day_slots(book, row, at):
    # Select by receipt clock so that malformed identifiers cannot disappear
    # from a day view. Limit the scan to this exchange date, using by_time.
    day = row["day"]
    start = et(day, "00:00").isoformat()
    last = min(utc(et(day, "23:59:59.999999").isoformat()), utc(at))
    for key, rec, _ in book.rows(SLOT, last, after=start):
        check(rec["day"] == day and key == day + "/" + str(rec["slot"]), "SHADOW_ROW_CHANGED")
        yield key, rec, None


def project(book, at, *, symbol, day, slot=None):
    ticker(symbol)
    check(
        book.mode in ("local", "fixture")
        and date.fromisoformat(day).isoformat() == day <= date_at(at)
        and (slot is None or type(slot) is int and 0 <= slot < 195),
        "SHADOW_QUERY",
    )
    row = _read(book, DAY, day, at)
    check(row and row["symbol"] == symbol and row["day"] == day, "SHADOW_SCOPE")
    payload = dict(
        schema=src.VERSION,
        day=day,
        symbol=symbol,
        slot=slot,
        as_of=at,
        daily=_day_view(book, row),
        mode=book.mode,
        production=False,
        orders=False,
        day_credit=0,
    )
    feed = Feed(book)
    inspect = scoring.historical_checker(row)
    if slot is not None:
        key = day + "/" + str(slot)
        rec = _read(book, SLOT, key, at)
        check(rec and rec["slot"] == slot, "SHADOW_SLOT")
        label = _label(book, SLOT, key, at)
        ok = inspect(rec)
        switch.verify_record(book, key, rec)
        chosen = switch.selected(row, rec) if ok is not None else row
        if chosen is not row:
            payload["daily"] = _day_view(book, chosen)
        if ok is None:
            label = None
        if rec.get("cost_proof"):
            src.verify_cost(feed, row, rec, rec["input_cutoff"])
        if rec.get("market_control"):
            check(
                src.market_from_feed(feed, chosen, rec) == rec["market_control"], "SHADOW_MARKET_CHANGED"
            )
        if ok and "primary_flow" in rec:
            src.checked_trade(feed, chosen, rec)
        if ok and "reversals" in rec:
            check(src.reversals_from_feed(feed, row, rec) == rec["reversals"], "R02_REVERSAL_PRICES")
        if ok and "residual" in rec:
            check(src.residual_from_feed(feed, row, rec) == rec["residual"], "R02_RESIDUAL_PRICES")
        check(ok or not label, "STOPPED_LABEL")
        if label:
            check(
                scoring.minute_label(feed, row, rec, label["available_at"]) == label,
                "SHADOW_LABEL_CHANGED",
            )
        if ok is None:
            payload["excluded_issue"] = dict(
                end=rec["end"],
                slot=slot,
                snapshot=rec["envelope"]["snapshot_hash"],
                reason="R02_OPENING_DIRECTION",
            )
        else:
            payload.update(issue=_slot_view(chosen, rec))
    else:
        ok = row["issued"]
        label = _label(book, DAY, day, at)
        if label:
            check(
                scoring.daily_label(feed, row, _session(day), label["available_at"]) == label,
                "SHADOW_LABEL_CHANGED",
            )
    status = "excluded" if ok is None else "mature" if label else "pending" if ok else "stopped"
    payload["settlement_gaps"] = []
    if ok and not label:
        due = rec["forecast"]["horizon_end"] if slot is not None else _session(day)["close_at"]
        payload["due_at"] = due
        if instant(at) >= instant(due):
            # Explain a missed label using this exact window and the query
            # clock. A read never supplies the worker's missing settlement.
            try:
                if slot is not None:
                    from .minute_resume import window_veto

                    if reason := window_veto(book, instant(rec["end"]), instant(due), at):
                        raise ValueError(reason)
                    scoring.minute_label(feed, row, rec, at)
                else:
                    if reason := scoring.endpoint_gap(book, _session(day), at):
                        raise ValueError(reason)
                    scoring.daily_label(feed, row, _session(day), at)
            except src.ERRORS as exc:
                status = "missing"
                payload["settlement_gaps"] = [src.reason(exc)]
            else:
                status = "unsettled"
                payload["settlement_gaps"] = ["WAITING_FOR_SETTLEMENT"]
    first_issue = None
    usage = []
    excluded = []
    if row.get("gate_links"):
        payload["gate_adoptions"] = list(_gate_links(book, row, at).values())
    for key, r, _ in _day_slots(book, row, at):
        state = inspect(r)
        if state is None:
            check(
                key == day + "/" + str(r["slot"]) and _read(book, SLOT, key, at) == r,
                "SHADOW_ROW_CHANGED",
            )
            excluded.append(r["slot"])
        if state:
            if first_issue is None:
                check(
                    key == day + "/" + str(r["slot"]) and _read(book, SLOT, key, at) == r,
                    "SHADOW_ROW_CHANGED",
                )
                switch.verify_record(book, key, r)
                f = r["forecast"]
                first_issue = dict(
                    slot=r["slot"],
                    end=r["end"],
                    issued_at=f["issued_at"],
                    forecast_id=f["forecast_id"],
                    prior_card_id=r["features"]["prior_card_id"],
                    feature_snapshot_id=f["feature_snapshot_id"],
                    model_digest=switch.selected(row, r)["model_digest"],
                    r_hat_bps=f["r_hat_bps"],
                    **(dict(model_used=r["application"]["model_used"]) if "application" in r else {}),
                )
                if pair := row.get("flow_pair"):
                    first_issue.update(
                        flow_policy_ref=pair["digest"], flow_branch=r.get("flow_choice", {}).get("branch")
                    )
            usage.append(r["end"])
    if excluded:
        payload["excluded_slots"] = excluded
    if row.get("controls", {}).get("execution") and not excluded:
        from .approved_execution import visible

        payload.update(visible(book, row, at, rec if slot is not None else None))
    review = book.read("approved_review", day) if not excluded else None
    if review and instant(review["at"]) <= instant(at):
        payload["review"] = review
    for key, note, _ in book.rows(
        "approved_training", at, after=et(day, "00:00").isoformat(), descending=True
    ):
        if not excluded and note["source_day"] == day and note["settings"] == bind(row["settings"]):
            check(
                note["model"] == row["model_digest"]
                and note["version"] == bind({k: v for k, v in note.items() if k != "version"})
                and _read(book, "approved_training", key, at) == note,
                "SHADOW_TRAIN_CHANGED",
            )
            payload.setdefault("training", []).append(note)
    nxt = None
    wanted = {
        s["submission"]
        for note in payload.get("training", [])
        if (s := note.get("conditional_candidate"))
        and s.get("submission")
        and s["status"] == "REVIEW_REQUIRED"
    }
    for later_id, later, _ in book.rows(DAY, at, after=et(day, "00:00").isoformat()):
        if later["day"] > day and later["settings"] == row["settings"] and later["slot_ready"]:
            if nxt and not wanted:
                break
            check(
                later_id == later["day"] and _read(book, DAY, later_id, at) == later, "SHADOW_ROW_CHANGED"
            )
            if wanted and any(
                link["submission"] in wanted for link in later.get("gate_links", {}).values()
            ):
                for key, info in _gate_links(book, later, at).items():
                    if key in wanted:
                        payload.setdefault("gate_followup", {})[key] = info
                        wanted.remove(key)
            if nxt:
                continue
            later_check = scoring.historical_checker(later)
            first = None
            for key, v, _ in _day_slots(book, later, at):
                if later_check(v) and (
                    not v.get("application") or v["application"]["model_used"] == "VALIDATED"
                ):
                    check(
                        key == later["day"] + "/" + str(v["slot"]) and _read(book, SLOT, key, at) == v,
                        "SHADOW_ROW_CHANGED",
                    )
                    switch.verify_record(book, key, v)
                    first = v
                    break
            nxt = dict(
                day=later["day"],
                model_version=later["model_version"],
                model_digest=later["model_digest"],
                version=later["version"],
                prior_card_id=later["prior"]["prior_card_id"],
                disposition=later["disposition"],
                reason=later["decision"],
                samples=later["samples"],
                first=first["end"] if first else None,
                first_issued_at=first["forecast"]["issued_at"] if first else None,
                first_forecast=first["forecast"]["forecast_id"] if first else None,
                **(
                    dict(
                        first_branch=first["flow_choice"]["branch"],
                        first_model=switch.selected(later, first)["model_digest"],
                    )
                    if first and first.get("flow_choice")
                    else {}
                ),
            )
            if not wanted:
                break
    return dict(
        payload,
        status=status,
        label=label,
        uses=len(usage),
        first_issue=first_issue,
        first=usage[0] if usage else None,
        last=usage[-1] if usage else None,
        next=nxt,
    )


def historical(home, params, mode, clock):
    check(
        set(params) in ({"symbol", "day"}, {"symbol", "day", "slot"})
        and all(len(v) == 1 and v[0].strip() for v in params.values())
        and mode != "replay",
        "SHADOW_QUERY",
    )
    index = params.get("slot", [None])[0]
    if index is not None:
        check(re.fullmatch("0|[1-9][0-9]{0,2}", index), "SHADOW_INDEX")
        index = int(index)
    b = Book(home / mode, mode, readonly=True)
    try:
        b.conn.execute("BEGIN")
        b.verify()
        return project(
            b, clock().isoformat(), symbol=params["symbol"][0], day=params["day"][0], slot=index
        )
    finally:
        b.close()


def current(b, at, *, enabled):
    """The live area may only expose a current delivery. History needs an explicit key."""
    day = date_at(at)
    index = navigation(b, at, approved=True)
    result = dict(
        schema=src.VERSION,
        enabled=enabled,
        day=day,
        history=index,
        gaps=[],
        last_valid=None,
        production=False,
        orders=False,
        day_credit=0,
    )
    today = next((d for d in index if d["day"] == day), None)
    target = (today or b.latest("selection", at) or {}).get("symbol")
    scoped = [d for d in index if target and d["symbol"] == target and d["issued"]]
    result["last_daily"] = dict(symbol=target, day=scoped[0]["day"]) if scoped else None
    last = next(((d, i) for d in scoped for i in d["slots"] if i[2]), None)
    if last:
        last_day, last_slot = last
        result["last_valid"] = dict(day=last_day["day"], symbol=last_day["symbol"], end=last_slot[1])
    if not enabled:
        return dict(result, gaps=["SHADOW_NOT_ENABLED"])
    row = _read(b, DAY, day, at)
    if not row:
        return dict(result, gaps=["NO_APPROVED_ACTIVATION"])
    scoring.check_day(row)
    result.update(symbol=row["symbol"], gaps=row["gaps"])
    if not row["issued"]:
        return result
    if instant(at) >= instant(row["valid_until"]):
        return dict(result, gaps=["SHADOW_EXPIRED"])
    try:
        delivery, verifier, pin, plan = src._profile(b.root.parent, day, b.mode)
        check(pin == row["opening_pin"], "SHADOW_APPROVAL_CHANGED")
        src.private_read(delivery / "daily.json", plan["daily_pin"])
        feed = Feed(b)
        check(not restrictions.blocked(feed, row["settings"], at), "INACTIVE_TARGET")
        check(not guard.outstanding(b, at, row["symbol"], "PART1"), "HOLD_PART1")
        result["daily"] = _day_view(b, row)
        if not row["slot_ready"]:
            return result
        src.confirm_models(delivery, plan)
        if row.get("gate_links"):
            from .gate_handoff import current as current_links

            current_links(b, row, at)
        check(not guard.outstanding(b, at, row["symbol"], "PART2"), "HOLD_PART2")
        if not today or not today["slots"]:
            return dict(result, gaps=["WAITING_FOR_SLOT"])
        slot = today["slots"][0][0]
        rec = _read(b, SLOT, day + "/" + str(slot), at)
        check(rec and rec["slot"] == slot, "SHADOW_SLOT")
        if not scoring.checked(row, rec):
            return dict(result, gaps=rec["forecast"]["reason_codes"])
        switch.verify_record(b, day + "/" + str(slot), rec)
        row = switch.selected(row, rec)
        prefix = switch.prefix(row)
        if prefix:
            result["daily"] = _day_view(b, row)
        check(instant(rec["at"]) <= instant(at) < instant(rec["expires_at"]), "SHADOW_SLOT_EXPIRED")
        check(
            not guard.withdrawn_since(
                b, row["symbol"], rec["at"], at, source=(SLOT, day + "/" + str(slot))
            ),
            "WAIT_NEW_SLOT",
        )
        check(
            not restrictions.interruption_since(feed, row["settings"], day, rec["input_cutoff"], at),
            "ISSUE_INTERRUPTION",
        )
        check(
            src._read(verifier / (prefix + str(slot) + ".json"), missing="NO_SLOT_REVIEW")
            == rec["proof"],
            "SHADOW_SLOT_REVIEW",
        )
        packet = src._read(
            delivery / (prefix + str(slot) + ".json"),
            rec["proof"]["payload"],
            missing="NO_FEATURE_DELIVERY",
        )
        from .feature_producer import PRODUCER

        if packet["producer"] == PRODUCER:
            src.confirm_history(delivery, slot, packet["inputs"]["delivery"]["history_ref"], prefix)
        root, approval = src.connections.minute_source(b.root.parent, day)
        check(plan["minute_pin"] == approval, "SHADOW_MINUTE_PIN")
        with src._directory(root) as fd:
            minute_plan, _ = src.minute_intake._approved(fd, root, approval, instant(at))
        if "validity" in rec:
            check(rec["validity"]["minute"] == minute_plan["valid_until"], "SHADOW_VALIDITY")
        if rec.get("market_control"):
            check(src.market_from_feed(feed, row, rec) == rec["market_control"], "SHADOW_MARKET_CHANGED")
        if "primary_flow" in rec:
            src.checked_trade(feed, row, rec, at=at, verifier=verifier)
        if "reversals" in rec:
            check(src.reversals_from_feed(feed, row, rec) == rec["reversals"], "R02_REVERSAL_PRICES")
        if "residual" in rec:
            check(src.residual_from_feed(feed, row, rec) == rec["residual"], "R02_RESIDUAL_PRICES")
        from .minute_resume import display_gap

        if reason := display_gap(feed, row["settings"], rec, at):
            return dict(result, gaps=[reason])
        visible = _slot_view(row, rec)
        if (visible["ofi_control"] or {}).get("raw"):
            from .approved_flow import changed, withdrawal

            obs = visible["ofi_control"]["raw"]
            reason = "FLOW_CHANGED" if changed(feed, obs, at) else withdrawal(b, row, obs)
            if reason:
                visible["ofi_control"] = dict(mode="MISSING", mean_bps=None, reason=reason)
        if rec.get("cost_proof"):
            from ..costs import cost_display

            try:
                src.verify_cost(feed, row, rec, at)
                check(instant(at) < instant(rec["cost_proof"]["valid_until"]), "SHADOW_COST_EXPIRED")
            except src.ERRORS as exc:
                # The immutable envelope still describes the original historical
                # issue. Do not extend an expired cost into the current view.
                f = visible["forecast"]
                visible.update(
                    cost_withdrawn=src.reason(exc),
                    forecast=dict(f, cost=cost_display(f["r_hat_bps"], None, None)),
                )
        result["live"] = visible
        return result
    except src.ERRORS as exc:
        return dict(result, gaps=[src.reason(exc)])
