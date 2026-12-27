"""LIVE-01 shadow replay. Verify the frozen panel and reconstruct the current slot.

The independent reader authenticates the review, history records and original
minute bytes through communicate. No approval authority or publishing here.
"""
from datetime import date, timedelta
from functools import lru_cache
from hashlib import sha256
from math import isfinite
import re
from types import MappingProxyType
from typing import NamedTuple

from . import slot_candles, slot_momentum, slot_volume, slot_opening, slot_residual, slot_flow, slot_reversal
from .core import canonical, check, decode, digest, instant, validate
from .desk_inputs import settings
from .intraday import MinuteTape, _slot_position, raw_factors
from .live_policy import live_settings
from .run_policy import decision_ref, overlay
from .slots import MINUTE
from .seasonality import normalize_seasonal, seasonal_fit
from .trading_clock import prior_checkpoint
from .training import inspect_candidate

RULE = "RUN-01.1"
DECISION = "LIVE-01/R02"
_FEEDS = {"equity": "equity", "market": "market_index", "sector": "sector_index"}
_RAW = {"slot_bps", "market_bps", "sector_bps", "spread_bps", "ma10_distance", "vwap_distance"}


class SampleGap(ValueError):
    """Only internally defined reasons can leave the offline verifier."""


def _sha(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "R02_HASH")


def series_ref(instrument, factor, feeds):
    parts = [DECISION, instrument, factor, feeds, 2]
    if term := slot_reversal.definition(factor):
        parts.extend([slot_reversal.METHOD, term.multiplier])
    elif slot_candles.definition(factor):
        parts.append(slot_candles.PROFILE)
    elif factor in slot_momentum.PERIODS:
        parts.append(slot_momentum.PROFILE)
    elif factor == slot_volume.NAME:
        parts.append(slot_volume.METHOD)
    elif factor == slot_residual.NAME:
        parts.append(slot_residual.METHOD)
    return digest(canonical(parts))


def _reference(symbol, key, review):
    if key in slot_flow.FACTORS:
        return review["flow_profile"]["series_ref"]
    return series_ref(symbol, key, review["feeds"])


def _binary(key):
    if slot_reversal.definition(key):
        return True
    if key in (slot_volume.NAME, slot_residual.NAME, *slot_flow.FACTORS) or key in slot_momentum.PERIODS:
        return False
    definition = slot_candles.definition(key)
    return definition[1] if definition else key not in _RAW


