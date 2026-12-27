"""Stage 3 offline diagnostics. No production card, label-store access or signature.

The caller authenticates the independent review and its manifest outside this
module. Local hashes bind the exact reviewed delivery and read-only inputs.
All mean and volatility contributions are log bps. No forecasts are persisted.
"""
from __future__ import annotations

from datetime import time, timedelta
from math import fsum, isfinite, prod

from .core import ET, canonical, check, decode, digest, instant, validate
from .delivery import Snapshot, assemble
from .events import (BlindBallot, EventKey, _audit_votes, check_event_clock, direction_group,
                     verify_point)
from .sessions import trading_days


def _numbers(*values):
    check(all(type(v) in (float, int) and isfinite(v) for v in values), "PRIOR_NUMBER")


def premarket_clock(day, observed_at, available_at, cutoff_at, *, checkpoint=None):
    observed, cutoff = instant(observed_at), instant(cutoff_at)
    local = observed.astimezone(ET)
    if checkpoint is None:
        check(day == cutoff.astimezone(ET).date().isoformat(), "PREMARKET_CLOCK")
    else:
        from .trading_clock import check_batch_clock
        from .trading_clock import calendar_rows
        from datetime import date
        target = date.fromisoformat(checkpoint.target_session)
        linked, = calendar_rows(target, target, available_at=cutoff_at)
        check(checkpoint == check_batch_clock(cutoff_at, linked["previous_session"],
                                              checkpoint.target_session, cutoff_at)
              and day == (checkpoint.target_session if checkpoint.version == "v2"
                          else linked["previous_session"]) and observed < cutoff,
              "PREMARKET_CLOCK")
    check(day == local.date().isoformat()
          and time(4) <= local.time() < time(9, 30)
          and observed <= instant(available_at) <= cutoff, "PREMARKET_CLOCK")


def _closed_observation(close_at, available_at, cutoff):
    check(instant(close_at) <= instant(available_at) <= cutoff, "STRUCTURE_CLOCK")


def _structure(rows, dates, instrument, version, cutoff, sessions):
    check(len(rows) == 3 and tuple(r["trading_date"] for r in rows) == dates[-4:-1],
          "STRUCTURE_DATES")
    closes = {s["session_date"]: s["close_at"] for s in sessions}
    refs = set()
    for row in rows:
        check((row["instrument_id"], row["list_version"]) == (instrument, version)
              and not row["missing_fields"] and row["snapshot_ref"].strip()
              and row["snapshot_ref"] not in refs, "STRUCTURE_SCOPE")
        _closed_observation(closes[row["trading_date"]], row["available_at"], cutoff)
        refs.add(row["snapshot_ref"])


def weak_update(*, kind, signal_bps, expected_bps, confidence, signal_precision,
                prior_precision):
    """One innovation on a weak component. K never operates on the event or baseline."""
    check(kind in ("reversal", "pead", "short_interest", "analyst", "inference"),
          "WEAK_KIND")
    _numbers(signal_bps, expected_bps, confidence, signal_precision, prior_precision)
    check(0 <= confidence <= 1 and signal_precision >= 0 and prior_precision > 0,
          "WEAK_PRECISION")
    total = signal_precision + prior_precision
    _numbers(total)
    change = (signal_bps - expected_bps) * confidence * (signal_precision / total)
    _numbers(change)
    return change


def means(*, alpha_on, alpha_id, beta_market, beta_sector, market_pre, sector_pre,
          event_on, event_id, weak_on, weak_id, phi, market_benchmark_on,
          market_benchmark_id, with_terms=False):
    """Benchmarks are the separately frozen zero-intercept market-beta forecasts."""
    _numbers(alpha_on, alpha_id, beta_market, beta_sector, market_pre, sector_pre,
             event_on, event_id, weak_on, weak_id, phi, market_benchmark_on,
             market_benchmark_id)
    market = beta_market * market_pre
    sector = beta_sector * sector_pre
    raw_on = alpha_on + market + sector + event_on + weak_on
    final_on = (raw_on + market_benchmark_on) / 2
    # R07: delta_i is alpha_id. Never use a realized gap, ranking or start adjustment.
    loading = min(0.5, max(0, phi))
    reversal = loading * final_on
    raw_id = alpha_id - reversal + event_id + weak_id
    final_id = (raw_id + market_benchmark_id) / 2
    _numbers(final_on, final_id)
    out = dict(mu_on_bps=final_on, mu_id_bps=final_id)
    if with_terms:
        out["terms"] = dict(
            on=dict(alpha=alpha_on, market=market, sector=sector, event=event_on,
                    weak=weak_on, raw=raw_on, benchmark=market_benchmark_on, final=final_on),
            id=dict(alpha=alpha_id, overnight=-reversal, event=event_id, weak=weak_id,
                    raw=raw_id, benchmark=market_benchmark_id, final=final_id),
            phi=loading,
        )
    return out


