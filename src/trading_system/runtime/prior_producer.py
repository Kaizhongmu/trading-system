"""Produce a private REVIEW_REQUIRED M2 draft. No releases, orders or journal writes."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from ..core import ET, canonical, check, decode, digest, instant, validate
from ..part1 import Packet
from ..shadow_exchange import private_dir, private_read, store_new
from ..shadow_prior import build_shadow_prior
from ..trading_clock import _plan, recorded_checkpoint
from . import approved_daily, approved_daily_archive as archive, approved_source, connections
from .book import ticker
from .integrity import require_environment

VERSION = "RUN-01.6/prior-draft-1"
CONFIG = "prior-inputs.json"
_KEYS = {"schema", "weekly", "daily", "article_sources", "received_at", "reviewer", "fixture"}


def dump(*, weekly, daily, received_at, reviewer, fixture, article_sources=None):
    """Pack original inputs for custody. The caller separately authenticates the bytes."""
    inputs = decode(
        archive.dump(
            weekly=weekly,
            daily=daily,
            article_sources=article_sources,
            received_at=received_at,
            prior=None,
            prior_route=[],
            gate_evidence=[],
        )
    )
    return canonical(
        dict(
            schema=VERSION,
            reviewer=reviewer,
            fixture=fixture,
            **{key: inputs[key] for key in ("weekly", "daily", "article_sources", "received_at")},
        )
    )


def _compute(raw, input_pin, *, settings, session, reviewer, version, mode, at):
    """Only the coordinator opens the estimator originals, before stage three."""
    check(mode in ("local", "fixture"), "PRIOR_MODE")
    check(digest(raw) == input_pin, "PRIOR_INPUT_PIN")
    packed = decode(raw)
    check(packed.keys() == _KEYS and packed["schema"] == VERSION, "PRIOR_INPUTS")
    require_environment(packed, mode)
    inputs = archive._unpack(packed)
    check(canonical(archive._pack(inputs)) == raw, "PRIOR_INPUTS")
    daily = inputs["daily"]
    check(daily.get("reviewed_digest"), "DAILY_REVIEW")
    check(
        instant(daily["as_of"])
        <= instant(inputs["received_at"])
        <= instant(at)
        < instant(session["open_at"]),
        "PRIOR_CLOCK",
    )
    h = daily["handoff"]
    check(
        all(
            h.get(k)
            for k in (
                "weekly_review",
                "cohort_audit",
                "baseline_audit",
                "cohort",
                "baseline",
                "panel",
                "pins",
                "roles",
            )
        )
        and "responses" in h,
        "DAILY_WEEKLY_REQUIRED",
    )
    roles = h["roles"]
    check(
        approved_source._id(reviewer)
        and inputs["reviewer"] == reviewer
        and len(roles) == 3
        and all(approved_source._id(r) for r in roles)
        and len(set(r.casefold() for r in roles)) == 3
        and reviewer.casefold() not in {r.casefold() for r in (*roles, "part1", "part2", "agent3")},
        "PRIOR_REVIEWER",
    )
    args = h["daily_args"]
    check(
        args.get("signed") and args.get("review") and args.get("inputs"), "SIGNED_REVIEW_REQUIRED"
    )
    delivery = args["delivery_inputs"]
    check(
        all(
            delivery.get(key)
            for key in (
                "page2",
                "events",
                "quality",
                "coverage",
                "calendar",
                "batch",
                "pins",
                "company_snapshots",
            )
        ),
        "DAILY_DELIVERY_REQUIRED",
    )
    src = decode(args["inputs"].raw)
    market = decode(delivery["calendar"].raw)
    batch = delivery["batch"]
    check(
        batch.target_session == market["session_date"] == session["session_date"]
        and src["baseline"]["instrument_id"] == settings["symbol"]
        and all(
            market[k] == session[k]
            for k in (
                "calendar_version",
                "session_type",
                "open_at",
                "close_at",
                "exchange",
                "next_session",
                "previous_session",
            )
        ),
        "DAILY_SCOPE",
    )
    clock = dict(sessions=src["sessions"], cutoff_at=batch.as_of, frozen_at=delivery["frozen_at"])
    point = recorded_checkpoint(market, clock, as_of=daily["as_of"])
    check(point.version == version and version in ("v1", "v2"), "PRIOR_VERSION")
    daily, weekly_receipt = archive.review_inputs(inputs)
    result = build_shadow_prior(**daily)
    if result["prior_card"] is None:
        raise approved_daily.DailyBlocked(result["blockers"])
    prior = result["prior_card"]
    check(
        prior["target_session"] == batch.target_session
        and prior["instrument_id"] == settings["symbol"]
        and result["version"] == version,
        "DAILY_SCOPE",
    )
    require_environment(
        dict(
            fixture=inputs["fixture"],
            prior=prior,
            source=src,
            close_bar=daily["close_bar"],
            review=decode(args["review"].raw),
        ),
        mode,
    )
    sources = dict(
        weekly_receipt=weekly_receipt,
        baseline_id=prior["baseline_id"],
        cutoff_at=batch.as_of,
        page2_digest=digest(delivery["page2"].raw),
        events_digest=digest(delivery["events"].raw),
        coverage_digest=delivery["coverage"].fingerprint,
        event_count=len(src["records"]),
        previous_close_digest=digest(canonical(daily["close_bar"])),
        band_pin=daily["band_pin"],
        reviewed_digest=daily["reviewed_digest"],
        agent3_digest=digest(args["review"].raw),
    )
    return inputs, result, sources, clock


def _draft(computed, pin, generated):
    from .workspace import code_version

    inputs, result, sources, _ = computed
    h = inputs["daily"]["handoff"]
    args = h["daily_args"]
    delivery = args["delivery_inputs"]
    base = decode(h["baseline"].envelope)
    session = decode(delivery["calendar"].raw)
    check(
        instant(inputs["received_at"]) <= instant(generated) < instant(session["open_at"]),
        "PRIOR_CLOCK",
    )
    card = result["prior_card"]
    sha = digest(canonical(card))
    run = delivery["batch"].run_id
    env = dict(
        schema_version="0.1.0",
        message_type="predictions.prior",
        message_id=digest(canonical([VERSION, run, pin, sha, generated])),
        run_id=run,
        parent_run_id=base["run_id"],
        producer=h["roles"][2],
        consumer=inputs["reviewer"],
        payload_ref="local:" + sha,
        snapshot_hash=sha,
        as_of=card["cutoff_at"],
        ingested_at=inputs["received_at"],
        generated_at=generated,
        available_at=generated,
        effective_from=generated,
        valid_until=session["open_at"],
        time_zone=ET.key,
        calendar_version=session["calendar_version"],
        versions=dict(base["versions"], code=code_version(), model=VERSION),
        input_snapshot_refs=list(
            dict.fromkeys(
                [
                    base["payload_ref"],
                    pin,
                    sources["weekly_receipt"],
                    args["inputs"].ref,
                    sources["agent3_digest"],
                    sources["reviewed_digest"],
                    sources["band_pin"],
                ]
            )
        ),
        depends_on=[decode(p.envelope)["message_id"] for p in (h["baseline"], *h["responses"])],
        status="REVIEW_REQUIRED",
        reason_codes=["PRIOR_REVIEW_REQUIRED"],
        missing_fields=[],
        quality_ref=delivery["quality"].ref,
        review_ref=None,
        approval_ref=None,
        is_shadow=True,
        is_backfill=False,
    )
    validate("communicate.envelope", env)
    return dict(
        schema=VERSION,
        fixture=inputs["fixture"],
        input_pin=pin,
        envelope=env,
        prior=card,
        sources=sources,
        version=result["version"],
    )


def _select(versions, session, at, version):
    check(type(versions) is dict and versions and versions.keys() <= {"v1", "v2"}, "PRIOR_CONFIG")
    check(session["open_at"] and instant(at) < instant(session["open_at"]), "PRIOR_CLOCK")
    plan = _plan(
        date.fromisoformat(session["previous_session"]),
        date.fromisoformat(session["session_date"]),
        session["open_at"],
    )
    if version is None:
        version = next(
            (
                p.version
                for p in reversed(plan)
                if p.version in versions and instant(p.cutoff_at) <= instant(at)
            ),
            None,
        )
    check(
        version in versions
        and any(p.version == version and instant(p.cutoff_at) <= instant(at) for p in plan),
        "PRIOR_VERSION",
    )
    return version


def _read_existing(computed, pin, raw, at):
    generated = decode(raw)["envelope"]["generated_at"]
    check(instant(generated) <= instant(at), "PRIOR_CLOCK")
    draft = _draft(computed, pin, generated)
    check(canonical(draft) == raw, "PRIOR_DRAFT_CONFLICT")
    return draft


def _review(raw, input_pin, draft_raw, draft_pin, *, settings, session, reviewer, mode, at):
    check(digest(draft_raw) == draft_pin, "PRIOR_DRAFT_PIN")
    version = decode(draft_raw)["version"]
    computed = _compute(
        raw,
        input_pin,
        settings=settings,
        session=session,
        reviewer=reviewer,
        version=version,
        mode=mode,
        at=at,
    )
    return computed, _read_existing(computed, input_pin, draft_raw, at)


def verify(raw, input_pin, draft_raw, draft_pin, *, settings, session, reviewer, mode, at):
    """Replay the proposal for the independent reviewer. Does not authorize anything."""
    _, draft = _review(
        raw,
        input_pin,
        draft_raw,
        draft_pin,
        settings=settings,
        session=session,
        reviewer=reviewer,
        mode=mode,
        at=at,
    )
    return draft


def handoff(
    raw,
    input_pin,
    draft_raw,
    draft_pin,
    *,
    settings,
    session,
    reviewer,
    mode,
    at,
    envelope,
    prior_route,
    gate_evidence,
    received_at,
):
    """Custodian only. Attach an independently released, draft-bound READY envelope verbatim.

    The caller authenticates the reviewer and gates outside this process. The returned
    bytes still require the original opening review and external pin before consumption.
    """
    computed, draft = _review(
        raw,
        input_pin,
        draft_raw,
        draft_pin,
        settings=settings,
        session=session,
        reviewer=reviewer,
        mode=mode,
        at=at,
    )
    inputs, result, _, clock = computed
    env = decode(envelope)
    check(
        draft_pin in env["input_snapshot_refs"]
        and instant(draft["envelope"]["generated_at"]) <= instant(env["generated_at"]),
        "PRIOR_RELEASE_BINDING",
    )
    delivery = dict(
        prior=Packet(envelope, canonical(draft["prior"])),
        prior_route=prior_route,
        gate_evidence=gate_evidence,
        received_at=received_at,
    )
    daily = inputs["daily"]
    market = decode(daily["handoff"]["daily_args"]["delivery_inputs"]["calendar"].raw)
    approved_daily._delivery(dict(daily=daily, **delivery), result, market, clock, at)
    weekly = dict(inputs["weekly"], **archive._weekly_inputs(daily["handoff"]))
    return archive.dump(
        weekly=weekly, daily=daily, article_sources=inputs["article_sources"], **delivery
    )


def _now(at, mode, clock, session):
    if clock:
        now = clock().isoformat()
    elif mode == "local":
        now = datetime.now(ET).isoformat()
    else:
        now = at
    check(instant(at) <= instant(now) < instant(session["open_at"]), "PRIOR_CLOCK")
    return now


def produce(home, settings, session, at, mode, *, clock=None, version=None):
    """Run after independent input receipt and before activation. Absent configuration is inert."""
    home = Path(home)
    if not (home / CONFIG).exists() and not (home / CONFIG).is_symlink():
        return None
    day = session["session_date"]
    row = dict(
        symbol=settings["symbol"],
        day=day,
        at=at,
        version=version,
        status="BLOCKED",
        prior_card_id=None,
        prior=None,
        sources=None,
        input_pin=None,
        draft_pin=None,
        gaps=[],
        issued=False,
        production=False,
        day_credit=0,
    )
    try:
        cfg = connections.private_config(home, CONFIG)
        if day not in cfg:
            return None
        version = row["version"] = _select(cfg[day], session, at, version)
        loc = cfg[day][version]
        check(
            loc.keys() == {"source", "input_pin", "reviewer", "outbox"}
            and approved_source._pin(loc["input_pin"]),
            "PRIOR_CONFIG",
        )
        path = Path(loc["source"])
        outbox = private_dir(Path(loc["outbox"]))
        check(
            path.parent != outbox
            and path.parent not in outbox.parents
            and outbox not in path.parent.parents,
            "PRIOR_DIRECTORY",
        )
        name = day + "." + ticker(row["symbol"]) + "." + version + ".json"
        target = outbox / name
        pin = row["input_pin"] = loc["input_pin"]
        try:
            raw = private_read(path)
        except FileNotFoundError:
            raise ValueError("PRIOR_INPUT_MISSING") from None
        computed = _compute(
            raw,
            pin,
            settings=settings,
            session=session,
            at=at,
            mode=mode,
            reviewer=loc["reviewer"],
            version=version,
        )
        existing = target.exists()
        if existing:
            body = private_read(target)
            draft = _read_existing(computed, pin, body, at)
        else:
            draft = _draft(computed, pin, _now(at, mode, clock, session))
            body = canonical(draft)
        # The selected receipt may have been revoked while replaying the full panel.
        check(connections.private_config(home, CONFIG).get(day) == cfg[day], "PRIOR_CONFIG_CHANGED")
        private_read(path, pin)
        _now(at if existing else draft["envelope"]["generated_at"], mode, clock, session)
        if not existing:
            store_new(target, body)
        row.update(
            status="REVIEW_REQUIRED",
            at=draft["envelope"]["generated_at"],
            prior_card_id=draft["prior"]["prior_card_id"],
            prior=draft["prior"],
            sources=draft["sources"],
            draft_pin=digest(body),
        )
    except approved_source.ERRORS as exc:
        row["gaps"] = list(getattr(exc, "reason_codes", None) or [approved_source.reason(exc)])
    return row
