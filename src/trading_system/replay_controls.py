"""HIST-05. Same-horizon, common-scale offline controls. No published forecasts."""
from __future__ import annotations

from math import sqrt
from statistics import fmean

from . import calibration, observations, replay_session
from .core import canonical, check, digest

NAMES = ("model", "zero", "market_beta")


def initial(symbols):
    return {name: {s: dict(errors=[], rates=replay_session._rates(),
                           clipped={80: 0, 90: 0}) for s in symbols} for name in NAMES}


def before(model, market_window, state, settings):
    """Only 22 past closes and the matching as-of calibration state enter here."""
    check(len(market_window) == 22 and list(market_window) == sorted(market_window)
          and min(market_window) == model["daily"]["start"]
          and max(market_window) == model["daily"]["through"], "CONTROL_WINDOW")
    xs = list(market_window.values())
    mu = .5*fmean(observations.log_bps(a, b) for a, b in zip(xs, xs[1:]))
    controls = {}
    for symbol, estimate in model["daily"]["estimates"].items():
        beta = estimate["peer_beta_market"]
        means = dict(model=estimate["mean_bps"], zero=0., market_beta=beta*mu)
        controls[symbol] = {k: dict(mean_bps=v, sigma_bps=estimate["sigma_bps"],
                              intervals=replay_session._intervals(state[k][symbol], v, settings))
                            for k, v in means.items()}
        check(controls[symbol]["model"]["intervals"] == model["features"][symbol]["intervals"],
              "CONTROL_CALIBRATION_DRIFT")
    return dict(through=max(market_window), prediction_market_bps=mu,
                window_sha256=digest(canonical(market_window)), estimates=controls,
                scope="RAW_RESEARCH_ONLY", eligibility=False)


def after(issued, labels, *, feedback, settings):
    """Evaluate first, then advance each eligible error stream separately."""
    check(set(issued["estimates"]) == set(labels) and labels, "CONTROL_SCOPE")
    scored = {}
    for s, band in issued["estimates"].items():
        label = labels[s]
        y = label["actual_bps"]
        check(set(band) == set(NAMES) and len({v["sigma_bps"] for v in band.values()}) == 1,
              "CONTROL_SCALE")
        result = {}
        for name in NAMES:
            frozen = band[name]
            mu = frozen["mean_bps"]
            intervals = frozen["intervals"]
            hits = {k: lo <= y <= hi for k, (lo, hi) in intervals.items()} if intervals else None
            result[name] = dict(log_score=calibration.log_score(y, mu, frozen["sigma_bps"]),
                                error_bps=y-mu, hits=hits, hit=None if y == 0 else y*mu > 0)
        check(result["model"]["log_score"] == label["candidate"]
              and result["zero"]["log_score"] == label["baseline"]
              and result["model"]["hits"] == label["hits"], "CONTROL_PAIR")
        scored[s] = result
    if feedback is not None:
        for s in scored:
            for k in NAMES:
                replay_session._feedback(feedback[k][s], issued["estimates"][s][k]["intervals"],
                                         scored[s][k], settings)
    return scored


def aggregate(days, *, names=NAMES):
    """Mean log density within date, then equal weight per date. Pool squared errors."""
    check(names in (NAMES, ("model", "without", "zero")), "CONTROL_NAMES")
    check(all(d and all(set(row) == set(names) for row in d.values()) for d in days),
          "UNPAIRED_REPLAY")
    if not days:
        return None
    sides = {}
    for name in names:
        rows = [row[name] for d in days for row in d.values()]
        errors = [r["error_bps"] for r in rows]
        intervals = [r["hits"] for r in rows if r["hits"] is not None]
        votes = [r["hit"] for r in rows if r["hit"] is not None]
        sides[name] = dict(
            mae_bps=fmean(map(abs, errors)), rmse_bps=sqrt(fmean(v*v for v in errors)),
            log_score=fmean(fmean(row[name]["log_score"] for row in d.values()) for d in days),
            total=len(errors), votes=len(votes), correct=sum(votes),
            covered_80=sum(r["80"] for r in intervals), covered_90=sum(r["90"] for r in intervals),
            interval_count=len(intervals))
    differences = {name: dict(
        log_score=fmean(fmean(row["model"]["log_score"]-row[name]["log_score"]
                              for row in d.values()) for d in days),
        mae_bps=sides["model"]["mae_bps"]-sides[name]["mae_bps"],
        rmse_bps=sides["model"]["rmse_bps"]-sides[name]["rmse_bps"])
        for name in names[1:]}
    return dict(days=len(days), sides=sides, differences=differences)


def state_pin(state):
    values = {k: {s: dict(errors=v["errors"], rates={str(i): str(x) for i, x in v["rates"].items()},
                          clipped={str(i): x for i, x in v["clipped"].items()}) for s, v in rows.items()}
              for k, rows in state.items()}
    return digest(canonical(values))


class Controls:
    """Couple the existing daily simulation to independent lagged calibration queues."""
    def __init__(self, symbols, settings):
        self.settings = settings
        self.current = initial(symbols)
        self.pending = {}

    def seal(self, forecast, market):
        model = forecast["model"]
        day, phase = forecast["day"], forecast["phase"]
        if not model:
            check(phase in ("warmup", "embargo", "missing"), "CONTROL_ABSENT")
            return None
        origin = forecast["through"]
        check(origin == model["daily"]["through"] < model["effective_from"] <= day
              and forecast["version"] == digest(canonical(model)), "CONTROL_MODEL")
        frozen = self.pending.get(origin)
        check(frozen is not None and phase in ("development", "frozen"), "CONTROL_MATURITY")
        return before(model, market, frozen, self.settings)

    def close(self, forecast, review, issued):
        from copy import deepcopy
        day, phase = forecast["day"], forecast["phase"]
        check(review["day"] == day and review["phase"] == phase
              and review["forecast_sha256"] == digest(canonical(forecast)), "CONTROL_FORECAST")
        scores = {}
        if issued:
            scores = after(issued, review["labels"], settings=self.settings,
                           feedback=self.current if phase == "development" else None)
        if phase in ("warmup", "development"):
            self.pending[day] = deepcopy(self.current)
            while len(self.pending) > 2:
                del self.pending[min(self.pending)]
        return dict(scores=scores, summary=aggregate([scores]) if scores else None,
                    updated=phase == "development", state_sha256=state_pin(self.current))
