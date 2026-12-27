"""Post-close use of *issued* M3 forecasts, apart from the local research estimator."""
from __future__ import annotations

from collections import Counter

from .. import kernel, realtime, slot_opening, slot_reversal, slot_flow
from ..core import check, instant
from ..slots import slot_schedule, variance_table
from . import approved_settlement as outcome, approved_source as src, restrictions
from .approved_shadow import SLOT
from .clock import et
from .inputs import names
from .metrics import compare
from .outcomes import bind
from . import flow_switch as switch

REVIEW = "approved_review"
PANEL = "approved_panel"
CONTROLS = ("zero", "market", "ofi", "drift", "unit_gate")


def _frozen(row, session):
    model = row.get("frozen_model")
    if not model:
        return None
    p = row["prior"]
    if "conditional" in model:
        from .. import conditional_gate

        conditional_gate.check_frozen(model, p)
    windows = variance_table(
        open_at=session["open_at"],
        close_at=session["close_at"],
        slot_minutes=2,
        shares=p["variance_shares"],
        sigma_day_bps=p["sigma_day_bps"],
    )
    weights = kernel.mix(p["regime"], realtime._coefficients(model["coefficients"]))
    return windows, weights


def _point(row, rec, label, session, frozen):
    """Reproduce the exact used exposure, including event gate, from its own daily version."""
    f, features, p = rec["forecast"], rec["features"], row["prior"]
    end = instant(rec["end"])
    model = row["frozen_model"]
    major = realtime._new_event(
        features["flag_updates"],
        rec["flags"],
        opening=instant(session["open_at"]),
        end=end,
        minutes=2,
        threshold=model["threshold"],
    )
    branch, g = model["news" if major else "normal"]
    values = {x["factor_id"]: x["value"] for x in features["factors"]}
    z = {
        k: slot_reversal.scaled(k, v["centered"]) if v["transform"] == "CENTER_BINARY" else v["z"]
        for k, v in values.items()
        if v["transform"] != "MISSING"
    }
    win = frozen[0][end]
    state = slot_opening.checked(row, rec)
    waiting = state["waiting"] if state else []
    args = dict(mu_id_bps=p["mu_id_bps"], r_sofar_bps=features["r_sofar_bps"], g=g)
    if waiting:
        recomputed = kernel.opening_values(win, **args)
    else:
        recomputed = kernel.forecast_values(win, weights=frozen[1], factors=z, **args)
    check(
        f["g_branch"] == branch
        and len(z) + len(waiting) == len(features["factors"])
        and all(f[k] == v for k, v in recomputed.items()),
        "SHADOW_FIT_CHANGED",
    )
    return dict(
        slot=rec["slot"],
        end=rec["end"],
        issued=rec["at"],
        ready=label["available_at"],
        z=z,
        **(dict(application=state) if state else {}),
        market=rec["market_control"]["mean_bps"],
        major=major,
        realized=features["r_sofar_bps"],
        terms={v["factor_id"]: v["contribution_bps"] for v in f["contributions"]},
        ofi_mode=features["ofi_mode"],
        **switch.sample_fields(row, rec),
        flow=rec.get("ofi_control"),
        **(
            dict(reversal_refs={k: v["reference"] for k, v in rec["reversals"].items()})
            if "reversals" in rec
            else {}
        ),
        **(dict(primary_flow_ref=rec["primary_flow"]["reference"]) if "primary_flow" in rec else {}),
        feature_ref=f["feature_snapshot_id"],
        y=label["actual_bps"],
        mean=f["r_hat_bps"],
        drift=f["drift_bps"],
        sigma=win.sigma_bps,
        fraction=win.fraction,
        cost=rec.get("cost_proof"),
        forecast=f["forecast_id"],
        label=bind(label),
    )


