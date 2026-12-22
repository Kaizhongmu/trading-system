"""Retrospective paired price-feature diagnostics on sealed development days only."""
from __future__ import annotations

from math import fsum, sqrt
from pathlib import Path

from . import history_fit as fit, learning, minute_replay as minute, training
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, store_new, timestamp

_NAMES = fit._NAMES
_SCHEMA = "REPLAY-FACTORS-1"
_BLOCKERS = ("NO_POINT_IN_TIME_RECEIPTS", "NO_LEARNING_BUNDLE", "NO_MARKET_BETA",
             "NO_TRUE_OFI", "NO_G_EQUAL_ONE", "NO_COST_EVIDENCE", "NO_AUTHORIZED_T22",
             "NO_LIVE_FACTOR_SHADOW", "NO_INDEPENDENT_REVIEW", "NO_APPROVAL")


def _models(rows):
    """Same training rows and univariate transforms, solve each restricted ridge anew."""
    full = fit._fit(rows)
    check(tuple(full["features"]) == _NAMES and len(_NAMES) == 4, "FACTOR_REGISTRY")
    columns = [[(r[3][j]-m)/s for r in rows]
               for j, (m, s) in enumerate(zip(full["means"], full["scales"]))]
    y = [r[4]-full["intercept_bps"] for r in rows]

    def cov(a, b):
        return fsum(u*v for u, v in zip(a, b))/len(rows)

    gram = [[cov(a, b)+(fit._RIDGE if i == j else 0) for j, b in enumerate(columns)]
            for i, a in enumerate(columns)]
    rhs = [cov(a, y) for a in columns]
    restricted = {}
    for drop, name in enumerate(_NAMES):
        keep = [i for i in range(4) if i != drop]
        beta = fit._solve([[gram[i][j] for j in keep] for i in keep], [rhs[i] for i in keep])
        model = {k: [full[k][j] for j in keep] for k in ("features", "means", "scales")}
        model.update(ridge=fit._RIDGE, weights_bps=beta, intercept_bps=full["intercept_bps"])
        residuals = (r[4]-fit._predict(model, _omit(r[3], drop)) for r in rows)
        model["sigma_bps"] = sqrt(fsum(e**2 for e in residuals)/len(rows))
        check(model["sigma_bps"] > 0, "FACTOR_SIGMA")
        restricted[name] = model
    return full, restricted


def _omit(x, i):
    return x[:i]+x[i+1:]


def _paired(records, models):
    pairs = []
    for row in records:
        if row["status"] != "issued":
            continue
        without = {}
        for i, name in enumerate(_NAMES):
            model = models[name]
            without[name] = (fit._predict(model, _omit(row["features"], i)), model["sigma_bps"])
        pairs.append(dict(member=row["member"], slot_end=row["slot_end"],
                          with_factor=(row["mean_bps"], row["sigma_bps"]),
                          zero=(row["zero_bps"], row["zero_sigma_bps"]), without=without))
    return pairs


def _score(pairs, results):
    check(len(pairs) == len(results), "FACTOR_PAIRS")
    scored = []
    for p, result in zip(pairs, results):
        check(all(p[k] == result[k] for k in ("member", "slot_end")), "FACTOR_ALIGNMENT")
        if "actual_bps" not in result:
            check(result.get("reason") == "MISSING_SIX_MINUTES", "FACTOR_MISSING")
            continue
        y = result["actual_bps"]
        values = {}
        for name in _NAMES:
            without = p["without"][name]
            controls = dict(zero_prediction=p["zero"], market_beta=None, ofi_only=None,
                            g_equal_one=None, without_factor=without)
            deltas = training.score_deltas(y, p["with_factor"], controls, ofi_mode="MISSING")
            check(result["delta"] == deltas["zero_prediction"], "FACTOR_ZERO")
            values[name] = dict(delta=deltas["without_factor"], without_abs_bps=abs(y-without[0]))
        scored.append(dict(member=p["member"], slot_end=p["slot_end"], actual_bps=y,
                           with_abs_bps=abs(y-p["with_factor"][0]), zero_delta=result["delta"], values=values))
    return scored


def _daily(scored):
    def mean(values):
        return sum(training._daily_number(v) for v in values)/len(scored) if scored else None
    return dict(n=len(scored), with_sum=fsum(r["with_abs_bps"] for r in scored),
                zero=mean(r["zero_delta"] for r in scored),
                without={k: fsum(r["values"][k]["without_abs_bps"] for r in scored) for k in _NAMES},
                deltas={k: mean(r["values"][k]["delta"] for r in scored) for k in _NAMES})


