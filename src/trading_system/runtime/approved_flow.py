"""Separate D244 comparison. Never overwrite the M3 model's order-flow input."""
from __future__ import annotations

from datetime import timedelta

from .. import flow
from ..core import instant, check, decode
from ..live_policy import live_settings
from ..seasonality import normalize_seasonal
from ..slots import MINUTE
from . import approved_source as src, restrictions, signal_training as train
from .outcomes import bind
from .signal_factors import scope, number
from .signal_plan import first_slot, comparison_plan

RAW = "approved_flow/"
MODEL = "approved_ofi/"
TRUE = "TRUE_OFI"
PROXY = "SIGNED_VOLUME_PROXY"
QUOTE = "best_quotes"
SECONDS = timedelta(seconds=1)


def series(row, kind):
    source = row["controls"][kind]
    equity = row["feeds"]["equity"]
    return bind(["control-flow/1", kind, scope(row["settings"]), source, equity])


def _topic(row, i):
    return RAW + str(2 * i % 30) + "/" + row["symbol"]


def _key(row, i):
    return row["day"] + "/" + str(i)


def _raw(e, row, i, end, at, verifier):
    session = e.dates[row["day"]]
    start = instant(session["open_at"])
    stock = row["symbol"]
    prices = e.feed.minutes(row["settings"], at, row["day"], end.isoformat())[stock]
    check(len(prices) == 2 * i + 2 and instant(prices[-1]["end"]) == end, "SHADOW_MINUTE_GAP")
    prices_end = prices[-1]
    src.check_import(e.feed, row["settings"], row["minute_pin"], end, prices_end, at)
    last_reset = max((instant(x["end"]) for x in prices if restrictions.interrupted(x)), default=start)
    reset = (last_reset - start) // MINUTE
    check(i >= first_slot("ofi", 2, reset), "FLOW_NO_ANCHOR")
    evidence = prices_end.get("flow_evidence")
    check(evidence and evidence["minute_ref"] == prices_end["bar_hash"], "NO_ORDER_FLOW")
    payload = dict(
        record={k: v for k, v in evidence.items() if k not in ("minute_ref", "transport_at")},
        minute_ref=prices_end["bar_hash"],
    )
    proof = src.control_proof(row, verifier, e.b.mode, "flow", i, payload, evidence["verified_ref"], at)
    published = instant(evidence["available_at"])
    transport = instant(evidence["transport_at"])
    check(
        end <= published <= transport <= instant(at)
        and published <= instant(proof["verified_at"])
        and instant(evidence["slot_end"]) == end
        and evidence["instrument_id"] == stock,
        "FLOW_CLOCK",
    )
    feeds = row["controls"]
    manifests = evidence["manifests"]
    # A tape can carry both legs. Absence of permission for one excludes
    # that leg only, and never grants it to the other route.
    permitted = {}
    problem = "FLOW_SOURCE"
    for name, group in ((QUOTE, "quotes"), ("trade", "trades")):
        if name not in feeds or not evidence.get(group):
            continue
        try:
            if manifests[name][:2] != feeds[name]:
                continue
            records = [raw.encode() for raw in evidence[group]]
            if not all(instant(decode(raw)["available_at"]) <= published for raw in records):
                problem = "FLOW_SOURCE_CLOCK"
                continue
            permitted[name] = records
        except src.ERRORS:
            continue
    check(permitted, problem)
    # Only a quote packet actually received by t+7 s can enter the true comparator.
    eligible = instant(at) <= end + 7 * SECONDS
    result = flow.choose_flow(
        instrument_id=stock,
        slot_end=end.isoformat(),
        slot_minutes=2,
        frozen_at=at,
        valid_from=last_reset.isoformat(),
        manifests=manifests,
        quotes=permitted.get(QUOTE, []) if eligible else [],
        trades=permitted.get("trade", []),
    )
    mode = result["ofi_mode"]
    check(mode in (TRUE, PROXY) and number(result["value"]), "FLOW_NOT_ELIGIBLE")
    kind = QUOTE if mode == TRUE else "trade"
    venue, source = feeds[kind]
    hashes = manifests[kind][2]
    seen = e.clock().isoformat() if e.clock else at
    check(instant(at) <= instant(seen) <= end + (7 if mode == TRUE else 10) * SECONDS, "FLOW_LATE")
    record = dict(
        day=row["day"],
        symbol=stock,
        slot=i,
        end=end.isoformat(),
        at=seen,
        kind=kind,
        series=series(row, kind),
        mode=mode,
        raw=result["value"],
        venue=venue,
        source=source,
        opening=row["opening_pin"],
        minute=prices_end["bar_hash"],
        approval=row["minute_pin"],
        minute_receipt=prices_end["receipt"],
        valid_from=last_reset.isoformat(),
        provider_at=evidence["available_at"],
        received_at=evidence["transport_at"],
        proof=proof,
        anchor=hashes[0],
        tape=bind(hashes),
        count=len(hashes),
        settings=bind(row["settings"]),
    )
    return dict(record, version=bind(record))


