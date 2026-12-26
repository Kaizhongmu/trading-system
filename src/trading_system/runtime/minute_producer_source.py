"""Translate a closed, authorized local export into M3 Communicate packets."""
from __future__ import annotations

import os
from pathlib import Path

from .. import minute_intake as intake
from ..core import canonical, check, decode, digest, instant, validate
from ..intraday import MinuteTape
from ..market_feed import _directory, _read, _save
from ..shadow_exchange import private_dir
from ..slots import MINUTE
from .book import ticker
from .minute_bridge import _name

_FIELDS = {
    "symbol",
    "kind",
    "exchange",
    "source_ref",
    "venue_scope",
    "currency",
    "price_basis",
    "adjustment_version",
    "corporate_action_as_of",
    "start",
    "end",
    "published_at",
    "is_final",
    "is_backfill",
    "halt_status",
    "open",
    "high",
    "low",
    "close",
    "volume",
}
_OPTIONAL = ("vwap", "spread_bps", "fixture")


def channels(home, day, pin, fixture, opening, context, root):
    """The submitter cannot bootstrap trust by hashing its own output."""
    try:
        with _directory(private_dir(Path(home))) as fd:
            profile = decode(_read(fd, "minute-producer.json")).get(day)
    except OSError:
        raise ValueError("PRODUCER_PROFILE_MISSING_OR_UNSAFE") from None
    check(
        type(profile) is dict
        and profile.keys() - {"layout"} == {"exports", "verification", "opening_pin"}
        and profile.get("layout", "combined") in ("combined", "by_symbol"),
        "PRODUCER_PROFILE",
    )
    try:
        origin, verifier = (private_dir(Path(profile[k])) for k in ("exports", "verification"))
    except OSError:
        raise ValueError("PRODUCER_CHANNEL_MISSING_OR_UNSAFE") from None
    check(len({root, origin, verifier}) == 3, "PRODUCER_CHANNELS")
    src, proof = (context.enter_context(_directory(p)) for p in (origin, verifier))
    try:
        raw = _read(proof, "opening.json")
    except OSError:
        raise ValueError("PRODUCER_OPENING_MISSING_OR_UNSAFE") from None
    check(digest(raw) == profile["opening_pin"], "PRODUCER_OPENING_PIN")
    start = decode(raw)
    check(
        start.keys()
        == {"approval", "fixture", "exports", "verification", "reviewer", "verified_at", "guard"}
        and start["approval"] == pin
        and start["fixture"] is fixture
        and start["exports"] == intake._location(src, origin)
        and start["verification"] == intake._location(proof, verifier)
        and intake._id(start["reviewer"])
        and start["reviewer"].casefold() not in ("data", "part2")
        and instant(start["verified_at"]) < opening,
        "PRODUCER_OPENING",
    )
    return src, proof, profile["opening_pin"], start, profile.get("layout", "combined")