def daily_increment(curve, *, k, direction, intensity, credibility):
    """Use one day's two increments. A missing component cannot become zero."""
    check(type(k) is int and 0 <= k <= 10, "EVENT_AGE")
    check(curve["mode"] in ("FITTED", "POOLED"), "DECAY_EVIDENCE_REQUIRED")
    _numbers(direction, intensity, credibility, curve["scale"])
    check(-1 <= direction <= 1 and 0 <= intensity <= 1 and 0 <= credibility <= 1,
          "EVENT_WEIGHT")
    weight = direction * intensity * credibility * curve["scale"]
    parts = []
    for key in ("h_on", "h_id"):
        check(len(curve[key]) == 11 and "increment_bps" in curve[key][k], "NO_INCREMENT")
        v = curve[key][k]["increment_bps"]
        _numbers(v, weight * v)
        parts.append(weight * v)
    return tuple(parts)


def _age(dates, first, known, admitted):
    """Dates end with the *target*. The three-session entrance ends one day earlier."""
    check(len(dates) >= 4 and first in dates, "EVENT_SESSION")
    k = len(dates) - 1 - dates.index(first)
    if k > 10:
        return None
    check(admitted or known >= dates[-4], "OUTSIDE_ENTRANCE")
    return k


def _latest(changes, instrument):
    latest = {}
    for change in changes:
        if change["instrument_id"] != instrument:
            continue
        key = change["event_id"]
        if key not in latest or latest[key]["revision"] < change["revision"]:
            latest[key] = change
    return latest


def _match_revision(event, pending):
    # Daily delivery contains pending versions. Signing may alter only the
    # review fields, never a direction, version, effective time or source.
    mutable = {"review_status", "review_ref", "reviewed_at", "model_eligible"}
    check(all(event[k] == v for k, v in pending.items() if k not in mutable),
          "STALE_OR_CHANGED_EVENT")


def admission_digest(event, reference):
    """An earlier admission must resolve independently to this reviewed revision."""
    return digest(canonical(["daily-admission-v1", reference, event]))


def _admissions(data, as_of, reviewed_at, admissions, ballots, delivery):
    by_day = {row["session_date"]: row for row in data["sessions"]}
    required = {}
    stock = data["baseline"]["instrument_id"]
    company = decode(delivery["company_snapshots"][stock].raw)
    latest = _latest(decode(delivery["events"].raw)["rows"], stock)
    check({r["event"]["event_id"] for r in data["records"]} == set(ballots), "VOTE_COVERAGE")
    for record in data["records"]:
        event = record["event"]
        validate("news.event", event)
        day = instant(event["first_published_at"]).astimezone(ET).date().isoformat()
        check(day in by_day, "EVENT_CALENDAR")
        check_event_clock(event, session=by_day[day], as_of=as_of)
        check(event["reviewed_at"] and max(instant(event["effective_from"]),
              instant(event["reviewed_at"])) <= reviewed_at, "EVENT_AFTER_REVIEW")
        check(len(event["blind_ballot_refs"]) == 3 and
              all(k.strip() for k in event["blind_ballot_refs"]), "BALLOT_COUNT")
        parent, child = EventKey(company["company_id"], event["event_type"],
                                 event["first_public_window_ref"], event["source_document_id"]).ids()
        check(child == event["event_id"] and (event["parent_event_id"] == parent or
              (event["parent_event_id"] is None and event["event_type"] not in ("earnings", "guidance"))),
              "EVENT_IDENTITY")
        votes = ballots[child]
        check(set(votes) == {"verified_at", "ballots"} and
              set(votes["ballots"]) == set(event["blind_ballot_refs"]), "VOTE_REFS")
        ready = instant(votes["verified_at"])
        check(instant(event["revised_at"] or event["first_known_at"]) <= ready, "VOTE_SOURCE")
        if child in latest:
            first_ready = verify_point(latest[child], articles=delivery["articles"], as_of=as_of,
                                       points=delivery["points"])
            check(first_ready <= ready, "VOTE_BEFORE_POINT")
        _audit_votes(event, {k: BlindBallot(**v) for k, v in votes["ballots"].items()},
                     ready, instant(event["available_at"]))
        previous = record["previous_admission_ref"]
        if previous is not None:
            check(type(previous) is str and previous.strip() and previous not in required,
                  "PRIOR_ADMISSION")
            required[previous] = admission_digest(event, previous)
    check(admissions == required, "ADMISSION_BINDING")


