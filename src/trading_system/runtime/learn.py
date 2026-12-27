"""Nightly Learning. Evidence-bound cards only, never labels or model writes."""
from __future__ import annotations

from .. import conditional_gate, learning
from ..core import check, instant
from .signal_factors import pin, scope
from .study_map import templates

# Each template has one executable name. External text cannot introduce code.
# Evidence must identify the actual passage and its first available time.
TEMPLATES = {
    "c2_marubozu": (
        "new_factors",
        "2m Marubozu",
        "B/R>=0.90 and max(U,L)/R<=0.05",
        "Test continuation after a wide body",
        "Related to body ratio",
        ("OHLC",),
        "0.85",
        "0.90",
        "0.95",
    ),
    "c2_spinning_top": (
        "new_factors",
        "2m Spinning Top",
        "0.10<B/R<=0.30 and min(U,L)>B",
        "Test fading momentum after balanced pressure",
        "Related to Doji",
        ("OHLC",),
        "0.35",
        "0.30",
        "0.25",
    ),
    "c2_doji_loose": (
        "threshold_changes",
        "2m Doji, loose",
        "0<B/R<=0.15",
        "Test weaker trend persistence after indecision",
        "Overlaps 0.10 Doji",
        ("OHLC",),
        "0.15",
        "0.10",
        "0.05",
    ),
    "c2_doji_strict": (
        "threshold_changes",
        "2m Doji, strict",
        "0<B/R<=0.05",
        "Test weaker trend persistence after indecision",
        "Subset of 0.10 Doji",
        ("OHLC",),
        "0.15",
        "0.10",
        "0.05",
    ),
    "c2_doji_body_ratio_x_vwap_distance": (
        "combination_changes",
        "2m Doji at VWAP distance",
        "I(0<B/R<=0.10)*(close-VWAP)/close*10000/sigma_day_bps",
        "Test mean reversion away from VWAP",
        "Shares Doji and VWAP inputs",
        ("OHLC", "VWAP", "volume"),
        "0.15",
        "0.10",
        "0.05",
    ),
    "momentum_5m_x_volume_ratio": (
        "combination_changes",
        "5m momentum with volume",
        "log_return_5m_bps/sigma_5m_bps*volume/mean_same_slot_volume_20",
        "Test short continuation under high participation",
        "Shares 5m return and volume",
        ("OHLCV",),
        "5",
        "15",
        "30",
    ),
    "gate_lookup": (
        "combination_changes",
        "D183-194 conditional gate",
        conditional_gate.VERSION,
        "Test conditional attenuation relative to g=1",
        "Shares posterior regime flags",
        ("regime", "q_sigma", "event"),
        "regime p >= 0.5",
        "regime p >= 0.6",
        "regime p >= 0.7",
    ),
}


TEMPLATES.update(templates())

# Data requirements are hard constraints. A signed tick series and true OFI
# are deliberately separate. Continuous transforms have no candle cutpoint.
CONTINUOUS = {
    "slot_bps": ("10000*log(close/previous_slot_close)", "Continuation at the last close", ("OHLC",)),
    "residual_bps": (
        "slot_bps-beta_market*market_bps-beta_sector*sector_bps",
        "Continuation net of synchronized index moves",
        ("OHLC", "market", "sector"),
    ),
    "ma10_distance": (
        "(close-MA10)/close*10000/sigma_day_bps",
        "Reversion toward a ten-slot mean",
        ("OHLC",),
    ),
    "vwap_distance": (
        "(close-VWAP)/close*10000/sigma_day_bps",
        "Reversion toward volume-weighted price",
        ("OHLCV", "VWAP"),
    ),
    "volume_ratio": (
        "volume/mean_same_slot_volume_20",
        "Test asymmetric activity conditional on regime",
        ("volume",),
    ),
    "signed_volume": (
        "sum(tick_sign*size)",
        "Continuation after signed participation",
        ("trades", "tick_rule"),
    ),
    "ofi": (
        "sum(best_bid_depth_change-best_ask_depth_change)",
        "Continuation after net demand at the best quotes",
        ("L2", "best_quotes"),
    ),
}
for period in (2, 6, 12):
    CONTINUOUS[f"c{period}_body_ratio"] = (
        f"abs(close_{period}m-open_{period}m)/(high_{period}m-low_{period}m)",
        "Body dominance conditional on regime",
        ("OHLC",),
    )
    CONTINUOUS[f"c{period}_close_pos"] = (
        f"(close_{period}m-low_{period}m)/(high_{period}m-low_{period}m)",
        "Pressure near the candle extreme",
        ("OHLC",),
    )
for horizon in (5, 15, 30):
    CONTINUOUS[f"momentum_{horizon}m"] = (
        f"log_return_{horizon}m_bps/sigma_{horizon}m_bps",
        "Continuation across closed minutes",
        (
            "OHLC",
            "prior_variance",
        ),
    )
