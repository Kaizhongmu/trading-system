"""Coordinator for independently reviewed M2 originals and the M3 receiver.

The caller authenticates the custodian's digest and authority out of band.
No helper in this module approves, publishes or reissues a prediction.
"""

from __future__ import annotations

from pathlib import Path

from ..core import canonical, check, decode, digest, instant, validate
from ..part1 import Packet
from ..run_policy import overlay
from ..shadow_exchange import private_read
from ..shadow_prior import build_shadow_prior
from ..trading_clock import recorded_checkpoint
from .approved_daily_archive import dump, open_archive, review_inputs


__all__ = ["dump", "load", "verify", "part2", "DailyBlocked"]
_MALFORMED = (
    LookupError,
    AttributeError,
    TypeError,
    ArithmeticError,
    RecursionError,
    StopIteration,
)


class DailyBlocked(ValueError):
    """Keep the first stop code compatible with one-code receivers and retain the full order."""

    def __init__(self, blockers):
        self.reason_codes = tuple(blockers) or ("DAILY_NO_CARD",)
        super().__init__(self.reason_codes[0])


def _packet_ref(packet):
    env = decode(packet.envelope)
    return dict(
        message_id=env["message_id"],
        run_id=env["run_id"],
        payload_ref=env["payload_ref"],
        review_ref=env["review_ref"],
        as_of=env["as_of"],
        effective_from=env["effective_from"],
        envelope_digest=digest(packet.envelope),
        snapshot_hash=digest(packet.raw),
    )


def _snapshot(item):
    return dict(ref=item.ref, snapshot_hash=digest(item.raw))


def _sources(daily, source, packet):
    """Index existing originals by their identifiers. No label or article bodies leave custody."""
    h = daily["handoff"]
    args = h["daily_args"]
    delivery = args["delivery_inputs"]
    batch, target = delivery["batch"], source["baseline"]["instrument_id"]
    review = decode(args["review"].raw)
    coverage = delivery["coverage"]
    articles = {}
    for ref in sorted(coverage.article_refs):
        item = delivery["articles"].registration(ref, batch.as_of)
        articles[ref] = {k: item[k] for k in ("envelope_hash", "snapshot_hash", "admission")}
    points = {
        (row["instrument_id"], row["event_id"], row["revision"]): delivery["points"][
            row["point_in_time_evidence_ref"]
        ][1]
        for row in decode(delivery["events"].raw)["rows"]
    }
    records = []
    for row in source["records"]:
        event = row["event"]
        key = target, event["event_id"], event["revision"]
        records.append(
            dict(
                event_id=event["event_id"],
                revision=event["revision"],
                parent_event_id=event["parent_event_id"],
                article_refs=event["article_refs"],
                first_known_at=event["first_known_at"],
                reviewed_at=event["reviewed_at"],
                review_ref=event["review_ref"],
                blind_ballot_refs=event["blind_ballot_refs"],
                previous_admission_ref=row["previous_admission_ref"],
                point_ref=event["point_in_time_evidence_ref"],
                point_digest=points.get(key),
                response_id=row["response"]["response_id"] if row["response"] else None,
                event_digest=digest(canonical(event)),
            )
        )
    return dict(
        cohort=_packet_ref(h["cohort"]),
        baseline=_packet_ref(h["baseline"]),
        responses=[_packet_ref(p) for p in h["responses"]],
        panel_ref=h["panel"].snapshot_ref,
        cohort_digest=h["cohort_audit"]["reviewed_digest"],
        weekly_input_digest=h["weekly_review"]["input_digest"],
        batch=vars(batch),
        company=_snapshot(delivery["company_snapshots"][target]),
        delivery={k: _snapshot(delivery[k]) for k in ("page2", "events", "quality", "calendar")},
        articles=articles,
        coverage_digest=coverage.fingerprint,
        review=_snapshot(args["review"]),
        released_ref=review["released_ref"],
        reviewed_at=review["reviewed_at"],
        inputs=_snapshot(args["inputs"]),
        run_at=args["run_at"],
        records=records,
        premarket={
            k: source["premarket"][k]
            for k in (
                "instrument_id",
                "snapshot_ref",
                "observed_at",
                "available_at",
                "market_bps",
                "sector_bps",
                "instrument_bps",
            )
        },
        structure=[
            {k: row[k] for k in ("trading_date", "snapshot_ref", "available_at")}
            for row in source["structure"]
        ],
        previous_close_ref=daily["close_bar"]["source_ref"],
        previous_close=daily["close_bar"],
        previous_close_digest=digest(canonical(daily["close_bar"])),
        band_pin=daily["band_pin"],
        prior=_packet_ref(packet),
    )