def _packet(raw, key, plan, pin, session, end, fixture, received, generated):
    row = decode(raw)
    feed = plan["feeds"][key]
    equity = feed["kind"] == "equity"
    check(
        _FIELDS <= row.keys() <= _FIELDS.union(_OPTIONAL)
        and row.get("fixture", False) is fixture
        and row["symbol"] == key
        and row["is_final"] is True
        and row["is_backfill"] is False
        and all(
            row[k] == feed[k]
            for k in ("exchange", "source_ref", "venue_scope", "kind", "adjustment_version")
        )
        and row["currency"] == "USD"
        and row["price_basis"] == ("adjusted" if equity else "index_points")
        and (equity or row["corporate_action_as_of"] is None),
        "EXPORT_SCOPE",
    )
    check(
        instant(row["start"]) == end - MINUTE
        and instant(row["end"]) == end
        and end <= instant(row["published_at"]) <= received <= generated,
        "EXPORT_CLOCK",
    )
    if equity:
        check(instant(row["corporate_action_as_of"]) <= instant(row["published_at"]), "EXPORT_ADJUSTMENT")
    volume = row["volume"]
    if equity or volume is not None:
        check(
            type(volume) in (int, float) and 0 <= volume <= 2**63 - 1 and int(volume) == volume,
            "EXPORT_VOLUME",
        )
    values = {k: row.get(k) for k in ("open", "high", "low", "close", "volume", "vwap", "spread_bps")}
    when = generated.isoformat()
    bar = dict(
        instrument_id=key,
        kind=row["kind"],
        session_date=plan["session_date"],
        session="regular",
        bar_start=(end - MINUTE).isoformat(),
        bar_end=end.isoformat(),
        received_at=received.isoformat(),
        available_at=when,
        source_ref=row["source_ref"],
        venue_scope=row["venue_scope"],
        missing_fields=sorted(k for k, v in values.items() if v is None),
        currency=row["currency"],
        price_basis=row["price_basis"],
        adjustment_version=row["adjustment_version"],
        corporate_action_as_of=row["corporate_action_as_of"],
        halt_status=row["halt_status"],
        **values,
    )
    payload = canonical(bar)
    snapshot = digest(payload)
    # Validate one exported interval here. Only the stateful receiver certifies continuity.
    tape = MinuteTape(
        session,
        instrument_id=key,
        kind=feed["kind"],
        approved_sources=[feed["source_ref"]],
        as_of=plan["approved_at"],
    )
    tape.cursor = end - MINUTE
    tape.append(payload, expected_hash=snapshot, frozen_at=when)
    name = digest(canonical([pin, key, end.isoformat()]))
    env = dict(
        message_id=name,
        run_id=plan["run_id"],
        parent_run_id=None,
        producer="data",
        consumer="part2",
        message_type="markets.bar",
        schema_version="0.1.0",
        as_of=end.isoformat(),
        generated_at=when,
        ingested_at=when,
        available_at=when,
        effective_from=when,
        valid_until=plan["valid_until"],
        time_zone="America/New_York",
        calendar_version=plan["calendar_version"],
        versions=dict(
            data=plan["data_version"],
            code=plan["code_version"],
            model=None,
            prompt=None,
            factor=None,
            rules="LIVE-01",
            parameter="LIVE-01",
        ),
        input_snapshot_refs=[feed["source_ref"]],
        status="READY",
        reason_codes=[],
        missing_fields=[],
        quality_ref=None,
        is_backfill=False,
        is_shadow=True,
        review_ref=None,
        approval_ref=pin,
        depends_on=[],
        snapshot_hash=snapshot,
        payload_ref="local:" + snapshot,
    )
    validate("communicate.envelope", env)
    return name, payload, canonical(env)


def capture(fd, src, pin, opening_pin, plan, sessions, end, fixture, at):
    """Write the first observations once. Polls waiting for verification are read-only."""
    prefix = _name(end)
    try:
        return _read(fd, prefix + ".capture")
    except FileNotFoundError:
        pass
    files = {k: prefix + "." + ticker(k) + ".json" for k in plan["feeds"]}
    # No directory scan or read of another minute. An independently writing
    # source publishes each complete export by atomic rename.
    for filename in files.values():
        os.stat(filename, dir_fd=src, follow_symlinks=False)
    rows, received = {}, {}
    last = at
    for key, filename in files.items():
        rows[key] = _read(src, filename)
        observed = intake._now()
        check(observed >= last, "PRODUCER_CLOCK")
        received[key] = observed.isoformat()
        last = observed
    generated = intake._now()
    check(last <= generated < instant(plan["valid_until"]), "PRODUCER_CLOCK")
    packets = [
        _packet(raw, k, plan, pin, sessions[k], end, fixture, instant(received[k]), generated)
        for k, raw in rows.items()
    ]
    validated = intake._now()
    check(generated <= validated < instant(plan["valid_until"]), "PRODUCER_CLOCK")
    check(intake.latency_status(validated - end) == "READY", "LATE_MINUTE")
    for key, (name, payload, envelope) in zip(rows, packets):
        _save(fd, name + ".source", rows[key])
        _save(fd, name + ".bar", payload)
        _save(fd, name + ".envelope", envelope)
    os.fsync(fd)
    staged = intake._now()
    check(validated <= staged < instant(plan["valid_until"]), "PRODUCER_CLOCK")
    frozen = canonical(
        dict(
            approval=pin,
            opening=opening_pin,
            fixture=fixture,
            end=end.isoformat(),
            received=received,
            generated_at=generated.isoformat(),
            stored_at=staged.isoformat(),
            sources={k: digest(r) for k, r in rows.items()},
        )
    )
    _save(fd, prefix + ".capture", frozen)
    os.fsync(fd)
    return frozen


