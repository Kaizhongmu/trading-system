"""Offline RUN-01 event responses. Only the reviewed aggregate can leave stage two."""
from __future__ import annotations

from .core import canonical, check, digest, validate
from .events import direction_group
from .hierarchical import fit_response
from .run_policy import decision_ref, overlay


def _pin(value):
    return digest(canonical(value))


def _binding(*, rows, sessions, approved, as_of, group, instrument_id, direction_sign,
             r01_decision_ref, t07_decision_ref, previous_announcements=()):
    check(r01_decision_ref == decision_ref("R01")
          and t07_decision_ref == decision_ref("T07"), "RESPONSE_DECISION")
    check(type(group) is tuple and len(group) == 6 and type(direction_sign) is int
          and direction_sign in (-1, 1) and direction_group(direction_sign) == group[2]
          and group[1] in ("earnings", "guidance", "rating", "product", "macro", "personnel", "other")
          and group[3] in ("above", "inline", "below", "no_baseline"), "RESPONSE_SCOPE")
    check(type(previous_announcements) in (tuple, list, set, frozenset)
          and all(type(p) is str and p.strip() for p in previous_announcements)
          and len(set(previous_announcements)) == len(previous_announcements), "PREVIOUS_IDS")
    # Never stringify composite keys. Require reusable collections for replay.
    check(type(rows) in (tuple, list) and type(sessions) in (tuple, list)
          and type(approved) is dict, "RESPONSE_SNAPSHOT")
    approvals = sorted(approved.items(), key=lambda entry: canonical(entry[0]))
    return _pin(dict(rows=rows, sessions=sessions, approved=approvals, as_of=as_of,
                     group=group, instrument_id=instrument_id, direction_sign=direction_sign,
                     previous=sorted(previous_announcements), r01=r01_decision_ref,
                     t07=t07_decision_ref))


def _check_parents(rows, approved):
    parents, versions = {}, {}
    for row in rows:
        event, symbol = row["event_id"], row["instrument_id"]
        key = event, symbol, row["k"]
        check(key in approved, "UNAPPROVED_LABEL")
        _, scope, parent, usable_at = approved[key]
        check(parents.setdefault(event, parent) == parent, "PARENT_CONFLICT")
        identity = (scope, row["event_revision"], row["first_affected_session"],
                    row["event_session_type"], usable_at)
        check(versions.setdefault((event, symbol), identity) == identity, "LABEL_REVISION_MIX")


def fit_event_curve(rows, *, sessions, approved, as_of, group, instrument_id, direction_sign,
                    r01_decision_ref, t07_decision_ref, previous_announcements=()):
    """Compute a candidate from the complete independently resolved label library."""
    snapshot = _binding(rows=rows, sessions=sessions, approved=approved, as_of=as_of, group=group,
                        instrument_id=instrument_id, direction_sign=direction_sign,
                        previous_announcements=previous_announcements,
                        r01_decision_ref=r01_decision_ref, t07_decision_ref=t07_decision_ref)
    _check_parents(rows, approved)
    half_life = overlay()["T07"]["half_life_sessions"]
    fit = fit_response(rows, sessions=sessions, approved=approved, as_of=as_of, group=group,
                       instrument_id=instrument_id, direction_sign=direction_sign,
                       previous_announcements=previous_announcements, t07=half_life)
    audit = dict(snapshot_digest=snapshot, half_life_sessions=half_life, group=group,
                 direction_sign=direction_sign, mature_sessions=fit["mature_sessions"],
                 group_events=fit["group_events"], instrument_events=fit["instrument_events"],
                 new_events=fit["new_events"], weight=fit["weight"], raw_scale=fit.get("raw_scale"),
                 variance_method="parent_cluster_conditional_pre_clamp")
    result = dict(status=fit["status"], reason=fit["reason"], published=False, payload=None,
                  audit=audit)
    if fit["status"] != "ok":
        return result
    response = dict(mode="FITTED" if fit["weight"] else "POOLED",
                    joint_fit_ref=_pin([snapshot, fit]), scale=fit["scale"],
                    scale_variance=fit["scale_variance"], h_on=fit["h_on"], h_id=fit["h_id"])
    payload = dict(instrument_id=instrument_id, category_id=group[0], event_type=group[1],
                   direction_group=group[2], surprise_group=group[3], as_of=as_of,
                   r01_decision_ref=r01_decision_ref, history_weight_version=t07_decision_ref,
                   mature_sessions=fit["mature_sessions"], cohort_event_count=fit["group_events"],
                   instrument_event_count=fit["instrument_events"], segment_report_ref=_pin(audit),
                   response=response)
    payload["response_id"] = _pin(payload)
    validate("predictions.response", payload)
    return dict(result, payload=payload)


def event_review_digest(payload, **inputs):
    """Offline review material. This digest does not establish reviewer authority."""
    return _pin([payload, _binding(**inputs)])


def verify_event_curve(payload, *, verified_refs, reviewed_digest, **inputs):
    """Recompute the complete aggregate. The caller independently authenticates both pins."""
    validate("predictions.response", payload)
    result = fit_event_curve(**inputs)
    check(result["status"] == "ok", "RESPONSE_DEGRADED")
    check(canonical(result["payload"]) == canonical(payload), "RESPONSE_REPLAY")
    refs = {payload["r01_decision_ref"], payload["history_weight_version"],
            payload["segment_report_ref"], payload["response"]["joint_fit_ref"]}
    check(type(verified_refs) in (set, frozenset, dict) and refs <= set(verified_refs),
          "RESPONSE_REFS")
    check(reviewed_digest == event_review_digest(payload, **inputs), "RESPONSE_REVIEW_MISMATCH")
    return result
