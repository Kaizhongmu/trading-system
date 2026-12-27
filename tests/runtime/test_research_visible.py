"""Small anonymous local packages and their reader, never the user's data."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_research_archive as archive
from test_research_runtime import article, checked, clock, company, event, run
from trading_system.core import canonical, decode, digest
from trading_system.runtime import research_visible as visible
from trading_system.runtime.book import WEIGHTS
from trading_system.runtime.research_evidence import ref

write, stamp = archive.write, archive.stamp


def trial(root, *, reason="[A1–A2] demo"):
    from desktop.review_packet import assemble

    target = root / "首批候选" / "demo"
    for folder in (target.parent, target, root / "预检"):
        folder.mkdir(mode=0o700)
    sources = []
    ledger = []
    for i in (1, 2):
        source = dict(
            id=f"A{i}",
            title=f"Example {i}",
            date="2026-03-10",
            publisher="Example",
            url=f"https://example.invalid/{i}",
            locator="Table",
            seen_at="2026-03-10T11:04:00-04:00",
        )
        sources.append(source)
        ledger.append(
            dict(
                source,
                symbol="UNIT",
                publication_at=None,
                checked_at=f"2026-03-10T11:0{4+i}:00-04:00",
                registered_at="2026-03-10T11:08:00-04:00",
                excerpt="Private words",
                excerpt_sha256=digest(b"Private words"),
            )
        )
    doc = dict(
        symbol="UNIT",
        name="Test Co",
        category="test",
        observation_at="2026-03-10T11:09:00-04:00",
        facts=["[A2] Observation"],
        management=["[A1、A2] Management"],
        assessment=["[A1] Hypothesis"],
        risks=[],
        watch=[],
        gaps=["no sector scores"],
        sources=sources,
        scores=[dict(value=v, reason=reason) for v in (3, None, None, 4, 3, 2)],
    )
    card = target / "UNIT.json"
    a = write(card, canonical(doc))
    b = write(card.with_suffix(".skill1.jsonl"), b"\n".join(canonical(line) for line in ledger))
    index = dict(topic="Synthetic", batch="demo", approved=[["demo/UNIT.json", a, b]])
    pin = write(root / "本机试阅-证据核对-v1.json", canonical(index))
    raw, _ = assemble(target.parent, **index, as_of="2026-03-10T11:10:00-04:00")
    write(root / "预检" / "review.json", raw)
    base = dict(
        batch="demo",
        review_digest=ref(decode(raw)),
        index_sha256=pin,
        unit="USD million",
        quarters=["2025Q2", "2025Q3", "2025Q4", "2026Q1"],
        companies={
            "UNIT": dict(
                candidate_sha256=a,
                ledger_sha256=b,
                revenue=["10"] * 4,
                prior_revenue=["40"],
                operating_income=["1"] * 4,
            )
        },
    )
    write(root / "评分依据-v2.json", canonical(dict(base, checksum=ref(base))))
    return card


class LocalTrial(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def test_bound_sources_time_and_reweight_without_refetching_or_filling_gaps(self):
        trial(self.root)
        with patch.object(visible, "candidate_records", wraps=visible.candidate_records) as read:
            offer = visible.preview(self.root, at=stamp(20))
            (row,) = offer["companies"]
            info = row["detail"]
            self.assertEqual(info["claim_refs"]["management"][0]["source_ids"], ["A1", "A2"])
            self.assertEqual(
                info["score_evidence"]["barrier"],
                dict(source_ids=["A1", "A2"], checked_at="2026-03-10T11:06:00-04:00"),
            )
            self.assertEqual(info["rule40_pct"], 10)
            financial = info["rule40_inputs"]
            self.assertEqual(financial["prior_detail"], "total_only")
            self.assertEqual(financial["unit"], "USD million")
            self.assertEqual(
                financial["total"],
                dict(
                    revenue="40",
                    operating_income="4",
                    prior_revenue="40",
                    growth_pct=0,
                    operating_margin_pct=10,
                ),
            )
            self.assertEqual([x["quarter"] for x in financial["periods"]], financial["quarters"])
            self.assertTrue(
                all(x["prior_revenue"] is None and x["growth_pct"] is None for x in financial["periods"])
            )
            self.assertEqual(info["available_at"], offer["as_of"])
            self.assertEqual(info["valid_until"], offer["valid_until"])
            self.assertNotIn("Private words", str(offer))
            self.assertEqual(row["provisional_interval"], dict(lower=2.45, upper=3.65))
            self.assertEqual(row["covered_weight"], 0.7)
            self.assertIsNone(row["contributions"]["growth"])
            weights = dict.fromkeys(WEIGHTS, 0)
            weights["rule40"] = 100
            info["facts"].clear()
            changed = visible.preview(self.root, at=stamp(21), weights=weights)["companies"][0]
            self.assertTrue(changed["detail"]["facts"])
            self.assertEqual(changed["detail"]["rule40_inputs"], financial)
            self.assertEqual(changed["contributions"]["rule40"], 2)
            self.assertEqual(changed["provisional_interval"], dict(lower=2.0, upper=2.0))
            self.assertIsNone(changed["total"])
            self.assertIsNone(changed["rank"])
            self.assertEqual(changed["scores"], row["scores"])
            self.assertFalse(visible.preview(self.root, at=offer["valid_until"])["companies"])
            self.assertFalse(visible.preview(self.root, at="2026-03-10T11:09:59-04:00")["companies"])
            self.assertEqual(read.call_count, 1)

    def test_quarter_prior_rates_keep_amounts_and_reject_unbound_changes(self):
        trial(self.root)
        path = self.root / "评分依据-v2.json"
        basis = decode(path.read_bytes())
        base = basis["companies"]["UNIT"]
        base.update(
            revenue=["4.000", "6.500", "9.500", "20"],
            operating_income=["-1.9", "0", "1.9", "4"],
            prior_revenue=["0", "5", "15", "20"],
        )
        basis["checksum"] = ref({k: v for k, v in basis.items() if k != "checksum"})
        path.write_bytes(canonical(basis))
        (report,) = visible.preview(self.root, at=stamp(20))["companies"]
        summary = report["detail"]["rule40_inputs"]
        self.assertEqual(summary["prior_detail"], "quarters")
        self.assertEqual(summary["periods"][0]["revenue"], "4.000")
        self.assertEqual(summary["periods"][0]["operating_margin_pct"], -47.5)
        self.assertIsNone(summary["periods"][0]["growth_pct"])
        self.assertEqual(summary["periods"][1]["growth_pct"], 30)
        self.assertEqual(summary["periods"][1]["operating_margin_pct"], 0)
        self.assertEqual(summary["total"]["revenue"], "40.000")
        self.assertEqual(summary["total"]["operating_margin_pct"], 10)
        self.assertIsNone(report["scores"]["growth"])
        base["revenue"][2] = "9.6"
        path.write_bytes(canonical(basis))
        self.assertFalse(visible.preview(self.root, at=stamp(21))["companies"])

    def test_per_day_new_arrival_before_expiry_and_no_stale_cache_after_replacement(self):
        file = trial(self.root)

        def project(when=stamp(21), day="2026-03-10", symbol="UNIT"):
            return visible.history(self.root, at=when, day=day, symbol=symbol)

        (row,) = project()["changes"]
        self.assertTrue(row["preview_only"])
        self.assertFalse(row["usable"])
        self.assertFalse(project(day="2026-03-09")["changes"])
        self.assertFalse(project(symbol="OTHER")["changes"])
        self.assertFalse(project(when=row["valid_until"])["changes"])
        stat = file.stat()
        raw = file.read_bytes()
        file.write_bytes(raw.replace(b"Test Co", b"Edit Co"))
        os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertFalse(project()["changes"])
        file.write_bytes(raw)
        self.assertEqual(len(project()["changes"]), 1)
        file.with_suffix(".skill1.jsonl").chmod(0o644)
        self.assertFalse(project()["changes"])

    def test_different_company_reference_and_unknown_range_rejected(self):
        trial(self.root, reason="[B1] wrong company")
        self.assertFalse(visible.preview(self.root, at=stamp(20))["companies"])
        for mark in ("[A1–A3]", "[A2–A1]", "[A1–B2]", "no source"):
            with self.assertRaises(ValueError):
                visible._citations(mark, {"A1": 1, "A2": 2})

    def test_read_only_delivery_uses_old_agent3_receiver_and_no_unreviewed_prose(self):
        from trading_system import desk, desk_inputs, shadow_exchange
        from trading_system.research_scores import score_rows
        from trading_system.shadow_journal import Journal

        trial(self.root)
        base = self.root / "影子运行"
        news = self.root / "本期新闻" / "articles.jsonl"
        cfg = self.root / "网页版" / "配置.json"
        for folder in (base, news.parent, cfg.parent):
            folder.mkdir(mode=0o700)
        projection = decode((self.root / "预检" / "review.json").read_bytes())
        basis = (self.root / "评分依据-v2.json").read_bytes()
        grades = score_rows(projection, decode(basis), list_version="v1", effective_session="2026-03-10")
        record = dict(
            article_id="example",
            revision=1,
            title="Example filing",
            translated_title=None,
            publisher="Local",
            channel="filing",
            source_url="https://example.invalid/article",
            source_record_ref="test",
            credibility="official",
            published_at=None,
            published_text=None,
            time_precision="unknown",
            first_seen_at=stamp(1),
            available_at=stamp(2),
            domains=["test"],
            evidence_level="body",
            claim_type="fact",
            summary="Unverified statement",
            facts=["Unverified fact"],
            attributed_opinions=[],
            duplicate_of=None,
            admission="pending",
            coverage="partial",
            missing_fields=["published_at"],
        )
        pin = write(news, canonical(record))
        data = dict(
            params=desk_inputs.settings(),
            review=projection,
            groups={"UNIT": "test"},
            scores=grades,
            screen=dict(status="unknown", rows=[], issues=["NO_DIRECTORY_CHECK"]),
            plan=dict(
                list_version="v1", market="MKT", sector={"test": "SECT"}, evidence=["test", digest(basis)]
            ),
            articles=[(record, ("UNIT",), dict(sha256=pin))],
        )
        failures = dict.fromkeys(["MKT", "SECT", "UNIT"], "NO_SOURCE")
        with patch.object(desk, "_prices", return_value=({}, failures)), patch.object(
            desk, "code_version", return_value="e" * 64
        ), patch.object(desk, "timestamp", return_value=stamp(10)), patch.object(
            shadow_exchange, "timestamp", return_value=stamp(10)
        ):
            run, receipt = desk._execute(data, Journal(base / "journal"), "a" * 64, stamp(8), base)
        release = self.root / run.name
        release.mkdir(mode=0o700)
        review = write(release / "review.json", (run / "review.json").read_bytes())
        manifest = dict(
            schema=1,
            mode="shadow",
            run_id=run.name,
            effective_sessions=0,
            as_of=projection["as_of"],
            runtime_as_of=stamp(10),
            valid_until=projection["valid_until"],
            review=dict(sha256=review, batch=projection["batch"]),
            receipt_sha256=ref(receipt),
        )
        write(
            cfg,
            canonical(
                dict(release=str(release), manifest=write(release / "manifest.json", canonical(manifest)))
            ),
        )

        def show(at=stamp(20)):
            return visible.history(self.root, at=at, symbol="UNIT")

        self.assertEqual(len(show(stamp(9))["changes"]), 1)
        before = {p: p.stat().st_mtime_ns for p in base.rglob("*")}
        result = show()
        self.assertNotIn("OLD_OBSERVATION_UNVERIFIED", result["gaps"])
        new = result["changes"][1]
        self.assertEqual(new["status"], "pending")
        self.assertEqual(new["version"], pin)
        self.assertEqual(new["article_available_at"], stamp(2))
        self.assertEqual(new["transport_at"], stamp(10))
        self.assertFalse(new["usable"])
        self.assertNotIn("Unverified", str(new))
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in base.rglob("*")})
        write(news, canonical(dict(record, title="altered")))
        self.assertIn("OLD_OBSERVATION_UNVERIFIED", show()["gaps"])
        self.assertEqual(len(show()["changes"]), 1)


def handoff(fixture, *, foreign=False, bad_scope=False, late=False):
    batch, pins = fixture.batch, fixture.pins
    template = decode((batch / "communicate" / "synthetic1@1.json").read_bytes())
    messages = []

    def message(key, content, deps, is_selection):
        seq = 15 if is_selection else 11
        path, packet = f"records/{key}.json", f"communicate/{key}.json"
        pins[path] = write(batch / path, canonical(content))
        sender, receiver = (
            ("manual_selection", "coordinator") if is_selection else ("skill2", "manual_selection")
        )
        run_id = "selection" if is_selection else "synthetic"
        env = dict(
            template,
            producer=sender,
            consumer=receiver,
            run_id=run_id,
            parent_run_id="synthetic" if is_selection else None,
            message_id=run_id + "/" + key,
            message_type="communicate.change" if is_selection else "news.trend",
            payload_ref=path,
            snapshot_hash=pins[path],
            as_of=stamp(seq),
            ingested_at=stamp(seq),
            generated_at=stamp(seq),
            available_at=stamp(seq),
            effective_from=stamp(seq + 1),
            versions=dict(template["versions"], data=key),
            input_snapshot_refs=deps,
            depends_on=["synthetic/" + d for d in deps],
            status="REVIEW_REQUIRED",
            reason_codes=["preview"],
            missing_fields=[],
        )
        pins[packet] = write(batch / packet, canonical(env))
        messages.append(
            dict(
                env,
                batch=batch.name,
                source_sha256=pins[path],
                record_path=f"{batch.name}/{path}",
                envelope_path=f"{batch.name}/{packet}",
                envelope_sha256=pins[packet],
                envelope_available_at=env["available_at"],
                available_at=env["effective_from"],
                actual_skill2_eligible=False,
                event_eligible=False,
                approved_for_prediction=False,
            )
        )

    refs = ["synthetic3@1" if foreign else "synthetic1@1", "synthetic2@1"]
    direction = dict(
        trend_id="idea",
        revision=1,
        category_id="example",
        sector="sector",
        subsector="Synthetic",
        kind="technology",
        duration="structural",
        window_start="2026-02-18",
        window_end="2026-03-10",
        expected_window="test window",
        logic="illustration",
        drivers=["change"],
        demand_scale="limited",
        impact="unknown",
        probability=0.5,
        confidence=0.2,
        falsifiers=["stop"],
        rank=1,
        article_refs=refs,
        analysis_as_of=stamp(8 if late else 11),
    )
    message("idea@1", direction, refs, False)
    decision = dict(
        recorded_at=stamp(14),
        selection_by="Mu",
        scope="research_only",
        future_selector="professional_supervisor",
        company_approved=bad_scope,
        score_approved=False,
        milestone_approved=False,
        selected="synthetic/idea@1",
        snapshot_hash=ref(direction),
        category_id="example",
        subsector="Synthetic",
    )
    pins["方向确认.json"] = write(batch / "方向确认.json", canonical(decision))
    change = dict(
        change_id="choice",
        kind="direction",
        previous_ref=None,
        proposed_ref="方向确认.json#sha256=" + ref(decision),
        requested_by="Mu",
        submitted_at=stamp(15),
        reason="example",
        impact=["skill3_research_only"],
        regression_ref=None,
        decision="preview",
        mu_approval_ref=None,
        effective_session=None,
        version="1",
    )
    message("choice@1", change, ["idea@1"], True)
    seal = "".join(f"{sha}  {path}\n" for path, sha in pins.items())
    fixture.pin = write(batch / "SHA256SUMS", seal.encode())
    for row in fixture.rows + messages:
        row["batch_manifest_sha256"] = fixture.pin
    fixture.inventory()
    path = fixture.proof / "manifest.json"
    manifest = decode(path.read_bytes())
    manifest.update(verified_at=stamp(20))
    manifest["files"]["nonarticle.jsonl"] = write(
        fixture.proof / "nonarticle.jsonl", b"\n".join(map(canonical, messages))
    )
    manifest["counts"]["nonarticle"] = len(messages)
    write(path, canonical(manifest))


class DatedDirection(TestCase):
    def setUp(self):
        self.sample = archive.PrivateArchive()
        self.sample.setUp()
        self.addCleanup(self.sample.doCleanups)

    def show(self, at=stamp(20), day=None):
        return visible.history(self.sample.root, at=at, day=day)

    def test_registered_claims_selection_and_revocation(self):
        handoff(self.sample)
        self.assertFalse(self.show(stamp(19))["items"])
        full = self.show()
        self.assertFalse(full["usable"])
        self.assertEqual(full["gaps"], [])
        (trend,) = full["directions"]
        self.assertEqual(trend["selection_available_at"], stamp(16))
        self.assertTrue(trend["selected"])
        self.assertEqual(trend["scope"], "research_only")
        self.assertFalse(trend["probability_calibrated"])
        self.assertEqual(len(full["items"]), 3)
        sources = {s["ref"]: s for s in full["items"]}
        self.assertEqual([sources[k]["article_ref"] for k in trend["source_refs"]], trend["article_refs"])
        for item in sources.values():
            self.assertEqual(item["registered_at"], item["first_knowable_at"])
            self.assertEqual("facts" in item, item["consumer"] == "skill2")
            self.assertFalse(item["usable"])
            self.assertNotIn("private summary", str(item))
        self.assertFalse(self.show(day="2026-03-09")["directions"])
        self.assertFalse(self.show(stamp(19))["directions"])
        self.assertFalse(self.show(day="2026-03-09")["items"])
        file = self.sample.batch / "方向确认.json"
        file.write_bytes(file.read_bytes() + b" ")
        self.assertFalse(self.show()["directions"])

    def test_qa_only_source_cannot_support_a_trend(self):
        handoff(self.sample, foreign=True)
        self.assertFalse(self.show()["directions"])

    def test_decision_cannot_promote_permission(self):
        handoff(self.sample, bad_scope=True)
        self.assertFalse(self.show()["directions"])

    def test_timeline_cannot_run_ahead_of_inputs(self):
        handoff(self.sample, late=True)
        self.assertFalse(self.show()["directions"])


class DailyProjection(TestCase):
    def test_undated_lead_does_not_hide_verified_daily_news(self):
        from trading_system.runtime.research_sources import _lead

        original = article()
        pending = _lead(
            "test",
            "metadata only",
            "https://example.invalid/m",
            "Issuer IR",
            clock("13:02"),
            clock("13:03"),
        )
        pending.update(symbols=["UNIT"], updated_at=clock("13:01"))
        before = checked(original) + checked(company([original])) + checked(event([original]))
        expected = visible.daily(run(before), symbol="UNIT")
        updated = visible.daily(run(before + [pending]), symbol="UNIT")
        self.assertEqual(len(updated["items"]), 1)
        for k in ("items", "events", "gaps", "observations"):
            self.assertEqual(updated[k], expected[k])
        (item,) = updated["pending"]
        self.assertIsNone(item["published_at"])
        self.assertNotIn("updated_at", item)
        self.assertNotIn("facts", item)

    def test_daily_original_consumption_matches_agent3_and_review(self):
        reviewed = article()
        pending = article(
            article_id="pending", title="Lead", source_url="https://example.invalid/pending"
        )
        records = (
            checked(reviewed) + checked(company([reviewed])) + checked(event([reviewed])) + [pending]
        )
        analysis = run(records)
        copy = deepcopy(analysis)
        today = visible.daily(analysis, symbol="UNIT")
        self.assertEqual(len(today["items"]), 1)
        self.assertEqual(today["items"][0]["facts"], reviewed["facts"])
        self.assertEqual(today["items"][0]["ref"], ref(reviewed))
        self.assertEqual(len(today["pending"]), 1)
        self.assertNotIn("facts", today["pending"][0])
        self.assertEqual(today["events"][0]["version"], analysis["event_delta"][0]["version"])
        expected = next(e for e in analysis["observations"] if e["symbol"] == "UNIT")
        self.assertEqual(today["observations"], expected["days"])
        self.assertEqual(today["inferences"], expected["inferences"])
        self.assertEqual(analysis, copy)
        today["items"][0]["facts"].clear()
        self.assertEqual(analysis, copy)
        late = clock("23:59", "2026-12-25")
        for field in ("transport_at", "first_knowable_at", "registered_at", "available_at"):
            changed = deepcopy(copy)
            next(row for row in changed["news"] if row["usable"])[field] = late
            self.assertEqual(visible.daily(changed, symbol="UNIT")["gaps"], ["DAILY_EVIDENCE_GAP"])
        expected["days"][0]["post_at"] = late
        self.assertEqual(visible.daily(analysis, symbol="UNIT")["gaps"], ["DAILY_EVIDENCE_GAP"])

    def test_late_only_and_missing_observation(self):
        old = article(
            published_at=clock("06:00"),
            first_seen_at=clock("06:05"),
            body_seen_at=clock("06:30"),
            first_knowable_at=clock("06:40"),
            available_at=clock("06:50"),
        )
        analysis = run(checked(old, when=clock("13:00")))
        result = visible.daily(analysis, symbol="UNIT")
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["late"]), 1)
        self.assertEqual(visible.daily({}, symbol="UNIT")["gaps"], ["RESEARCH_NOT_AVAILABLE"])
