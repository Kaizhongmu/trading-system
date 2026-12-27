"""Static exchange-open warm-up boundaries shared by research and scoring."""
from __future__ import annotations

from functools import lru_cache

from ..core import check, instant
from ..slot_candles import minimum_bars
from .. import slot_reversal
from .signal_factors import number, pin, value
from .study_map import CONFIRM

POLICY = "open-clock/1"


@lru_cache(maxsize=512)
def first_slot(name, width, restart=0):
    """Zero-based first possible slot. Only the live path passes a restart."""
    check(type(width) is int and width in (1, 2, 3, 6), "SLOT_WIDTH")
    check(type(restart) is int and restart >= 0, "INTERRUPTION")
    if "_x_" in name:
        return max(first_slot(part, width, restart) for part in name.split("_x_"))

    def aligned(period):
        # Whole candles remain on the exchange-open grid after a halt.
        return ((restart + period - 1) // period) * period

    if term := slot_reversal.definition(name):
        return term.first(width, restart)
    minimum = restart + width
    if name in ("ofi", "primary_ofi"):
        # The prior quote must precede the slot start but not the last restart.
        minimum += 1
    for period in (2, 6, 12):
        if name.startswith(f"c{period}_"):
            count = minimum_bars(name.partition("_")[2])
            minimum = max(minimum, aligned(period) + count * period)
    if name.startswith("candle_2m."):
        minimum = max(minimum, aligned(2) + 2 * minimum_bars(name.partition(".")[2]))
    for horizon in (5, 15, 30):
        if name in (f"momentum_{horizon}m", f"momentum_{horizon}m_bps"):
            minimum = max(minimum, restart + horizon)
    if name == "ma10_distance":
        minimum = aligned(width) + 10 * width
    if name in CONFIRM:
        size = CONFIRM[name][0]
        # ATR includes the first long candle in a three-bar pattern. For
        # shorter patterns the trend must end before formation. A confirming
        # close is usable only at the first strictly later decision.
        prior = 13 if size == 3 else 14
        minimum = max(minimum, aligned(2) + 2 * (prior + size + 1) + 1)
    return (minimum - 1) // width


def planned(p, names):
    if not names:
        return True
    width = p["row"]["features"]["scope"][3]
    return all(p["slot"] >= first_slot(name, width) for name in names)


def complete_day(points):
    """The full scheduled ledger includes every opening drift observation."""
    if not points:
        return False
    f = points[0].get("row", {}).get("features", {})
    if "duration" not in f:  # Compact numerical panels, already split by day.
        return True
    count = (f["duration"] - 6) // f["scope"][3]
    return len(points) == count and all(
        p["slot"] == slot and not p["row"]["features"]["quality"].get("restart_minute")
        for slot, p in enumerate(points)
    )


def _names(fit):
    regimes = fit.get("regimes") or {}
    inferred = set(regimes.get("trend", {}))
    names = fit.get("factors", sorted(inferred))
    check(len(names) == len(set(names)) and (not regimes or set(names) == inferred), "MODEL_FACTOR_SET")
    return names


def comparison_plan(names, width, *, policy="research-ofi/1"):
    """Freeze the common horizon before looking at returns or missing quotes."""
    anchor = first_slot("ofi", width)
    start = max([anchor, *(first_slot(k, width) for k in names)])
    return dict(
        policy=policy,
        first_slot=start,
        anchor=anchor,
        regular=(390 - 6) // width - start,
        early_close=(210 - 6) // width - start,
        reason="FLOW_NO_ANCHOR",
    )


def schedule(names, comparison, width, *, paired=None):
    factors = {k: first_slot(k, width) for k in names}
    shadow = {k: first_slot(k, width) for k in comparison}
    first = max(factors.values(), default=0)
    plan = dict(
        policy=POLICY,
        width=width,
        factors=factors,
        shadow=shadow,
        first_factor_slot=first,
        first_pair_slot=max(first, max(shadow.values(), default=0)),
    )
    if paired is not None:
        expected = comparison_plan([*factors, *shadow], width)
        check(pin(paired) == pin(expected), "INVALID_COMPARISON_PLAN")
        plan.update(first_pair_slot=expected["first_slot"], comparison_plan=expected)
    return plan


def frozen_plan(fit, shadow, width):
    return schedule(
        _names(fit),
        _names(shadow["fit"]) if shadow else (),
        width,
        paired=shadow.get("comparison_plan") if shadow else None,
    )


def slot_fields(plan, slot):
    waiting = sorted(k for k, start in plan["factors"].items() if slot < start)
    contender = sorted(k for k, start in plan["shadow"].items() if slot < start)
    return dict(
        forecast_factors=sorted(plan["factors"]),
        shadow_factors=sorted(plan["shadow"]),
        warmup_factors=waiting,
        shadow_warmup_factors=contender,
        first_factor_slot=plan["first_factor_slot"],
        first_pair_slot=plan["first_pair_slot"],
        factor_applicable=not waiting,
        pair_applicable=slot >= plan["first_pair_slot"],
        **({"comparison_plan": plan["comparison_plan"]} if "comparison_plan" in plan else {}),
        plan_digest=pin(plan),
    )


def check_warmup(f, raw, z, plan, slot):
    """Only an unmet clock can justify the drift branch, never a feed gap."""
    width = plan["width"]
    feeds = f["quality"].get("feeds", {})
    check(
        not f["quality"]["restart_minute"]
        and not f["quality"].get("global_stop")
        and set(feeds) == {"symbol", "market", "sector"}
        and all(
            feed["bars"] == (slot + 1) * width
            and feed["end"] == f["slot_end"]
            and instant(f["slot_end"]) <= instant(feed["available_at"]) <= instant(f["available_at"])
            for feed in feeds.values()
        )
        and all(
            number(raw.get(k)) for k in ("volume", "market_bps", "sector_bps", "slot_bps", "residual_bps")
        )
        and raw["volume"] >= 0
        and number(f["r_sofar_bps"])
        and number(f["close"])
        and f["close"] > 0,
        "WARMUP_INPUTS",
    )
    for name, first in plan["factors"].items():
        if slot >= first:
            check(number(z.get(name)), "FACTOR_NOT_READY")
        # An interaction cannot hide a missing operand which is already due.
        for term in name.split("_x_"):
            if slot >= first_slot(term, width):
                x = value(raw, term)
                check(type(x) is bool or number(x), "FACTOR_NOT_READY")
            elif term in CONFIRM and (slot + 1) * width >= 2:
                check(number(raw.get("c2_body_ratio")), "FACTOR_NOT_READY")


def verify_issue(pred, features, width, baseline):
    """Reject a later missing value relabeled as an opening warm-up."""
    if "model_used" not in pred:
        check(
            not {"plan_digest", "warmup_factors", "factor_applicable", "pair_applicable"}.intersection(
                pred
            ),
            "INCOMPLETE_WARMUP_PLAN",
        )
        return None
    slot = pred["slot"]
    plan = schedule(
        pred["forecast_factors"], pred["shadow_factors"], width, paired=pred.get("comparison_plan")
    )
    expected = slot_fields(plan, slot)
    check(
        all(type(pred[k]) is type(v) and pred[k] == v for k, v in expected.items()), "INVALID_WARMUP_PLAN"
    )
    check(expected["pair_applicable"] or pred.get("shadow") is None, "EARLY_SHADOW")
    from .candle_signal import component

    candle = component(features, pred.get("sigma_bps")) if expected["factor_applicable"] else None
    if candle is not None:
        check(
            number(pred.get("candle_bps"))
            and pred["candle_bps"] == pred["gate"] * candle
            and pred["drift"] == baseline
            and pred["mean_bps"]
            == baseline
            + sum(pred["contributions"][k] for k in sorted(pred["contributions"]))
            + pred["candle_bps"],
            "INVALID_CANDLE_ISSUE",
        )
    else:
        check("candle_bps" not in pred, "INVALID_CANDLE_ISSUE")
    if not expected["factor_applicable"]:
        check_warmup(features, features["raw"], pred["standardized"], plan, slot)
        check(
            pred["model_used"] == "WARMUP_DRIFT"
            and pred["status"] == "RESEARCH_DRIFT"
            and pred["mean_bps"] == pred["drift"] == baseline
            and pred["gate"] == 1
            and pred["contributions"] == {},
            "INVALID_WARMUP_DRIFT",
        )
    elif plan["factors"]:
        check(
            (pred["model_used"], pred["status"])
            in (("STUDY", "RESEARCH_FIT"), ("VALIDATED", "VALIDATED_RESEARCH"))
            and set(pred["contributions"]) == set(plan["factors"])
            and all(number(pred["standardized"].get(k)) for k in plan["factors"]),
            "INVALID_FITTED_ISSUE",
        )
    elif candle is not None and features["candle"]["weight"]:
        check(
            pred["model_used"] == "CANDLE"
            and pred["status"] == "RESEARCH_CANDLE"
            and pred["gate"] == 1
            and not pred["contributions"],
            "INVALID_CANDLE_ISSUE",
        )
    else:
        check(pred["model_used"] == "DRIFT" and pred["contributions"] == {}, "INVALID_DRIFT_ISSUE")
    return pred["plan_digest"]
