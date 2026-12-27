"""D210 residual from a reviewed M2 exposure and three synchronous two-minute prices."""
from __future__ import annotations

from math import isfinite
import re

from .core import canonical, check, digest, instant
from .observations import log_bps
from .slots import MINUTE

NAME = "residual_bps"
METHOD = "cohort-overnight-residual/1"
ROLES = ("equity", "market", "sector")
BENCHMARKS = ROLES[1:]


def pin(x):
    return digest(canonical(x))


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def _hash(x):
    return type(x) is str and re.fullmatch("[0-9a-f]{64}", x)


def _ref(x):
    return type(x) is str and x and x.strip() == x


def binding(daily, mapping, review):
    """Reconstruct the model input from the actual prior, not model-supplied slopes.

    Mapping is a separate statement from the independently pinned opening file.
    Weekly cohort slopes describe overnight returns; they are not a fitted
    intraday regression. An ETF mapping is never an index observation.
    """
    check(
        type(mapping) is dict
        and set(mapping)
        == {"panel_ref", "list_version", "evidence", "known_at", "reviewed_at", "market", "sector"},
        "R02_RESIDUAL_MAPPING",
    )
    p = daily["prior"]
    b = daily["weekly"]["baseline"]
    s = daily["sources"]
    original = s["baseline"]
    check(
        b["instrument_id"] == p["instrument_id"]
        and b["baseline_id"] == p["baseline_id"]
        and original["snapshot_hash"] == pin(b)
        and original["payload_ref"] in daily["prior_envelope"]["input_snapshot_refs"]
        and instant(original["as_of"]) <= instant(original["effective_from"]) <= instant(p["cutoff_at"])
        and _hash(daily["weekly_receipt"]),
        "R02_RESIDUAL_BASELINE",
    )
    check(
        mapping["panel_ref"] == s["panel_ref"]
        and mapping["list_version"] == b["list_version"]
        and _hash(mapping["evidence"])
        and instant(mapping["known_at"]) <= instant(original["as_of"])
        and max(instant(original["effective_from"]), instant(daily["received_at"]))
        <= instant(mapping["reviewed_at"])
        <= instant(review["reviewed_at"]),
        "R02_RESIDUAL_MAPPING",
    )
    for role in BENCHMARKS:
        leg = mapping[role]
        check(
            type(leg) is dict
            and set(leg) == {"instrument_id", "kind", "price_basis", "source_ref"}
            and leg["instrument_id"]
            == review["feeds"][role]["instrument_id"]
            == review["roster"][p["instrument_id"]][role + "_index"]
            and leg["kind"] == role + "_index"
            and leg["price_basis"] == "index_points"
            and _ref(leg["source_ref"]),
            "R02_RESIDUAL_MAPPING",
        )
        check(_number(b["beta_" + role]["estimate"]), "R02_RESIDUAL_BASELINE")
    return dict(
        method=METHOD,
        prior_card_id=p["prior_card_id"],
        baseline_id=b["baseline_id"],
        beta_market=b["beta_market"],
        beta_sector=b["beta_sector"],
        source=original,
        mapping=mapping,
        weekly_receipt=daily["weekly_receipt"],
        panel_ref=s["panel_ref"],
        cohort_digest=s["cohort_digest"],
        weekly_input_digest=s["weekly_input_digest"],
        feeds=pin(review["feeds"]),
        roster=pin(review["roster"]),
    )


def validate(review, verified, session, clock):
    """All historical loadings have their own pre-open vintage and source."""
    profile = review["residual_profile"]
    check(
        type(profile) is dict
        and set(profile) - {"joins"} == {"basis", "history"}
        and verified
        and pin(profile["basis"]) == verified
        and profile["basis"]["method"] == METHOD
        and type(profile["history"]) is dict,
        "R02_RESIDUAL_BASELINE",
    )
    _connections(review)
    feeds = review["feeds"]
    by_day = {s["session_date"]: s for s in clock["sessions"] if s["open_at"]}
    scope = pin([METHOD, feeds])
    basis = profile["basis"]
    issued = {("prior", review["prior_envelope"]["snapshot_hash"]): session["session_date"]}
    for day, vintage in profile["history"].items():
        check(
            day in by_day
            and day < session["session_date"]
            and type(vintage) is dict
            and set(vintage)
            == {
                "day",
                "scope",
                "baseline_hash",
                "mapping_hash",
                "prior_hash",
                "available_at",
                "beta_market",
                "beta_sector",
            }
            and vintage["day"] == day
            and vintage["scope"] == scope
            and _hash(vintage["baseline_hash"])
            and _hash(vintage["mapping_hash"])
            and _hash(vintage["prior_hash"])
            and _number(vintage["beta_market"])
            and _number(vintage["beta_sector"])
            and instant(vintage["available_at"])
            <= instant(by_day[day]["open_at"])
            < instant(by_day[day]["close_at"])
            <= instant(review["fit_at"]),
            "R02_RESIDUAL_HISTORY",
        )
        values = (vintage["beta_market"], vintage["beta_sector"], vintage["mapping_hash"])
        if vintage["mapping_hash"] == basis["mapping"]["evidence"]:
            check(
                instant(basis["mapping"]["known_at"]) <= instant(vintage["available_at"]),
                "R02_RESIDUAL_HISTORY",
            )
        if vintage["baseline_hash"] == basis["source"]["snapshot_hash"]:
            check(
                instant(basis["source"]["effective_from"]) <= instant(vintage["available_at"])
                and values
                == (
                    basis["beta_market"]["estimate"],
                    basis["beta_sector"]["estimate"],
                    basis["mapping"]["evidence"],
                ),
                "R02_RESIDUAL_HISTORY",
            )
        check(
            issued.setdefault(vintage["baseline_hash"], values) == values
            and issued.setdefault(("prior", vintage["prior_hash"]), day) == day,
            "R02_RESIDUAL_HISTORY",
        )