def _learning(factors, previous):
    # Attribute only the two literal rule checks to Learning. No proposal cards are built.
    rules = {}
    for i, name in enumerate(_NAMES):
        levels = {"status": "NOT_APPLICABLE", "reason": "Continuous raw price feature"}
        learning._thresholds("new_factors", levels, False)
        width = (2, 5, 15, 30)[i]
        formula = (f"log_bps(open[t-{width-1}], close[t])" if i == 0 else
                   f"log_bps(close[t-{width}] if t>{width} else open[1], close[t])")
        key = learning._rule_key(dict(formula=formula, thresholds=levels))
        check(key not in rules.values(), "FACTOR_DUPLICATE")
        rules[name] = key
    actions = {}
    for name, row in factors.items():
        actions[name] = ("REVIEW_DETERIORATION" if row["diagnostic"]["shadow_alert"] else
                         "INSUFFICIENT_PAIRS" if row["paired_sessions"] < 10 else
                         "REVIEW_NONPOSITIVE_GAIN" if row["mean_log_gain_nats"] <= 0 else
                         "CONTINUE_PAIRED_REVIEW")
    return dict(rule_keys=rules, checks=["threshold_applicability", "literal_duplicates"],
                previous_review_sha256=previous, review_flags=actions, inspect_learning="NOT_RUN",
                signed_bundle=False, proposal_created=False, model_advice=False, applied=False,
                missing=["part1_receipt", "rules_version", "rejection_history", "verified_evidence",
                         "nightly_manifest", "authorized_clock"])


def _report(history, previous):
    def test(clusters):
        return training.day_test(clusters, aggregation="mean", alternative="greater")
    clusters = {k: {day: (v["deltas"][k],) for day, v in history.items()} for k in _NAMES}
    reports = {k: test(values) for k, values in clusters.items()}
    family = training.family_tests(_NAMES, reports)
    zero = test({day: (v["zero"],) for day, v in history.items()})
    n = sum(v["n"] for v in history.values())
    factors = {}
    latest = history[next(reversed(history))]
    for k, report in reports.items():
        q = family["q_adjusted"].get(k)
        count = report["paired_sessions"]
        deterioration = training.shadow_deterioration([(day, values[0]) for day, values in clusters[k].items()])
        passed = q is not None and training.factor_screen(count, report["t"], q)
        factors[k] = dict(status=report["status"], reason=report.get("reason"), observations=n,
                          paired_sessions=count, mean_log_gain_nats=report["mean"],
                          with_mae_bps=fsum(v["with_sum"] for v in history.values())/n if n else None,
                          without_mae_bps=fsum(v["without"][k] for v in history.values())/n if n else None,
                          t=report.get("t"), p_raw=report.get("p_raw"), q_adjusted=q, factor_screen=passed,
                          replay_ten_days=count >= 10, s34_shortfall=max(0, 60-count), diagnostic=deterioration,
                          daily_gain_nats=float(latest["deltas"][k]) if latest["n"] else None,
                          daily_with_mae_bps=latest["with_sum"]/latest["n"] if latest["n"] else None,
                          daily_without_mae_bps=latest["without"][k]/latest["n"] if latest["n"] else None,
                          eligible=False)
    blockers = list(_BLOCKERS)
    if zero["paired_sessions"] < 60:
        blockers.append("S34_FEWER_THAN_60")
    if zero["paired_sessions"] < 10:
        blockers.append("REPLAY_FEWER_THAN_10")
    return dict(factors=factors, family=family, zero_reference=zero, learning=_learning(factors, previous),
                blockers=blockers, eligible=False, day_credit=0, effective_sessions=0, released=False,
                production_changed=False)


def _window(sessions, n, batches):
    days = [s["session_date"] for s in sessions[:n+1]]
    groups = {s["session_date"]: [(s["session_date"], instant(s["open_at"]),
                                   instant(s["close_at"]), instant(s["close_at"]))] for s in sessions[:n]}
    close = instant(sessions[n-2]["close_at"])
    start = instant(sessions[n]["open_at"])
    training._check_fit(close, start)
    selected = training._partition(groups, days, n, close, start, instant(sessions[n]["close_at"]), 1)
    check(selected["train"] == tuple(days[:-2]) and selected["embargoed"] == (days[-2],)
          and not selected["purged"] and not selected["immature"], "FACTOR_SPLIT")
    return [r for day in selected["train"] for r in batches[day]]


