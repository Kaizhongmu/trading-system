"""Constructed arithmetic cases only. No observed label library or real review."""
from copy import deepcopy
from datetime import date
import unittest

from trading_system.core import canonical, digest, validate
from trading_system.event_curve import event_review_digest, fit_event_curve, verify_event_curve
from trading_system.prior import daily_increment
from trading_system.run_policy import decision_ref
from trading_system.trading_clock import calendar_rows


GROUP = ("category", "earnings", "negative", "above", "trend", "period")
OTHER = (*GROUP[:-1], "another")


def library():
    rows = calendar_rows(date(2026, 1, 2), date(2026, 3, 2), available_at="2026-01-01T00:00:00Z")
    return dict(rows=[], approved={}, sessions=rows, as_of=rows[-1]["close_at"],
                group=GROUP, instrument_id="target", direction_sign=-1,
                r01_decision_ref=decision_ref("R01"), t07_decision_ref=decision_ref("T07"))


def append(data, parent, symbol, index, y, *, group=GROUP, event=None):
    days = [s for s in data["sessions"] if s["session_type"] == "regular"]
    day, previous = days[index], days[index - 1]
    event = event or parent

    def observed(start, end):
        return dict(state="observed", start_at=start, end_at=end, residual_bps=-y, reason=None)

    row = dict(event_id=event, instrument_id=symbol, event_revision=1, event_session_type="premarket",
               first_affected_session=day["session_date"], k=0, trading_date=day["session_date"],
               partial=False, overnight=observed(previous["close_at"], day["open_at"]),
               intraday=observed(day["open_at"], day["close_at"]), volume_ratio=1, gap_flag=False,
               missing_fields=[], market_ref="m", sector_ref="s", beta_snapshot_ref="b",
               price_snapshot_ref="p", adjustment_version="a", matured_at=day["close_at"],
               backfill_version="v")
    data["rows"].append(row)
    data["approved"][event, symbol, 0] = digest(canonical(row)), group, parent, day["open_at"]


def pooled(count=15, days=10):
    data = library()
    for i in range(count):
        append(data, str(i), "i" + str(i), 1, i)
    for j in range(2, days + 1):
        append(data, "other" + str(j), "peer", j, 100, group=OTHER)
    return data


def fitted(count):
    data = library()
    for i in range(count):
        # Two observations per segment per parent, with common mean exactly 1.
        y = 2 + i % 2
        append(data, str(i), "target", i + 1, y)
        append(data, str(i), "peer", i + 1, 2 - y)
    return data


def review(data, payload):
    return dict(reviewed_digest=event_review_digest(payload, **data),
                verified_refs={payload["r01_decision_ref"], payload["history_weight_version"],
                               payload["response"]["joint_fit_ref"], payload["segment_report_ref"]})