def freeze_review(review, *, inputs, required, residual_ref=None, flow_ref=None):
    """Pin review bytes, not a caller-owned mutable approval flag."""
    prior, session, model, table, as_of, width, threshold, gates, clock = inputs
    config, rules = settings(), overlay()
    check(type(review) is dict, "R02_REVIEW_KEYS")
    extended = "feature_set" in review
    motion = review.get("feature_set") == slot_momentum.PROFILE
    check(not extended or motion or review["feature_set"] == slot_candles.PROFILE, "R02_FEATURE_SET")
    volume = "volume_profile" in review
    check(not volume or slot_volume.NAME in required, "R02_VOLUME_PROFILE")
    residual = "residual_profile" in review
    check(residual == (slot_residual.NAME in required), "R02_RESIDUAL_BASELINE")
    primary = "flow_profile" in review
    slot_flow.validate(review, flow_ref)
    primary_keys = {review["flow_profile"]["factor_id"]} if primary else set()
    check(set(slot_flow.FACTORS).intersection(required) == primary_keys, "R02_FLOW_AUTHORITY")
    reversals = slot_reversal.validate(review, required, session)
    extras = {"feature_set", "volume_profile", "opening_plan", "residual_profile", "flow_profile",
              "reversal_profile"}
    check(set(review) - extras == {
        "decision", "method_ref", "feeds", "roster", "evaluation", "family", "t22",
        "training_end", "fit_at", "reviewed_at", "input_hash", "history", "training_digest",
        "prior_envelope", "prior_route",
    }, "R02_REVIEW_KEYS")
    check(review["method_ref"] == decision_ref("R02")
          and threshold == rules["T10"]["intensity"] and review["t22"] == rules["T22"]["one_sided"]
          and type(model["training_sessions"]) is int
          and model["training_sessions"] == rules["S31"]["sessions"], "R02_POLICY")
    check(config["version"] == RULE and config["mode"] == "shadow"
          and not config["production_signals"] and not config["orders"]
          and width == config["slot_minutes"] == 2 and model["rule_version"] == RULE
          and review["decision"] == DECISION and config["horizon_minutes"] == 6
          and session["calendar_version"] == config["calendar_version"], "R02_VERSION")
    prior_checkpoint(date.fromisoformat(session["session_date"]), clock["sessions"],
                     cutoff_at=clock["cutoff_at"])
    check(review["input_hash"] == digest(canonical(
        [prior, session, model, table, as_of, width, threshold, clock]))
        and digest(canonical(review)) in gates, "R02_REVIEW")
    check(instant(review["training_end"]) <= instant(review["fit_at"])
          < instant(session["open_at"]) - timedelta(minutes=30)
          and max(instant(clock["frozen_at"]), instant(review["fit_at"]))
          <= instant(review["reviewed_at"]) <= instant(as_of), "R02_FIT_CLOCK")
    check(instant(clock["sessions"][0]["available_at"]) <= instant(review["fit_at"]),
          "R02_CALENDAR")
    _check_prior(prior, review, gates, session, as_of, clock, rules)
    _check_training(model, review, clock, gates, prior)
    _check_feeds(review, prior, gates)
    check(set(review["history"]) == required, "R02_FACTORS")
    for key, offsets in review["history"].items():
        check(key in _RAW or key.startswith("candle_2m.") and key[10:].strip()
              or extended and slot_candles.definition(key) is not None
              or reversals and slot_reversal.definition(key) is not None
              or motion and key in slot_momentum.PERIODS
              or key in (slot_residual.NAME, *slot_flow.FACTORS)
              or volume and key == slot_volume.NAME, "R02_UNSUPPORTED")
        check(type(offsets) is dict and set(offsets) <= {str(i) for i in range(0, 30, 2)},
              "R02_OFFSETS")
        for pin in offsets.values():
            _sha(pin)
    frozen = {k: review[k] for k in ("history", "fit_at", "feeds")}
    # An independently reviewed event or reversal model always has at
    # least one structurally unobservable opening slot. Require the plan
    # here, not after the first forecast is already missing for that day.
    if primary or reversals:
        check("opening_plan" in review, "R02_OPENING_PLAN")
    if "opening_plan" in review:
        slot_opening.validate(review["opening_plan"], required, session)
        frozen["opening_plan"] = review["opening_plan"]
    if reversals:
        frozen["reversal_profile"] = review["reversal_profile"]
    if primary:
        frozen["flow_profile"] = review["flow_profile"]
    if residual:
        slot_residual.validate(review, residual_ref, session, clock)
        frozen["residual_profile"] = review["residual_profile"]
    if volume:
        slot_volume.validate_profile(review, session, clock)
        frozen["volume_profile"] = review["volume_profile"]
    if extended:
        supported = slot_momentum.PERIODS.get if motion else slot_candles.definition
        check(any(supported(k) for k in required), "R02_FEATURE_SET")
        frozen["feature_set"] = review["feature_set"]
    return canonical(dict(review=frozen, prior=prior, session=session, sessions=clock["sessions"],
                          as_of=as_of))


def _check_prior(prior, review, gates, session, as_of, clock, rules):
    """The news cutoff is not the time at which the final prior first existed."""
    env = review["prior_envelope"]
    route = review["prior_route"]
    validate("communicate.envelope", env)
    pin = digest(canonical(prior))
    check(env["message_type"] == "predictions.prior" and env["status"] == "READY"
          and env["is_shadow"] and not env["is_backfill"]
          and not env["reason_codes"] and not env["missing_fields"]
          and route == [env["producer"], env["consumer"]]
          and all(x.strip() == x and x for x in route) and route[0].casefold() != route[1].casefold()
          and env["versions"]["parameter"] == rules["version"]
          and env["versions"]["rules"] == rules["base"]
          and env["calendar_version"] == session["calendar_version"]
          and env["snapshot_hash"] == pin and env["payload_ref"] == "local:" + pin
          and {env["review_ref"], env["quality_ref"], digest(canonical([route, env]))} <= set(gates),
          "R02_PRIOR_PACKET")
    check(instant(env["as_of"]) == instant(prior["cutoff_at"]) <= instant(clock["frozen_at"])
          <= instant(env["generated_at"]) <= instant(env["available_at"])
          <= instant(env["effective_from"]) <= instant(review["reviewed_at"])
          <= instant(as_of) < instant(env["valid_until"])
          and instant(env["ingested_at"]) <= instant(env["generated_at"]), "R02_PRIOR_CLOCK")
    calibration = prior["calibration"]
    check(calibration["version"] == decision_ref("S22")
          and [r["target"] for r in calibration["intervals"]] == ["overnight", "close_to_close"],
          "R02_PRIOR_TARGETS")


