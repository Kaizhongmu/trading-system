"""D183–D194 conditional table. Unversioned M3 packages keep their original keys."""
from __future__ import annotations

from math import isfinite
from types import MappingProxyType

from .core import canonical, check, digest
from .kernel import gate_branch

VERSION = "conditional-lookup/1"
RANGES = MappingProxyType(
    dict(
        trend_strong=(1.5, 2.0),
        trend_weak=(1.1, 1.4),
        range_bound=(0.5, 0.8),
        event=(0.5, 0.7),
        no_dominant=(0.9, 1.1),
    )
)
UNIT = ("unclassified", "extreme_unclassified")
KEYS = frozenset((*RANGES, *UNIT, *("extreme_" + key for key in RANGES if key != "event")))


def formula(pseudocount):
    """Identity used by Learning, including the actual shrinkage and fallback, not a label."""
    # Event priority is applied before the extreme-quantile split, per Q29.
    return (
        f"{VERSION} a={float(pseudocount)!r}, z=signal/sigma, y=(actual-drift)/sigma. "
        "Base fits exclude extreme bins. Trend p>=0.6 strong iff abs(mu_id)>=0.5*sigma_day. "
        "Range p>=0.6, no dominant if max p<0.6 and max p-min p<=0.15. "
        "Fit only when sum(z*z)>0. "
        "g=clip((sum(z*y)+a)/(sum(z*z)+a),lo,hi). "
        "Event first (major news or p_event>=0.6), otherwise q_sigma>=0.9 uses "
        "max(0.5,0.8*g_base). Empty or zero-exposure state and unclassified use g=1. "
        "Ranges " + canonical(dict(RANGES)).decode()
    )


def branch(probabilities, *, major_news, q_sigma, mu_id_bps, sigma_day_bps):
    args = dict(major_news=major_news, mu_id_bps=mu_id_bps, sigma_day_bps=sigma_day_bps)
    key = gate_branch(probabilities, q_sigma=q_sigma, **args)
    if key != "extreme":
        return key
    return "extreme_" + gate_branch(probabilities, q_sigma=0, **args)


def check_table(table, pin):
    """Check every branch, including those not reachable on today's prior."""
    check(type(table) is dict and table.keys() == KEYS, "UNMAPPED_GATE")
    check(
        all(type(v) in (float, int) and isfinite(v) and 0.5 <= v <= 2 for v in table.values())
        and all(table[k] == 1 for k in UNIT),
        "GATE_VALUE",
    )
    for key, (lo, hi) in RANGES.items():
        g = table[key]
        check(g == 1 or lo <= g <= hi, "GATE_VALUE")
        if key != "event":
            high = table["extreme_" + key]
            # A measured no-dominant fit can also be exactly one.
            check((g == 1 and high == 1) or (lo <= g <= hi and high == max(0.5, 0.8 * g)), "GATE_EXTREME")
    check(digest(canonical(table)) == pin, "GATE_TABLE_PIN")


def approved(table, model, review):
    """Legacy grants are never upgraded by inference from the table shape."""
    grant = model["g"]
    if grant.get("table_version") != VERSION:
        return False
    check(
        grant["mode"] == "LOOKUP"
        and review
        and grant["validation_ref"] == review["evaluation"]["review_ref"],
        "GATE_VALIDATION",
    )
    check_table(table, grant["table_ref"])
    return True


def check_frozen(model, p):
    """Reconstruct both the regular and priority-news rows when consuming a stored issue."""
    mapping = model["conditional"]
    check(
        mapping["grant"]["mode"] == "LOOKUP" and mapping["grant"]["table_version"] == VERSION,
        "GATE_VALIDATION",
    )
    check_table(mapping["table"], mapping["grant"]["table_ref"])
    for major, key in ((False, "normal"), (True, "news")):
        name = branch(
            p["regime"],
            major_news=major,
            q_sigma=p["q_sigma"],
            mu_id_bps=p["mu_id_bps"],
            sigma_day_bps=p["sigma_day_bps"],
        )
        check(model[key] == [name, mapping["table"][name]], "SHADOW_FIT_CHANGED")