def _adjacent_keys(review):
    approved = review["history"][NAME]
    return {k for k in approved if str((int(k) + 2) % 30) in approved}


def _connections(review):
    links = review["residual_profile"].get("joins", {})
    check(type(links) is dict and set(links) == _adjacent_keys(review), "R02_RESIDUAL_CONTINUITY")
    for v in links.values():
        check(
            type(v) is dict
            and set(v) == {"observations", "reopened"}
            and _hash(v["observations"])
            and type(v["reopened"]) is list
            and all(type(t) is str and instant(t).isoformat() == t for t in v["reopened"])
            and sorted(set(v["reopened"])) == v["reopened"],
            "R02_RESIDUAL_CONTINUITY",
        )


def continuity(points, review, offset, sessions):
    """Use the same pre-reviewed closes at both ends, without looking for a future delivery."""
    links = review["residual_profile"].get("joins", {})
    before = links.get(str((offset - 2) % 30))
    after = links.get(str(offset))
    if not before and not after:
        return
    trading = {s["session_date"]: s for s in sessions if s["open_at"]}
    incoming, outgoing, breaks = [], [], []
    reopened = set(after["reopened"]) if after else set()
    for p in points:
        day = p["session_date"]
        session = trading[day]
        end = instant(p["slot_end"])
        origin = end - 2 * MINUTE
        legs = p["residual"]["legs"]
        if before and origin > instant(session["open_at"]):
            if legs["equity"]["start_kind"] == "open":
                breaks.append(origin.isoformat())
            else:
                incoming.append(
                    [
                        day,
                        origin.isoformat(),
                        [[name, legs[name]["start_hash"], float(legs[name]["start"])] for name in ROLES],
                    ]
                )
        if after and end + 2 * MINUTE <= instant(session["close_at"]) and end.isoformat() not in reopened:
            outgoing.append(
                [
                    day,
                    end.isoformat(),
                    [[name, p["sources"][name]["sha256"], float(legs[name]["close"])] for name in ROLES],
                ]
            )
    if before:
        check(
            sorted(breaks) == before["reopened"] and pin(sorted(incoming)) == before["observations"],
            "R02_RESIDUAL_CONTINUITY",
        )
    if after:
        check(pin(sorted(outgoing)) == after["observations"], "R02_RESIDUAL_CONTINUITY")


def _value(legs, market, sector):
    moves = {key: log_bps(legs[key]["start"], legs[key]["close"]) for key in ROLES}
    return moves, moves["equity"] - market * moves["market"] - sector * moves["sector"]


def historical(point, review, opening, traces):
    """Prices are part of the witnessed historical panel. Never apply today's β."""
    basis = review["residual_profile"]["history"].get(point["session_date"])
    x = point["residual"]
    at = instant(point["slot_end"])
    count, tail = divmod(at - opening, MINUTE)
    check(
        basis
        and set(x) == {"exposure", "reset", "legs"}
        and not tail
        and count >= 2
        and x["exposure"] == pin(basis)
        and type(x["reset"]) is int
        and 0 <= x["reset"] <= count - 2
        and set(x["legs"]) == set(ROLES),
        "R02_RESIDUAL_HISTORY",
    )
    for role, leg in x["legs"].items():
        check(
            set(leg) == {"start", "close", "start_hash", "start_kind"}
            and _hash(leg["start_hash"])
            and leg["start_kind"] == ("open" if count - x["reset"] == 2 else "close")
            and _number(leg["start"])
            and _number(leg["close"])
            and leg["start"] > 0
            and leg["close"] > 0,
            "R02_RESIDUAL_HISTORY",
        )
        # An opening price belongs to the bar closing a minute after the
        # window starts. A previous close belongs to the bar ending at start.
        origin = at - (1 if leg["start_kind"] == "open" else 2) * MINUTE
        if role == "equity":
            # Intersecting reversal and residual panels share the same stock tape.
            start = at - 2 * MINUTE
            check(
                traces.setdefault(("ohlc", leg["start_kind"], start), leg["start"]) == leg["start"]
                and traces.setdefault(("ohlc", "close", at), leg["close"]) == leg["close"],
                "R02_RESIDUAL_HISTORY",
            )
        identity = (role, origin)
        sha = leg["start_hash"]
        check(
            traces.setdefault(sha, identity) == identity
            and traces.setdefault(("bar", identity), sha) == sha,
            "R02_RESIDUAL_HISTORY",
        )
    check(
        len(
            {v["start_hash"] for v in x["legs"].values()}
            | {v["sha256"] for v in point["sources"].values()}
        )
        == 6,
        "R02_RESIDUAL_HISTORY",
    )
    _, value = _value(x["legs"], basis["beta_market"], basis["beta_sector"])
    check(_number(point["value"]) and value == point["value"], "R02_RESIDUAL_HISTORY")