def capture(e, ctx, row, i, end, at):
    """Prime a real flow observation independently of whether a forecast is possible."""
    if not ({QUOTE, "trade"} & row.get("controls", {}).keys()) or i < 1:
        return
    topic, key = _topic(row, i), _key(row, i)
    if e.b.read(topic, key) or e.b.read("approved_forecast", key):
        return
    try:
        if not (ctx.verifier / ("flow-" + str(i) + ".json")).exists():
            return
        ctx.current(e.b.root.parent, row["settings"], at, e.b.mode)
        obs = _raw(e, row, i, end, at, ctx.verifier)
        # Even a valid observation requires the complete minute chain at handoff.
        if reason := e.restored_minutes.gap(row["settings"], at, row["day"], end, preview=True):
            return reason
        if reason := withdrawal(e.b, row, obs):
            return reason
        current = e.clock().isoformat() if e.clock else at
        ctx.current(e.b.root.parent, row["settings"], current, e.b.mode)
        from .minute_resume import stream_veto

        inspected = e.clock().isoformat() if e.clock else at
        if reason := stream_veto(e.b, end, inspected, handoff=True):
            return reason
        seen = e.clock().isoformat() if e.clock else at
        limit = end + (7 if obs["mode"] == TRUE else 10) * SECONDS
        check(
            instant(obs["at"]) <= instant(current) <= instant(inspected) <= instant(seen) <= limit,
            "FLOW_LATE",
        )
        if seen != obs["at"]:
            obs.pop("version")
            obs.update(at=seen)
            obs["version"] = bind(obs)
        e.b.once(topic + key, seen, lambda: e.b.send(topic, key, obs))
    except src.ERRORS as exc:
        return src.reason(exc)


def _pinned(doc):
    return doc and doc["version"] == bind({k: v for k, v in doc.items() if k != "version"})


def _value(obs):
    return dict(
        session_date=obs["day"],
        series_ref=obs["series"],
        slot_minutes=2,
        slot_end=obs["end"],
        available_at=obs["at"],
        value=obs["raw"],
    )


def changed(feed, obs, at):
    return feed.changed_supplement(
        "flow_evidence", obs["symbol"], obs["day"], obs["end"], obs["at"], at, minute=obs.get("minute")
    )


def withdrawal(book, row, obs):
    """The immutable tape has already been checked. Reopen the external receipt at release."""
    try:
        _, verifier, pin, _ = src._profile(book.root.parent, row["day"], book.mode)
        check(pin == row["opening_pin"], "SHADOW_APPROVAL_CHANGED")
        proof = src._read(verifier / ("flow-" + str(obs["slot"]) + ".json"), missing="NO_CONTROL_REVIEW")
        check(bind(proof) == bind(obs["proof"]), "FLOW_CHANGED")
    except src.ERRORS as exc:
        return src.reason(exc)


def retain(book, row, obs):
    """A raw receipt is not a usable history point until the slot rechecks it."""
    i = obs["slot"]
    book.label(_topic(row, i), _key(obs, i), dict(version=obs["version"], accepted=True))


