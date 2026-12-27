"""D290. Same position on the previous twenty sessions of this length."""
from __future__ import annotations

from math import fsum, isfinite

from .core import canonical, check, decode, digest, instant
from .observations import volume_ratio
from .sessions import trading_days
from .slots import MINUTE, HORIZON

NAME = "volume_ratio"
METHOD = "same-slot-volume/1"
DAYS = 20


def valid_quantity(x):
    return type(x) in (float, int) and isfinite(x) and x >= 0


def validate_profile(review, session, clock):
    """Date selection precedes checking for missing values. Never skip a hole."""
    profile = review["volume_profile"]
    check(
        type(profile) is dict
        and set(profile) == {"basis", "days", "slots"}
        and profile["basis"] == METHOD
        and type(profile["slots"]) is dict,
        "R02_VOLUME_PROFILE",
    )
    dates = trading_days(clock["sessions"], review["fit_at"])
    calendar = {d["session_date"]: d for d in clock["sessions"]}
    opening, close = instant(session["open_at"]), instant(session["close_at"])
    check(
        dates[-1] == session["session_date"]
        and calendar[dates[-1]]["calendar_version"] == session["calendar_version"]
        and instant(calendar[dates[-1]]["open_at"]) == opening
        and instant(calendar[dates[-1]]["close_at"]) == close,
        "R02_VOLUME_SCOPE",
    )
    days = [
        d
        for d in dates[:-1]
        if instant(calendar[d]["close_at"]) - instant(calendar[d]["open_at"]) == close - opening
    ][-DAYS:]
    check(
        len(days) == DAYS
        and days == profile["days"]
        and all(instant(calendar[d]["close_at"]) <= instant(review["fit_at"]) for d in days),
        "R02_VOLUME_DATES",
    )
    allowed = {str(i) for i in range((close - opening - HORIZON) // (2 * MINUTE))}
    for key, values in profile["slots"].items():
        check(
            key in allowed
            and str(int(key) * 2 % 30) in review["history"][NAME]
            and type(values) is list
            and len(values) == DAYS
            and all(x is None or valid_quantity(x) for x in values),
            "R02_VOLUME_PROFILE",
        )


def window(review, prior, end):
    """Bind the full slot, not just the offset within a Fourier phase."""
    start = instant(prior["variance_shares"][0]["bucket_start"])
    elapsed, tail = divmod(end - start, 2 * MINUTE)
    check(not tail and elapsed > 0, "R02_VOLUME_SCOPE")
    index = elapsed - 1
    profile = review["volume_profile"]
    return dict(
        basis=METHOD,
        symbol=prior["instrument_id"],
        day=prior["target_session"],
        prior_card_id=prior["prior_card_id"],
        slot=index,
        end=end.isoformat(),
        feed=review["feeds"]["equity"],
        days=profile["days"],
        values=profile["slots"].get(str(index)),
        panel=review["history"][NAME].get(str(index * 2 % 30)),
    )


def reference(calendar, baseline):
    return digest(canonical([METHOD, calendar, baseline]))


def quantities(review, sessions, offset):
    """Cross-check the overlapping raw days at the exact slot, including zero prints."""
    profile = review["volume_profile"]
    calendar = {s["session_date"]: s for s in sessions}
    result = {}
    for slot, values in profile["slots"].items():
        if int(slot) * 2 % 30 == offset:
            previous = []
            for day, v in zip(profile["days"], values, strict=True):
                at = instant(calendar[day]["open_at"]) + (int(slot) + 1) * 2 * MINUTE
                # Older unobserved volumes are nonnegative. The observed
                # subset of the previous 20 gives a lower bound on the mean.
                if v is not None:
                    result[day, at] = (v, fsum(previous) / DAYS)
                    previous.append(v)
    return result


def denominator(baseline):
    values = baseline["values"]
    check(
        type(values) is list and len(values) == DAYS and all(map(valid_quantity, values)),
        "R02_VOLUME_MISSING",
    )
    average = fsum(values) / DAYS
    check(average > 0 and isfinite(average), "R02_VOLUME_ZERO_MEAN")
    return average


def observation(review, prior, end, minutes, calendar):
    """Minute bytes have passed the three-source comparison, including quantities."""
    baseline = window(review, prior, end)
    mean = denominator(baseline)
    equity = minutes["equity"][-2:]
    current = [decode(o["raw"].encode())["volume"] for o in equity]
    check(len(current) == 2 and all(map(valid_quantity, current)), "R02_VOLUME_CURRENT")
    amount = fsum(current)
    return dict(
        baseline=baseline,
        reference=reference(calendar, baseline),
        volume=amount,
        mean=mean,
        ratio=volume_ratio(amount, baseline["values"]),
        inputs=[o["sha256"] for o in equity],
    )


def checked(day, record):
    """On historical read and settlement require the exact pre-issue baseline and receipt."""
    factors = [f for f in record["features"]["factors"] if f["factor_id"] == NAME]
    if not factors:
        check("volume" not in record, "R02_VOLUME_SCOPE")
        return
    (factor,) = factors
    obs = record["volume"]
    b = obs["baseline"]
    mean = denominator(b)
    end = instant(record["end"])
    check(
        b["basis"] == METHOD
        and b["symbol"] == day["symbol"]
        and b["day"] == day["day"]
        and type(b["slot"]) is int
        and b["slot"] == record["slot"]
        and instant(b["end"]) == end
        and b["prior_card_id"] == day["prior"]["prior_card_id"]
        and b["feed"] == day["feeds"]["equity"]
        and obs["reference"] == reference(day["calendar_version"], b)
        and obs["reference"] in record["proof"]["approved_refs"]
        and len(obs["inputs"]) == 2
        and obs["inputs"][-1] == record["anchors"]["equity"]["bar_hash"]
        and valid_quantity(obs["volume"])
        and valid_quantity(obs["mean"])
        and valid_quantity(obs["ratio"])
        and obs["mean"] == mean
        and obs["ratio"] == factor["value"]["raw"] == volume_ratio(obs["volume"], b["values"])
        and factor["value"]["transform"] == "WINSOR_Z"
        and instant(factor["source_bar_end"]) == instant(factor["effective_from"]) == end,
        "R02_VOLUME_REFERENCE",
    )
