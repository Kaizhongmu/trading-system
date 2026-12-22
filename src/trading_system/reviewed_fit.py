"""Weekly build and independent arithmetic replay. Do not import in the daily worker."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date

from .baseline import har_window
from .cohort import sufficient_statistics, verify_prior
from .core import canonical, check, digest, instant, validate
from .estimation import cohort_betas
from .run_policy import decision_ref
from .segment_baseline import fit_segment_baseline, verify_segment_baseline
from .trading_clock import calendar_rows


def cohort_parameters(panel, *, weights):
    """Full cross-section for the cohort. The stock estimator then excludes self."""
    stats = sufficient_statistics(panel, segment="overnight", weights=weights, variance_ddof=1)
    check(len(panel.dates) == stats["observed_sessions"] == 21, "R04_PANEL")
    beta = cohort_betas(stats, method="joint_centered_moments", daily_free_parameters=2)
    return dict(category_id=panel.category_id, list_version=panel.list_version,
                member_ids=[i for i, _ in panel.members], window_start=panel.dates[0],
                window_end=panel.dates[-1], beta_market=beta["beta_market"],
                beta_sector=beta["beta_sector"], **{k: stats[k] for k in
                ("observed_sessions", "mean_bps", "variance_bps2", "volatility_bps")})


def _scope(panel, sessions, days, *, instrument_id, har_args):
    check(sessions and list(sessions) == calendar_rows(
        date.fromisoformat(sessions[0]["session_date"]),
        date.fromisoformat(sessions[-1]["session_date"]),
        available_at=sessions[0]["available_at"], exchange=sessions[0]["exchange"]),
        "WEEKLY_CALENDAR")
    har = har_window(sessions, days, instrument_id=instrument_id, as_of=panel.as_of, **har_args)
    check(tuple(row.session_date for row in days[1:]) == panel.dates, "PANEL_HAR_CLOCK")
    return har, {s["session_date"]: s["close_at"] for s in sessions
                 if s["session_date"] in panel.dates and s["session_type"] == "early_close"}


def build_baseline(*, panel, instrument_id, cohort_id, baseline_id, sessions, days, har_args,
                   endogeneity_report_ref, change_report_ref, score_inputs=None):
    """Derive schema values. The result has no review authority."""
    har, closes = _scope(panel, sessions, days, instrument_id=instrument_id, har_args=har_args)
    report = fit_segment_baseline(panel, instrument_id=instrument_id, cohort_id=cohort_id,
                                  as_of=panel.as_of, r04_decision_ref=decision_ref("R04"),
                                  score_inputs=score_inputs, close_times=closes)
    if report["status"] != "ok":
        return dict(payload=None, report=report, published=False)
    keys = ("instrument_id", "category_id", "cohort_id", "list_version", "window_start",
            "window_end", "observed_sessions", "r04_decision_ref", "fit_report_ref",
            "precision_audit_ref", "score_weighting")
    payload = dict({k: report[k] for k in keys}, baseline_id=baseline_id, har=har,
                   endogeneity_report_ref=endogeneity_report_ref, change_report_ref=change_report_ref,
                   **report["parameters"], **report["budget"])
    validate("predictions.baseline", payload)
    return dict(payload=payload, report=report, published=False)


def weekly_input_digest(*, sessions, days, har_args):
    """Pin the RV observations themselves as well as the resulting HAR levels."""
    return digest(canonical([sessions, [asdict(p) for p in days], har_args]))


def verify_weekly(group, baseline, responses, *, panel, cohort_audit, baseline_review,
                  sessions, days, har_args, input_digest, event_reviews):
    """Rebuild estimates from separately authenticated sources, outside the daily process.

    The replay service stores the result hash against immutable communicate packets.
    No label, observation, private panel or outcome enters the daily certificate.
    """
    from .part1 import weekly_digest
    check(input_digest == weekly_input_digest(sessions=sessions, days=days, har_args=har_args),
          "WEEKLY_INPUT")
    verify_prior(group, panel=panel, **cohort_audit)
    check(cohort_audit["segment"] == "overnight" and cohort_audit["variance_ddof"] == 1,
          "WEEKLY_SEGMENT")
    first = cohort_parameters(panel, weights=cohort_audit["weights"])
    check(canonical(first) == canonical({k: group[k] for k in first}), "COHORT_REPLAY")
    i = baseline["instrument_id"]
    har, closes = _scope(panel, sessions, days, instrument_id=i, har_args=har_args)
    if har["rv_basis"] == "RANGE_PROXY":
        check(har_args["proxy_approval_ref"] in baseline_review["verified_refs"], "PROXY_REVIEW")
    verify_segment_baseline(baseline, panel=panel, instrument_id=i, cohort_id=group["cohort_id"],
                            har=har, close_times=closes, as_of=panel.as_of,
                            r04_decision_ref=decision_ref("R04"), **baseline_review)
    checked = {}
    for response in responses:
        from .event_curve import verify_event_curve
        key = response["response_id"]
        check(key in event_reviews and key not in checked
              and response["instrument_id"] == i and response["category_id"] == panel.category_id
              and instant(response["as_of"]) == instant(panel.as_of), "WEEKLY_RESPONSE")
        verify_event_curve(response, **event_reviews[key])
        checked[key] = response
    check(checked.keys() == event_reviews.keys(), "WEEKLY_RESPONSE_SET")
    return weekly_digest(group, baseline, checked, panel_as_of=panel.as_of,
                         input_digest=input_digest, cohort_digest=cohort_audit["reviewed_digest"])