def warm(e, row, index, at):
    """Prepare one closed slot's arithmetic, without publishing or accepting the receipt."""
    try:
        obs = e.b.read(_topic(row, index), _key(row, index))
        if not obs or obs["mode"] != TRUE or not _pinned(obs) or instant(obs["at"]) > at:
            return None
        memo = {}
        _normalize(e, row, obs, memo)
        return memo
    except src.ERRORS:
        # All checks still run at the scheduled issue, even after a failed warm-up.
        return None


def _normalize(e, row, obs, memo=None):
    ref = obs["series"]
    fit = row["at"]
    day = obs["day"]
    sessions = [x for x in e.calendar if x["session_date"] <= day and x["open_at"]]
    t = sessions[-1]
    length = instant(t["close_at"]) - instant(t["open_at"])
    live = live_settings()
    n = live["R02"]["winsor_sessions"]
    same = [
        s["session_date"]
        for s in sessions[:-1]
        if instant(s["close_at"]) - instant(s["open_at"]) == length
    ][-n:]
    history = []
    pins = []
    if same:
        from .inputs import utc
        from .minute_resume import known_vetoes

        allowed = set(same)
        # Previously accepted observations remain in the journal, but a
        # conflict known by this fit cannot warm a subsequent comparator.
        removed = dict(known_vetoes(e.b, instant(e.dates[same[0]]["open_at"]), instant(fit), fit))
        for key, old, verdict in e.b.rows(
            _topic(row, obs["slot"]), fit, labeled=True, after=e.dates[same[0]]["open_at"]
        ):
            if old["day"] not in allowed or old["series"] != ref:
                continue
            check(
                _pinned(old)
                and verdict == dict(version=old["version"], accepted=True)
                and key == _key(old, old["slot"])
                and old["mode"] == TRUE
                and old["symbol"] == obs["symbol"]
                and old["kind"] == QUOTE,
                "FLOW_HISTORY_CHANGED",
            )
            if (removed and utc(old["end"]) in removed) or changed(e.feed, old, fit):
                continue
            history.append(_value(old))
            pins.append(old["version"])
        sessions = [s for s in sessions if s["session_date"] >= same[0]]
    # Re-read and validate every accepted original. Reuse only the arithmetic on
    # the identical inputs for this one slot. Never reuse a review or an approval.
    pinned = bind(pins)
    if memo is not None:
        key = bind([live, fit, ref, sessions, obs, pinned])
        if memo and memo.get("proof") == bind([key, memo.get("result")]):
            return memo["result"]
    result = normalize_seasonal(
        _value(obs), history, sessions=sessions, fit_at=fit, series_ref=ref, binary=False
    )
    # Keep the actual inputs by reference. Tuples and integer map keys must
    # round trip exactly across the Communicate journal.
    info = {
        k: result[k]
        for k in (
            "method_version",
            "fit_at",
            "center",
            "scale",
            "observations",
            "reason",
            "value",
            "series_ref",
        )
    }
    norm = dict(
        info,
        position=list(result["position"]),
        bounds=list(result["bounds"]) if result["bounds"] else None,
        buckets=list(result["buckets"]),
        history=pinned,
        sources=len(pins),
        required=n,
    )
    if memo is not None:
        memo.update(result=norm, proof=bind([key, norm]))
    return norm


def _window(row):
    plan = row.get("opening_plan")
    if plan is None:
        return None
    from ..slot_opening import plan as opening_plan

    keys = sorted(plan["starts"])
    check(plan == opening_plan(keys) and plan["first_factor_slot"] > 0, "R02_OPENING_PLAN")
    return dict(plan=bind(plan), comparison=comparison_plan(keys, 2, policy="reviewed-ofi/1"))


def _model_topic(row):
    keys = [series(row, QUOTE), row["settings"], row["rule_version"]]
    if "opening_plan" in row:
        keys.append(_window(row))
    return MODEL + bind(keys)


def _applicable(row, i):
    if "opening_plan" not in row:
        return True
    return i >= _window(row)["comparison"]["first_slot"]


def load_model(b, row, at):
    if QUOTE not in row.get("controls", {}):
        return None
    doc = b.latest(_model_topic(row), at)
    if (
        doc
        and _pinned(doc)
        and doc.get("window") == _window(row)
        and doc["from_day"] <= row["day"]
        and doc["through"] < row["day"]
        and (
            instant(doc["fit_at"]) <= instant(at)
            and doc["series"] == series(row, QUOTE)
            and doc["train_days"] >= train.OOS
            and number(doc["beta"])
        )
    ):
        return doc


