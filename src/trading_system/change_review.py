"""M6 preflight of a single, already reviewed change. No approval or release API."""
from __future__ import annotations

from fractions import Fraction

from .baseline import _number, _references
from .core import ET, canonical, check, digest, instant, validate
from .sessions import trading_days
from .shadow import _FIRST, assess
from .slots import step
from .training import _comparison, _net_gate, inspect_candidate

_WEIGHTS = {"barrier", "growth", "profitability", "maturity", "demand_fit", "rule40"}
_PROMOTION = {"regression", "shadow", "comparison", "out_of_sample", "net_cost"}


def _weights(values):
    check(type(values) is dict and set(values) == _WEIGHTS
          and all(0 <= _number(v) <= 1 for v in values.values())
          and sum(Fraction(str(v)) for v in values.values()) == 1, "CHANGE_WEIGHTS")


def _single(change_refs, key):
    check(type(change_refs) is list and change_refs == [key], "SINGLE_CHANGE")


def _versions(change, current, candidate):
    kind = change["kind"]
    check(change["decision"] == "approved"
          and kind in ("model", "rule", "weights", "slot", "parameter", "window", "rollback"),
          "CHANGE_SCOPE")
    _references(change["change_id"], change["version"], change["reason"], *change["impact"],
                change["requested_by"], change["regression_ref"], candidate["version"],
                candidate["ref"])
    check(change["proposed_ref"] == candidate["ref"] and change["previous_ref"] != candidate["ref"]
          and candidate["object_kind"] in ("COLUMN", "RULE", "MODEL", "FACTOR"), "CANDIDATE")
    if current is None:
        check(change["previous_ref"] is None and kind != "rollback", "FIRST_RELEASE")
    else:
        _references(current["ref"], current["version"])
        check(current["ref"] == change["previous_ref"] and current["version"] != candidate["version"]
              and current["object_kind"] == candidate["object_kind"], "CURRENT_VERSION")
    if kind == "weights":
        _weights(candidate["weights"])
    if kind == "slot":
        step(candidate["slot_minutes"])


def _day(at):
    return at.astimezone(ET).date().isoformat()


def _effective(kind, approved_day, previous, effective):
    check(approved_day <= effective, "BACKDATED_CHANGE")
    if kind == "weights":
        check(previous <= approved_day < effective, "NEXT_TRADING_DAY")


def _approvals(change, manifest, scope, key, as_of):
    review, mu = manifest["review"], manifest["approval"]
    validate("communicate.review", review)
    _single(mu["change_refs"], key)
    _references(review["review_id"], review["reviewer"])
    check(review["subject"] == "release" and review["verdict"] == "accepted"
          and not review["missing_fields"] and not review["rework_scope"]
          and review["reviewer"] not in (change["requested_by"], "Mu")
          and set(review["input_refs"]) == {key, change["proposed_ref"]}
          and review["released_ref"] == change["proposed_ref"], "INDEPENDENT_QA")
    check(mu["approver"] == "Mu" and mu["decision"] == "approved"
          and mu["ref"] == change["mu_approval_ref"]
          and mu["kind"] == change["kind"] and mu["scope_digest"] == scope
          and mu["review_digest"] == digest(canonical(review)), "MU_CHANGE_APPROVAL")
    reviewed, approved = instant(review["reviewed_at"]), instant(mu["approved_at"])
    check(instant(change["submitted_at"]) <= reviewed <= approved <= instant(as_of), "CHANGE_CLOCK")
    return reviewed, approved


def _artifacts(change, proofs, review, scope, reviewed):
    topics = {"regression", "rollback"} if change["kind"] == "rollback" else _PROMOTION
    check(type(proofs) is dict and set(proofs) == topics, "CHANGE_EVIDENCE")
    refs, hashes, artifacts = set(), set(), {}
    for topic, proof in proofs.items():
        ref, value = proof["ref"], proof["artifact"]
        _references(ref)
        pin = digest(canonical(value))
        check(proof["verdict"] == "accepted" and proof["scope_digest"] == scope
              and type(value) is dict and proof["artifact_digest"] == pin and pin not in hashes
              and ref not in refs and ref not in (review["review_id"], change["mu_approval_ref"])
              and instant(proof["available_at"]) <= reviewed, "CHANGE_PROOF")
        refs.add(ref)
        hashes.add(pin)
        artifacts[topic] = value
    check(set(review["evidence_refs"]) == refs and review["review_id"] != change["mu_approval_ref"]
          and change["regression_ref"] == proofs["regression"]["ref"], "CHANGE_RECEIPTS")
    return artifacts


