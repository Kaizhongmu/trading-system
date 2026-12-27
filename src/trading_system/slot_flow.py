"""D289. Individually reviewed primary series, separate from the D244 comparator."""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isfinite
import re
from typing import NamedTuple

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
OFI = "primary_ofi"
QUOTE_METHOD = "reviewed-best-quotes/1"
QUOTES = "best_quotes"
TRUE = "TRUE_OFI"
FACTORS = (NAME, OFI)


class Route(NamedTuple):
    factor: str
    method: str
    kind: str
    field: str
    mode: str
    series_key: str


TICKS = Route(NAME, METHOD, KIND, "trades", MODE, "trade_series")
BOOK = Route(OFI, QUOTE_METHOD, QUOTES, "quotes", TRUE, "primary_ofi_series")


def route(profile):
    check(type(profile) is dict, "R02_FLOW_AUTHORITY")
    for selected in (TICKS, BOOK):
        if (profile.get("method"), profile.get("factor_id")) == (selected.method, selected.factor):
            return selected
    raise ValueError("R02_FLOW_AUTHORITY")


def panel_identity(row):
    profile = row.get("flow_profile")
    if profile is None:
        return {}
    return {route(profile).series_key: profile["series_ref"]}


def matches_panel(row, panel):
    return panel_identity(row) == {k: panel[k] for k in (TICKS.series_key, BOOK.series_key) if k in panel}


def pin(x):
    return digest(canonical(x))


def _id(x):
    return type(x) is str and bool(x) and x.strip() == x


def _hash(x):
    return _id(x) and re.fullmatch("[0-9a-f]{64}", x) is not None


def series(profile, feeds):
    # The weekly fit and daily approval may change. Never mix feed identities
    # or an event series with a minute approximation or a quote series.
    selected = route(profile)
    return pin(
        [
            selected.method,
            selected.factor,
            selected.kind,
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
        and route(p).factor == p["factor_id"]
        and p["instrument_id"] == review["feeds"]["equity"]["instrument_id"]
        and _id(p["source_ref"])
        and _id(p["venue_scope"])
        and _hash(p["permission"])
        and p["series_ref"] == series(p, review["feeds"])
        and p["training_ref"] == pin([p["method"], p["series_ref"], review["training_digest"]])
        and pin(p) == authority,
        "R02_FLOW_AUTHORITY",
    )


def needed(profile, index):
    return profile is not None and index > 0


def _total(profile, evidence, end, origin, minute, cutoff):
    selected = route(profile)
    events = evidence.get(selected.field)
    manifest = evidence["manifests"].get(selected.kind)
    check(
        type(events) is list
        and events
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
    # Supply only the independently authorized stream to the calculator.
    # Use the provider publication as the freeze. No event made available
    # after that time can have been included in the original packet.
    raw = [r.encode() for r in events]
    result = choose_flow(
        instrument_id=profile["instrument_id"],
        slot_end=end.isoformat(),
        slot_minutes=2,
        valid_from=origin.isoformat(),
        frozen_at=evidence["available_at"],
        manifests={selected.kind: manifest},
        quotes=raw if selected is BOOK else [],
        trades=raw if selected is TICKS else [],
    )
    check(result["ofi_mode"] == selected.mode and isfinite(result["value"]), "R02_FLOW_TAPE")
    if selected is BOOK:
        # Also check earlier pre-window quotes, even if they do not enter a delta.
        for line in raw:
            q = decode(line)
            check(q["bid_price"] <= q["ask_price"], "R02_FLOW_TAPE")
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
        prior["review"] == pin([profile["method"], profile["series_ref"], prior["valid_from"], q]),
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
    selected = route(profile)
    manifest = evidence["manifests"][selected.kind][2]
    ticks = [decode(q.encode()) for q in evidence[selected.field]]
    window = [q for q in ticks if instant(q["exchange_at"]) >= end - 2 * MINUTE]
    if selected is TICKS:
        volume = fsum(q["size"] for q in window)
        check(isfinite(volume) and abs(value) <= volume, "R02_FLOW_TAPE")
        details = dict(trades=len(window), volume=volume)
    else:
        anchor = ticks[-len(window) - 1]
        details = dict(
            updates=len(window),
            prior_at=anchor["exchange_at"],
            prior_quote=manifest[-len(window) - 1],
            last_quote=manifest[-1],
        )
    item = dict(
        method=selected.method,
        mode=selected.mode,
        factor_id=selected.factor,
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
        **details,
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
        panel=review["history"][review["flow_profile"]["factor_id"]].get(str(2 * index % 30)),
    )


def checked(row, rec):
    f = rec["features"]
    forecast = rec["forecast"]
    factors = {a["factor_id"]: a["value"] for a in f["factors"]}
    profile = row.get("flow_profile")
    if profile is None:
        check(
            not set(FACTORS).intersection(factors)
            and "primary_flow" not in rec
            and f["ofi_mode"] == forecast["ofi_mode"] == "MISSING",
            "R02_FLOW_AUTHORITY",
        )
        return
    selected = route(profile)
    check(set(FACTORS).intersection(factors) == {selected.factor}, "R02_FLOW_AUTHORITY")
    item = factors[selected.factor]
    check(profile["series_ref"] == series(profile, row["feeds"]), "R02_FLOW_SOURCE")
    if not needed(profile, rec["slot"]):
        check(
            f["ofi_mode"] == forecast["ofi_mode"] == "MISSING"
            and "primary_flow" not in rec
            and selected.factor in rec["application"]["waiting"]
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
        and obs["method"] == selected.method
        and obs["factor_id"] == selected.factor
        and obs["venue"] == profile["venue_scope"]
        and obs["source"] == profile["source_ref"]
        and proof["reviewer"] == row["reviewer"]
        and proof["opening_pin"] == row["opening_pin"]
        and proof["fixture"] is rec["proof"]["fixture"]
        and obs["series"] == profile["series_ref"] == item["reference_ref"]
        and obs["raw"] == item["raw"]
        and item["transform"] == "WINSOR_Z"
        and forecast["ofi_mode"] == f["ofi_mode"] == obs["mode"] == selected.mode
        and instant(obs["sampled_at"])
        == instant(f["received_at"])
        <= instant(f["available_at"])
        <= instant(rec["proof"]["verified_at"]),
        "R02_FLOW_CHANGED",
    )
