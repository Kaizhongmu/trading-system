"""R09. Two previously approved models, one durable decision per closed window."""
from __future__ import annotations


from .. import slot_flow
from ..core import check, instant, canonical
from .outcomes import bind

METHOD = "quote-first/1"
PREF = "proxy-"
QUOTE, PROXY = slot_flow.OFI, slot_flow.NAME
READY = "approved_flow_ready"
CHOICE = "approved_flow_choice"
GATE = slot_flow.LIMIT
PROXY_INPUT = "proxy_flow_evidence"
PRIMARY_INPUT = "flow_evidence"


def frozen_model(ctx):
    from .. import conditional_gate

    m = ctx.model
    model = m["model"]
    frozen = dict(
        coefficients=model["coefficients"],
        threshold=m["threshold"],
        normal=list(ctx.calculation.gates[False]),
        news=list(ctx.calculation.gates[True]),
    )
    if model["g"].get("table_version") == conditional_gate.VERSION:
        frozen["conditional"] = dict(grant=model["g"], table=m["table"])
    return frozen


def fields(ctx):
    """Freeze the actual independently evaluated parameters of this branch."""
    m = ctx.model
    model = m["model"]
    r = m["factor_review"]
    return dict(
        frozen_model=frozen_model(ctx),
        rule_version=model["rule_version"],
        model_version=model["candidate_model_version"],
        model_digest=m["verified_digest"],
        model_pin=ctx.model_pin,
        model_review=model["review_ref"],
        evaluation_id=model["evaluation_id"],
        training_end=r["training_end"],
        disposition=model["disposition"],
        samples=model["training_observations"],
        decision=model["reason"],
        flow_profile=r["flow_profile"],
        flow_panels=r["history"][r["flow_profile"]["factor_id"]],
        opening_plan=r["opening_plan"],
    )


def scope(ctx):
    # Same target, clock, calendar and non-flow evidence for both estimators.
    review = ctx.model["factor_review"]
    key = review["flow_profile"]["factor_id"]
    return dict(
        daily=ctx.plan["daily_pin"],
        minute=ctx.plan["minute_pin"],
        prior=ctx.daily["prior"]["prior_card_id"],
        session=ctx.daily["session"],
        feeds=review["feeds"],
        roster=review["roster"],
        common={
            k: review.get(k)
            for k in ("residual_profile", "volume_profile", "feature_set", "reversal_profile", "t22")
        },
        offsets=sorted(review["history"][key]),
        history={k: v for k, v in review["history"].items() if k != key},
        start=review["opening_plan"]["first_factor_slot"],
    )


def freeze(ctx):
    from .feature_producer import PRODUCER

    grant = ctx.plan["flow_pair"]
    check(
        type(grant) is dict
        and set(grant) == {"method", "deadline_ms", "review_ref", "model_pin", "profile"}
        and grant["method"] == METHOD
        and grant["deadline_ms"] == 7000
        and type(grant["deadline_ms"]) is int
        and slot_flow._id(grant["review_ref"])
        and grant["review_ref"] != ctx.plan["review_ref"]
        and slot_flow._hash(grant["model_pin"])
        and ctx.plan["producer"] == PRODUCER
        and slot_flow.route(ctx.plan.get("primary_flow")) is slot_flow.BOOK
        and slot_flow.route(grant["profile"]) is slot_flow.TICKS,
        "R09_DUAL_APPROVAL",
    )
    main, backup = fields(ctx), fields(ctx.alternate)
    common = scope(ctx)
    check(
        canonical(common) == canonical(scope(ctx.alternate))
        and main["model_digest"] != backup["model_digest"]
        and main["flow_profile"]["series_ref"] != backup["flow_profile"]["series_ref"],
        "R09_MODEL_SCOPE",
    )
    policy = dict(
        method=METHOD,
        priority=[QUOTE, PROXY],
        deadline_ms=7000,
        opening=ctx.pin,
        shared=bind(common),
        controls=bind(ctx.plan.get("controls", {})),
        review_ref=grant["review_ref"],
        primary=bind(main),
        proxy=bind(backup),
        first_slot=common["start"],
    )
    return dict(policy=policy, digest=bind(policy), backup=backup, primary_model=main["model_digest"])