def _check_training(model, review, clock, gates, prior):
    evaluation = review["evaluation"]
    check(evaluation["target"] == "return_6min_bps"
          and review["training_digest"] in gates and evaluation["review_ref"] in gates
          and prior["agent3_review_ref"] in gates, "R02_REVIEW")
    family = review["family"]
    check(set(family) == {"family_id", "hypotheses", "reports", "comparison_ids"},
          "R02_FAMILY_KEYS")
    for report in family["reports"].values():
        fields = {"status", "paired_sessions", "mean", "excluded_sessions", "alternative", "aggregation"}
        fields.update({"t", "p_raw"} if report["status"] == "MEASURED" else {"reason"})
        check(set(report) == fields and report["aggregation"] in ("mean", "sum")
              and type(report["excluded_sessions"]) in (list, tuple)
              and all(type(d) is str for d in report["excluded_sessions"]), "R02_REPORT_KEYS")
    report = inspect_candidate(model, evaluation, family=review["family"],
                               verified_digest=review["training_digest"], t22=review["t22"])
    window = [r for r in clock["sessions"] if r["session_type"] != "closed" and
              evaluation["window_start"] <= r["session_date"] <= evaluation["window_end"]]
    check(not report["blockers"] and len(window) >= evaluation["effective_sessions"]
          and window[0]["session_date"] == evaluation["window_start"]
          and window[-1]["session_date"] == evaluation["window_end"]
          and instant(window[-1]["close_at"]) <= instant(review["training_end"]),
          "R02_MODEL_GATE")


def _check_feeds(review, prior, gates):
    feeds = review["feeds"]
    check(set(feeds) == set(_FEEDS) and feeds["equity"]["instrument_id"] == prior["instrument_id"]
          and len({row["instrument_id"] for row in feeds.values()}) == 3, "R02_FEEDS")
    for name, row in feeds.items():
        check(set(row) == {"instrument_id", "source_ref", "venue_scope", "currency",
                           "adjustment_version"} and
              all(type(v) is str and v.strip() for key, v in row.items()
                  if key != "adjustment_version" or name == "equity" or v is not None),
              "R02_FEED_BASIS")
    roster = review["roster"]
    symbol = prior["instrument_id"]
    check(type(roster) is dict and symbol in roster and digest(canonical(roster)) in gates,
          "R02_ROSTER")
    excluded = {feed["instrument_id"] for name, feed in feeds.items() if name != "equity"}
    for key, item in roster.items():
        check(type(item) is dict and set(item) == {"sector_index", "market_index", "peers"}
              and type(item["peers"]) is list and item["peers"], "R02_ROSTER")
        group = [key, item["sector_index"], item["market_index"], *item["peers"]]
        check(all(type(s) is str and s and s.strip() == s for s in group)
              and len(set(group)) == len(group) and not excluded.intersection([key, *item["peers"]]),
              "R02_ROSTER")
    check(roster[symbol]["sector_index"] == feeds["sector"]["instrument_id"]
          and roster[symbol]["market_index"] == feeds["market"]["instrument_id"], "R02_ROSTER")