class EventCurve(unittest.TestCase):
    def test_library_days_and_six_part_scope(self):
        for data, reason in ((pooled(days=9), "SHORT_LIBRARY"), (pooled(14), "SHORT_GROUP")):
            result = fit_event_curve(**data)
            self.assertEqual(result["reason"], reason)
            self.assertIsNone(result["payload"])
        data = pooled()
        result = fit_event_curve(**data)
        payload = result["payload"]
        validate("predictions.response", payload)
        self.assertEqual((payload["mature_sessions"], payload["cohort_event_count"]), (10, 15))
        curve = payload["response"]
        self.assertEqual((curve["mode"], curve["scale"], curve["scale_variance"]), ("POOLED", 1, 0))
        self.assertAlmostEqual(curve["h_on"][0]["increment_bps"], 7)
        self.assertAlmostEqual(curve["h_on"][0]["variance_bps2"], 20 / 15)
        self.assertEqual(curve["h_id"][1], dict(eligible_events=0, unavailable_reason="SHORT_POINT"))
        with self.assertRaisesRegex(ValueError, "NO_INCREMENT"):
            daily_increment(curve, k=1, direction=-1, intensity=1, credibility=1)
        self.assertFalse(result["published"])
        self.assertNotIn("residual_bps", str(result))
        self.assertEqual(verify_event_curve(payload, **data, **review(data, payload)), result)

    def test_weighted_mean_variance(self):
        data = library()
        for i in range(15):
            append(data, str(i), "target", i + 1, i)
        point = fit_event_curve(**data)["payload"]["response"]["h_on"][0]
        weights = [2 ** (i / 252) for i in range(15)]
        mean = sum(i*w for i, w in enumerate(weights)) / sum(weights)
        variance = 15/14 * sum((w*(i-mean))**2 for i, w in enumerate(weights)) / sum(weights)**2
        self.assertAlmostEqual(point["increment_bps"], mean)
        self.assertAlmostEqual(point["variance_bps2"], variance)

    def test_cluster_before_squaring_and_preserve_variance_when_clipped(self):
        short = fit_event_curve(**fitted(29))["payload"]["response"]
        self.assertEqual((short["scale"], short["scale_variance"]), (1, 0))
        result = fit_event_curve(**fitted(30))
        curve = result["payload"]["response"]
        weights = [2 ** (i / 252) for i in range(30)]
        y = [2 + i % 2 for i in range(30)]
        slope = sum(w*v for w, v in zip(weights, y)) / sum(weights)
        # The two scores for each announcement are equal, each with half the weight.
        score_ss = sum((w*(v-slope))**2 for w, v in zip(weights, y))
        self.assertAlmostEqual(result["audit"]["raw_scale"], slope)
        self.assertEqual((curve["mode"], curve["scale"]), ("FITTED", 1.3))
        self.assertAlmostEqual(curve["scale_variance"], .25 * 30/29 * score_ss / sum(weights)**2)

    def test_overlap_and_no_new_observations(self):
        data = pooled()
        previous = tuple(str(i) for i in range(15))
        self.assertEqual(fit_event_curve(**data, previous_announcements=previous)["reason"],
                         "NO_NEW_SAMPLE")
        append(data, "conflict", "i0", 1, 4)
        result = fit_event_curve(**data)
        self.assertEqual(result["reason"], "JOINT_FIT_REQUIRED")
        self.assertIsNone(result["payload"])

    def test_same_parent_does_not_inflate_count(self):
        data = pooled(14)
        append(data, "0", "another", 1, 30, event="another-event")
        self.assertEqual(fit_event_curve(**data)["reason"], "SHORT_GROUP")

    def test_direction_and_decisions(self):
        data = pooled()
        for change in (dict(direction_sign=1), dict(direction_sign=True),
                       dict(t07_decision_ref="x"), dict(r01_decision_ref="x")):
            with self.assertRaises(ValueError):
                fit_event_curve(**dict(data, **change))

    def test_independent_replay(self):
        data = pooled()
        payload = fit_event_curve(**data)["payload"]
        proof = review(data, payload)
        with self.assertRaisesRegex(ValueError, "RESPONSE_REFS"):
            verify_event_curve(payload, **data, **dict(proof, verified_refs={"ok"}))
        with self.assertRaisesRegex(ValueError, "RESPONSE_REVIEW_MISMATCH"):
            verify_event_curve(payload, **data, **dict(proof, reviewed_digest="approved"))
        changed = deepcopy(payload)
        changed["response"]["h_id"][0]["variance_bps2"] = 0
        with self.assertRaisesRegex(ValueError, "RESPONSE_REPLAY"):
            verify_event_curve(changed, **data, **review(data, changed))
        with self.assertRaisesRegex(ValueError, "RESPONSE_REPLAY"):
            verify_event_curve(payload, **data, **proof, previous_announcements=["0"])
        data["rows"][0]["intraday"]["residual_bps"] = 1
        with self.assertRaisesRegex(ValueError, "GROUP_BINDING"):
            verify_event_curve(payload, **data, **proof)

    def test_only_one_eligible_segment_cannot_fill_the_other(self):
        data = pooled()
        row = data["rows"][0]
        row["overnight"] = dict(state="unobservable", start_at=None, end_at=None,
                                residual_bps=None, reason="gap")
        row["missing_fields"] = ["overnight"]
        key = row["event_id"], row["instrument_id"], 0
        data["approved"][key] = (digest(canonical(row)), *data["approved"][key][1:])
        curve = fit_event_curve(**data)["payload"]["response"]
        self.assertEqual(curve["h_on"][0], dict(eligible_events=14, unavailable_reason="SHORT_POINT"))
        self.assertEqual(curve["h_id"][0]["eligible_events"], 15)
        with self.assertRaisesRegex(ValueError, "NO_INCREMENT"):
            daily_increment(curve, k=0, direction=-1, intensity=.5, credibility=.5)

    def test_unobservable_dates_do_not_age_the_library(self):
        data = pooled()
        row = data["rows"][-1]
        row["missing_fields"] = ["overnight", "intraday"]
        for side in row["missing_fields"]:
            row[side] = dict(state="unobservable", start_at=None, end_at=None,
                             residual_bps=None, reason="gap")
        key = row["event_id"], row["instrument_id"], 0
        data["approved"][key] = (digest(canonical(row)), *data["approved"][key][1:])
        self.assertEqual(fit_event_curve(**data)["reason"], "SHORT_LIBRARY")

    def test_target_and_hidden_scope_are_bound(self):
        data = pooled()
        payload = fit_event_curve(**data)["payload"]
        proof = review(data, payload)
        for change in (dict(group=OTHER), dict(instrument_id="another")):
            with self.assertRaises(ValueError):
                verify_event_curve(payload, **dict(data, **change), **proof)