def verified(
    fd,
    src,
    proof,
    frozen,
    pin,
    opening_pin,
    start,
    plan,
    sessions,
    end,
    at,
    *,
    conversions=None,
    bound=None,
    reader=None,
):
    """Only pins supplied on the independent verification channel can reach the receiver."""
    read = reader or _read
    rec = decode(frozen)
    fixture = start["fixture"]
    keys = plan["feeds"].keys()
    check(
        rec.keys()
        == {"opening", "approval", "fixture", "end", "received", "generated_at", "stored_at", "sources"}
        and rec["approval"] == pin
        and rec["opening"] == opening_pin
        and rec["fixture"] is fixture
        and rec["end"] == end.isoformat()
        and rec["received"].keys() == rec["sources"].keys() == keys,
        "CAPTURE_CHANGED",
    )
    generated = instant(rec["generated_at"])
    staged = instant(rec["stored_at"])
    check(end <= generated <= staged <= at, "CAPTURE_CLOCK")
    try:
        raw = read(proof, _name(end) + ".verified")
    except FileNotFoundError:
        return None
    witness_pin = digest(raw)
    witness = decode(raw)
    check(
        witness.keys() == {"approval", "end", "reviewer", "capture", "verified_at", "envelopes"}
        and witness["approval"] == pin
        and witness["reviewer"] == start["reviewer"]
        and witness["end"] == end.isoformat()
        and witness["capture"] == digest(frozen)
        and witness["envelopes"].keys() == keys,
        "VERIFICATION_SCOPE",
    )
    check(staged <= instant(witness["verified_at"]) <= at, "VERIFICATION_CLOCK")
    for key in keys:
        raw = read(src, _name(end) + "." + ticker(key) + ".json")
        check(digest(raw) == rec["sources"][key], "EXPORT_CHANGED")
        # A restored session can have an entire day of opened exports.
        # Reuse only the deterministic transformation, keyed by its exact
        # immutable inputs. The decision, source, witness, output files and
        # sealed stream are always reopened, including after a successful preview.
        cache_key = None
        if conversions is not None and len(raw) <= 8192 and len(frozen) <= 8192:
            cache_key = (pin, opening_pin, key, end, fixture, canonical(sessions[key]), frozen, raw)
        converted = conversions.get(cache_key) if cache_key is not None else None
        if converted is None:
            converted = _packet(
                raw, key, plan, pin, sessions[key], end, fixture, instant(rec["received"][key]), generated
            )
            if cache_key is not None and len(conversions) < 3 * 390:
                conversions[cache_key] = converted
        name, payload, envelope = converted
        # For a restored batch this single read binds both the M3 receipt
        # and the independently reconstructed packet to the on-disk files.
        if bound is not None and key in bound:
            check(bound[key] == [envelope.decode(), payload.decode()], "MINUTE_CHANGED")
        check(
            read(fd, name + ".source") == raw
            and read(fd, name + ".bar") == payload
            and read(fd, name + ".envelope") == envelope,
            "PRODUCER_CHANGED",
        )
        check(witness["envelopes"][key] == digest(envelope), "UNVERIFIED_PACKET")
    return frozenset(witness["envelopes"].values()), witness["verified_at"], witness_pin