def _run(sample, sessions, old, root, save):
    days = [s["session_date"] for s in sessions]
    gap = fit._MIN_DAYS
    check(len(days) == 127 and old["warmup_days"] == days[:gap] and old["embargo_days"] == [days[gap],days[100]]
          and old["frozen_days"] == days[101:] and [r["day"] for r in old["days"]] == days[gap+1:100],
          "FACTOR_DATES")
    batches, history, reports = {}, {}, []
    previous = None
    for n, session in enumerate(sessions[:100]):
        day = days[n]
        if n <= gap:
            tapes, records = minute._freeze(sample, session, None)
            batches[day], _, _ = minute._reveal(session, tapes, records, train=True, score=False)
            continue
        original = old["days"][n-gap-1]
        rows = _window(sessions, n, batches)
        model, restricted = _models(rows)
        identity = dict(day=day, phase="development", version=digest(canonical(model)),
                        through=rows[-1][0], fit_rows=len(rows))
        tapes, records = minute._freeze(sample, session, dict(identity, model=model))
        raw = private_read(root/(day+".forecast.json"), original["forecast_sha256"])
        check(raw == canonical(dict(identity, records=records)), "FACTOR_FORECAST")
        pairs = _paired(records, restricted)
        forecast = save(day+".forecast.json", dict(identity, without_models=restricted, pairs=pairs,
                        original_sha256=original["forecast_sha256"], previous_review_sha256=previous))
        batches[day], results, _ = minute._reveal(session, tapes, records, train=True, score=True)
        review = decode(private_read(root/(day+".review.json"), original["review_sha256"]))
        check(canonical(results) == canonical(review["results"]) and all(review[k] == v for k,v in identity.items())
              and review["forecast_sha256"] == original["forecast_sha256"], "FACTOR_LABELS")
        scored = _score(pairs, results)
        history[day] = _daily(scored)
        report = dict(identity, **_report(history, previous), issued=len(pairs), scored=len(scored),
                      missing_labels=len(pairs)-len(scored), forecast_sha256=forecast,
                      source_review_sha256=original["review_sha256"], added_rows=len(batches[day]))
        previous = save(day+".review.json", dict(report, results=scored))
        reports.append(dict(report, review_sha256=previous))
    last = reports[-1]
    return dict(schema=_SCHEMA, scope="SAMPLE_ONLY", point_in_time=False, days=reports,
                frozen_evaluated=False, learning=last["learning"], factors=last["factors"], family=last["family"],
                zero_reference=last["zero_reference"], blockers=last["blockers"], eligible=False, day_credit=0,
                effective_sessions=0, production_changed=False, released=False)


def replay(path: Path, pin: str, output: Path, *, minute_root: Path, summary_pin: str, verify=False):
    """Caller provides an independently pinned, already verified minute archive and replay."""
    path, root, output = Path(path), private_dir(Path(minute_root)), private_dir(Path(output))
    private_dir(path.parent)
    check(type(verify) is bool and output not in (path.parent,root) and root not in output.parents,
          "FACTOR_DIRECTORY")
    old = decode(private_read(root/"summary.json", summary_pin))
    protocol = decode(private_read(root/"protocol.json", old["protocol_sha256"]))
    check(old["schema"] == protocol["schema"] == "MINUTE-REPLAY-1" and old["scope"] == "SAMPLE_ONLY"
          and old["eligible"] is False and old["day_credit"] == 0 and protocol["archive_pin"] == pin
          and protocol["slot_minutes"] == 2 and protocol["target"] == "return_6min_bps", "FACTOR_BINDING")
    sample = minute.load_sample(path, pin)
    sessions = [s for s in minute.evaluation_sessions(available_at=timestamp()) if s["open_at"]]
    remaining, checked = {p.name for p in output.iterdir()}, {}

    def save(name, data):
        raw = canonical(data)
        key = digest(raw)
        if name in remaining:
            check(private_read(output/name, key) == raw, "FACTOR_CHANGED")
            remaining.remove(name)
        else:
            check(not verify and not remaining, "FACTOR_MISSING_OR_EXTRA")
            store_new(output/name, raw)
        checked[name] = key
        return key

    binding = save("protocol.json", dict(schema=_SCHEMA, archive_pin=pin, minute_summary_sha256=summary_pin,
                   hypotheses=list(_NAMES), adjustment="BY", aggregation="mean", alternative="greater",
                   period="development", features="leave_one_out", point_in_time=False, day_credit=0))
    result = dict(_run(sample,sessions,old,root,save), protocol_sha256=binding)
    save("summary.json", result)
    check(not remaining and {p.name for p in output.iterdir()} == checked.keys(), "FACTOR_CONTENTS")
    for name, key in checked.items():
        private_read(output/name,key)
    return result