def model(day, branch):
    if branch == QUOTE:
        return day
    check(branch == PROXY and day.get("flow_pair"), "R09_MODEL_SCOPE")
    return dict(day, **day["flow_pair"]["backup"])


def prefix(day):
    if day.get("flow_pair") and day["flow_profile"]["factor_id"] == PROXY:
        return PREF
    return ""


def topic(day):
    return PROXY_INPUT if prefix(day) else PRIMARY_INPUT


def _put(b, topic, key, data):
    check(not b.job, "R09_READY_CLOCK")
    check(b.once(topic + "/" + key, data["at"], lambda: b.send(topic, key, data)), "R09_CHOICE_CHANGED")


def _read(b, topic, key):
    hit = b.conn.execute(
        "SELECT at,version FROM messages WHERE topic=? AND id=?", (topic, key)
    ).fetchone()
    if not hit:
        return None
    obj = b.read(topic, key)
    check(
        instant(obj["at"]) == instant(hit[0]) and hit[1] == bind([topic, key, hit[0], obj]),
        "R09_CHOICE_CHANGED",
    )
    return obj


def register(b, row, key, index, end, at, inputs, proof, binding, limit, panel_pin):
    """Store actual completion only. Reading a newly found file cannot backdate readiness."""
    if not row.get("flow_pair") or not index or at > end + GATE:
        return
    profile = row["flow_profile"]
    branch = profile["factor_id"]
    flow = inputs["delivery"]["flow"]
    material = flow["evidence"]
    check(end <= instant(inputs["at"]) <= instant(proof["verified_at"]) <= at, "R09_READY_CLOCK")
    data = dict(
        at=at.isoformat(),
        branch=branch,
        day=row["day"],
        symbol=row["symbol"],
        slot=index,
        policy=row["flow_pair"]["digest"],
        model=row["model_digest"],
        series=profile["series_ref"],
        minute=material["minute_ref"],
        arrival=material["transport_at"],
        flow_review=flow["proof"]["verified_at"],
        approved=proof["verified_at"],
        payload=proof["payload"],
        witness=bind(proof),
        binding=binding,
        valid_until=limit.isoformat(),
        factor_pin=bind(flow["proof"]),
        panel_pin=panel_pin,
    )
    name = key + "/" + branch
    old = _read(b, READY, name)
    if old is not None:
        check(old == dict(data, at=old["at"]), "R09_CHOICE_CHANGED")
    else:
        _put(b, READY, name, data)


def gate_reason(book, row, record, index, end, at):
    """Do not infer file withdrawal time from a later poll or use post-gate tape revisions."""
    from . import approved_source as src
    from .inputs import Feed

    limit = end + GATE
    if instant(record["valid_until"]) <= limit:
        return "R09_GATE_EXPIRED"
    branch = model(row, record["branch"])
    if Feed(book).changed_supplement(
        topic(branch),
        row["symbol"],
        row["day"],
        end.isoformat(),
        record["arrival"],
        limit.isoformat(),
        minute=record["minute"],
    ):
        return "R09_GATE_CONFLICT"
    try:
        delivery, verifier, pin, _ = src._profile(book.root.parent, row["day"], book.mode)
        check(pin == row["opening_pin"], "SHADOW_APPROVAL_CHANGED")
        pre = prefix(branch)
        name = pre + str(index) + ".json"
        src.private_read(verifier / name, record["witness"])
        src.private_read(delivery / name, record["payload"])
        src.private_read(verifier / (pre + "primary-flow-" + str(index) + ".json"), record["factor_pin"])
        src.confirm_history(delivery, index, record["panel_pin"], pre)
    except src.ERRORS:
        return "R09_GATE_WITHDRAWN" if instant(at) == limit else "R09_GATE_UNCERTAIN"


