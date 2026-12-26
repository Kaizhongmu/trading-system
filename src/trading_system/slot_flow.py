"""D289. A tick-rule primary series separately approved from the D244 comparator."""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isfinite
import re

from .core import canonical, check, decode, digest, instant
from .flow import choose_flow
from .slots import MINUTE

NAME = "signed_volume"
METHOD = "reviewed-tick-rule/1"
MODE = "SIGNED_VOLUME_PROXY"
PURPOSE = "M3_FACTOR"
KIND = "trade"
REVIEW = "reviewed-flow-factor/1"
LIMIT = timedelta(seconds=7)


def pin(x):
    return digest(canonical(x))


def _id(x):
    return type(x) is str and bool(x) and x.strip() == x


def _hash(x):
    return _id(x) and re.fullmatch("[0-9a-f]{64}", x) is not None


def series(profile, feeds):
    # The weekly fit and daily approval may change. Never mix feed identities
    # or an event series with a minute approximation or a quote series.
    return pin(
        [
            METHOD,
            NAME,
            KIND,
            profile["instrument_id"],
            profile["venue_scope"],
            profile["source_ref"],
            feeds,
            2,
        ]
    )


def validate(review, authority):
    p = review.get("flow_profile")
    if p is None and "flow_profile" not in review:
        check(authority is None, "R02_FLOW_AUTHORITY")
        return
    check(
        type(p) is dict
        and set(p)
        == {
            "method",
            "factor_id",
            "purpose",
            "instrument_id",
            "venue_scope",
            "source_ref",
            "permission",
            "series_ref",
            "training_ref",
        }
        and p["purpose"] == PURPOSE
        and p["method"] == METHOD
        and p["factor_id"] == NAME
        and p["instrument_id"] == review["feeds"]["equity"]["instrument_id"]
        and _id(p["source_ref"])
        and _id(p["venue_scope"])
        and _hash(p["permission"])
        and p["series_ref"] == series(p, review["feeds"])
        and p["training_ref"] == pin([METHOD, p["series_ref"], review["training_digest"]])
        and pin(p) == authority,
        "R02_FLOW_AUTHORITY",
    )


def needed(profile, index):
    return profile is not None and index > 0


def _total(profile, evidence, end, origin, minute, cutoff):
    trades = evidence.get("trades")
    manifest = evidence["manifests"].get(KIND)
    check(
        type(trades) is list
        and trades
        and type(manifest) is list
        and len(manifest) == 3
        and manifest[:2] == [profile["venue_scope"], profile["source_ref"]]
        and type(manifest[2]) is list
        and _id(evidence["verified_ref"])
        and evidence["instrument_id"] == profile["instrument_id"]
        and evidence["minute_ref"] == minute
        and instant(evidence["slot_end"]) == end,
        "R02_FLOW_SOURCE",
    )
    posted = instant(evidence["available_at"])
    received = instant(evidence["transport_at"])
    check(end <= posted <= received <= cutoff <= end + LIMIT, "R02_FLOW_CLOCK")
    check(origin < end - 2 * MINUTE, "FLOW_NO_ANCHOR")
    # The quote side, even if present, belongs to the independent control.
    # Use the provider publication as the freeze. No event made available
    # after that time can have been included in the original packet.
    result = choose_flow(
        instrument_id=profile["instrument_id"],
        slot_end=end.isoformat(),
        slot_minutes=2,
        valid_from=origin.isoformat(),
        frozen_at=evidence["available_at"],
        manifests={KIND: manifest},
        quotes=[],
        trades=[r.encode() for r in trades],
    )
    check(result["ofi_mode"] == MODE and isfinite(result["value"]), "R02_FLOW_TAPE")
    return result["value"]


def historical(point, profile, opening):
    end = instant(point["slot_end"])
    prior = point["flow"]
    if point["value"] is None:
        check(prior is None, "R02_FLOW_HISTORY")
        return
    check(
        type(prior) is dict
        and set(prior) == {"evidence", "valid_from", "review"}
        and opening <= instant(prior["valid_from"]) < end - 2 * MINUTE
        and (instant(prior["valid_from"]) - opening) % MINUTE == timedelta(0),
        "R02_FLOW_HISTORY",
    )
    q = prior["evidence"]
    check(
        prior["review"] == pin([METHOD, profile["series_ref"], prior["valid_from"], q]),
        "R02_FLOW_HISTORY",
    )
    value = _total(
        profile,
        q,
        end,
        instant(prior["valid_from"]),
        point["sources"]["equity"]["sha256"],
        instant(point["available_at"]),
    )
    check(type(point["value"]) in (int, float) and point["value"] == value, "R02_FLOW_HISTORY")


