"""Constructed accounting vectors in isolated journals. No operational credit or sign-off."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading_system.core import canonical, digest, instant
from trading_system.live_streak import registration, registry_pin, summarize
from trading_system.shadow import _FIRST
from trading_system.shadow_journal import Journal
from trading_system.slots import slot_schedule
from trading_system.trading_clock import calendar_rows

START = "2026-11-25"
END = "2026-12-01"
LOCK = "2026-11-24T22:00:00Z"
AVAILABLE = "2026-11-23T12:00:00Z"


def pin(value):
    return digest(canonical(value))


def plan(key, part="PART1", target="overnight"):
    return registration(object_id=key, part=part, target=target if part == "PART1"
                        else "return_6min_bps", candidate_version="candidate-" + key,
                        instrument_ids=["A"], baseline_versions={n: n + "-version" for n in _FIRST[part]},
                        first_day=START, locked_at=LOCK, registration_ref="reg-"+key,
                        reviewer="qa", producer="model")


class Streak(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.journal = Journal(Path(tmp.name).resolve() / "isolated")
        self.pins = set()
        self.a = plan("one")
        self.b = plan("two", "PART2")
        self.c = plan("three", target="close_to_close")
        self.days = [s for s in calendar_rows(date.fromisoformat(START), date.fromisoformat(END),
                                              available_at=AVAILABLE) if s["open_at"]]

    def report(self, records, *plans, through=END, as_of="2026-12-01T23:00:00Z"):
        registry = {p["object_id"]: p for p in plans}
        return summarize(plans=registry, records=records, first_day=START, through=through,
                         as_of=as_of, calendar_available_at=AVAILABLE,
                         verified_pins=self.pins | {registry_pin(registry)})

    def record(self, reg, index, *, missing=(), mode="prospective", safe=True,
               late=False, ofi="TRUE_OFI", bad_version=False, reuse=(), source=None, deps=(),
               volatility_mean=0, parent=None, clock=(0, 0, 0, 0)):
        session = self.days[index]
        day = session["session_date"]
        label = reg["object_id"] + day
        daily = reg["part"] == "PART1"
        field = "open_at" if reg["target"] == "overnight" else "close_at"
        ends = [session[field]] if daily else slot_schedule(session, slot_minutes=2, as_of=LOCK)
        mask = pin([reg["target"], [["A", t] for t in ends]])
        samples = []
        for j, end in enumerate(ends):
            t = instant(end)
            outcome = t if daily else t + timedelta(minutes=6)
            sample = dict(instrument_id="A", end=end, input_ref=label + end,
                          price_basis="adjusted", adjustment_version="basis",
                          actual_bps=1, matured_at=outcome.isoformat(), outcome_ref=source or "out-" + end,
                          controls={})
            for name, version in dict(reg["baseline_versions"], candidate=reg["candidate_version"]).items():
                stamp = (instant(session["open_at"]) - timedelta(minutes=10)
                         if daily else t + timedelta(seconds=10))
                if late and j == len(ends)//2 and name == "candidate":
                    stamp += timedelta(minutes=10) if daily else timedelta(microseconds=1)
                leg = dict(version="wrong" if bad_version and name == "candidate" else version,
                           issued_at=stamp.isoformat(), available_at=stamp.isoformat(),
                           mean_bps=volatility_mean if name == "previous_volatility" else 0,
                           sigma_bps=1, issue_ref=label + end + name, ofi_mode=None if daily else ofi)
                if name in reuse:
                    leg["issue_ref"] = "shared-issue"
                self.pins.add(pin([pin(reg), day, mask, "A", end, sample["input_ref"], name, leg]))
                if name in missing:
                    leg = None
                if name == "candidate":
                    sample[name] = leg
                else:
                    sample["controls"][name] = leg
            samples.append(sample)
        snapshot = pin([day, [s["input_ref"] for s in samples]])
        safety = dict(kind="NO_PREDICTION", input_snapshot_ref=snapshot, receipt_ref="safe-" + label)
        self.pins.add(pin([pin(reg), day, safety]))
        record = dict(session_date=day, plan_digest=pin(reg), mode=mode, input_snapshot_ref=snapshot,
                      sample_set_ref=mask, samples=samples, safe_mode=safety if safe else None)
        at = (instant(session["close_at"]) + timedelta(minutes=1)).isoformat()
        refs = [reg["registration_ref"], pin(reg), snapshot, mask]
        payload = dict(review_id="review-"+label, reviewer="qa", subject="research", input_refs=refs,
                       verdict="accepted", evidence_refs=[pin(record)], missing_fields=[], rework_scope=[],
                       reviewed_at=at, released_ref=pin(record))
        env = dict(message_id="msg-"+label, run_id=label, parent_run_id=parent, producer="qa",
                   consumer="coordinator", message_type="communicate.review", schema_version="0.1.0",
                   payload_ref="local:"+pin(payload), snapshot_hash=pin(payload), as_of=at,
                   available_at=at, generated_at=at, ingested_at=at, effective_from=at, valid_until=None,
                   time_zone="America/New_York", calendar_version=session["calendar_version"],
                   versions=dict(data="d", code="c", prompt=None, model=reg["candidate_version"],
                                 factor=None, parameter="LIVE-01", rules="LIVE-01"),
                   input_snapshot_refs=refs, status="READY", reason_codes=[], missing_fields=[],
                   quality_ref=None, is_backfill=False, is_shadow=True,
                   review_ref=None, approval_ref=None, depends_on=list(deps))
        for key, offset in zip(("generated_at", "ingested_at", "available_at", "effective_from"), clock):
            env[key] = (instant(at) + timedelta(microseconds=offset)).isoformat()
        previous = self.journal.verify()["head"]
        receipt = self.journal.record(env, payload)
        self.pins.add(receipt["digest"])
        record["journal"] = dict(sequence=receipt["sequence"], previous=previous,
                                 envelope=env, payload=payload)
        return record

    def test_empty_and_unfinished(self):
        result = self.report({}, self.a, through=START, as_of="2026-11-25T20:59:59Z")
        self.assertEqual((result["pending"], result["closed"]), ([START], []))
        self.assertEqual(result["system"]["total"], 0)
        finished = self.report({}, self.a)
        self.assertEqual(finished["system"]["missing"], [s["session_date"] for s in self.days])
        self.assertEqual(finished["objects"]["one"]["reasons"][START], ["NO_REVIEWED_RECORD"])

    def test_holiday_then_weekend_then_gap(self):
        data = [self.record(self.a, i) for i in (0, 1, 3)]
        result = self.report({"one": data}, self.a)
        self.assertEqual(result["objects"]["one"]["common"], dict(total=3, longest=2, current=1,
                         dates=[START, "2026-11-27", END], missing=["2026-11-30"]))
        self.assertEqual(result["system"]["status"], "INCOMPLETE_REGISTRY")
        self.assertEqual(result["system"]["total"], 0)
        self.assertEqual(result["system"]["missing_targets"], ["close_to_close", "return_6min_bps"])
        self.assertFalse(result["released"])

    def test_multiple_registered_objects_and_true_ofi(self):
        daily = [self.record(self.a, i) for i in range(4)]
        intra = [self.record(self.b, 1), self.record(self.b, 2, ofi="SIGNED_VOLUME_PROXY")]
        result = self.report(dict(one=daily, two=intra), self.a, self.b)
        self.assertEqual(result["system"]["dates"], [])
        self.assertEqual(result["system"]["missing_targets"], ["close_to_close"])
        extra = plan("four")
        rows = dict(one=daily, two=intra, three=[self.record(self.c, 1)], four=[self.record(extra, 1)])
        result = self.report(rows, self.a, self.b, self.c, extra)
        self.assertEqual(result["system"]["status"], "COMPLETE")
        self.assertEqual(result["system"]["dates"], ["2026-11-27"])
        rows["four"] = []
        self.assertEqual(self.report(rows, self.a, self.b, self.c, extra)["system"]["total"], 0)
        controls = result["objects"]["two"]["benchmarks"]
        self.assertEqual(controls["market_beta"]["paired"]["total"], 2)
        self.assertEqual(controls["ofi_only"]["matured"]["total"], 1)
        self.assertEqual(result["objects"]["one"]["common"]["current"], 4)

    def test_same_day_leg_alias_and_unresolved_dependency(self):
        rows = [self.record(self.a, 0, reuse=[*_FIRST["PART1"], "candidate"]),
                self.record(self.a, 1, deps=["unresolved"])]
        result = self.report({"one": rows}, self.a)["objects"]["one"]
        self.assertEqual(result["common"]["total"], 0)
        for row in rows:
            self.assertEqual(result["reasons"][row["session_date"]], ["INVALID_DAY_EVIDENCE"])

    def test_cross_day_issue_and_outcome_reuse(self):
        rows = [self.record(self.a, i, reuse=["candidate"]) for i in (0, 1)]
        rows += [self.record(self.a, i, source="shared-outcome") for i in (2, 3)]
        result = self.report({"one": rows[::-1]}, self.a)["objects"]["one"]
        self.assertEqual(result["common"]["dates"], [START, "2026-11-30"])
        self.assertEqual(result["common"]["longest"], 1)

    def test_nonzero_previous_volatility_never_counts_but_other_controls_remain(self):
        rows = dict(one=[self.record(self.a, 1, volatility_mean=21), self.record(self.a, 2)],
                    two=[self.record(self.b, i) for i in (1, 2)],
                    three=[self.record(self.c, i) for i in (1, 2)])
        report = self.report(rows, self.a, self.b, self.c)
        self.assertEqual(report["system"]["dates"], [self.days[2]["session_date"]])
        controls = report["objects"]["one"]["benchmarks"]
        self.assertEqual(controls["previous_volatility"]["paired"]["total"], 1)
        self.assertEqual(controls["zero_return"]["paired"]["total"], 2)
        self.assertEqual(controls["market_beta"]["paired"]["total"], 2)

    def test_conflicting_cross_object_issuance_or_missing_parent_fails(self):
        rows = dict(one=[self.record(self.a, 0, reuse=["candidate"]), self.record(self.a, 1)],
                    two=[self.record(self.b, i) for i in (0, 1)],
                    three=[self.record(self.c, 0, reuse=["candidate"]),
                           self.record(self.c, 1, parent="unresolved")])
        report = self.report(rows, self.a, self.b, self.c)
        self.assertEqual(report["system"]["total"], 0)
        self.assertEqual(report["objects"]["three"]["common"]["total"], 0)

    def test_review_is_generated_then_ingested_before_becoming_effective(self):
        clocks = [(0, 1, 2, 2), (1, 0, 2, 2), (0, 2, 1, 2), (1, 2, 3, 4)]
        rows = {p["object_id"]: [self.record(p, i, clock=c) for i, c in enumerate(clocks)]
                for p in (self.a, self.b, self.c)}
        report = self.report(rows, self.a, self.b, self.c)
        self.assertEqual(report["system"]["dates"], [self.days[i]["session_date"] for i in (0, 3)])

    def test_cross_target_outcome_reuse_and_registry_pin(self):
        rows = dict(one=[self.record(self.a, 0, source="shared")],
                    two=[self.record(self.b, 0)], three=[self.record(self.c, 0, source="shared")])
        result = self.report(rows, self.a, self.b, self.c)
        self.assertEqual(result["system"]["total"], 0)
        self.assertEqual(result["objects"]["three"]["reasons"][START], ["INVALID_DAY_EVIDENCE"])
        result = summarize(plans=dict(one=self.a, two=self.b, three=self.c), records=rows,
                           first_day=START, through=END, as_of=END+"T23:00:00Z",
                           calendar_available_at=AVAILABLE,
                           verified_pins=self.pins | {registry_pin({"one": self.a})})
        self.assertEqual(result["system"]["status"], "UNVERIFIED_REGISTRY")
        self.assertEqual(result["objects"]["one"]["common"]["total"], 0)

    def test_maturity_not_pairing(self):
        rows = [self.record(self.a, 0, missing=["candidate"]), self.record(self.a, 1, safe=False),
                self.record(self.a, 2, missing=["previous_volatility"]),
                self.record(self.a, 3, bad_version=True)]
        result = self.report({"one": rows}, self.a)
        controls = result["objects"]["one"]["benchmarks"]
        self.assertEqual(controls["zero_return"]["matured"]["total"], 4)
        self.assertEqual(controls["zero_return"]["paired"]["total"], 1)
        self.assertEqual(controls["previous_volatility"]["paired"]["total"], 0)
        self.assertEqual(result["objects"]["one"]["common"]["total"], 0)

    def test_late_middle_slot_and_replay(self):
        rows = [self.record(self.b, 0, late=True), self.record(self.b, 1, mode="historical"),
                self.record(self.b, 2, mode="diagnostic"), self.record(self.b, 3, mode="control")]
        result = self.report({"two": rows}, self.b)
        self.assertEqual(result["objects"]["two"]["common"]["total"], 0)
        self.assertEqual(result["objects"]["two"]["benchmarks"]["market_beta"]["matured"]["total"], 1)

    def test_missing_pin_modified_and_wrong_scope(self):
        rows = [self.record(self.a, i) for i in range(3)]
        rows[0]["samples"][0]["actual_bps"] += 1
        rows[1]["journal"]["envelope"]["is_backfill"] = True
        rows[2]["samples"].clear()
        self.assertEqual(self.report({"one": rows}, self.a)["objects"]["one"]["common"]["total"], 0)
        valid = self.record(self.a, 3)
        self.pins.clear()
        self.assertEqual(self.report({"one": [valid]}, self.a)["objects"]["one"]["common"]["total"], 0)

    def test_no_future_or_duplicates(self):
        with self.assertRaisesRegex(ValueError, "LIVE_RANGE"):
            self.report({}, self.a, as_of="2026-11-30T23:00:00Z")
        row = self.record(self.a, 0)
        with self.assertRaisesRegex(ValueError, "UNEXPECTED_OR_DUPLICATE_DAY"):
            self.report({"one": [row, row]}, self.a)

    def test_ten_total_with_a_hole_is_not_ten_consecutive(self):
        end = "2026-12-10"
        self.days = [s for s in calendar_rows(date.fromisoformat(START), date.fromisoformat(end),
                                              available_at=AVAILABLE) if s["open_at"]]
        self.assertEqual(len(self.days), 11)
        rows = [self.record(self.a, i) for i in range(11) if i != 5]
        result = self.report({"one": rows}, self.a, through=end, as_of=end+"T23:00:00Z")["objects"]["one"]["common"]
        self.assertEqual((result["total"], result["longest"], result["current"]), (10, 5, 5))
        rows.append(self.record(self.a, 5))
        result = self.report({"one": rows}, self.a, through=end, as_of=end+"T23:00:00Z")["objects"]["one"]["common"]
        self.assertEqual((result["total"], result["longest"], result["current"]), (11, 11, 11))

    def test_unverified_registry_and_safety_only(self):
        row = self.record(self.a, 0, missing=[*_FIRST["PART1"], "candidate"])
        result = self.report({"one": [row]}, self.a)
        self.assertEqual(result["objects"]["one"]["common"]["total"], 0)
        plans = {"one": self.a}
        r = summarize(plans=plans, records={"one": [self.record(self.a, 1)]}, first_day=START,
                      through=END, as_of=END+"T23:00:00Z", calendar_available_at=AVAILABLE,
                      verified_pins=self.pins)
        self.assertEqual(r["system"]["total"], 0)
        self.assertFalse(r["registry_verified"])

    def test_registered_but_not_started_never_lists_future_days(self):
        report = self.report({}, self.a, through="2026-11-24", as_of=LOCK)
        self.assertEqual(report["status"], "NOT_STARTED")
        self.assertFalse(report["pending"] or report["closed"] or report["system"]["missing"])
        self.assertEqual(report["system"]["current"], 0)