def completed(choice):
    """First completion remains independently durable even if it cannot win."""
    result = choice["qualified"].copy()
    for name, record in choice.get("excluded", {}).items():
        check(name in result and not result[name] and record, "R09_CHOICE_CHANGED")
        result[name] = record
    return result


def decision(day, index, end, at, records, reasons):
    pair = day["flow_pair"]
    policy = pair["policy"]
    check(
        pair["digest"] == bind(policy)
        and policy["method"] == METHOD
        and policy["priority"] == [QUOTE, PROXY]
        and policy["deadline_ms"] == 7000
        and policy["opening"] == day["opening_pin"]
        and bind(pair["backup"]) == policy["proxy"]
        and day["model_digest"] == pair["primary_model"]
        and policy["primary"] == bind({k: day[k] for k in pair["backup"]}),
        "R09_MODEL_SCOPE",
    )
    check(index > 0 and instant(at) >= end + GATE, "R09_EARLY_LOCK")
    check(set(records) == {QUOTE, PROXY}, "R09_CHOICE_CHANGED")
    qualified, excluded = records.copy(), {}
    for key, value in records.items():
        if not value:
            continue
        parameters = model(day, key)
        check(
            value["branch"] == key
            and value["policy"] == pair["digest"]
            and value["day"] == day["day"]
            and value["symbol"] == day["symbol"]
            and value["slot"] == index
            and value["model"] == parameters["model_digest"]
            and value["series"] == parameters["flow_profile"]["series_ref"]
            and end
            <= instant(value["arrival"])
            <= instant(value["approved"])
            <= instant(value["at"])
            <= end + GATE
            and end <= instant(value["flow_review"]) <= instant(value["approved"]),
            "R09_CHOICE_CHANGED",
        )
        if "valid_until" in value:
            reason = reasons.get(key)
            check(
                slot_flow._hash(value["factor_pin"])
                and slot_flow._hash(value["panel_pin"])
                and (reason == "R09_GATE_EXPIRED") == (instant(value["valid_until"]) <= end + GATE)
                and reason
                in (
                    None,
                    "R09_GATE_EXPIRED",
                    "R09_GATE_CONFLICT",
                    "R09_GATE_WITHDRAWN" if instant(at) == end + GATE else "R09_GATE_UNCERTAIN",
                ),
                "R09_CHOICE_CHANGED",
            )
            if reason:
                qualified[key] = None
                excluded[key] = value
    gaps = {k: reasons.get(k, "R09_NOT_VERIFIED_BY_CUTOFF") for k, v in qualified.items() if not v}
    chosen = next((k for k in (QUOTE, PROXY) if qualified[k]), None)
    if QUOTE in excluded and gaps[QUOTE] == "R09_GATE_UNCERTAIN":
        # An indeterminate higher-priority withdrawal cannot promote a lower-priority grant.
        chosen = None
    return dict(
        method=METHOD,
        day=day["day"],
        symbol=day["symbol"],
        slot=index,
        at=at,
        gate=(end + GATE).isoformat(),
        branch=chosen,
        qualified=qualified,
        **({"excluded": excluded} if excluded else {}),
        gaps=gaps,
        policy=pair["digest"],
        prior=day["prior"]["prior_card_id"],
        model=records[chosen]["model"] if chosen else None,
        degraded=chosen == PROXY,
    )


def lock(b, row, key, index, end, at, reasons):
    """Only use previously witnessed observations. Never choose again after a restart."""
    old = _read(b, CHOICE, key)
    if old:
        return old
    records = {k: _read(b, READY, key + "/" + k) for k in (QUOTE, PROXY)}
    gaps = {}
    for name, record in records.items():
        if record:
            check("valid_until" in record, "R09_CHOICE_CHANGED")
            veto = gate_reason(b, row, record, index, end, at)
            if veto:
                gaps[name] = veto
        elif name in reasons:
            gaps[name] = reasons[name]
    result = decision(row, index, end, at, records, gaps)
    _put(b, CHOICE, key, result)
    return result


def locked(b, key):
    result = _read(b, CHOICE, key)
    check(result, "R09_CHOICE_REQUIRED")
    return result