for factor, (formula, mechanism, data) in CONTINUOUS.items():
    TEMPLATES[factor] = (
        "new_factors",
        factor,
        formula,
        mechanism,
        "Possible overlap with return and candle features",
        data,
        None,
        None,
        None,
    )


def _dates(calendar, at):
    return [
        row["session_date"]
        for row in calendar
        if row.get("close_at")
        and instant(row["close_at"]) <= instant(at)
        and instant(row["available_at"]) <= instant(at)
    ]


def _card(source, dates, at, prior, *, settings=None):
    key = source["factor"]
    group, name, formula, mechanism, correlation, data, loose, base, strict = TEMPLATES[key]
    if key == "gate_lookup":
        from .signal_training import parameters

        formula = conditional_gate.formula(parameters(settings or {})["gate_pseudocount"])
    citation = {k: source[k] for k in ("work", "year", "chapter_or_page", "applicability")}
    check(
        type(citation["year"]) is int
        and 0 < citation["year"] <= instant(at).year
        and all(
            type(citation[k]) is str and citation[k].strip()
            for k in ("work", "chapter_or_page", "applicability")
        ),
        "INCOMPLETE_CITATION",
    )
    evidence = {
        k: source[k]
        for k in (
            "first_known_at",
            "verified_at",
            "verified_ref",
            "evidence_key",
            "applicability_checked",
            "qualitative",
        )
    }
    known, qualitative = learning._sources([citation], {pin(citation): evidence}, instant(at))
    levels = (
        dict(status="DEFINED", loose=loose, central=base, strict=strict)
        if loose
        else dict(status="NOT_APPLICABLE", reason="Continuous with no classification threshold")
    )
    learning._thresholds(group, levels, qualitative)
    current = prior.get("factors", [])
    check(
        key not in current
        and (
            not key.startswith("c2_doji_")
            or group != "threshold_changes"
            or "c2_doji_body_ratio" in current
        ),
        "NO_INCREMENT",
    )
    record = dict(
        candidate_id=key,
        name=name,
        formula=formula,
        evidence=[citation],
        direction_and_mechanism=mechanism,
        regimes_and_sessions="trend/range/event, complete US cash windows only",
        expected_correlation=correlation,
        required_data=list(data),
        difference="One change to " + prior.get("version", "initial"),
        expected_gain="Positive paired log score and executable net increment",
        falsification_condition="Fails S34, costs, controls or forward shadow",
        thresholds=levels,
    )
    rule = learning._rule_key(record)
    positions = {day: i for i, day in enumerate(dates)}
    learning._cooldown(prior.get("rejections", []), positions, dates[-1], key, rule, known, instant(at))
    return dict(
        record,
        group=group,
        rule_key=rule,
        source=dict(citation, **evidence, factor=key),
        proposed_at=at,
        session=dates[-1],
    )


def propose(*, settings, at, previous, calendar, sources=()):
    """Use reviewed source passages, never filenames, titles or post-cutoff evidence."""
    dates = _dates(calendar or (), at)
    if not dates:
        return []
    prior = previous or {}
    check(not prior or prior["scope"] == scope(settings), "LEARNING_SCOPE")
    selected = {}
    pool = prior.get("candidate_pool", {})
    remaining = 3 - prior.get("proposal_counts", {}).get(dates[-1], 0)
    if remaining <= 0:
        return []
    for source in sources:
        try:
            card = _card(source, dates, at, prior, settings=settings)
            old = pool.get(card["candidate_id"], {})
            if old.get("status") in ("PENDING", "QUEUED", "SHADOW", "VALIDATED_RESEARCH"):
                continue
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        selected.setdefault(card["rule_key"], card)
        if len(selected) == remaining:
            break
    return list(selected.values())


def review_candidates(candidates, dates, at, prior, *, settings=None):
    """Rebuild the proposal without labels, including its cooldown and definition."""
    check(type(candidates) in (list, tuple) and len(candidates) <= 3, "CANDIDATE_LIMIT")
    already = prior.get("proposal_counts", {}).get(dates[-1], 0) if dates else 0
    check(already + len(candidates) <= 3, "DAILY_CANDIDATE_LIMIT")
    valid, invalid, seen = [], [], set()
    for item in candidates:
        try:
            proposed = item["proposed_at"]
            check(
                instant(proposed) <= instant(at)
                and dates
                and _card(item["source"], dates, proposed, prior, settings=settings) == item,
                "CANDIDATE_SCOPE",
            )
            check(item["rule_key"] not in seen, "DUPLICATE_PROPOSAL")
            seen.add(item["rule_key"])
            valid.append(item)
        except (KeyError, ValueError, TypeError, AttributeError):
            invalid.append(
                dict(
                    candidate_id=item.get("candidate_id") if type(item) is dict else None,
                    status="REJECTED",
                    reasons=["INVALID_CANDIDATE_OR_COOLDOWN"],
                )
            )
    return valid, invalid