def _events(records, baseline, dates, cutoff, run, weights, changes):
    latest = _latest(changes, baseline["instrument_id"])
    sums, seen, refs = [], set(), set()
    for record in records:
        e = record["event"]
        validate("news.event", e)
        check(e["event_id"] not in seen, "DUPLICATE_EVENT")
        seen.add(e["event_id"])
        if e["event_id"] in latest:
            _match_revision(e, latest[e["event_id"]])
        check(e["review_status"] == "passed" and e["review_ref"]
              and e["review_ref"].strip() and e["reviewed_at"], "EVENT_REVIEW_REQUIRED")
        check(e["instrument_id"] == baseline["instrument_id"]
              and e["list_version"] == baseline["list_version"] and e["model_eligible"]
              and e["membership"] == "regular" and not e["is_backfill"], "EVENT_SCOPE")
        known = instant(e["first_known_at"])
        revised = instant(e["revised_at"]) if e["revised_at"] else known
        available = instant(e["available_at"])
        check(instant(e["first_published_at"]) <= known <= revised <= cutoff
              and revised <= available <= instant(e["effective_from"]) <= run
              and available <= instant(e["reviewed_at"]) <= run, "LATE_EVENT")
        previous = record["previous_admission_ref"]
        check(previous is None or previous.strip(), "ADMISSION")
        check(previous is not None or e["event_id"] in latest, "MISSING_DAILY_EVENT")
        k = _age(dates, e["first_affected_session"], known.astimezone(ET).date().isoformat(),
                 previous is not None)
        if k is None:
            continue
        check(k or e["session_type"] != "intraday", "PRE_EVENT_OVERNIGHT")
        response = record["response"]
        validate("predictions.response", response)
        check(response["instrument_id"] == e["instrument_id"]
              and response["category_id"] == baseline["category_id"]
              and response["event_type"] == e["event_type"]
              and response["direction_group"] == direction_group(e["direction"])
              and response["surprise_group"] == e["surprise"]
              and instant(response["as_of"]) <= cutoff, "RESPONSE_SCOPE")
        refs.add(response["response_id"])
        sums.append(daily_increment(response["response"], k=k, direction=e["direction"],
                                    intensity=e["intensity"], credibility=weights[e["credibility"]]))
    return fsum(x for x, _ in sums), fsum(x for _, x in sums), sorted(refs)


def volatility(*, har_bps, pre_bps, abs_pre_loading, negative_bps, volume_bps,
               iv_bps, event_multipliers, cap):
    """Inputs from a frozen volatility specification. No HAR fit or T08 default."""
    factors = tuple(event_multipliers)
    if factors:
        check(cap is not None, "T08_REQUIRED")
        _numbers(cap, *factors)
        check(1.8 <= cap <= 4 and all(v >= 1 for v in factors), "VOLATILITY_MULTIPLIER")
    _numbers(har_bps, pre_bps, abs_pre_loading, negative_bps, volume_bps)
    check(har_bps > 0 and abs_pre_loading >= 0, "VOLATILITY_BASE")
    base = har_bps + abs(pre_bps) * abs_pre_loading + negative_bps + volume_bps
    if iv_bps is not None:
        _numbers(iv_bps)
        base += iv_bps
    multiplier = min(prod(factors), cap) if factors else 1
    value = base * multiplier
    _numbers(value)
    check(value > 0, "VOLATILITY")
    return dict(sigma_day_bps=value, iv_mode="OFF" if iv_bps is None else "ON")


def sigma_rank(current, history, *, days, instrument, basis, cutoff):
    """S23 empirical CDF (ties included) over the 252 preceding trading days.

    Only a full, consecutive, same-basis history produces a percentile.
    days ends with the target. The current forecast is never in history.
    """
    _numbers(current)
    check(current > 0, "VOLATILITY")
    if len(days) <= 252 or len(history) < 252:
        return None
    check(len(history) == 252, "SIGMA_WINDOW")
    count = 0
    for day, row in zip(days[-253:-1], history):
        check(row["trading_date"] == day and row["instrument_id"] == instrument
              and row["rv_basis"] == basis and instant(row["available_at"]) <= cutoff,
              "SIGMA_HISTORY")
        value = row["sigma_day_bps"]
        _numbers(value)
        check(value > 0, "VOLATILITY")
        count += value <= current
    return count / 252