def observation(profile, packet, *, day, index, end, opening, reset, minute, cutoff, panel):
    from .runtime.signal_plan import first_slot

    check(
        type(index) is int
        and type(reset) is int
        and 0 <= reset
        and opening + (index + 1) * 2 * MINUTE == end
        and index >= first_slot("ofi", 2, reset),
        "FLOW_NO_ANCHOR",
    )
    check(type(packet) is dict and set(packet) == {"evidence", "proof"}, "R02_FLOW_SOURCE")
    evidence = packet["evidence"]
    proof = packet["proof"]
    origin = opening + reset * MINUTE
    value = _total(profile, evidence, end, origin, minute, cutoff)
    record = {k: v for k, v in evidence.items() if k not in ("minute_ref", "transport_at")}
    check(
        type(proof) is dict
        and set(proof)
        == {
            "schema",
            "fixture",
            "opening_pin",
            "reviewer",
            "day",
            "symbol",
            "slot",
            "purpose",
            "series_ref",
            "review_ref",
            "complete",
            "verified_at",
            "payload",
        }
        and proof["schema"] == REVIEW
        and proof["purpose"] == PURPOSE
        and type(proof["fixture"]) is bool
        and _hash(proof["opening_pin"])
        and _id(proof["reviewer"])
        and proof["day"] == day
        and proof["symbol"] == profile["instrument_id"]
        and type(proof["slot"]) is int
        and proof["slot"] == index
        and proof["complete"] is True
        and proof["series_ref"] == profile["series_ref"]
        and proof["review_ref"] == evidence["verified_ref"]
        and pin(dict(record=record, minute_ref=minute)) == proof["payload"]
        and instant(evidence["available_at"]) <= instant(proof["verified_at"]),
        "R02_FLOW_PROOF",
    )
    # A file can appear between the recorded poll and the actual read.
    # Only a fully bound, in-window proof may be reconsidered on a later poll.
    verified = instant(proof["verified_at"])
    check(verified <= end + LIMIT, "R02_FLOW_CLOCK")
    check(verified <= cutoff, "R02_FLOW_PENDING")
    manifest = evidence["manifests"][KIND][2]
    ticks = [decode(q.encode()) for q in evidence["trades"]]
    window = [q for q in ticks if instant(q["exchange_at"]) >= end - 2 * MINUTE]
    volume = fsum(q["size"] for q in window)
    check(isfinite(volume) and abs(value) <= volume, "R02_FLOW_TAPE")
    item = dict(
        method=METHOD,
        mode=MODE,
        factor_id=NAME,
        day=day,
        slot=index,
        profile=pin(profile),
        start=(end - 2 * MINUTE).isoformat(),
        end=end.isoformat(),
        valid_from=origin.isoformat(),
        symbol=profile["instrument_id"],
        source=profile["source_ref"],
        venue=profile["venue_scope"],
        series=profile["series_ref"],
        panel=panel,
        minute=minute,
        tape=pin(manifest),
        count=len(manifest),
        anchor=manifest[0],
        anchor_at=ticks[0]["exchange_at"],
        last_at=window[-1]["exchange_at"],
        trades=len(window),
        volume=volume,
        raw=value,
        provider_at=evidence["available_at"],
        received_at=evidence["transport_at"],
        sampled_at=cutoff.isoformat(),
        proof=proof,
    )
    return dict(item, reference=pin(item))


def from_tapes(review, prior, equity, end, at, packet):
    opening = instant(prior["variance_shares"][0]["bucket_start"])
    index = (end - opening) // (2 * MINUTE) - 1
    return observation(
        review["flow_profile"],
        packet,
        day=prior["target_session"],
        index=index,
        end=end,
        opening=opening,
        reset=equity._reset,
        minute=equity._refs[-1][1],
        cutoff=instant(at),
        panel=review["history"][NAME].get(str(2 * index % 30)),
    )


def checked(row, rec):
    f = rec["features"]
    forecast = rec["forecast"]
    factors = {a["factor_id"]: a["value"] for a in f["factors"]}
    profile = row.get("flow_profile")
    if profile is None:
        check(
            NAME not in factors
            and "primary_flow" not in rec
            and f["ofi_mode"] == forecast["ofi_mode"] == "MISSING",
            "R02_FLOW_AUTHORITY",
        )
        return
    item = factors[NAME]
    check(profile["series_ref"] == series(profile, row["feeds"]), "R02_FLOW_SOURCE")
    if not needed(profile, rec["slot"]):
        check(
            f["ofi_mode"] == forecast["ofi_mode"] == "MISSING"
            and "primary_flow" not in rec
            and NAME in rec["application"]["waiting"]
            and item["transform"] == "MISSING",
            "FLOW_NO_ANCHOR",
        )
        return
    obs = rec["primary_flow"]
    proof = obs["proof"]
    check(
        obs["reference"]
        == pin({k: v for k, v in obs.items() if k != "reference"})
        == f["order_flow_quality_ref"]
        and obs["reference"] in rec["proof"]["approved_refs"]
        and obs["slot"] == rec["slot"]
        and obs["end"] == rec["end"]
        and obs["day"] == row["day"]
        and obs["symbol"] == row["symbol"]
        and obs["minute"] == rec["anchors"]["equity"]["bar_hash"]
        and obs["panel"] == row["flow_panels"][str(2 * rec["slot"] % 30)]
        and obs["profile"] == pin(profile)
        and obs["method"] == METHOD
        and obs["factor_id"] == NAME
        and obs["venue"] == profile["venue_scope"]
        and obs["source"] == profile["source_ref"]
        and proof["reviewer"] == row["reviewer"]
        and proof["opening_pin"] == row["opening_pin"]
        and proof["fixture"] is rec["proof"]["fixture"]
        and obs["series"] == profile["series_ref"] == item["reference_ref"]
        and obs["raw"] == item["raw"]
        and item["transform"] == "WINSOR_Z"
        and forecast["ofi_mode"] == f["ofi_mode"] == obs["mode"] == MODE
        and instant(obs["sampled_at"])
        == instant(f["received_at"])
        <= instant(f["available_at"])
        <= instant(rec["proof"]["verified_at"]),
        "R02_FLOW_CHANGED",
    )