def inspect_minutes(frozen, minutes, *, health):
    """Inspect all three authenticated feeds before Guard chooses the fault scope."""
    context = decode(frozen)
    observed, tapes = {}, []
    last_received = instant(context["as_of"])
    for name, kind in _FEEDS.items():
        feed = context["review"]["feeds"][name]
        tape = MinuteTape(context["session"], instrument_id=feed["instrument_id"], kind=kind,
                          approved_sources=[feed["source_ref"]], as_of=context["as_of"])
        try:
            for item in minutes[name]:
                check(type(item) is dict and set(item) == {"raw", "sha256", "frozen_at"},
                      "R02_MINUTE_KEYS")
                raw = item["raw"].encode("utf-8")
                bar = decode(raw)
                check(all(bar[k] == v for k, v in feed.items()), "R02_SOURCE")
                last_received = max(last_received, instant(bar["received_at"]))
                tape.append(raw, expected_hash=item["sha256"], frozen_at=item["frozen_at"])
            status = tape.snapshot_health(2)
            declared = health[name]
            check(status["status"] == declared["status"]
                  and all(instant(status[k]) == instant(declared[k]) for k in ("end", "available_at")),
                  "R02_HEALTH")
            observed[name] = status
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError):
            # Never let a local exception hide a simultaneous benchmark outage.
            observed[name] = dict(status="UNAVAILABLE")
        tapes.append(tape)
    return observed, (tapes, last_received)


def snapshot(tapes, prior, review, slot_end, available_at, *, flow=None, received_at=None):
    """Only raw values. The producing and independent reading paths call this separately."""
    profile = review.get("feature_set")
    check(profile in (None, slot_candles.PROFILE, slot_momentum.PROFILE), "R02_FEATURE_SET")
    scales = (slot_momentum.scales(prior, slot_end, review["history"], tapes[0].calendar)
              if profile == slot_momentum.PROFILE else None)
    candles = profile and any(slot_candles.definition(k) for k in review["history"])
    baseline = None
    if "volume_profile" in review:
        baseline = slot_volume.window(review, prior, instant(slot_end))
        slot_volume.denominator(baseline)
    state = None
    if "opening_plan" in review:
        state = slot_opening.application(review["opening_plan"], prior, instant(slot_end))
        if state["waiting"] and any(tape._reset for tape in tapes):
            raise SampleGap("R02_OPENING_INTERRUPTED")
    exposure = review.get("residual_profile", {}).get("basis")
    betas = tuple(exposure["beta_" + k]["estimate"] for k in slot_residual.BENCHMARKS) if exposure else None
    raw = raw_factors(*tapes, slot_end=slot_end, available_at=available_at, slot_minutes=2,
                      previous_close=prior["previous_close"], sigma_day_bps=prior["sigma_day_bps"],
                      position_basis="signed_price_sigma" if candles else None,
                      momentum_scales=scales, benchmark_betas=betas,
                      volume_history=baseline["values"] if baseline else ())
    if state:
        # Longer period patterns may still depend on an already due intraday position.
        for name in state["waiting"]:
            _, interaction, position = name.partition("_x_")
            if interaction:
                value = raw["raw"][position]
                if type(value) not in (int, float) or not isfinite(value):
                    raise SampleGap("R02_OPENING_OPERAND")
        raw["application"] = state
    if "flow_profile" in review and not (state and review["flow_profile"]["factor_id"] in state["waiting"]):
        if not flow:
            raise SampleGap("R02_FLOW_MISSING")
        obs = slot_flow.from_tapes(review, prior, tapes[0], instant(slot_end),
                                   received_at or available_at, flow)
        raw["primary_flow"] = obs
        raw["raw"][obs["factor_id"]] = obs["raw"]
    else:
        check(flow is None, "R02_FLOW_AUTHORITY")
    if exposure:
        proof = slot_residual.from_tapes(review, prior, tapes, instant(slot_end))
        check(raw["raw"][slot_residual.NAME] == proof["residual_bps"], "R02_RESIDUAL_PRICES")
        raw["residual_ref"] = proof["reference"]
    if baseline:
        raw["volume_reference"] = slot_volume.reference(tapes[0].calendar, baseline)
    if "reversal_profile" in review:
        keys = set(review["reversal_profile"]["factors"]) - set(state["waiting"] if state else ())
        tape = tapes[0]
        raw["reversals"] = slot_reversal.readings(keys, review["history"], prior, tape._rows,
                                                 [x[1] for x in tape._refs], tape._reset, instant(slot_end))
    if candles:
        raw["periods"] = slot_candles.calculate(tapes[0], raw["raw"], instant(slot_end))
    return raw


