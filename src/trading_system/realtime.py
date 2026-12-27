"""Part 2 input checks and offline rehearsal. No receiver, orders or online fit."""
from __future__ import annotations

from datetime import timedelta
from types import MappingProxyType

from .core import canonical, check, digest, instant, validate
from . import conditional_gate, slot_opening
from .costs import checked_cost, cost_display
from .factor_delivery import (RULE, SampleGap, checked_values, delivery_hash, freeze_review,
                              inspect_minutes)
from .health import stopped
from .kernel import forecast_values, gate_branch, lookup, mix, opening_values
from .sessions import validate_session
from .trading_clock import recorded_checkpoint
from .slots import HORIZON, latency_status, next_slot, step, variance_table


def _coefficients(rows):
    result = {}
    for name, group in rows.items():
        result[name] = {item["factor_id"]: item["weight_bps"] for item in group}
        check(len(result[name]) == len(group), "DUPLICATE_COEFFICIENT")
    return result


def _new_event(flags, evidence, *, opening, end, minutes, threshold):
    """External reviewer binds each flag, measured intensity and first known time."""
    seen, active = set(), False
    for item in flags:
        ref = item["review_ref"]
        check(ref not in seen and ref in evidence, "UNREVIEWED_FLAG")
        seen.add(ref)
        signed, first_known, intensity = evidence[ref]
        approved, effective = instant(item["approved_at"]), instant(item["effective_from"])
        known = instant(first_known)
        check(signed == digest(canonical(item)) and opening <= known <= approved
              and next_slot(approved, opening, minutes) == effective <= end, "FLAG_CLOCK")
        check(type(intensity) in (int, float) and 0 <= intensity <= 1
              and type(threshold) in (int, float) and 0.5 <= threshold <= 1, "FLAG_THRESHOLD")
        if intensity >= threshold and end < known + timedelta(minutes=10):
            active = True
    check(seen == set(evidence), "INCOMPLETE_FLAGS")
    return active


def _values(rows, *, opening, end, weights, approved_refs):
    required = {key for key, _ in weights.entries}
    values = {}
    for factor in rows:
        source = instant(factor["source_bar_end"])
        check(opening < source <= instant(factor["effective_from"]) <= end, "FACTOR_CLOCK")
        key, value = factor["factor_id"], factor["value"]
        check(key not in values, "DUPLICATE_FACTOR")
        if value["transform"] == "MISSING":
            values[key] = None
            continue
        check(value["reference_ref"] in approved_refs, "FACTOR_REFERENCE")
        # A non-empty reference cannot decide the outstanding 20/40-session rule.
        # Continuous comparisons live in intraday.normalize_diagnostic only.
        if value["transform"] == "WINSOR_Z":
            check(value["r02_decision_ref"] in approved_refs, "R02_REFERENCE")
            check(key not in required, "R02_UNRESOLVED")
            values[key] = None
            continue
        values[key] = value["centered"]
    check(all(values.get(k) is not None for k, _ in weights.entries), "REQUIRED_FACTOR_MISSING")
    return {k: values[k] for k, _ in weights.entries}


def _aligned(signal, f, prior_id, version, issued, health):
    t = instant(signal.slot_end)
    check(f["instrument_id"] == signal.instrument_id and f["target_session"] == signal.target_session
          and f["slot_minutes"] == signal.slot_minutes and f["prior_card_id"] == prior_id
          and f["rule_version"] == version, "FEATURE_VERSION")
    check(instant(f["last_bar_start"]) == t - step(signal.slot_minutes)
          and instant(f["last_bar_end"]) == t == instant(f["slot_end"])
          <= instant(f["received_at"]) <= instant(f["available_at"]) <= issued
          and latency_status(issued - t) == "READY", "FEATURE_CLOCK")
    check(all(instant(health[name]["available_at"]) <= instant(f["available_at"])
              for name in ("equity", "market", "sector")), "FUTURE_FEED")