def selected(day, rec):
    choice = rec.get("flow_choice")
    valid = rec["forecast"]["kind"] == "PREDICTION"
    if not day.get("flow_pair") or not rec["slot"]:
        check(not choice, "R09_CHOICE_CHANGED")
        return day
    if not choice:
        check(not valid, "R09_CHOICE_REQUIRED")
        return day
    # Always verify both grants against the unmodified daily activation.
    end = instant(rec["end"])
    check(
        instant(choice["at"]) <= instant(rec["at"])
        and choice == decision(day, rec["slot"], end, choice["at"], completed(choice), choice["gaps"]),
        "R09_CHOICE_CHANGED",
    )
    key = choice["branch"]
    if valid:
        check(key and instant(choice["at"]) <= instant(rec["input_cutoff"]), "R09_CHOICE_REQUIRED")
        observation = choice["qualified"][key]
        check(
            (
                "valid_until" not in observation
                or (
                    observation["factor_pin"] == bind(rec["primary_flow"]["proof"])
                    and instant(observation["valid_until"]) == instant(rec["expires_at"])
                )
            )
            and observation["payload"] == rec["proof"]["payload"]
            and observation["witness"] == bind(rec["proof"])
            and observation["minute"] == rec["primary_flow"]["minute"]
            and observation["arrival"] == rec["primary_flow"]["received_at"]
            and observation["flow_review"] == rec["primary_flow"]["proof"]["verified_at"]
            and observation["approved"] == rec["proof"]["verified_at"]
            and observation["binding"]
            == bind(
                [
                    day["opening_pin"],
                    rec["proof"],
                    rec["anchors"],
                    rec["minute_prefix"],
                    rec["validity"]["anchors"],
                ]
            ),
            "R09_CHOICE_CHANGED",
        )
    return model(day, key) if key else day


def verify_record(b, key, rec):
    if choice := rec.get("flow_choice"):
        check(
            choice == _read(b, CHOICE, key)
            and completed(choice) == {k: _read(b, READY, key + "/" + k) for k in (QUOTE, PROXY)},
            "R09_CHOICE_CHANGED",
        )


def sample_fields(day, rec):
    if not day.get("flow_pair"):
        return {}
    choice = rec.get("flow_choice")
    return dict(
        model_used_digest=day["model_digest"],
        flow_branch=choice["branch"] if choice else None,
        flow_choice_ref=bind(choice) if choice else None,
    )


def review_scope(row, points):
    if not row.get("flow_pair"):
        return {}
    counts = {k: sum(p["flow_branch"] == k for p in points) for k in (QUOTE, PROXY)}
    used = [k for k, n in counts.items() if n]
    return dict(
        policy=row["flow_pair"]["digest"],
        counts=counts,
        fit_branch=used[0] if len(used) == 1 else None,
        models={k: model(row, k)["model_digest"] for k in (QUOTE, PROXY)},
    )


def fitting_branch(row, summary):
    if not row.get("flow_pair"):
        check(not summary, "R09_MODEL_SCOPE")
        return row
    check(summary and summary["policy"] == row["flow_pair"]["digest"], "R09_MODEL_SCOPE")
    check(summary["fit_branch"], "R09_MIXED_FLOW_DAY")
    return model(row, summary["fit_branch"])


def training_refs(b, row, panel):
    for p in panel["points"]:
        if not p["slot"]:
            continue
        key = row["day"] + "/" + str(p["slot"])
        choice = _read(b, CHOICE, key)
        check(
            choice
            and bind(choice) == p["flow_choice_ref"]
            and choice["branch"] == p["flow_branch"]
            and choice["model"] == p["model_used_digest"]
            and choice["policy"] == row["flow_pair"]["digest"]
            and decision(
                row, p["slot"], instant(p["end"]), choice["at"], completed(choice), choice["gaps"]
            )
            == choice,
            "R09_CHOICE_CHANGED",
        )
        verify_record(b, key, dict(flow_choice=choice))