def observed_factor(raw, key):
    """Keep the exact close of the latest fully observed bar for this feature."""
    at = raw["slot_end"]
    if slot_reversal.definition(key):
        obs = raw["reversals"][key]
        return obs["active"], obs["source_bar_end"]
    if key in (slot_volume.NAME, slot_residual.NAME, *slot_flow.FACTORS):
        return raw["raw"][key], at
    if key in slot_momentum.PERIODS:
        n = slot_momentum.PERIODS[key]
        if raw["post_reset_minutes"] < n:
            raise SampleGap("R02_MOMENTUM_" + str(n) + "M_WARMUP")
        check(key in raw["momentum_scale_refs"], "R02_MOMENTUM_SCALE")
        return raw["raw"][key], at
    candle = slot_candles.definition(key)
    if not candle:
        value = raw["raw"][key] if key in _RAW else raw["candles"][2]["flags"].get(key[10:])
        return value, at
    period, _, interaction = candle
    bar = raw["periods"][str(period)]
    if bar["end"] is None:
        raise SampleGap("R02_CANDLE_" + str(period) + "M_WARMUP")
    field = key.partition("_")[2].partition("_x_")[0]
    if field in ("near", "far", "equal") and bar["completed"] < slot_candles.minimum_bars(field):
        raise SampleGap("R02_DISTANCE_" + str(period) + "M_WARMUP")
    return raw["raw"].get(key), at if interaction else bar["end"]


def _current(context, source_data, features, packet):
    tapes, last_received = source_data
    check(last_received <= instant(features["received_at"]), "R02_RECEIPT")
    raw = snapshot(tapes, context["prior"], context["review"],
                   features["slot_end"], features["available_at"], flow=packet,
                   received_at=features["received_at"])
    order = raw.get("primary_flow")
    if order:
        check(features["order_flow_quality_ref"] == order["reference"], "R02_FLOW_CHANGED")
    check(all(raw[k] == features[k] for k in ("realized_overnight_bps", "r_sofar_bps"))
          and features["ofi_mode"] == (order["mode"] if order else "MISSING"), "R02_RETURNS")
    return raw