def _regression(result, previous, proposed):
    check(result["previous_version"] == previous and result["candidate_version"] == proposed
          and type(result["tests"]) is int and result["tests"] > 0
          and type(result["failures"]) is int and result["failures"] == 0, "CHANGE_REGRESSION")


def _rollback(record, current, candidate):
    """A rollback needs its own approval and an already verified recovery target."""
    _references(record["recovery_test_ref"], record["registry_ref"])
    check(record["from_version"] == current["version"] and record["target_ref"] == candidate["ref"]
          and record["target_version"] == candidate["version"], "ROLLBACK_TARGET")
    if record["mode"] == "STABLE":
        check(record["last_stable_ref"] == candidate["ref"], "ROLLBACK_STABLE")
    else:
        check(record["mode"] == "NO_PREDICTION" and record["last_stable_ref"] is None
              and candidate["mode"] == "NO_PREDICTION", "ROLLBACK_SAFETY")


def _duration(days, complete, alert):
    check(type(days) is int and days >= 10 and complete is True and alert is False,
          "SHADOW_DURATION")


def _winner(report, win):
    pair = report["paired_scores"]
    check(report["shadow_action"] == "CONTINUE" and pair.get("rollback_alarm") is False
          and pair.get("paired_sessions") == 10 and pair["mean_log_score_delta_nats_day"] > 0
          and win["result"] == "WON" and win["report_digest"] == digest(canonical(report)),
          "SHADOW_WIN")


def _shadow(current, candidate, args, wins):
    plan = args["plan"]
    check(plan["candidate_version"] == candidate["version"]
          and plan["object_kind"] == candidate["object_kind"], "SHADOW_CANDIDATE")
    control = plan["control"]
    if current is None:
        check(control["mode"] == "FIRST_RELEASE", "FIRST_CONTROLS")
    else:
        check(control["mode"] == "STABLE" and control["version"] == current["version"],
              "STABLE_CONTROL")
    result = assess(**args)
    _duration(result["effective_sessions"], result["duration_met"], result["shadow_alert"])
    check(set(wins) == set(result["reports"]), "MISSING_WIN")
    for name, report in result["reports"].items():
        _winner(report, wins[name])


def _calendar_scope(start, end, n, sessions, ready):
    days = trading_days(sessions, ready.isoformat())
    check(all(start <= d <= end for d in days) and n <= len(days)
          and all(instant(s["close_at"]) <= ready for s in sessions
                  if s["session_type"] != "closed"), "OOS_CALENDAR")


def _part2_gate(evaluation, pin, t22):
    """Reuse M3 family and g checks. Only a verified unit fallback can omit a win."""
    training = pin["training"]
    result = inspect_candidate(training, evaluation, family=pin["family"],
                               verified_digest=pin["verified_digest"], t22=t22)
    check(training["disposition"] in ("PROPOSE_SHADOW", "CONTINUE_SHADOW")
          and not result["blockers"], "OOS_TRAINING")
    gate = training["g"]
    if gate["mode"] == "LOOKUP":
        check(result["comparisons"]["g_equal_one"] is True
              and evaluation["controls"]["g_equal_one"]["mean_log_score_delta_nats_day"] > 0,
              "OOS_UNIT_GATE")
    else:
        check(gate["mode"] == "FALLBACK" and gate["value"] == 1, "OOS_FALLBACK")


