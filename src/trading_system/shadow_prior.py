"""Read-only daily assembly from weekly communicate packets and reviewed aggregates."""
from __future__ import annotations

from datetime import date
from math import exp, isfinite

from .core import canonical, check, decode, digest, instant, validate
from .observations import checked_bar
from .part1 import replay_weekly_to_daily
from .prior_check import _buckets, _references, regime
from .run_policy import decision_ref, overlay
from .trading_clock import prior_checkpoint

_TARGETS = ("overnight", "close_to_close")


def event_effects(flags):
    rule = overlay()["T08"]
    check(type(flags) is list and len(set(flags)) == len(flags) and
          set(flags) <= {"earnings", "macro", "major_macro", "expiry", "news"},
          "DAILY_FLAGS")
    return [rule[k] for k in ("earnings", "macro", "expiry")
            if k in flags or k == "macro" and "major_macro" in flags]


def _rules(source, update, evidence):
    config = overlay()
    flags = evidence["event_flags"]
    vol = source["volatility"]
    check(source["phi"] == config["D129"]["phi"] and
          canonical(source["credibility"]) == canonical(config["credibility"])
          and vol["cap"] == config["T08"]["event_cap"]
          and vol["event_multipliers"] == event_effects(flags), "DAILY_PARAMETERS")
    check(instant(evidence["flag_available_at"]) <= instant(update["cutoff_at"])
          and evidence["intensity_source_ref"].strip(), "DAILY_FLAG_CLOCK")
    intensity = evidence["intensity"]
    check((not flags and intensity is None) or
          (flags and type(intensity) in (int, float) and 0 <= intensity <= 1), "NEWS_INTENSITY")
    if update["q_sigma"] is None:
        return None
    return regime(flags=flags, intensity=intensity, pre_bps=source["premarket"]["instrument_bps"],
                  sigma_on_bps=source["baseline"]["sigma_on_bps"]["estimate"],
                  q_sigma=update["q_sigma"], t10=config["T10"]["intensity"],
                  t11=config["T11"]["high_volatility"], t12=config["T12"]["pre_sigma_ratio"],
                  vectors=config["T30"])


def _bands(update, reference, receipt, pin):
    """Never accept a bare T09 reference or caller-supplied coverage percentages."""
    check(pin == digest(canonical(receipt)) and receipt["published"] is False
          and receipt["version"] == decision_ref("S22") and receipt["reference"] == reference
          and all(receipt[k] == update[k] for k in
                  ("instrument_id", "target_session", "cutoff_at", "iv_mode", "rv_basis")),
          "DAILY_BANDS")
    means = dict(overnight=update["mu_on_bps"],
                 close_to_close=update["mu_on_bps"] + update["mu_id_bps"])
    reports = receipt["reports"]
    check(receipt["centers"] == means and reports.keys() == means.keys(), "BAND_TARGETS")
    window = overlay()["S22"]["window_sessions"]
    if receipt["intervals"] is None:
        check(all(r["reason"] == "INSUFFICIENT_HISTORY" and r["intervals"] is None
                  and 0 <= r["observed"] < window for r in reports.values()), "COLD_BANDS")
        return None
    expected = []
    for k in _TARGETS:
        report = reports[k]
        check(report["observed"] == window and report["reason"] is None
              and report["main_target"] == 90 and 0 <= report["count"] <= window, "BAND_STATUS")
        widths = []
        for t in (80, 90):
            hits = report["empirical"]
            hit = hits[t] if t in hits else hits[str(t)]
            check((hit is None if report["count"] == 0 else
                   type(hit) in (float, int) and 0 <= hit <= 1), "BAND_COVERAGE")
            row = report["intervals"][f"coverage_{t}"]
            lo, hi = row["lower_bps"], row["upper_bps"]
            check(all(type(v) in (float, int) and isfinite(v) for v in (lo, hi)) and
                  lo <= means[k] <= hi and row["lower_price"] == reference * exp(lo/10000)
                  and row["upper_price"] == reference * exp(hi/10000), "BAND_PRICE")
            widths.append((lo, hi))
        check(widths[1][0] <= widths[0][0] <= widths[0][1] <= widths[1][1], "BAND_ORDER")
        expected.append(dict(target=k, **report["intervals"]))
    check(canonical(receipt["intervals"]) == canonical(expected), "BAND_REPLAY")
    return dict(method="ACI", version=receipt["version"], intervals=expected)


def handoff_digest(handoff, as_of):
    """Bind the actual review and complete dependency chain even for equal projections."""
    daily = handoff["daily_args"]
    delivery = daily["delivery_inputs"]
    batch, ref = delivery["batch"], delivery["review_request_id"]
    inputs, review = daily["inputs"], daily["review"]
    checksum = delivery["pins"][batch, "reconciliation", ref]
    approved = daily["signed"][batch, review.ref, inputs.ref]
    sources = {k: [delivery[k].ref, digest(delivery[k].raw)] for k in
               ("page2", "events", "quality", "calendar")}
    return digest(canonical([
        vars(batch), delivery["frozen_at"], sources, ref, checksum, approved,
        inputs.ref, digest(inputs.raw), review.ref, digest(review.raw), daily["run_at"],
        handoff["roles"], handoff["pins"], handoff["weekly_review"],
        handoff["cohort_audit"]["reviewed_digest"], daily.get("admission_reviews"),
        daily.get("ballot_reviews"), as_of]))


