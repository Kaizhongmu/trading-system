"""Anonymous in-memory controls for isolated contract QA. Unit tests only.

All prices and review tokens are test arithmetic. No market or article evidence.
No application state or production receipts.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest
from test_reviewed_fit import inputs, verify_weekly
from test_band_history import _bar
def _sibling(name, source):
    spec = spec_from_file_location(name, Path(__file__).resolve().parents[1] / source)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


coverage_controls = _sibling("arithmetic_coverage", "m1/test_coverage.py")
from trading_system.core import canonical, digest, decode
from trading_system.trading_clock import calendar_rows, version_plan
from trading_system.delivery import Batch, Snapshot, assemble, _company_roster
from trading_system.intake import EvidenceIndex
from trading_system.part1 import Packet, replay_weekly_to_daily
from trading_system.run_policy import overlay, decision_ref
from trading_system.prior import _review_digest
from trading_system.shadow_prior import build_shadow_prior, review_material
from trading_system.band_history import interval_report
from datetime import date

def mid(x):
    return digest(canonical(x))

a = inputs()
panel = a["panel"]
sy = "a"
asof = "2026-03-30T23:59:00-04:00"
freeze = "2026-03-30T23:59:10-04:00"
daily_time = "2026-03-31T08:00:00-04:00"
consumed = "2026-03-31T08:30:00-04:00"
sessions = calendar_rows(date(2025, 1, 2), date(2026, 3, 31), available_at="2025-01-01T00:00:00Z")
days = [x for x in sessions if x["open_at"]]
day = days[-1]
previous = days[-2]
fixture = coverage_controls.SourceRows()
fixture.setUp()
fixture.kw.update(
    as_of=asof,
    target_session=day["session_date"],
    run_id="arithmetic-only",
    list_version="v",
    evidence=EvidenceIndex(
        [], cutoff=asof, frozen_at=freeze, verified_bodies=(), conflicts=(), authorized_sources=()
    ),
)
row = coverage_controls.Finding(fixture.a, "awaiting_registration", "a", 1, record_ref="QA-only")
cov = fixture.run_rows(row, **fixture.empty_receipts(row))
batch = Batch("arithmetic-only", "v", day["session_date"], asof)
counts = dict(deduplicated=0, merged=0, backfilled=0)
quality = dict(
    report_id="qa-only",
    session_date=day["session_date"],
    missing_fields=[],
    source_coverage=list(cov.quality),
    **counts,
    revisions=0,
    age_slots=None,
    latency_report_ref=None,
    usage_ref=None,
    mature_event_days=0,
    h_state="none",
    g_state="none",
    shadow_days=0,
    rv_mode="RV_5MIN",
    iv_status="OFF",
    ofi_mode="MISSING",
    alerts=[]
)


def company(i, category="g", trading_status="active"):
    return dict(
        company_id=i,
        company_name="arith",
        list_version="v",
        category_ids=[category],
        primary_category_id=category,
        origin="selection",
        membership="regular",
        instrument_id=i,
        symbol="anonymous",
        exchange="NYSE",
        instrument_type="common",
        trading_status=trading_status,
        adr_liquidity_ref=None,
        transmission=None,
        research_as_of=panel.as_of,
        conclusion=None,
        product_route=None,
        barriers=None,
        failure_conditions=[],
        incumbent_comparison=None,
        native_comparison=None,
        quarters=[],
        guidance_history_ref=None,
        valuation=dict(
            as_of=previous["session_date"],
            ps=None,
            pe=None,
            peg=None,
            rule40_pct=None,
            peer_comparison=None,
        ),
        analyst_snapshot=None,
        institutional_holdings=[],
        bull_case_refs=[],
        bear_case_refs=[],
        insider_transaction_refs=[],
        risks=[],
        evidence=[
            dict(
                field="qa-only",
                kind="fact",
                source_ref="QA",
                source_date=previous["session_date"],
                available_at=panel.as_of,
            )
        ],
        missing_fields=["quarters"],
    )


def obs(i, category):
    entries = [
        dict(
            trading_date=x["session_date"],
            volume_ratio=1,
            return_bps=0,
            gap_bps=0,
            open_position=0,
            close_position=1,
            after_hours_bps=0,
            ma_distance_sigma=0,
            pattern_text="a",
            snapshot_ref="obs-" + x["session_date"],
            missing_fields=[],
        )
        for x in days[-3:-1]
    ]
    return dict(
        instrument_id=i,
        membership="regular",
        list_version="v",
        as_of=asof,
        category_id=category,
        start_score_ref=None,
        news=[],
        upcoming_refs=[],
        market_structure=None,
        observations=entries,
        observed_inferences=[],
        historical_match=dict(
            sample_count=0,
            mode="none",
            summary=None,
            confidence=None,
            matching_rule_ref="control",
            sample_set_ref=None,
        ),
        invalidation_checks=[],
        missing_fields=[],
    )


def m1(category="g", status="active", *, health=quality):
    members = {k: "regular" for k in "abc"}
    pins = {}

    def snap(kind, ref, obj):
        obj = Snapshot(ref, canonical(obj))
        pins[(batch, kind, ref)] = digest(obj.raw)
        return obj

    cs = {k: snap("news.company", "company-" + k, company(k, category, status)) for k in members}
    page = snap("news.observation", "page", {"rows": [obs(i, category) for i in members]})
    changes = snap("news.event", "changes", {"rows": []})
    qr = snap("communicate.quality", "quality", health)
    cal = snap("markets.session", "calendar", day)
    windows = fixture.kw["coverage_windows"]
    request = "request"
    companies = _company_roster(
        batch, members, cs, {}, pins, [page.ref, changes.ref, qr.ref, cal.ref]
    )
    receipt = [
        members,
        counts,
        True,
        request,
        windows,
        freeze,
        cov.fingerprint,
        [(s.ref, digest(s.raw)) for s in (page, changes, qr, cal)],
        {},
        {},
        companies,
    ]
    pins[(batch, "reconciliation", request)] = mid(receipt)
    return dict(
        batch=batch,
        frozen_at=freeze,
        page2=page,
        events=changes,
        quality=qr,
        calendar=cal,
        pins=pins,
        coverage=cov,
        windows=windows,
        members=members,
        verified_counts=counts,
        review_request_id=request,
        empty_verified=True,
        company_snapshots=cs,
    )


stock = a["baseline"]


def packet(kind, data, role, consumer, ref, review, stamp, parents=(), run="weekly", ver="control"):
    versions = dict(
        data=ver,
        code="qa-only",
        prompt=None,
        model=None,
        factor=None,
        parameter=overlay()["version"],
        rules=overlay()["base"],
    )
    envelope = dict(
        message_id="qa-" + kind,
        run_id=run,
        parent_run_id=None,
        producer=role,
        consumer=consumer,
        message_type="predictions." + kind,
        schema_version="0.1.0",
        payload_ref=ref,
        snapshot_hash=mid(data),
        as_of=panel.as_of,
        available_at=stamp,
        generated_at=stamp,
        ingested_at=stamp,
        effective_from=stamp,
        valid_until=None,
        time_zone="America/New_York",
        calendar_version=day["calendar_version"],
        versions=versions,
        input_snapshot_refs=list(parents),
        status="READY",
        reason_codes=[],
        missing_fields=[],
        quality_ref=None,
        is_backfill=False,
        is_shadow=True,
        review_ref=review,
        approval_ref=None,
        depends_on=[],
    )
    return Packet(canonical(envelope), canonical(data))


def weekly(run="weekly", ver="control", later="2026-03-30T21:02:00Z"):
    first = packet(
        "cohort",
        a["group"],
        "qa1",
        "qa2",
        "c",
        a["group"]["review_ref"],
        "2026-03-30T21:01:00Z",
        run=run,
        ver=ver,
    )
    second = packet("baseline", stock, "qa2", "qa3", "b", "baseline-review", later, parents=("c",))
    pins = {
        decode(item.envelope)["message_id"]: (
            digest(item.envelope),
            decode(item.envelope)["payload_ref"],
            digest(item.raw),
        )
        for item in (first, second)
    }
    return dict(
        cohort=first,
        baseline=second,
        responses=[],
        roles=("qa1", "qa2", "qa3"),
        pins=pins,
        panel=panel,
        cohort_audit=a["cohort_audit"],
        baseline_audit=dict(
            audited_intraday={},
            har=stock["har"],
            weighting=stock["score_weighting"],
            verified_refs=a["baseline_review"]["verified_refs"],
        ),
        weekly_review=dict(input_digest=a["input_digest"], reviewed_digest=verify_weekly(**a)),
    )


def source(n=252):
    return dict(
        sessions=sessions,
        baseline=stock,
        available_at=asof,
        structure=[
            dict(
                trading_date=x["session_date"],
                instrument_id=sy,
                list_version="v",
                missing_fields=[],
                snapshot_ref="obs-" + x["session_date"],
                available_at=x["close_at"],
            )
            for x in days[-4:-1]
        ],
        premarket=dict(
            instrument_id=sy,
            snapshot_ref="pre",
            observed_at="2026-03-30T08:55:00-04:00",
            available_at="2026-03-30T09:00:00-04:00",
            market_bps=1,
            sector_bps=0,
            instrument_bps=1,
        ),
        records=[],
        credibility=overlay()["credibility"],
        weak=dict(on=[], id=[]),
        phi=0.15,
        market_benchmark_on=0,
        market_benchmark_id=0,
        volatility=dict(
            har_bps=2,
            abs_pre_loading=0.5,
            negative_bps=1,
            volume_bps=1,
            iv_bps=None,
            event_multipliers=[],
            cap=2.5,
        ),
        sigma_history=[
            dict(
                trading_date=d["session_date"],
                instrument_id=sy,
                rv_basis="RV_5MIN",
                available_at=d["open_at"],
                sigma_day_bps=5,
            )
            for d in days[-(n + 1) : -1]
        ],
        variance_masses=[1] * 13,
    )


def daily(src, md, release=None):
    manifest = assemble(**md)
    recon = md["pins"][batch, "reconciliation", manifest["review_request_id"]]
    if release is None:
        release = "sha256:" + mid(["daily-delivery-v1", batch.run_id, manifest, recon])
    raw = Snapshot("control-input", canonical(src))
    r = Snapshot(
        "qa-only",
        canonical(
            dict(
                review_id="qa-only",
                reviewer="arithmetic",
                subject="daily_delivery",
                input_refs=["page", "changes", "quality", "request"],
                verdict="accepted",
                evidence_refs=["opaque"],
                missing_fields=[],
                rework_scope=[],
                reviewed_at=freeze,
                released_ref=release,
            )
        ),
    )
    fingerprints = [digest(md[k].raw) for k in ("page2", "events", "quality", "calendar")]
    binding = _review_digest(
        r.raw, assemble(**md), fingerprints, raw.raw, md["pins"][batch, "reconciliation", "request"]
    )
    return dict(
        delivery_inputs=md,
        review=r,
        inputs=raw,
        signed={(batch, r.ref, raw.ref): binding},
        run_at=daily_time,
    )


def runwk(x=None, md=None, release=None, **kw):
    h = dict(**weekly(**kw), daily_args=daily(source() if x is None else x, md or m1(), release))
    return h, replay_weekly_to_daily(**h)


def bar(day):
    return dict(_bar(day), instrument_id=sy)


def bands(update, n=120):
    history = dict(instrument_id=sy, version=decision_ref("S22"), rv_basis="RV_5MIN", entries=[])
    refs = {"test"}
    subset = [s for s in sessions if s["session_date"] >= days[-n - 2]["session_date"]]
    for i in range(-n - 1, -1):
        prev, tgt = days[i - 1], days[i]
        calendar = [
            s for s in subset if prev["session_date"] <= s["session_date"] <= tgt["session_date"]
        ]
        point = version_plan(
            date.fromisoformat(tgt["session_date"]), calendar, as_of=tgt["open_at"]
        )[-1]
        ref = "qa" + str(i)
        refs.add(ref)
        issue = dict(
            instrument_id=sy,
            target_session=tgt["session_date"],
            rv_basis="RV_5MIN",
            iv_mode="OFF",
            mu_on_bps=1,
            mu_id_bps=2,
            cutoff_at=point.cutoff_at,
            version=history["version"],
            issued_at=point.cutoff_at,
            frozen_at=point.cutoff_at,
            previous_close=1,
            issue_ref=ref,
            is_shadow=True,
            is_backfill=False,
            intervals=None,
        )
        history["entries"].append(
            dict(
                issue=issue,
                session=tgt["session_date"],
                previous=bar(prev),
                outcome=bar(tgt),
                matured_at=tgt["close_at"],
            )
        )
    return interval_report(
        update,
        reference=1,
        history=history,
        sessions=subset,
        history_digest=mid([history, subset]),
        verified_refs=refs,
    )


def prepare(h, r, n=120, band=None):
    up = r["daily"]
    if band is None:
        band = bands(up, n)
    pin = mid(band)
    health = decode(h["daily_args"]["delivery_inputs"]["quality"].raw)
    cold = dict(mature_sessions=health["mature_event_days"], h_status=health["h_state"],
                g_status=health["g_state"], factor_shadow_sessions=health["shadow_days"])
    evidence = dict(
        event_flags=[],
        flag_available_at=asof,
        intensity=None,
        intensity_source_ref="int",
        volatility_fit_ref="vol",
        flag_source_ref="flag",
        structure_snapshot_ref="structure",
        events_snapshot_ref="events",
        cold_start=cold,
        method_report_ref="method",
    )
    refs = {
        r["weekly_receipt"],
        pin,
        "int",
        "vol",
        "flag",
        "structure",
        "events",
        "method",
        stock["baseline_id"],
        "qa-only",
        "pre",
        "control-input",
        "test",
        decision_ref("S22"),
    }
    close = bar(previous)
    reviewed = review_material(
        up,
        handoff=h,
        as_of=consumed,
        weekly_receipt=r["weekly_receipt"],
        close_bar=close,
        evidence=evidence,
        input_sha=digest(h["daily_args"]["inputs"].raw),
        band_pin=pin
    )
    return dict(
        handoff=h,
        close_bar=close,
        evidence=evidence,
        verified_refs=refs,
        reviewed_digest=reviewed,
        band_report=band,
        band_pin=pin,
        as_of=consumed,
    )


class AnonymousHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hand, cls.replay = runwk()
        cls.args = prepare(cls.hand, cls.replay)
        cls.md = cls.hand["daily_args"]["delivery_inputs"]

    def test_full_control(self):
        self.assertEqual(self.replay["blockers"], ("T09_REQUIRED",))
        result = build_shadow_prior(**self.args)
        self.assertIsNotNone(result["prior_card"])
        self.assertFalse(result["published"] or result["scored"] or result["blockers"])

    def test_cold_bands_not_a_card(self):
        cold = build_shadow_prior(**prepare(self.hand, self.replay, n=0))
        self.assertIsNotNone(cold["point"])
        self.assertIsNone(cold["prior_card"])
        self.assertIn("INSUFFICIENT_HISTORY", cold["blockers"])

    def test_short_sigma_not_a_card(self):
        cold = build_shadow_prior(**prepare(*runwk(x=source(251)), n=0))
        self.assertIsNone(cold["prior_card"])
        self.assertIn("INCOMPLETE_SIGMA_HISTORY", cold["blockers"])

    def reject_old_final(self, h, **kw):
        with self.assertRaises(ValueError):
            build_shadow_prior(**dict(self.args, handoff=h, **kw))

    def test_reapproved_weekly_sources_are_not_an_old_weekly_approval(self):
        from dataclasses import replace
        from trading_system.cohort import review_digest

        def swap_pin(identity):
            return replace(panel, company_pins=tuple(
                (c, i, mid("other") if i == identity else pin) for c, i, pin in panel.company_pins))

        volume = replace(panel, rows=(replace(panel.rows[0], volume=2), *panel.rows[1:]))
        for changed in (swap_pin(sy), swap_pin("b"), volume):
            audit = dict(self.hand["cohort_audit"])
            audit["reviewed_digest"] = review_digest(
                decode(self.hand["cohort"].raw),
                panel=changed, weights=audit["weights"], segment=audit["segment"],
                variance_ddof=audit["variance_ddof"])
            h = dict(self.hand, panel=changed, cohort_audit=audit)
            for args in (dict(self.args, handoff=h),
                         prepare(h, self.replay, band=self.args["band_report"])):
                with self.assertRaisesRegex(ValueError, "WEEKLY_BINDING"):
                    build_shadow_prior(**args)

    def test_same_projection_replaced_company_bytes(self):
        alt = m1(status="halted")
        self.assertNotEqual(
            alt["pins"][batch, "reconciliation", "request"],
            self.md["pins"][batch, "reconciliation", "request"],
        )
        self.reject_old_final(dict(self.hand, daily_args=daily(source(), alt)))

    def test_halted_current_member(self):
        with self.assertRaisesRegex(ValueError, "TRADING_ELIGIBILITY"):
            runwk(md=m1(status="halted"))

    def test_overall_days_cannot_substitute_for_a_factor(self):
        args = prepare(*runwk(md=m1(health=dict(quality, shadow_days=900))))
        with self.assertRaisesRegex(ValueError, "FACTOR_STATUS"):
            build_shadow_prior(**args)

    def test_mismatched_primary_category_even_after_refresh(self):
        with self.assertRaises(ValueError):
            h, r = runwk(md=m1(category="other"))
            build_shadow_prior(**prepare(h, r, band=self.args["band_report"]))

    def test_wrong_released_ref_even_after_refresh(self):
        with self.assertRaises(ValueError):
            h, r = runwk(release="unrelated")
            build_shadow_prior(**prepare(h, r, band=self.args["band_report"]))

    def test_disjoint_weekly_run_or_data_even_after_refresh(self):
        for changes in (dict(run="other"), dict(ver="other")):
            with self.subTest(**changes), self.assertRaises(ValueError):
                h, r = runwk(**changes)
                build_shadow_prior(**prepare(h, r, band=self.args["band_report"]))

    def test_effective_microsecond_after_daily_review(self):
        with self.assertRaises(ValueError):
            h, r = runwk(later="2026-03-30T23:59:10.000001-04:00")
            build_shadow_prior(**prepare(h, r, band=self.args["band_report"]))

    def test_changed_weekly_envelope_with_same_payload(self):
        changed = weekly(later="2026-03-30T21:02:00.000001Z")
        self.reject_old_final(dict(changed, daily_args=self.hand["daily_args"]))

    def test_changed_reviewed_run_at(self):
        altered = dict(self.hand["daily_args"], run_at="2026-03-31T08:00:00.000001-04:00")
        self.reject_old_final(dict(self.hand, daily_args=altered))

    def test_changed_assembly_as_of(self):
        self.reject_old_final(self.hand, as_of="2026-03-31T08:30:00.000001-04:00")


if __name__ == "__main__":
    unittest.main()