def variance_shares(open_at, close_at, masses):
    """Already folded half-day/regular U-profile. Never infer a close from weekdays."""
    start, close = instant(open_at).astimezone(ET), instant(close_at).astimezone(ET)
    masses = tuple(masses)
    _numbers(*masses)
    total = fsum(masses)
    check(start.date() == close.date() and start < close and total > 0
          and all(v >= 0 for v in masses), "VARIANCE_PROFILE")
    result = []
    for value in masses:
        check(start < close, "EXCESS_BUCKET")
        end = min(start + timedelta(minutes=30), close)
        result.append(dict(bucket_start=start.isoformat(), bucket_end=end.isoformat(),
                           share=value / total))
        start = end
    check(start == close, "INCOMPLETE_BUCKETS")
    return result


def _review_digest(review_raw, manifest, fingerprints, inputs_raw, reconciliation):
    """A changed source plan or evidence ledger invalidates the prior local sign-off."""
    return digest(canonical([digest(review_raw), manifest, fingerprints, digest(inputs_raw),
                             reconciliation]))


def delivery_ref(batch, manifest, reconciliation):
    """Content address the exact Agent 3 release, including its independent reconciliation."""
    return "sha256:" + digest(canonical(["daily-delivery-v1", batch.run_id,
                                         manifest, reconciliation]))


def _reviewed(delivery_inputs, review, inputs, signed, run):
    """signed is the external verifier's map keyed by (Batch, review ref, input ref).

    The value binds the exact review, reconstructed delivery, both increments,
    quality report, target calendar, stage-three input and independently
    checked reconciliation pin for that same delivery. The caller checks
    signer identity, independence, approval scope and completeness upstream.
    """
    check(isinstance(review, Snapshot) and isinstance(inputs, Snapshot)
          and review.ref.strip() and inputs.ref.strip() and signed, "SIGNED_REVIEW_REQUIRED")
    delivery_inputs = dict(delivery_inputs)
    batch = delivery_inputs["batch"]
    pins = delivery_inputs["pins"] = dict(delivery_inputs["pins"])
    manifest = assemble(**delivery_inputs)
    reconciliation = pins[(batch, "reconciliation", manifest["review_request_id"])]
    fingerprints = [digest(delivery_inputs[k].raw) for k in ("page2", "events", "quality", "calendar")]
    seal = _review_digest(review.raw, manifest, fingerprints, inputs.raw, reconciliation)
    check(signed.get((batch, review.ref, inputs.ref)) == seal, "REVIEW_BINDING")
    receipt = decode(review.raw)
    validate("communicate.review", receipt)
    required = {manifest[k] for k in ("page2_delta_ref", "event_delta_ref", "quality_ref")}
    check(receipt["subject"] == "daily_delivery" and receipt["verdict"] == "accepted"
          and not receipt["missing_fields"] and not receipt["rework_scope"]
          and required <= set(receipt["input_refs"])
          and instant(delivery_inputs["frozen_at"]) <= instant(receipt["reviewed_at"]) <= run,
          "REVIEW_REQUIRED")
    data = decode(inputs.raw)
    check(receipt["released_ref"] == delivery_ref(batch, manifest, reconciliation)
          and manifest["review_request_id"] in receipt["input_refs"], "REVIEW_RELEASE")
    baseline = data["baseline"]
    key = baseline["instrument_id"]
    check(key in delivery_inputs["company_snapshots"]
          and decode(delivery_inputs["company_snapshots"][key].raw)["primary_category_id"]
          == baseline["category_id"], "DAILY_CATEGORY")
    company = decode(delivery_inputs["company_snapshots"][key].raw)
    check(company["trading_status"] == "active" and company["membership"] == "regular"
          and company["exchange"] in {"NYSE", "Nasdaq"} and
          (company["instrument_type"] == "common" or
           company["instrument_type"] == "ADR" and company["adr_liquidity_ref"].strip()),
          "TRADING_ELIGIBILITY")
    changes = decode(delivery_inputs["events"].raw)["rows"]
    check(_latest(changes, key).keys() <= {rec["event"]["event_id"] for rec in data["records"]},
          "INCOMPLETE_DAILY_EVENTS")
    return data