def _delivery(archive, result, session, clock, at):
    packet, route, gates = archive["prior"], archive["prior_route"], archive["gate_evidence"]
    daily = archive["daily"]
    h = daily["handoff"]
    prior = result["prior_card"]
    if prior is None:
        raise DailyBlocked(result["blockers"])
    check(type(packet) is Packet, "DAILY_PRIOR_REQUIRED")
    check(packet.raw == canonical(prior), "DAILY_CARD_MISMATCH")
    env = decode(packet.envelope)
    validate("communicate.envelope", env)
    rules, baseline = overlay(), decode(h["baseline"].envelope)
    check(
        route == [h["roles"][2], "part2"] == [env["producer"], env["consumer"]]
        and all(x.strip() == x and x for x in route)
        and route[0].casefold() != route[1]
        and baseline["payload_ref"] in env["input_snapshot_refs"]
        and baseline["run_id"] in (env["parent_run_id"], env["run_id"]),
        "DAILY_PRIOR_ROUTE",
    )
    pin = digest(packet.raw)
    check(
        env["message_type"] == "predictions.prior"
        and env["status"] == "READY"
        and env["is_shadow"]
        and not env["is_backfill"]
        and not env["missing_fields"]
        and not env["reason_codes"]
        and env["snapshot_hash"] == pin
        and env["payload_ref"] == "local:" + pin
        and env["calendar_version"] == session["calendar_version"]
        and env["versions"]["rules"] == rules["base"]
        and env["versions"]["parameter"] == rules["version"],
        "DAILY_PRIOR_PACKET",
    )
    required = {
        env["review_ref"],
        env["quality_ref"],
        digest(canonical([route, env])),
        prior["agent3_review_ref"],
    }
    check(
        type(gates) in (tuple, list)
        and all(type(k) is str and k.strip() for k in gates)
        and required <= set(gates),
        "DAILY_PRIOR_REVIEW",
    )
    point = recorded_checkpoint(session, clock, as_of=daily["as_of"])
    check(
        point.version == result["version"]
        and instant(env["as_of"]) == instant(prior["cutoff_at"]) == instant(point.cutoff_at)
        and instant(env["ingested_at"]) <= instant(env["generated_at"])
        and instant(daily["as_of"])
        <= instant(env["generated_at"])
        <= instant(env["available_at"])
        <= instant(env["effective_from"])
        < instant(session["open_at"])
        and instant(env["available_at"]) <= instant(archive["received_at"]) < instant(session["open_at"]),
        "DAILY_PRIOR_CLOCK",
    )
    check(
        instant(at) >= max(instant(archive["received_at"]), instant(env["effective_from"])),
        "DAILY_NOT_AVAILABLE",
    )
    check(env["valid_until"] and instant(at) < instant(env["valid_until"]), "DAILY_EXPIRED")
    return env, [gate for gate in gates if gate in required]


