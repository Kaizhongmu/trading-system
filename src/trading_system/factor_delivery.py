"""RUN-01 shadow replay. Verify the frozen panel and reconstruct the current slot.

The independent reader authenticates the review, history records and original
minute bytes through communicate. No approval authority or publishing here.
"""
from datetime import date, timedelta
import re

from .core import canonical, check, decode, digest, instant, validate
from .desk_inputs import settings
from .intraday import MinuteTape, raw_factors
from .run_policy import decision_ref, overlay
from .seasonality import normalize_seasonal
from .trading_clock import version_plan
from .training import inspect_candidate

RULE = "RUN-01.1"
DECISION = RULE + "/R02"
_FEEDS = {"equity": "equity", "market": "market_index", "sector": "sector_index"}
_RAW = {"slot_bps", "market_bps", "sector_bps", "spread_bps", "ma10_distance", "vwap_distance"}


class SampleGap(ValueError):
    """Only internally defined reasons can leave the offline verifier."""


def _sha(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "R02_HASH")


def series_ref(instrument, factor, feeds):
    return digest(canonical([DECISION, instrument, factor, feeds, 2]))


def freeze_review(review, *, inputs, required):
    """Pin review bytes, not a caller-owned mutable approval flag."""
    prior, session, model, table, as_of, width, threshold, gates, clock = inputs
    config, rules = settings(), overlay()
    check(type(review) is dict and set(review) == {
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
    # A v1 frozen before the weekend v2 deadline cannot be used after that deadline.
    final = version_plan(date.fromisoformat(session["session_date"]), clock["sessions"], as_of=as_of)[-1]
    check(instant(clock["cutoff_at"]) == instant(final.cutoff_at), "R02_STALE_CHECKPOINT")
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
        check(key in _RAW or key.startswith("candle_2m.") and key[10:].strip(),
              "R02_UNSUPPORTED")
        check(type(offsets) is dict and set(offsets) <= {str(i) for i in range(0, 30, 2)},
              "R02_OFFSETS")
        for pin in offsets.values():
            _sha(pin)
    frozen = {k: review[k] for k in ("history", "fit_at", "feeds")}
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


def _current(context, source_data, features):
    tapes, last_received = source_data
    check(last_received <= instant(features["received_at"]), "R02_RECEIPT")
    prior = context["prior"]
    raw = raw_factors(*tapes, slot_end=features["slot_end"], available_at=features["available_at"],
                      slot_minutes=2, previous_close=prior["previous_close"],
                      sigma_day_bps=prior["sigma_day_bps"])
    check(all(raw[k] == features[k] for k in ("realized_overnight_bps", "r_sofar_bps"))
          and features["ofi_mode"] == "MISSING", "R02_RETURNS")
    return raw


def _history(points, review, key, ref, offset, traces):
    pin = review["history"][key].get(str(offset))
    if not pin:
        raise SampleGap("R02_MISSING_PANEL")
    check(type(points) is list and digest(canonical(points)) == pin, "R02_PANEL_PIN")
    seen = set()
    for p in points:
        check(set(p) == {"session_date", "slot_minutes", "slot_end", "available_at", "value",
                         "series_ref", "sources"} and p["series_ref"] == ref
              and p["slot_minutes"] == 2 and set(p["sources"]) == set(_FEEDS), "R02_POINT")
        for name, source in p["sources"].items():
            check(type(source) is dict and set(source) == {"feed", "end", "available_at", "sha256"},
                  "R02_SOURCE_KEYS")
            sha = source["sha256"]
            _sha(sha)
            check(sha not in seen and source["feed"] == review["feeds"][name]
                  and instant(source["end"]) == instant(p["slot_end"])
                  <= instant(source["available_at"]) <= instant(p["available_at"]),
                  "R02_TRACE")
            stamp = (name, instant(source["end"]))
            check(traces.setdefault(stamp, source) == source
                  and traces.setdefault(sha, stamp) == stamp, "R02_TRACE_MIX")
            seen.add(sha)


def checked_values(frozen, delivery, *, features, tapes, approved_refs):
    """Recompute all model inputs outside the frozen arithmetic kernel."""
    if frozen is None or delivery is None:
        raise SampleGap("R02_EVIDENCE_REQUIRED")
    context = decode(frozen)
    review = context["review"]
    check(type(delivery["history"]) is dict, "R02_HISTORY_KEYS")
    rows = {row["factor_id"]: row for row in features["factors"]}
    if set(delivery["history"]) < set(review["history"]):
        raise SampleGap("R02_MISSING_PANEL")
    check(len(rows) == len(features["factors"]) and
          set(rows) == set(review["history"]) == set(delivery["history"])
          and set(delivery) == {"history", "minutes"} and set(delivery["minutes"]) == set(_FEEDS)
          and features["transform_audit_ref"] == digest(canonical(delivery)), "R02_DELIVERY")
    raw = _current(context, tapes, features)
    values, traces = {}, {}
    for key, row in rows.items():
        binary = key not in _RAW
        observed = raw["candles"][2]["flags"].get(key[10:]) if binary else raw["raw"][key]
        ref = series_ref(raw["instrument_id"], key, review["feeds"])
        points = delivery["history"][key]
        _history(points, review, key, ref, raw["position"][1], traces)
        current = dict(session_date=raw["target_session"], series_ref=ref, slot_minutes=2,
                       slot_end=raw["slot_end"], available_at=raw["available_at"], value=observed)
        result = normalize_seasonal(current, points, sessions=context["sessions"],
                                    fit_at=review["fit_at"], series_ref=ref, binary=binary)
        if result["reason"]:
            raise SampleGap("R02_" + result["reason"])
        end = instant(raw["slot_end"])
        value = row["value"]
        check(instant(row["source_bar_end"]) == end == instant(row["effective_from"])
              and value["transform"] == ("CENTER_BINARY" if binary else "WINSOR_Z")
              and value["reference_ref"] == ref and ref in approved_refs
              and (binary or value["r02_decision_ref"] == DECISION in approved_refs)
              and value["raw"] == observed
              and value["centered" if binary else "z"] == result["value"], "R02_MISMATCH")
        values[key] = result["value"]
    return values