def inspect(e, row, i, end, at, gap=None):
    if not ({QUOTE, "trade"} & row.get("controls", {}).keys()):
        return None
    empty = dict(mode="MISSING", mean_bps=None)
    if i < 1:
        return dict(empty, reason="FLOW_NO_ANCHOR")
    try:
        obs = e.b.read(_topic(row, i), _key(row, i))
        if not obs:
            return dict(empty, reason=gap or "NO_ORDER_FLOW")
        check(
            _pinned(obs)
            and instant(obs["end"]) == end
            and instant(obs["at"]) <= instant(at)
            and obs["opening"] == row["opening_pin"]
            and obs["approval"] == row["minute_pin"]
            and obs["series"] == series(row, obs["kind"]),
            "FLOW_CHANGED",
        )
        bar = e.feed.minutes(row["settings"], at, row["day"], obs["end"])[row["symbol"]][-1]
        src.check_import(e.feed, row["settings"], row["minute_pin"], end, bar, at)
        tape = bar.get("flow_evidence")
        check(
            tape
            and obs["minute"] == bar["bar_hash"] == tape["minute_ref"]
            and obs["received_at"] == tape["transport_at"],
            "FLOW_CHANGED",
        )
        _, verifier, pin, _ = src._profile(e.b.root.parent, row["day"], e.b.mode)
        check(pin == row["opening_pin"], "SHADOW_APPROVAL_CHANGED")
        packet = dict(
            record={k: v for k, v in tape.items() if k not in ("minute_ref", "transport_at")},
            minute_ref=bar["bar_hash"],
        )
        check(
            src.control_proof(row, verifier, e.b.mode, "flow", i, packet, tape["verified_ref"], at)
            == obs["proof"],
            "FLOW_CHANGED",
        )
        if obs["mode"] != TRUE:
            return dict(mode=PROXY, raw=obs, reason="PROXY_ONLY", mean_bps=None)
        return dict(mode=TRUE, raw=obs)
    except src.ERRORS as exc:
        return dict(empty, reason=src.reason(exc))


def estimate(e, row, observation, memo=None):
    if not observation or observation["mode"] != TRUE:
        return observation
    obs = observation["raw"]
    try:
        norm = _normalize(e, row, obs, memo)
        usable = _applicable(row, obs["slot"])
        model = row.get("ofi_model") if usable else None
        value = norm["value"]
        beta = model["beta"] if model else None
        mean = beta * value if value is not None and beta is not None else None
        return dict(
            mode=TRUE,
            raw=obs,
            norm=norm,
            beta=beta,
            model=model["version"] if model else None,
            mean_bps=mean,
            reason=norm["reason"]
            or ("FLOW_OPENING" if not usable else "NO_OFI_MODEL" if not model else None),
        )
    except src.ERRORS as exc:
        return dict(mode="MISSING", mean_bps=None, reason=src.reason(exc))


def freeze(data, forecast):
    body = dict(
        data,
        forecast=forecast["forecast_id"],
        issued_at=forecast["issued_at"],
        sigma_bps=forecast["sigma_6min_bps"],
    )
    body.pop("issue_ref", None)
    return dict(body, issue_ref=bind(body))