def _oos(evaluation, plan, candidate, cost, ready):
    validate("predictions.evaluation", evaluation)
    controls, n = evaluation["controls"], evaluation["effective_sessions"]
    model = candidate["version"] if candidate["object_kind"] == "MODEL" else candidate["model_version"]
    check(evaluation["model_version"] == model and evaluation["target"] == plan["target"]
          and controls["part"] == plan["part"] and type(n) is int
          and 60 <= n <= evaluation["observations"]
          and evaluation["window_start"] <= evaluation["window_end"] <= _day(ready), "OOS_SCOPE")
    _calendar_scope(evaluation["window_start"], evaluation["window_end"], n,
                    candidate["evaluation_sessions"], ready)
    if plan["part"] == "PART2":
        _part2_gate(evaluation, candidate["training_evidence"], cost["t22"])
    for name in _FIRST[plan["part"]]:
        row = controls[name]
        if name == "ofi_only":
            check(row.get("mode") == "TRUE_OFI", "TRUE_OFI_REQUIRED")
            row = row["result"]
        check(_comparison(row, n) and row["mean_log_score_delta_nats_day"] > 0, "OOS_BASELINE")
        if plan["control"]["mode"] == "FIRST_RELEASE":
            check(row["baseline_version"] == plan["comparisons"][name]["version"], "OOS_VERSION")
    new = evaluation["new_factor"]
    check((new["status"] == "CANDIDATE") == (candidate["object_kind"] == "FACTOR"), "OOS_KIND")
    if new["status"] == "CANDIDATE":
        pair = new["comparison_without_factor"]
        check(new["candidate_id"] == candidate["factor_id"] and _comparison(pair, n, factor=True)
              and pair["mean_log_score_delta_nats_day"] > 0
              and pair["baseline_version"] != model, "OOS_FACTOR")
    net = evaluation["net_return"]
    _references(cost["t22_approval_ref"], cost["execution_audit_ref"])
    check(cost["evaluation_id"] == evaluation["evaluation_id"] and _net_gate(net, cost["t22"])
          and cost["execution_audit_ref"] == net["execution_audit_ref"], "OOS_NET_COST")


def preflight(*, change, manifest, sessions, as_of, verified_digest):
    """Read-only cross-check for one M6 promotion or dedicated rollback.

    An independent verifier authenticates approvals, current registry, single
    change scope and all artifacts, including T22, QA independence, frozen
    comparisons, holdout reuse, trial family, execution costs and calendar.
    Digests alone cannot establish authenticity. No operational permission
    follows from this check.

    Pin canonical [change, manifest, sessions, as_of]. manifest supplies
    change_refs ([change_id@version]), current (or None), candidate, review,
    approval and proofs by topic. Each accepted proof pins its own artifact,
    availability, reference and scope_digest over [change, current, candidate].
    The shadow artifact contains assess keyword arguments. comparison maps
    each control to an independently reviewed result and report_digest. On promotion,
    candidate includes evaluation_sessions for the test window and for PART2
    training_evidence (training, family, verified_digest for inspect_candidate).
    """
    check(verified_digest == digest(canonical([change, manifest, sessions, as_of])), "CHANGE_BINDING")
    validate("communicate.change", change)
    key = change["change_id"] + "@" + change["version"]
    _single(manifest["change_refs"], key)
    current, candidate = manifest["current"], manifest["candidate"]
    _versions(change, current, candidate)
    scope = digest(canonical([change, current, candidate]))
    reviewed, approved = _approvals(change, manifest, scope, key, as_of)
    effective = change["effective_session"]
    check(effective in trading_days(sessions, as_of), "CHANGE_CALENDAR")
    session = next(s for s in sessions if s["session_date"] == effective)
    check(instant(session["available_at"]) <= approved, "CHANGE_CALENDAR_TIME")
    _effective(change["kind"], _day(approved), session["previous_session"], effective)
    proofs = manifest["proofs"]
    data = _artifacts(change, proofs, manifest["review"], scope, reviewed)
    _regression(data["regression"], None if current is None else current["version"], candidate["version"])
    if change["kind"] == "rollback":
        _rollback(data["rollback"], current, candidate)
    else:
        args = data["shadow"]
        check(instant(args["as_of"]) <= instant(proofs["shadow"]["available_at"])
              <= instant(proofs["comparison"]["available_at"]), "SHADOW_PROOF_TIME")
        _shadow(current, candidate, args, data["comparison"])
        ready = instant(proofs["out_of_sample"]["available_at"])
        check(data["net_cost"]["t22_approval_ref"] != change["mu_approval_ref"], "T22_APPROVAL")
        _oos(data["out_of_sample"], args["plan"], candidate, data["net_cost"], ready)
    return dict(scope="EVIDENCE_ONLY", released=False, production_changed=False)