def review_material(update, *, weekly_receipt, close_bar, evidence, input_sha, band_pin,
                    handoff, as_of):
    """Independent pin over exact local materials. This helper grants no authority."""
    return digest(canonical([update, weekly_receipt, close_bar, evidence, input_sha, band_pin,
                             decision_ref("D129"), handoff_digest(handoff, as_of)]))


def _cold_start(cold, update, quality, records, factor_report_id):
    check((factor_report_id is None and cold["factor_shadow_sessions"] == 0) or
          (factor_report_id == quality["report_id"] and factor_report_id.strip()
           and cold["factor_shadow_sessions"] == quality["shadow_days"]), "FACTOR_STATUS")
    check((cold["mature_sessions"], cold["h_status"], cold["g_status"],
           update["iv_mode"], update["rv_basis"])
          == (quality["mature_event_days"], quality["h_state"], quality["g_state"],
              quality["iv_status"], quality["rv_mode"]), "COLD_STATUS")
    for record in records:
        response = record["response"]
        if response and response["response_id"] in update["response_refs"]:
            check(10 <= response["mature_sessions"] <= cold["mature_sessions"]
                  and cold["h_status"] in ("FITTED", "POOLED", "MIXED")
                  and (cold["h_status"] == "MIXED" or
                       cold["h_status"] == response["response"]["mode"]), "COLD_RESPONSE")


def build_shadow_prior(*, handoff, close_bar, evidence, verified_refs, reviewed_digest,
                       band_report, band_pin, as_of):
    """All trust anchors come from an outside reviewer. No store access or issuance."""
    replay = replay_weekly_to_daily(**handoff)
    weekly = replay["weekly_receipt"]
    daily = handoff["daily_args"]
    update = replay["daily"]
    raw = daily["inputs"].raw
    source = decode(raw)
    check(weekly and reviewed_digest == review_material(update, weekly_receipt=weekly,
          close_bar=close_bar, evidence=evidence, input_sha=digest(raw), band_pin=band_pin,
          handoff=handoff, as_of=as_of),
          "DAILY_REVIEW")
    sessions = source["sessions"]
    point = prior_checkpoint(date.fromisoformat(update["target_session"]), sessions,
                             cutoff_at=update["cutoff_at"])
    target = sessions[-1]
    check(target["session_date"] == update["target_session"]
          and instant(point.cutoff_at) == instant(update["cutoff_at"])
          <= instant(daily["run_at"]) <= instant(as_of) < instant(target["open_at"]),
          "DAILY_CLOCK")
    previous, = (s for s in sessions if s["session_date"] == target["previous_session"])
    checked_bar(close_bar, previous, update["cutoff_at"])
    check(close_bar["instrument_id"] == update["instrument_id"] and
          close_bar["source_ref"].strip(), "DAILY_CLOSE")
    reference = close_bar["close"]
    _buckets(update["variance_shares"], target["open_at"], target["close_at"])
    scores = _rules(source, update, evidence)
    calibration = _bands(update, reference, band_report, band_pin)
    check({weekly, band_pin, evidence["intensity_source_ref"], evidence["volatility_fit_ref"],
           evidence["flag_source_ref"]} <= set(verified_refs)
          and all(k.strip() for k in verified_refs), "DAILY_EVIDENCE")
    _cold_start(evidence["cold_start"], update,
                decode(daily["delivery_inputs"]["quality"].raw), source["records"],
                evidence.get("factor_report_id"))
    if evidence.get("factor_report_id") is not None:
        check(evidence["factor_report_id"] in verified_refs, "FACTOR_REPORT")
    company = decode(daily["delivery_inputs"]["company_snapshots"][update["instrument_id"]].raw)
    if company["instrument_type"] == "ADR":
        check(company["adr_liquidity_ref"] in verified_refs, "ADR_REVIEW")
    fields = ("instrument_id", "target_session", "cutoff_at", "premarket_session", "half_day",
              "baseline_id", "response_refs", "agent3_review_ref", "premarket_snapshot_ref",
              "mu_on_bps", "mu_id_bps", "sigma_day_bps", "q_sigma", "variance_shares",
              "iv_mode", "rv_basis")
    card = {k: update[k] for k in fields}
    card.update({k: evidence[k] for k in ("structure_snapshot_ref", "events_snapshot_ref",
                 "event_flags", "flag_available_at", "cold_start", "method_report_ref")})
    card.update(previous_close=reference, regime=scores, calibration=calibration or
                dict(version=decision_ref("S22")))
    _references(card, update["inputs_ref"], close_bar["source_ref"], verified_refs)
    blocked = [b for b in replay["blockers"] if b != "T09_REQUIRED" or not calibration]
    if calibration is None:
        blocked.append("INSUFFICIENT_HISTORY")
    outcome = dict(published=False, scored=False, prior_card=None, point=None,
                   blockers=tuple(dict.fromkeys(blocked)), version=point.version)
    if blocked:
        if set(blocked) <= {"INSUFFICIENT_HISTORY", "T09_REQUIRED"}:
            outcome["point"] = {k: update[k] for k in (
                "instrument_id", "target_session", "cutoff_at", "mu_on_bps",
                "mu_id_bps", "rv_basis", "iv_mode")}
            outcome["point"].update(previous_close=reference, intervals=None,
                                    version=decision_ref("S22"))
        return outcome
    card["prior_card_id"] = digest(canonical([reviewed_digest, card]))
    validate("predictions.prior", card)
    return dict(outcome, prior_card=card)