def review(e, row, at, gaps):
    day = row["day"]
    b = e.b
    session = e.dates[day]
    check(instant(session["close_at"]) <= instant(at), "INTRADAY_REVIEW")
    planned = slot_schedule(session, slot_minutes=2, as_of=at)
    pairs, points = [], []
    branch_pairs = {k: [] for k in (switch.QUOTE, switch.PROXY)}
    opening_samples = 0
    disputed_quotes = 0
    missing = Counter()
    issued = 0
    frozen = _frozen(row, session)
    proxy_day = switch.model(row, switch.PROXY) if row.get("flow_pair") else None
    proxy_frozen = _frozen(proxy_day, session) if proxy_day else None
    observed = set()
    for ident, rec, label in b.rows(SLOT, at, labeled=True, after=et(day, "00:00").isoformat()):
        if rec["day"] != day:
            continue
        try:
            slot = rec["slot"]
            check(
                ident == day + "/" + str(slot)
                and slot not in observed
                and instant(planned[slot]) == instant(rec["end"])
                and instant(label["available_at"]) <= instant(at),
                "SHADOW_PAIR",
            )
            check(
                outcome.minute_label(e.feed, row, rec, label["available_at"]) == label,
                "SHADOW_LABEL_CHANGED",
            )
            # A label always refers to the original issue. Only the score
            # and the future fitting sample use this later information set.
            src.check_review_flow(e.feed, rec, at)
            f = rec["forecast"]
            sigma = f["sigma_6min_bps"]
            controls = {k: (v["mean_bps"], sigma) for k, v in label["controls"].items()}
            if "ofi" in controls:
                from .approved_flow import changed

                if changed(e.feed, rec["ofi_control"]["raw"], at):
                    del controls["ofi"]
                    disputed_quotes += 1
            if frozen and "market_control" in rec:
                chosen = switch.selected(row, rec)
                points.append(
                    _point(chosen, rec, label, session, frozen if chosen is row else proxy_frozen)
                )
            else:
                missing["NO_FROZEN_COMPARISON"] += 1
            if slot_opening.warming(rec):
                opening_samples += 1
                controls = {}
            observed.add(slot)
            pairs.append((label["actual_bps"], f["r_hat_bps"], sigma, controls))
            if rec.get("flow_choice") and not slot_opening.warming(rec):
                branch_pairs[rec["flow_choice"]["branch"]].append(pairs[-1])
        except src.ERRORS as exc:
            missing[src.reason(exc)] += 1
    for _, rec, _ in b.rows(SLOT, at, after=et(day, "00:00").isoformat()):
        if rec["day"] == day and rec["forecast"]["kind"] == "PREDICTION":
            issued += 1
    if len(observed) < len(planned):
        missing["INCOMPLETE_DAY"] = len(planned) - len(observed)
    from .minute_resume import window_veto

    opening, stop = instant(session["open_at"]), instant(session["close_at"])
    if window_veto(b, opening, stop, at):
        missing["DISPUTED_MINUTE"] += 1
    for symbol in names(row["settings"])[:3]:
        if restrictions.crosses(
            restrictions.trade_spans(e.feed, symbol, day, at, row["settings"]["peers"]), opening, stop
        ):
            missing["INTERRUPTED_DAY"] += 1
    paired = compare(pairs, CONTROLS)
    table = {
        k: dict(n=v["n"], delta_log_score=v["delta_log_score"], control=v["control"])
        for k, v in paired["paired"].items()
    }
    version = None
    scope = switch.review_scope(row, points)
    if not missing and len(points) == len(planned) == issued and issued:
        pts = sorted(points, key=lambda x: x["slot"])
        use = proxy_day if scope.get("fit_branch") == switch.PROXY else row
        main_names = sorted(k for k, _ in frozen[1].entries)
        proxy_names = sorted(k for k, _ in proxy_frozen[1].entries) if proxy_frozen else []
        for x in pts:
            waiting = x.get("application", {}).get("waiting", ())
            names_used = proxy_names if x.get("flow_branch") == switch.PROXY else main_names
            check(sorted([*x["z"], *waiting]) == names_used, "SHADOW_FACTOR_SCOPE")
        mixed = scope and not scope["fit_branch"]
        factors = [] if mixed else proxy_names if use is proxy_day else main_names
        panel = dict(
            day=day,
            at=at,
            symbol=row["symbol"],
            settings=bind(row["settings"]),
            factors=factors,
            **(dict(opening_plan=use["opening_plan"]) if "opening_plan" in use else {}),
            **(dict(flow_scope=scope, activation=row["model_digest"]) if scope else {}),
            prior=row["prior"]["prior_card_id"],
            model=use["model_digest"],
            rule=use["rule_version"],
            feeds=bind(row["feeds"]),
            **(dict(reversal_profile=row["reversal_profile"]) if "reversal_profile" in row else {}),
            **({} if mixed else slot_flow.panel_identity(use)),
            points=pts,
        )
        version = bind(panel)
        if not b.read(PANEL, version):
            b.send(PANEL, version, panel)
    return dict(
        day=day,
        symbol=row["symbol"],
        at=at,
        settings=bind(row["settings"]),
        planned=len(planned),
        **(
            dict(opening_samples=opening_samples, factor_samples=len(pairs) - opening_samples)
            if "opening_plan" in row
            else {}
        ),
        issued=issued,
        **(
            dict(
                flow_scope=scope,
                flow_metrics={k: compare(ps, CONTROLS) for k, ps in branch_pairs.items()},
            )
            if scope
            else {}
        ),
        missing=dict(missing),
        **(dict(disputed_quotes=disputed_quotes) if disputed_quotes else {}),
        pairs=table,
        metrics=paired["model"],
        model=row.get("model_digest"),
        panel=version,
        day_credit=0,
        gaps=sorted(gaps),
        production=False,
        orders=False,
    )
