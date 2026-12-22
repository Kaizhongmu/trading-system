"""Anonymous k=1 previous-admission controls. No stored facts or signing authority."""
import test_shadow_contract_qa as qa
from trading_system.core import decode, digest
from trading_system.event_curve import fit_event_curve
from trading_system.events import EventKey, ballot_subject
from trading_system.reviewed_fit import verify_weekly
from trading_system.part1 import replay_weekly_to_daily
from trading_system.shadow_prior import build_shadow_prior
import unittest
import test_event_curve as ec
from datetime import date
from trading_system.trading_clock import calendar_rows


def curve_for(group):
    data = ec.library()
    data.update(
        as_of=qa.panel.as_of,
        group=group,
        instrument_id=qa.sy,
        sessions=calendar_rows(
            date(2026, 1, 2), date(2026, 3, 30), available_at="2026-01-01T00:00:00Z"
        ),
    )
    days = [d for d in data["sessions"] if d["open_at"]]
    for i in range(15):
        ec.append(data, "former" + str(i), "peer", i + 1, 2 + i, group=group)
        row = data["rows"][-1]
        old = data["approved"].pop((row["event_id"], "peer", 0))
        row["k"] = 1
        row["first_affected_session"] = days[i]["session_date"]
        data["approved"][(row["event_id"], "peer", 1)] = (
            qa.mid(row),
            old[1],
            old[2],
            days[i]["open_at"],
        )
    payload = fit_event_curve(**data)["payload"]
    assert payload is not None
    return payload, dict(data, **ec.review(data, payload))


group = ("g", "earnings", "negative", "above", "trend", "period")
curve, review = curve_for(group)
parent, child = EventKey("a", "earnings", "token", "token").ids()
event = dict(
    event_id=child,
    parent_event_id=parent,
    instrument_id="a",
    membership="regular",
    list_version="v",
    source_document_id="token",
    event_type="earnings",
    first_public_window_ref="token",
    article_refs=["token"],
    primary_evidence_ref="token",
    credibility="official",
    first_published_at="2026-03-30T05:00:00-04:00",
    first_known_at="2026-03-30T05:01:00-04:00",
    first_affected_session="2026-03-30",
    session_type="premarket",
    revision=1,
    prior_revision_ref=None,
    revised_at=None,
    revision_reason=None,
    available_at="2026-03-30T05:10:00-04:00",
    effective_from="2026-03-30T05:11:00-04:00",
    is_backfill=False,
    point_in_time_evidence_ref="token",
    surprise="above",
    consensus=dict(source_ref="token", as_of="2026-03-30T04:59:59-04:00", comparison_ref="token"),
    direction=-1,
    intensity=1,
    reason="opaque",
    scoring_version="arith",
    blind_ballot_refs=["first", "second", "third"],
    direction_spread=0,
    intensity_spread=0,
    same_tier_conflict=False,
    review_reasons=[],
    review_status="passed",
    review_ref="unit-only",
    reviewed_at="2026-03-30T05:15:00-04:00",
    model_eligible=True,
)


def prior_from(event, *, authentic=True, mature=True, same_judge=False):
    h = qa.weekly()
    h["weekly_review"]["reviewed_digest"] = verify_weekly(
        **dict(qa.a, responses=[curve], event_reviews={curve["response_id"]: review})
    )
    packet = qa.packet(
        "response",
        curve,
        "qa2",
        "qa3",
        "rc",
        "curve-review",
        "2026-03-30T21:03:00Z",
        parents=("c",),
    )
    env = decode(packet.envelope)
    h["pins"][env["message_id"]] = (digest(packet.envelope), "rc", digest(packet.raw))
    h["responses"] = [packet]
    x = qa.source()
    x["records"] = [dict(event=event, previous_admission_ref="simple-token", response=curve)]
    health = dict(qa.quality, mature_event_days=curve["mature_sessions"] if mature else 0,
                  h_state="POOLED")
    h["daily_args"] = qa.daily(x, qa.m1(health=health))
    h["daily_args"]["ballot_reviews"] = {
        child: dict(verified_at=event["first_known_at"], ballots={
            k: dict(judge_ref="same" if same_judge else k, isolation_ref=k,
                    subject_digest=ballot_subject(event), submitted_at=event["available_at"],
                    direction=-1, intensity=1) for k in event["blind_ballot_refs"]})}
    if authentic:
        h["daily_args"]["admission_reviews"] = {
            "simple-token": qa.mid(["daily-admission-v1", "simple-token", event])}
    r = replay_weekly_to_daily(**h)
    args = qa.prepare(h, r)
    args["verified_refs"].add(curve["response_id"])
    return build_shadow_prior(**args)


class HistoricalAdmission(unittest.TestCase):
    def test_one_prior_k1(self):
        result = prior_from(event)
        self.assertEqual(result["blockers"], ())
        self.assertFalse(result["published"] or result["scored"])
        self.assertEqual(result["prior_card"]["response_refs"], [curve["response_id"]])

    def test_unverified_admission(self):
        with self.assertRaisesRegex(ValueError, "ADMISSION_BINDING"):
            prior_from(event, authentic=False)

    def test_insufficient_library(self):
        with self.assertRaisesRegex(ValueError, "COLD_RESPONSE"):
            prior_from(event, mature=False)

    def test_same_judge_even_with_three_references(self):
        with self.assertRaisesRegex(ValueError, "评委或隔离"):
            prior_from(event, same_judge=True)

    def test_unverified_ballot_count(self):
        with self.assertRaisesRegex(ValueError, "BALLOT_COUNT"):
            prior_from(dict(event, blind_ballot_refs=["one"]))

    def test_consensus_must_precede_first_press(self):
        for when in [event["first_published_at"], "2026-04-01T10:00:00-04:00"]:
            with self.subTest(when=when), self.assertRaises(ValueError):
                prior_from(dict(event, consensus=dict(event["consensus"], as_of=when)))

    def test_session_age_cannot_restart(self):
        # The first release and peer estimate precede the replay window. The
        # declared impact date would wrongly revive a long-expired increment.
        old = dict(
            event,
            first_published_at="2026-03-12T09:31:00-04:00",
            first_known_at="2026-03-12T09:31:00-04:00",
            session_type="intraday",
            available_at="2026-03-12T09:32:00-04:00",
            effective_from="2026-03-12T09:33:00-04:00",
            reviewed_at="2026-03-12T09:33:00-04:00",
            consensus=dict(event["consensus"], as_of="2026-03-12T09:30:00-04:00"),
        )
        with self.assertRaises(ValueError):
            prior_from(old)

    def test_reviewed_after_daily_signature(self):
        with self.assertRaises(ValueError):
            prior_from(dict(event, reviewed_at="2026-03-30T23:59:10.000001-04:00"))


if __name__ == "__main__":
    unittest.main()