def checked(row, rec):
    data = rec.get("ofi_control")
    if not data:
        return
    f = rec["forecast"]
    check(data == freeze(data, f) and data["mode"] in (TRUE, PROXY, "MISSING"), "SHADOW_FLOW_CHANGED")
    if data["mode"] == "MISSING":
        check(data["mean_bps"] is None and data["reason"], "SHADOW_FLOW_CHANGED")
        return
    obs = data["raw"]
    expected = QUOTE if data["mode"] == TRUE else "trade"
    end = instant(rec["end"])
    check(
        _pinned(obs)
        and obs["mode"] == data["mode"]
        and obs["kind"] == expected
        and obs["slot"] == rec["slot"] >= 1
        and obs["series"] == series(row, expected)
        and obs["day"] == row["day"]
        and obs["symbol"] == row["symbol"]
        and obs["opening"] == row["opening_pin"]
        and obs["approval"] == row["minute_pin"]
        and obs["minute"] == rec["anchors"]["equity"]["bar_hash"]
        and end == instant(obs["end"])
        and end
        <= instant(obs["provider_at"])
        <= instant(obs["received_at"])
        <= instant(obs["at"])
        <= min(instant(rec["input_cutoff"]), end + (7 if expected == QUOTE else 10) * SECONDS),
        "SHADOW_FLOW_CLOCK",
    )
    if expected != "best_quotes":
        check(data["mean_bps"] is None and data["reason"] == "PROXY_ONLY", "SHADOW_FLOW_CHANGED")
        return
    norm = data["norm"]
    usable = _applicable(row, obs["slot"])
    model = row.get("ofi_model") if usable else None
    check(usable or data["reason"] == (norm["reason"] or "FLOW_OPENING"), "SHADOW_FLOW_MODEL")
    check(
        norm["series_ref"] == obs["series"]
        and norm["fit_at"] == row["at"]
        and (
            not model
            and data["beta"] is data["model"] is None
            or model
            and _pinned(model)
            and model.get("window") == _window(row)
            and data["model"] == model["version"]
            and data["beta"] == model["beta"]
            and model["series"] == obs["series"]
            and instant(model["fit_at"]) <= instant(row["at"])
        ),
        "SHADOW_FLOW_MODEL",
    )
    if norm["value"] is not None:
        lo, hi = norm["bounds"]
        check(
            not norm["reason"]
            and norm["scale"] > 0
            and norm["observations"] == norm["required"]
            and norm["value"] == (min(hi, max(lo, obs["raw"])) - norm["center"]) / norm["scale"],
            "SHADOW_FLOW_TRANSFORM",
        )
    check(
        data["mean_bps"]
        == (model["beta"] * norm["value"] if model and norm["value"] is not None else None),
        "SHADOW_FLOW_CHANGED",
    )


def link(point, data, series_ref):
    """Training receives an independent comparator column only, never a new forecast factor."""
    if (
        data
        and data["mode"] == TRUE
        and data["raw"]["series"] == series_ref
        and number(data["norm"]["value"])
    ):
        check(
            data["forecast"] == point["row"]["prediction"]["forecast_id"] and "ofi" not in point["z"],
            "SHADOW_FLOW_CHANGED",
        )
        point["z"] = dict(point["z"], ofi=data["norm"]["value"])
        point["comparison_mode"] = TRUE
        point["comparison_ref"] = data["issue_ref"]


def refit(b, root, days, panel, params, *, fit_at, target):
    dates = list(days)[-train.TRAIN - train.EMBARGO : -train.EMBARGO]
    # Discard the entire day if a comparator was missing on an applicable
    # closed slot. The leading quote-anchor gap stays visible on the first slot.
    window = _window(root)
    first = window["comparison"]["first_slot"] if window else first_slot("ofi", 2)
    keys = tuple(root["opening_plan"]["starts"]) if window else ()
    batches = train.complete_flow_batches(panel, dates, first, instant(fit_at), names=keys)
    points = [p for batch in batches for p in batch]
    beta = train.ofi_fit(points, params) if len(batches) >= train.OOS else None
    if beta is None:
        return dict(train_days=len(batches), observations=len(points), reason="NO_OFI_MODEL")
    model = dict(
        series=series(root, QUOTE),
        scope=bind(root["settings"]),
        fit_at=fit_at,
        through=dates[-1],
        from_day=target,
        train_days=len(batches),
        observations=len(points),
        ridge=params["ridge"],
        beta=beta,
        method="zero-intercept-ofi-ridge/1",
        **(dict(window=window) if window else {}),
        inputs=bind(
            [
                [p["comparison_ref"], p["day"], p["slot"], p["z"]["ofi"], p["y"], p["ready"].isoformat()]
                for p in points
            ]
        ),
    )
    model["version"] = bind(model)
    b.send(_model_topic(root), b.job, model)
    return model