class Replay:
    """One reviewed local calculation per instrument, prior, model and trading day.

    The independent caller checks permissions, review/expiry, session, rule and
    source identity, and binds the exact snapshots. Digests alone are not approval.
    No diagnostic value is copied into the outbound stop message.
    """
    def __init__(self, *, prior, session, model, table, as_of, slot_minutes,
                 verified_digest, threshold, gate_evidence, clock=None, factor_review=None,
                 residual_ref=None, flow_ref=None):
        inputs = [prior, session, model, table, as_of, slot_minutes, threshold, gate_evidence]
        if clock is not None:
            inputs.append(clock)
        if factor_review is not None:
            check(clock is not None, "CLOCK_REQUIRED")
            inputs.append(factor_review)
        check(verified_digest == digest(canonical(inputs)), "UNVERIFIED_INPUT")
        validate("predictions.prior", prior)
        validate("predictions.training", model)
        validate_session(session, as_of)
        premarket = session["previous_session"]
        if clock is not None or session["session_date"] >= "2025-01-01":
            point = recorded_checkpoint(session, clock, as_of=as_of)
            check(point.version in ("v1", "v2") and
                  instant(point.cutoff_at) == instant(prior["cutoff_at"]), "PRIOR_CHECKPOINT")
            if point.version == "v2":
                premarket = point.target_session
        check(session["session_type"] != "closed" and prior["target_session"] == session["session_date"]
              and prior["half_day"] == (session["session_type"] == "early_close")
              and prior["premarket_session"] == premarket
              and instant(prior["flag_available_at"]) <= instant(prior["cutoff_at"])
              <= instant(as_of) < instant(session["open_at"]), "WRONG_PRIOR_DAY")
        required = {model["g_diagnostics_ref"], model["review_ref"]}
        if model["g"]["mode"] == "LOOKUP":
            required.update((model["g"]["validation_ref"], model["g"]["table_ref"]))
        check(model["disposition"] in ("PROPOSE_SHADOW", "CONTINUE_SHADOW")
              and type(gate_evidence) in (list, tuple)
              and required <= set(gate_evidence), "MODEL_NOT_REVIEWED")
        self.opening, self.close = instant(session["open_at"]), instant(session["close_at"])
        self.identity = (prior["instrument_id"], prior["target_session"], slot_minutes)
        self.prior_id, self.version = prior["prior_card_id"], model["rule_version"]
        self.mu = prior["mu_id_bps"]
        self.threshold = threshold
        self.weights = mix(prior["regime"], _coefficients(model["coefficients"]))
        self.windows = MappingProxyType(variance_table(
            open_at=session["open_at"], close_at=session["close_at"], slot_minutes=slot_minutes,
            shares=prior["variance_shares"], sigma_day_bps=prior["sigma_day_bps"]))
        selector = (conditional_gate.branch if conditional_gate.approved(table, model, factor_review)
                    else gate_branch)
        gates = {}
        for major in (False, True):
            branch = selector(prior["regime"], major_news=major, q_sigma=prior["q_sigma"],
                                 mu_id_bps=self.mu, sigma_day_bps=prior["sigma_day_bps"])
            gates[major] = lookup(table, branch, validated=True,
                                  beats_unit=model["g"]["mode"] == "LOOKUP")
        self.gates = MappingProxyType(gates)
        self.model_digest = verified_digest
        self._review = None
        self._prior_expiry = None
        self._opening_refs = MappingProxyType({})
        if factor_review is not None:
            self._review = freeze_review(factor_review, inputs=inputs[:-1], residual_ref=residual_ref,
                                         flow_ref=flow_ref,
                                         required={k for k, _ in self.weights.entries})
            self._prior_expiry = instant(factor_review["prior_envelope"]["valid_until"])
            if "opening_plan" in factor_review:
                plan = factor_review["opening_plan"]
                self._opening_refs = MappingProxyType({
                    t: slot_opening.application(plan, prior, t)["reference"] for t in self.windows
                    if (t - self.opening) // step(slot_minutes) <= plan["first_factor_slot"]})
        self._last = None

    def evaluate(self, signal, *, guard, health, halted, warm, features, cost, cost_ref,
                 bucket, flags, approved_refs, at, receipt, delivery=None):
        """Offline use always withholds. Diagnostics cannot authorize a slot."""
        stop, values = self._compute(signal, guard=guard, health=health, halted=halted, warm=warm,
                                     features=features, cost=cost, cost_ref=cost_ref, bucket=bucket,
                                     flags=flags, approved_refs=approved_refs, at=at, receipt=receipt,
                                     delivery=delivery)
        if stop is None:
            reasons = ("OFFLINE_ONLY",) if self._review else ("OFFLINE_ONLY", "R02_UNRESOLVED")
            stop = stopped(signal, at, *reasons)
        return dict(message=stop, diagnostic=values, published=False)

    def _compute(self, signal, *, guard, health, halted, warm, features, cost, cost_ref,
                 bucket, flags, approved_refs, at, receipt, delivery=None):
        """A slot is consumed once even if a source fails. No retries or retrofits."""
        t = instant(signal.slot_end)
        check((signal.instrument_id, signal.target_session, signal.slot_minutes) == self.identity
              and self.opening < t <= self.close and not (t - self.opening) % step(signal.slot_minutes)
              and (self._last is None or self._last < t), "SLOT_SCOPE_OR_REPLAY")
        check(instant(at) >= t, "ISSUE_BEFORE_CLOSE")
        self._last = t
        within_window = t + HORIZON <= self.close
        verified, observed, tapes = False, health, None
        try:
            slot = [self.model_digest, vars(signal), health, halted, warm, features,
                    cost, cost_ref, bucket, flags, sorted(approved_refs), at]
            check(receipt == delivery_hash(self._review, t, delivery, prefix=slot), "SLOT_BINDING")
            if self._review is not None and delivery is not None and within_window:
                # Authenticate the current snapshot independently of factor history.
                # Unbound bytes must not open a global circuit.
                minutes = delivery["minutes"]
                check(features["market_snapshot_ref"] == digest(canonical(minutes))
                      and features["market_snapshot_ref"] in approved_refs
                      and features["instrument_id"] == signal.instrument_id
                      and features["target_session"] == signal.target_session
                      and features["slot_minutes"] == signal.slot_minutes
                      and instant(features["slot_end"]) == t, "R02_MINUTES")
                observed, tapes = inspect_minutes(self._review, minutes, health=health)
            verified = True
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError):
            # The independent health feed and existing circuits still apply.
            pass
        stop = guard.inspect(signal, at=at, health=observed, halted=halted,
                             warm=warm, within_window=within_window)
        if stop:
            return stop, None
        if self._prior_expiry is not None and instant(at) >= self._prior_expiry:
            return stopped(signal, at, "PRIOR_EXPIRED"), None
        if t not in self.windows:
            return stopped(signal, at, "NO_VARIANCE"), None
        try:
            check(verified, "SLOT_BINDING")
            if self._review is not None:
                check(type(health) is dict and set(health) == {"market", "sector", "equity"}
                      and all(set(row) == {"status", "end", "available_at"} for row in health.values()),
                      "R02_HEALTH_KEYS")
            validate("predictions.features", features)
            _aligned(signal, features, self.prior_id, self.version, instant(at), health)
            check({features[k] for k in ("market_snapshot_ref", "transform_audit_ref",
                  "order_flow_quality_ref")} <= set(approved_refs), "AUDIT_REFS")
            major = _new_event(features["flag_updates"], flags, opening=self.opening, end=t,
                               minutes=signal.slot_minutes, threshold=self.threshold)
            if self.version == RULE or self._review is not None or delivery is not None:
                values = checked_values(self._review, delivery, features=features, tapes=tapes,
                                        approved_refs=approved_refs)
            else:
                values = _values(features["factors"], opening=self.opening, end=t,
                                 weights=self.weights, approved_refs=approved_refs)
            branch, g = self.gates[major]
            if t in self._opening_refs:
                numbers = opening_values(self.windows[t], mu_id_bps=self.mu,
                                         r_sofar_bps=features["r_sofar_bps"], g=g)
            else:
                numbers = forecast_values(self.windows[t], mu_id_bps=self.mu,
                                          r_sofar_bps=features["r_sofar_bps"], weights=self.weights,
                                          g=g, factors=values)
            total = None
            if cost is not None:
                check(cost_ref in approved_refs, "COST_REF")
                total = checked_cost(cost, instrument_id=signal.instrument_id, time_bucket=bucket,
                                     as_of=features["available_at"], method="historical_median")
            numbers.update(g_branch=branch, horizon_minutes=6, horizon_end=self.windows[t].horizon_end,
                           ofi_mode=features["ofi_mode"],
                           cost=slot_opening.cost(cost_display(numbers["r_hat_bps"], total, cost_ref),
                                                  self._opening_refs.get(t)))
        except SampleGap as exc:
            return stopped(signal, at, str(exc)), None
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError):
            return stopped(signal, at, "INVALID_OR_INCOMPLETE_SNAPSHOT"), None
        return None, numbers