def verify(raw, expected_digest, *, symbol, target_session, at):
    """Verify a single custodian selection at the actual read time."""
    try:
        archive = open_archive(raw, expected_digest)
        check(instant(archive["received_at"]) <= instant(at), "DAILY_NOT_AVAILABLE")
        h = archive["daily"]["handoff"]
        check(
            all(
                h.get(k)
                for k in (
                    "cohort",
                    "baseline",
                    "panel",
                    "weekly_review",
                    "cohort_audit",
                    "baseline_audit",
                    "roles",
                    "pins",
                )
            )
            and "responses" in h,
            "DAILY_WEEKLY_REQUIRED",
        )
        args = h["daily_args"]
        delivery = args["delivery_inputs"]
        check(
            all(args.get(k) for k in ("inputs", "review", "signed", "run_at")),
            "SIGNED_REVIEW_REQUIRED",
        )
        check(
            all(
                delivery.get(k)
                for k in (
                    "page2",
                    "events",
                    "batch",
                    "calendar",
                    "quality",
                    "coverage",
                    "company_snapshots",
                    "pins",
                )
            ),
            "DAILY_DELIVERY_REQUIRED",
        )
        source = decode(args["inputs"].raw)
        session = decode(delivery["calendar"].raw)
        check(
            source["baseline"]["instrument_id"] == symbol and session["session_date"] == target_session,
            "DAILY_SCOPE",
        )
        clock = dict(
            sessions=source["sessions"],
            cutoff_at=delivery["batch"].as_of,
            frozen_at=delivery["frozen_at"],
        )
        daily, receipt = review_inputs(archive)
        result = build_shadow_prior(**daily)
        env, gates = _delivery(archive, result, session, clock, at)
        return dict(
            prior=result["prior_card"],
            version=result["version"],
            session=session,
            clock=clock,
            weekly=dict(
                cohort=decode(h["cohort"].raw),
                baseline=source["baseline"],
                responses=[decode(p.raw) for p in h["responses"]],
            ),
            prior_envelope=env,
            prior_route=archive["prior_route"],
            gate_evidence=gates,
            effective_from=env["effective_from"],
            valid_until=env["valid_until"],
            as_of=daily["as_of"],
            received_at=archive["received_at"],
            weekly_receipt=receipt,
            reviewed_digest=daily["reviewed_digest"],
            archive_digest=expected_digest,
            sources=_sources(daily, source, archive["prior"]),
            published=False,
            production=False,
        )
    except _MALFORMED:
        raise ValueError("DAILY_ARCHIVE_INVALID") from None


def load(path, expected_digest, *, symbol, target_session, at):
    """Read a private immutable selection. Do not discover or infer an approval pin."""
    try:
        raw = private_read(Path(path))
    except OSError:
        raise ValueError("DAILY_ARCHIVE_UNAVAILABLE") from None
    return verify(raw, expected_digest, symbol=symbol, target_session=target_session, at=at)


def part2(
    daily,
    *,
    model,
    table,
    as_of,
    slot_minutes,
    threshold,
    gate_evidence,
    verified_digest,
    factor_review,
    at,
    residual_mapping=None,
    primary_flow=None,
):
    """Bind M3's independent original review to this exact M2 delivery."""
    from ..realtime import Replay

    try:
        env = daily["prior_envelope"]
        prior = daily["prior"]
        check(
            model["part1_snapshot_ref"] == prior["prior_card_id"]
            and canonical(factor_review["prior_envelope"]) == canonical(env)
            and factor_review["prior_route"] == daily["prior_route"]
            and set(daily["gate_evidence"]) <= set(gate_evidence),
            "DAILY_PART2_BINDING",
        )
        check(
            max(instant(daily["received_at"]), instant(env["effective_from"]))
            <= instant(factor_review["reviewed_at"])
            <= instant(as_of)
            <= instant(at)
            < instant(env["valid_until"]),
            "DAILY_PART2_CLOCK",
        )
        residual_ref = None
        if "residual_profile" in factor_review or residual_mapping is not None:
            from .. import slot_residual

            basis = slot_residual.binding(daily, residual_mapping, factor_review)
            check("residual_profile" in factor_review, "R02_RESIDUAL_BASELINE")
            residual_ref = slot_residual.pin(basis)
        return Replay(
            prior=prior,
            residual_ref=residual_ref,
            flow_ref=digest(canonical(primary_flow)) if primary_flow is not None else None,
            session=daily["session"],
            clock=daily["clock"],
            model=model,
            table=table,
            as_of=as_of,
            slot_minutes=slot_minutes,
            threshold=threshold,
            gate_evidence=gate_evidence,
            verified_digest=verified_digest,
            factor_review=factor_review,
        )
    except _MALFORMED:
        raise ValueError("DAILY_PART2_INVALID") from None
