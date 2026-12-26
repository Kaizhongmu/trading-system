"""Build an unsigned M3 payload from admitted live receipts. No approval authority."""
from __future__ import annotations

from datetime import timedelta
import os

from ..core import canonical, check, decode, digest, instant, validate
from ..factor_delivery import DECISION, _RAW, _history, series_ref
from ..intraday import MinuteTape, raw_factors
from ..market_feed import _directory
from ..seasonality import normalize_seasonal
from ..shadow_exchange import private_read, store_new
from ..slots import MINUTE, HORIZON, next_slot
from . import approved_source as src, minute_bridge
from .inputs import names
from .outcomes import bind
from .signal_factors import _get_cost

PRODUCER = "local-r02/1"
ROLES = ("equity", "market", "sector")


def _prefix(e, ctx, settings, end, at):
    gap = e.restored_minutes.gap(settings, at, ctx.plan["day"], end, preview=True, arithmetic=True)
    if gap:
        raise ValueError(gap)
    opened = instant(ctx.daily["session"]["open_at"])
    ids = names(settings)[:3]
    fixture = e.b.mode == "fixture"
    stamps = e.feed.minutes(settings, at, ctx.plan["day"], end.isoformat())
    n = (end - opened) // MINUTE
    check(n > 0 and all(len(stamps[i]) == n for i in ids), "SHADOW_MINUTE_GAP")
    root, pin = src.connections.minute_source(e.b.root.parent, ctx.plan["day"])
    check(pin == ctx.plan["minute_pin"], "SHADOW_MINUTE_PIN")
    feeds = ctx.model["factor_review"]["feeds"]
    data = {k: [] for k in ROLES}
    tapes = [
        MinuteTape(
            ctx.daily["session"],
            instrument_id=key,
            kind=kind,
            approved_sources=[feeds[role]["source_ref"]],
            as_of=ctx.model["as_of"],
        )
        for key, role, kind in zip(ids, ROLES, ("equity", "market_index", "sector_index"))
    ]
    with _directory(root) as fd:
        plan = sessions = None
        for i in range(n):
            moment = opened + (i + 1) * MINUTE
            proof, stored, packets = minute_bridge._proof(fd, moment, pin, fixture, instant(at))
            allowed = proof["allowed"]
            # Halt and resume packets deliberately have no permitted stock price.
            # Replay the original three-leg receiver decision to recover only a
            # verified discontinuity, never reinterpret withheld OHLC as trading.
            if stamps[ids[0]][i].get("halt_status") in ("halted", "resumed"):
                if plan is None:
                    plan, sessions = minute_bridge.intake._approved(fd, root, pin, instant(at))
                recovered, status = minute_bridge._bars(
                    fd,
                    moment,
                    pin,
                    plan,
                    sessions,
                    ids,
                    (proof, stored, packets),
                    instant(stamps[ids[0]][i]["available_at"]),
                )
                check(
                    status == "HALTED"
                    and recovered[0]["halt_status"] == stamps[ids[0]][i]["halt_status"],
                    "SHADOW_MINUTE_CHANGED",
                )
                check(i < n - 2, "HALTED_OR_WARMUP")
                allowed = {r["symbol"]: r["bar_hash"] for r in recovered}
            for ticker, role, tape in zip(ids, ROLES, tapes):
                row = stamps[ticker][i]
                check(
                    row["bar_hash"] == allowed.get(ticker)
                    and row["decision"] == bind(proof)
                    and row["receipt"] == proof["receipt"]
                    and instant(row["end"]) == moment
                    and instant(row["stored_at"]) == stored
                    and instant(row["available_at"]) <= instant(at)
                    and row["envelope"] == digest(packets[ticker][0].encode()),
                    "SHADOW_MINUTE_CHANGED",
                )
                src.check_import(e.feed, settings, pin, moment, row, at)
                raw = packets[ticker][1]
                bar = decode(raw.encode())
                check(all(bar[k] == v for k, v in feeds[role].items()), "R02_SOURCE")
                tape.append(raw.encode(), expected_hash=row["bar_hash"], frozen_at=stored.isoformat())
                data[role].append(dict(raw=raw, sha256=row["bar_hash"], frozen_at=stored.isoformat()))
    health = {k: t.snapshot_health(2) for k, t in zip(ROLES, tapes)}
    check(all(h["status"] == "READY" and instant(h["end"]) == end for h in health.values()), "R02_HEALTH")
    stock = stamps[ids[0]][-1]
    quality = bind([ctx.pin, stock["decision"], stock["receipt"], end.isoformat(), health])
    return tapes, data, health, stock, quality