def observation(basis, panel, prior, end, reset, legs):
    opening = instant(prior["variance_shares"][0]["bucket_start"])
    count, tail = divmod(end - opening, MINUTE)
    check(
        not tail
        and count >= 2
        and count % 2 == 0
        and type(reset) is int
        and 0 <= reset <= count - 2
        and _hash(panel),
        "R02_RESIDUAL_CLOCK",
    )
    check(
        set(legs) == set(ROLES)
        and basis["prior_card_id"] == prior["prior_card_id"]
        and basis["baseline_id"] == prior["baseline_id"],
        "R02_RESIDUAL_BASELINE",
    )
    for leg in legs.values():
        check(
            set(leg) == {"start", "close", "start_hash", "stop_hash"}
            and _hash(leg["start_hash"])
            and _hash(leg["stop_hash"])
            and _number(leg["start"])
            and _number(leg["close"])
            and leg["start"] > 0
            and leg["close"] > 0,
            "R02_RESIDUAL_PRICES",
        )
    check(
        len({leg[k] for leg in legs.values() for k in ("start_hash", "stop_hash")}) == 6,
        "R02_RESIDUAL_PRICES",
    )
    moves, value = _value(legs, basis["beta_market"]["estimate"], basis["beta_sector"]["estimate"])
    result = dict(
        method=METHOD,
        symbol=prior["instrument_id"],
        day=prior["target_session"],
        slot=count // 2 - 1,
        start=(end - 2 * MINUTE).isoformat(),
        end=end.isoformat(),
        start_kind="open" if count - reset == 2 else "close",
        reset=reset,
        prior_card_id=prior["prior_card_id"],
        baseline_id=basis["baseline_id"],
        basis_ref=pin(basis),
        panel=panel,
        legs=legs,
        moves=moves,
        residual_bps=value,
    )
    return dict(result, reference=pin(result))


def from_tapes(review, prior, tapes, end):
    """Use the post-reset clock for all three legs, not the independent Q33 return."""
    eq = tapes[0]
    first = len(eq._rows) - eq._reset == 2
    start_index = -2 if first else -3
    legs = {}
    for role, t in zip(ROLES, tapes, strict=True):
        row = t._rows[start_index]
        legs[role] = dict(
            start=row["open" if first else "close"],
            close=t._rows[-1]["close"],
            start_hash=t._refs[start_index][1],
            stop_hash=t._refs[-1][1],
        )
    key = str((len(eq._rows) - 2) % 30)
    return observation(
        review["residual_profile"]["basis"], review["history"][NAME].get(key), prior, end, eq._reset, legs
    )


def checked(day, record):
    items = [r for r in record["features"]["factors"] if r["factor_id"] == NAME]
    if "residual_basis" not in day:
        check(not items and "residual" not in record, "R02_RESIDUAL_BASELINE")
        return
    check(len(items) == 1, "R02_RESIDUAL_SCOPE")
    basis = day["residual_basis"]
    obs = record["residual"]
    entry = items[0]
    end = instant(record["end"])
    check(
        basis["source"] == day["sources"]["baseline"]
        and basis["source"]["snapshot_hash"] == pin(day["weekly"]["baseline"])
        and basis["weekly_receipt"] == day["weekly_receipt"]
        and basis["feeds"] == pin(day["feeds"])
        and all(basis["beta_" + k] == day["weekly"]["baseline"]["beta_" + k] for k in BENCHMARKS),
        "R02_RESIDUAL_BASELINE",
    )
    check(
        obs
        == observation(
            basis,
            day["residual_panels"][str(2 * record["slot"] % 30)],
            day["prior"],
            end,
            obs["reset"],
            obs["legs"],
        )
        and obs["slot"] == record["slot"]
        and obs["reference"] in record["proof"]["approved_refs"]
        and instant(entry["source_bar_end"]) == instant(entry["effective_from"]) == end
        and entry["value"]["transform"] == "WINSOR_Z"
        and _number(entry["value"]["raw"])
        and entry["value"]["raw"] == obs["residual_bps"]
        and all(
            obs["legs"][k]["stop_hash"] == record["anchors"][k]["bar_hash"]
            and obs["legs"][k]["close"] == record["anchors"][k]["close"]
            for k in ROLES
        ),
        "R02_RESIDUAL_REFERENCE",
    )