def daily_update(*, delivery_inputs, review, inputs, signed, run_at, admission_reviews=None,
                 ballot_reviews=None):
    """Compute one diagnostic update from the locally authenticated source bundle.

    The bound input snapshot holds the stage-two baseline, calendar, resolved
    three-session structure index, premarket snapshot, reviewed as-of event
    ledger with h versions, and precomputed factor/model contributions.
    available_at covers the latest *source* used for those contributions.
    Run and acceptance times may follow cutoff, source observations may not.
    """
    run = instant(run_at)
    data = _reviewed(delivery_inputs, review, inputs, signed, run)
    batch = delivery_inputs["batch"]
    cutoff = instant(batch.as_of)
    days = trading_days(data["sessions"], batch.as_of)
    _admissions(data, batch.as_of, instant(decode(review.raw)["reviewed_at"]),
                {} if admission_reviews is None else admission_reviews,
                {} if ballot_reviews is None else ballot_reviews, delivery_inputs)
    target = decode(delivery_inputs["calendar"].raw)
    check(len(days) >= 4 and days[-1] == batch.target_session
          and target in data["sessions"] and run < instant(target["open_at"]), "PRIOR_SESSION")
    baseline = data["baseline"]
    validate("predictions.baseline", baseline)
    instrument = baseline["instrument_id"]
    check(delivery_inputs["members"].get(instrument) == "regular"
          and baseline["list_version"] == batch.list_version
          and baseline["window_start"] <= baseline["window_end"] <= days[-2]
          and instant(data["available_at"]) <= cutoff, "BASELINE_SCOPE")
    _structure(data["structure"], days, instrument, batch.list_version, cutoff, data["sessions"])
    pre = data["premarket"]
    check(pre["instrument_id"] == instrument and pre["snapshot_ref"].strip(), "PREMARKET_SCOPE")
    from .delivery import _clock
    point = _clock(batch.as_of, days[-2], days[-1], delivery_inputs["frozen_at"])
    premarket_day = days[-1] if point and point.version == "v2" else days[-2]
    premarket_clock(premarket_day, pre["observed_at"], pre["available_at"], batch.as_of,
                    checkpoint=point)
    changes = decode(delivery_inputs["events"].raw)["rows"]
    event_on, event_id, refs = _events(data["records"], baseline, days, cutoff, run,
                                       data["credibility"], changes)
    weak = {}
    for side in ("on", "id"):
        signals = data["weak"][side]
        check(len({r["kind"] for r in signals}) == len(signals), "DUPLICATE_WEAK")
        weak[side] = fsum(weak_update(**r) for r in signals)
    forecast = means(alpha_on=baseline["alpha_on_bps"]["estimate"],
                     alpha_id=baseline["alpha_id_bps"]["estimate"],
                     beta_market=baseline["beta_market"]["estimate"],
                     beta_sector=baseline["beta_sector"]["estimate"],
                     market_pre=pre["market_bps"], sector_pre=pre["sector_bps"],
                     event_on=event_on, event_id=event_id, weak_on=weak["on"], weak_id=weak["id"],
                     phi=data["phi"], market_benchmark_on=data["market_benchmark_on"],
                     market_benchmark_id=data["market_benchmark_id"])
    sigma = volatility(pre_bps=pre["instrument_bps"], **data["volatility"])
    basis = baseline["har"]["rv_basis"]
    q_sigma = sigma_rank(sigma["sigma_day_bps"], data["sigma_history"], days=days,
                         instrument=instrument, basis=basis, cutoff=cutoff)
    shares = variance_shares(target["open_at"], target["close_at"], data["variance_masses"])
    # Decision refs are identifiers, never proof that R01/R04 have been resolved.
    blockers = ["R04_UNRESOLVED"]
    if refs:
        blockers.append("R01_UNRESOLVED")
    if sigma["iv_mode"] == "OFF":
        blockers.append("T09_REQUIRED")
    if q_sigma is None:
        blockers.append("INCOMPLETE_SIGMA_HISTORY")
    return dict(instrument_id=instrument, target_session=days[-1], cutoff_at=batch.as_of,
                premarket_session=premarket_day, half_day=target["session_type"] == "early_close",
                baseline_id=baseline["baseline_id"], response_refs=refs,
                agent3_review_ref=review.ref, premarket_snapshot_ref=pre["snapshot_ref"],
                inputs_ref=inputs.ref, rv_basis=basis, q_sigma=q_sigma,
                variance_shares=shares, blockers=tuple(blockers), prior_card=None,
                **forecast, **sigma)