def panel(ctx, offset):
    # Store a large same-position panel only once. Its original factor-level pins
    # are part of the premarket review, never supplied by the slot submitter.
    review = ctx.model["factor_review"]
    path = ctx.delivery / ("r02-" + str(offset) + ".json")
    point_set = src._read(path, missing="R02_MISSING_PANEL")
    check(point_set.keys() == review["history"].keys(), "R02_HISTORY_KEYS")
    for key, rows in point_set.items():
        check(
            type(rows) is list and bind(rows) == review["history"][key].get(str(offset)), "R02_PANEL_PIN"
        )
    return point_set


def _factors(ctx, raw, history, available):
    review = ctx.model["factor_review"]
    offset = raw["position"][1]
    traces = {}
    output = []
    for key, points in sorted(history.items()):
        ref = series_ref(raw["instrument_id"], key, review["feeds"])
        _history(points, review, key, ref, offset, traces)
        binary = key not in _RAW
        v = raw["candles"][2]["flags"].get(key[10:]) if binary else raw["raw"][key]
        current = dict(
            session_date=raw["target_session"],
            series_ref=ref,
            slot_minutes=2,
            slot_end=raw["slot_end"],
            available_at=available,
            value=v,
        )
        normalized = normalize_seasonal(
            current,
            points,
            sessions=ctx.daily["clock"]["sessions"],
            fit_at=review["fit_at"],
            series_ref=ref,
            binary=binary,
        )
        if normalized["reason"]:
            raise ValueError("R02_" + normalized["reason"])
        value = dict(raw=v, reference_ref=ref)
        if binary:
            value.update(transform="CENTER_BINARY", centered=normalized["value"])
        else:
            value.update(transform="WINSOR_Z", z=normalized["value"], r02_decision_ref=DECISION)
        output.append(
            dict(
                factor_id=key, source_bar_end=raw["slot_end"], effective_from=raw["slot_end"], value=value
            )
        )
    return output


def _updates(e, settings, opening, end):
    from .research import intraday_flag

    before = (end - timedelta(microseconds=1)).isoformat()
    if not e.feed.marker(before)[1]:
        return [], {}
    state = intraday_flag(
        settings=settings,
        at=before,
        calendar=e.calendar,
        records=e.feed.records("news", before),
        include_events=True,
    )
    check(not state["blocked"], "INACTIVE_TARGET")
    items, refs = [], {}
    for event in state["reviewed_events"]:
        approved = instant(event["assessment_visible_at"])
        known = instant(event["first_known_at"])
        if known < opening or known + 10 * MINUTE <= end:
            continue
        moment = next_slot(approved, opening, 2)
        check(known <= approved < end and moment <= end, "FLAG_CLOCK")
        ref = event["version"]
        item = dict(
            flag=event["event_id"],
            review_ref=ref,
            approved_at=event["assessment_visible_at"],
            effective_from=moment.isoformat(),
        )
        check(ref not in refs, "DUPLICATE_EVENT")
        refs[ref] = [bind(item), event["first_known_at"], event["intensity"]]
        items.append(item)
    return items, refs


def _write(path, raw):
    # Exclusive staging plus link, never replace or complete an older delivery.
    # The verifier must see a single-link owner-only file after publication.
    temporary = path.with_suffix(".incomplete")
    store_new(temporary, raw)
    os.link(temporary, path, follow_symlinks=False)
    temporary.unlink()
    with _directory(path.parent) as fd:
        os.fsync(fd)
    check(private_read(path) == raw, "FEATURE_WRITE")