def _history(points, review, key, ref, offset, traces, sessions):
    pin = review["history"][key].get(str(offset))
    if not pin:
        raise SampleGap("R02_MISSING_PANEL")
    check(type(points) is list and digest(canonical(points)) == pin, "R02_PANEL_PIN")
    amounts = slot_volume.quantities(review, sessions, offset) if key == slot_volume.NAME else {}
    fields = {"session_date", "slot_minutes", "slot_end", "available_at", "value", "series_ref", "sources"}
    reversal = slot_reversal.definition(key)
    if key in (slot_residual.NAME, *slot_flow.FACTORS) or reversal:
        fields.add("reversal" if reversal else ("residual" if key == slot_residual.NAME else "flow"))
        opens = {s["session_date"]: instant(s["open_at"]) for s in sessions if s["open_at"]}
    seen = set()
    for p in points:
        check(set(p) == fields and p["series_ref"] == ref
              and p["slot_minutes"] == 2 and set(p["sources"]) == set(_FEEDS), "R02_POINT")
        if reversal:
            slot_reversal.historical(p, key, opens[p["session_date"]], traces)
        if key in slot_flow.FACTORS:
            slot_flow.historical(p, review["flow_profile"], opens[p["session_date"]])
        if key == slot_residual.NAME:
            slot_residual.historical(p, review, opens[p["session_date"]], traces)
        if p["value"] is not None and key in (slot_residual.NAME, *slot_flow.FACTORS):
            opening = opens[p["session_date"]]
            reset = (p["residual"]["reset"] if key == slot_residual.NAME else
                     (instant(p["flow"]["valid_from"]) - opening) // MINUTE)
            slot_opening.historical_restart(traces, opening, instant(p["slot_end"]), reset)
        if key == slot_volume.NAME and p["value"] is not None and not slot_volume.valid_quantity(p["value"]):
            raise SampleGap("R02_VOLUME_HISTORY")
        end, ready = instant(p["slot_end"]), instant(p["available_at"])
        if amounts and p["value"] is not None:
            match = amounts.get((p["session_date"], end))
            if match:
                amount, floor = match
                if ((amount == 0) != (p["value"] == 0)
                        or floor > 0 and p["value"] > amount / floor):
                    raise SampleGap("R02_VOLUME_HISTORY")
        for name, source in p["sources"].items():
            check(type(source) is dict and set(source) == {"feed", "end", "available_at", "sha256"},
                  "R02_SOURCE_KEYS")
            sha = source["sha256"]
            _sha(sha)
            check(sha not in seen and source["feed"] == review["feeds"][name]
                  and (source["end"] == p["slot_end"] or instant(source["end"]) == end)
                  and end <= (ready if source["available_at"] == p["available_at"]
                              else instant(source["available_at"])) <= ready, "R02_TRACE")
            stamp = (name, end)
            check(traces.setdefault(stamp, source) == source
                  and traces.setdefault(sha, stamp) == stamp
                  and traces.setdefault(("bar", stamp), sha) == sha, "R02_TRACE_MIX")
            seen.add(sha)
    if key == slot_residual.NAME:
        slot_residual.continuity(points, review, offset, sessions)


class HistoryPanel(NamedTuple):
    """Process-local representation of the original, never a wire value or a trust flag."""
    raw: bytes

    def fits(self, frozen, end):
        # Reopen the pinned policy even on a hit. The caller has just reopened
        # the history under the current approval and checked its permissions.
        live_settings()
        check(type(self.raw) is bytes and type(frozen) is bytes, "R02_DELIVERY")
        return _historical(frozen, end, self.raw)


@lru_cache(maxsize=1)
def _historical(frozen, end, raw):
    """Only one scheduled close and exact frozen originals. No current prices or permissions."""
    context, history = decode(frozen), decode(raw)
    check(canonical(history) == raw, "SHADOW_BYTES")
    review = context["review"]
    check(history.keys() == review["history"].keys(), "R02_HISTORY_KEYS")
    session = context["session"]
    opening, close = instant(session["open_at"]), instant(session["close_at"])
    _, offset = _slot_position(opening, end, close, 2)
    target = dict(session_date=session["session_date"], slot_end=end.isoformat(), slot_minutes=2)
    traces, result = {}, {}
    for key, points in sorted(history.items()):
        ref = _reference(context["prior"]["instrument_id"], key, review)
        _history(points, review, key, ref, offset, traces, context["sessions"])
        result[key] = seasonal_fit(target, points, sessions=context["sessions"],
                                   fit_at=review["fit_at"], series_ref=ref, binary=_binary(key))
    return MappingProxyType(result)


def delivery_hash(frozen, end, delivery, *, prefix=None):
    """Hash exactly the public canonical receipt, including the complete original panel."""
    history = delivery.get("history") if type(delivery) is dict else None
    if type(history) is not HistoryPanel:
        if prefix is None:
            return digest(canonical(delivery))
        return digest(canonical(prefix if delivery is None else [*prefix, delivery]))
    check(set(delivery) - {"flow"} == {"history", "minutes"}, "R02_DELIVERY")
    history.fits(frozen, end)  # Reject arbitrary bytes before using their canonical encoding.
    # The canonical object orders history before minutes. Stream the exact
    # verified bytes so a multi-factor panel need not be serialized again.
    h = sha256()
    if prefix is not None:
        check(type(prefix) is list and prefix, "SLOT_BINDING")
        h.update(canonical(prefix)[:-1] + b",")
    if "flow" in delivery:
        h.update(b'{"flow":' + canonical(delivery["flow"]) + b',"history":')
    else:
        h.update(b'{"history":')
    h.update(history.raw)
    h.update(b',"minutes":')
    h.update(canonical(delivery["minutes"]))
    h.update(b"}" if prefix is None else b"}]")
    return h.hexdigest()


def checked_values(frozen, delivery, *, features, tapes, approved_refs):
    """Recompute all model inputs outside the frozen arithmetic kernel."""
    if frozen is None or delivery is None:
        raise SampleGap("R02_EVIDENCE_REQUIRED")
    context = decode(frozen)
    review = context["review"]
    original = delivery["history"]
    end = instant(features["slot_end"])
    prepared = type(original) is HistoryPanel
    history = original.fits(frozen, end) if prepared else original
    check(prepared or type(history) is dict, "R02_HISTORY_KEYS")
    rows = {row["factor_id"]: row for row in features["factors"]}
    if set(history) < set(review["history"]):
        raise SampleGap("R02_MISSING_PANEL")
    check(len(rows) == len(features["factors"]) and
          set(rows) == set(review["history"]) == set(history)
          and set(delivery) - {"flow"} == {"history", "minutes"} and set(delivery["minutes"]) == set(_FEEDS)
          and features["transform_audit_ref"] == delivery_hash(frozen, end, delivery), "R02_DELIVERY")
    if "flow" in delivery:
        check(type(delivery["flow"]) is dict, "R02_FLOW_SOURCE")
    raw = _current(context, tapes, features, delivery.get("flow"))
    state = raw.get("application")
    if state and state["reference"] not in approved_refs:
        raise SampleGap("R02_OPENING_REFERENCE")
    values, traces = {}, {}
    for key, row in rows.items():
        binary = _binary(key)
        if state and key in state["waiting"]:
            ref = _reference(raw["instrument_id"], key, review)
            check(ref in approved_refs and row == slot_opening.marker(key, features["slot_end"]),
                  "R02_OPENING_CLOCK")
            if prepared:
                check(history[key].series_ref == ref and history[key].binary == binary, "R02_DELIVERY")
            else:
                _history(history[key], review, key, ref, raw["position"][1], traces, context["sessions"])
                target = dict(session_date=features["target_session"], slot_end=features["slot_end"],
                              slot_minutes=features["slot_minutes"])
                seasonal_fit(target, history[key], sessions=context["sessions"],
                             fit_at=review["fit_at"], series_ref=ref, binary=binary)
            continue
        observed, bar_end = observed_factor(raw, key)
        if slot_reversal.definition(key):
            if raw["reversals"][key]["reference"] not in approved_refs:
                raise SampleGap("R02_REVERSAL_REFERENCE")
            check(type(row["value"]["raw"]) is bool
                  and type(row["value"]["centered"]) in (float, int), "R02_REVERSAL_REFERENCE")
        if key == slot_residual.NAME and raw["residual_ref"] not in approved_refs:
            raise SampleGap("R02_RESIDUAL_REFERENCE")
        if key == slot_volume.NAME and raw["volume_reference"] not in approved_refs:
            raise SampleGap("R02_VOLUME_REFERENCE")
        if key in slot_momentum.PERIODS and raw["momentum_scale_refs"][key] not in approved_refs:
            raise SampleGap("R02_MOMENTUM_" + str(slot_momentum.PERIODS[key]) + "M_REFERENCE")
        ref = _reference(raw["instrument_id"], key, review)
        if prepared:
            fit = history[key]
            check(fit.series_ref == ref and fit.binary == binary, "R02_DELIVERY")
            score, reason = fit.apply(observed, end, raw["available_at"])
        else:
            points = history[key]
            _history(points, review, key, ref, raw["position"][1], traces, context["sessions"])
            current = dict(session_date=raw["target_session"], series_ref=ref, slot_minutes=2,
                           slot_end=raw["slot_end"], available_at=raw["available_at"], value=observed)
            result = normalize_seasonal(current, points, sessions=context["sessions"],
                                        fit_at=review["fit_at"], series_ref=ref, binary=binary)
            score, reason = result["value"], result["reason"]
        if reason:
            raise SampleGap("R02_" + reason)
        value = row["value"]
        check(instant(row["source_bar_end"]) == instant(bar_end) <= end == instant(row["effective_from"])
              and value["transform"] == ("CENTER_BINARY" if binary else "WINSOR_Z")
              and value["reference_ref"] == ref and ref in approved_refs
              and (binary or value["r02_decision_ref"] == DECISION in approved_refs)
              and value["raw"] == observed
              and value["centered" if binary else "z"] == score, "R02_MISMATCH")
        values[key] = slot_reversal.scaled(key, score)
    return values