def produce(e, ctx, settings, index, end, at):
    """One closed slot, in the authorized delivery directory only. Never write the verifier."""
    real = e.b.mode == "local"
    check(
        (real and e.clock is not None or e.b.mode == "fixture" and e.clock is None)
        and ctx.plan["producer"] == PRODUCER
        and ctx.plan["fixture"] is not real,
        "FEATURE_MODE",
    )

    def observed():
        return instant(e.clock().isoformat()) if real else instant(at)

    now = observed()
    day = ctx.plan["day"]
    start, close = (instant(ctx.daily["session"][k]) for k in ("open_at", "close_at"))
    check(
        type(index) is int
        and index >= 0
        and end == start + (index + 1) * 2 * MINUTE
        and end + HORIZON <= close
        and end <= instant(at) <= now < end + timedelta(seconds=8)
        and not e.b.read("approved_forecast", day + "/" + str(index)),
        "FEATURE_TIME",
    )
    locked = e.b.read("approved_day", day)
    check(
        locked["slot_ready"]
        and locked["opening_pin"] == ctx.pin
        and locked["settings"] == settings
        and locked["model_digest"] == ctx.model["verified_digest"],
        "FEATURE_SCOPE",
    )
    ctx.current(e.b.root.parent, settings, at, e.b.mode)
    target = ctx.delivery / (str(index) + ".json")
    check(not target.exists() and not (ctx.verifier / target.name).exists(), "FEATURE_ALREADY_DELIVERED")
    tapes, minutes, health, stock, quality = _prefix(e, ctx, settings, end, at)
    card = ctx.daily["prior"]
    current = raw_factors(
        *tapes,
        slot_end=end.isoformat(),
        available_at=at,
        slot_minutes=2,
        previous_close=card["previous_close"],
        sigma_day_bps=card["sigma_day_bps"],
    )
    offset = current["position"][1]
    history = panel(ctx, offset)
    factors = _factors(ctx, current, history, at)
    flags, events = _updates(e, settings, start, end)
    _, cost_state = _get_cost(stock, settings["symbol"], index, end, instant(at))
    cost = stock["cost_evidence"]["costs"][0] if cost_state else None
    order_flow_ref = bind([quality, "MISSING", stock["bar_hash"]])
    signal = dict(
        instrument_id=settings["symbol"],
        target_session=day,
        slot_minutes=2,
        slot_end=end.isoformat(),
        quality_ref=quality,
    )
    finished = observed()
    features = dict(
        instrument_id=settings["symbol"],
        target_session=day,
        slot_minutes=2,
        slot_end=end.isoformat(),
        prior_card_id=card["prior_card_id"],
        last_bar_start=(end - 2 * MINUTE).isoformat(),
        last_bar_end=end.isoformat(),
        received_at=at,
        available_at=finished.isoformat(),
        market_snapshot_ref=bind(minutes),
        rule_version=ctx.model["model"]["rule_version"],
        transform_audit_ref=bind(dict(history=history, minutes=minutes)),
        ofi_mode="MISSING",
        order_flow_quality_ref=order_flow_ref,
        realized_overnight_bps=current["realized_overnight_bps"],
        r_sofar_bps=current["r_sofar_bps"],
        factors=factors,
        flag_updates=flags,
    )
    features["feature_snapshot_id"] = bind(features)
    validate("predictions.features", features)
    # Only materialize the full history again at the independent reader, before
    # receipt verification. Approval references cannot come from this proposal.
    args = dict(
        health=health,
        halted=False,
        warm=True,
        features=features,
        cost=cost,
        cost_ref=cost_state["verified_ref"] if cost_state else None,
        bucket=str(index) if cost_state else None,
        flags=events,
        at=finished.isoformat(),
        delivery=dict(minutes=minutes, history_ref=bind(history)),
    )
    proposal = dict(schema=src.VERSION, fixture=not real, producer=PRODUCER, signal=signal, inputs=args)
    raw = canonical(proposal)
    # A proposal goes to an independent party. Reopen the original chain
    # here, after computing the factors and before committing the file.
    if gap := e.restored_minutes.gap(settings, at, day, end, preview=True):
        raise ValueError(gap)
    checked = observed()
    ctx.current(e.b.root.parent, settings, checked.isoformat(), e.b.mode)
    from .minute_resume import prefix_veto

    inspected = observed()
    if reason := prefix_veto(e.b, ctx.daily["session"], end, inspected.isoformat(), handoff=True):
        raise ValueError(reason)
    check(
        now <= finished <= checked <= inspected <= observed() < end + timedelta(seconds=8),
        "FEATURE_DEADLINE",
    )
    _write(target, raw)
    return dict(
        status="AWAITING_REVIEW",
        payload=digest(raw),
        slot=index,
        day=day,
        generated_at=finished.isoformat(),
        receipt=None,
        orders=False,
        production=False,
    )
