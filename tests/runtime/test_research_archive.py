"""Synthetic private archive only. No external archive or live reader required."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, digest, instant
from trading_system.news_routes import APPLE, WEB
from trading_system.runtime import book, research
from trading_system.runtime.research_archive import checked_archives
from trading_system.runtime.research_evidence import ref, register
from trading_system.trading_clock import calendar_rows


def stamp(tick):
    return f"2026-03-10T13:00:00.{tick:06d}-04:00"


def write(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return digest(raw)


class PrivateArchive(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.root = base / "local"
        self.proof = self.root / "上游时间取证-01"
        self.batch = base / "上游研究" / "2026-03-10-R99"
        for path in (
            self.root,
            self.proof,
            self.batch.parent,
            self.batch,
            self.batch / "records",
            self.batch / "communicate",
        ):
            path.mkdir(mode=0o700)
        self.rows, self.pins = [], {}
        for i, method in enumerate(("apple_news", "publisher_website", "issuer_ir"), 1):
            self.source(i, method)
        seal = "".join(f"{sha}  {path}\n" for path, sha in self.pins.items())
        self.pin = write(self.batch / "SHA256SUMS", seal.encode())
        for r in self.rows:
            r["batch_manifest_sha256"] = self.pin
        self.inventory()

    def source(self, i, method):
        key = f"synthetic{i}@1"
        record, packet = f"records/{key}.json", f"communicate/{key}.json"
        ready = i == 2
        missing = [] if ready else ["incomplete"]
        url = None if i == 1 else f"https://example.invalid/{i}"
        data = dict(
            article_id=f"synthetic{i}",
            revision=1,
            title=f"Private test {i}",
            translated_title=None,
            publisher="Forbes" if i < 3 else "Example",
            channel=method,
            source_url=url,
            source_record_ref=key,
            credibility="media",
            published_at=stamp(1),
            published_text=None,
            time_precision="exact",
            first_seen_at=stamp(2),
            available_at=stamp(3),
            domains=["test"],
            evidence_level="body",
            claim_type="fact",
            summary="private summary",
            facts=["synthetic fact"],
            attributed_opinions=[],
            duplicate_of=None,
            admission="evidence",
            coverage="complete" if ready else "partial",
            missing_fields=missing,
        )
        self.pins[record] = write(self.batch / record, canonical(data))
        env = dict(
            message_id=f"synthetic/{key}",
            run_id="synthetic",
            parent_run_id=None,
            producer="skill1",
            consumer="qa" if i == 3 else "skill2",
            message_type="news.article",
            schema_version="0.1.0",
            payload_ref=record,
            snapshot_hash=self.pins[record],
            as_of=stamp(4),
            ingested_at=stamp(5),
            generated_at=stamp(6),
            available_at=stamp(7),
            effective_from=stamp(7 + i),
            valid_until=None,
            time_zone="America/New_York",
            calendar_version="test",
            versions=dict(
                data=key,
                code="test",
                prompt=None,
                model=None,
                factor=None,
                parameter="test",
                rules="test",
            ),
            input_snapshot_refs=[],
            status="READY" if ready else "PARTIAL" if i == 1 else "REVIEW_REQUIRED",
            reason_codes=missing,
            missing_fields=missing,
            quality_ref=None,
            is_backfill=False,
            is_shadow=False,
            review_ref=None,
            approval_ref=None,
            depends_on=[],
        )
        self.pins[packet] = write(self.batch / packet, canonical(env))
        row = {**data, **env, "available_at": env["effective_from"]}
        row.update(
            batch=self.batch.name,
            source_sha256=self.pins[record],
            envelope_sha256=self.pins[packet],
            record_path=f"{self.batch.name}/{record}",
            envelope_path=f"{self.batch.name}/{packet}",
            article_available_at=data["available_at"],
            envelope_available_at=env["available_at"],
            source_record_ref_sha256=digest(key.encode()),
            source_url_sha256=digest(url.encode()) if url else None,
            actual_skill2_eligible=ready,
            skill2_exclusions=[]
            if ready
            else (["OTHER_ROUTE"] if i == 3 else []) + ["NOT_READY", "INCOMPLETE"],
            event_eligible=False,
            approved_for_prediction=False,
            formal_review=False,
            full_text_stored=False,
        )
        self.rows.append(row)

    def inventory(self, **updates):
        data = b"".join(canonical(r) + b"\n" for r in reversed(self.rows))
        files = {f: write(self.proof / f, data) for f in ("articles.jsonl", "evidence.jsonl")}
        manifest = dict(
            version="upstream-clock-01",
            root=str(self.batch.parent),
            batches=[dict(batch=self.batch.name, manifest_sha256=self.pin)],
            files=files,
            counts=dict(evidence=len(self.rows)),
        )
        write(self.proof / "manifest.json", canonical(dict(manifest, **updates)))

    def test_exact_boundary_separate_consumer_and_no_restricted_text(self):
        for i in range(4):
            records = checked_archives(self.root, at=stamp(7 + i))
            self.assertEqual([r["available_at"] for r in records], [stamp(8 + j) for j in range(i)])
        self.assertEqual([r["channel"] for r in records], [APPLE, WEB, WEB])
        self.assertEqual([r["actual_skill2_eligible"] for r in records], [False, True, False])
        for row in records:
            self.assertTrue(row["archive_only"] and row["observation_only"])
            self.assertFalse(row["approved_for_prediction"] or row["usable"] or row["event_eligible"])
            self.assertIn("NO_INDEPENDENT_REVIEW", row["limitations"])
            self.assertFalse(
                {"summary", "facts", "source_url", "body_sha256", "record_path"} & row.keys()
            )
        self.assertEqual(checked_archives(self.root / "missing", at=stamp(10)), [])

    def test_no_new_coverage_or_trading_when_reimported(self):
        records = checked_archives(self.root, at=stamp(10))
        calendar = calendar_rows(date(2026, 3, 1), date(2026, 3, 11), available_at="2026-02-01T12:00:00Z")

        def analyze(rows):
            return research.analyze(
                settings=book.selection("UNIT", "MKT", "SECT", [], category="test"),
                at=stamp(10),
                target="2026-03-11",
                calendar=calendar,
                previous=None,
                records=rows,
                panel={},
            )

        empty, full = analyze([]), analyze(records + records)
        for key in ("events", "news", "tasks", "trends", "companies", "score", "observations"):
            self.assertEqual(empty[key], full[key])
        archive = full["quality"].pop("origin_archive")
        empty["quality"].pop("origin_archive")
        self.assertEqual(empty["quality"], full["quality"])
        self.assertEqual(archive["by_channel"], {APPLE: 1, WEB: 2})
        self.assertEqual((archive["count"], archive["skill2_complete"], archive["qa_only"]), (3, 1, 1))
        review = dict(
            kind="verification",
            reviewer="reviewer",
            decision="approved",
            review_ref="external",
            source_sha256=ref(records[1]),
            available_at=stamp(10),
        )
        self.assertEqual(analyze([*records, review])["evidence_count"], 0)

    def test_future_payload_corruption_does_not_change_earlier_snapshot(self):
        expected = checked_archives(self.root, at=stamp(9))
        path = self.batch / "records/synthetic3@1.json"
        path.write_bytes(b"changed")
        self.assertEqual(checked_archives(self.root, at=stamp(9)), expected)
        with self.assertRaisesRegex(ValueError, "INPUT_PIN"):
            checked_archives(self.root, at=stamp(10))
        earlier = register(expected, at=stamp(7), start=instant(stamp(1)))
        self.assertEqual(earlier, register([], at=stamp(7), start=instant(stamp(1))))

    def test_raw_index_clock_permission_and_original_root_checked(self):
        for key, value in (
            ("available_at", stamp(1)),
            ("article_available_at", stamp(1)),
            ("actual_skill2_eligible", True),
            ("approved_for_prediction", True),
            ("record_path", "../changed"),
            ("event_eligible", True),
        ):
            with self.subTest(key=key):
                old = self.rows[0][key]
                self.rows[0][key] = value
                self.inventory()
                with self.assertRaises(ValueError):
                    checked_archives(self.root, at=stamp(10))
                self.rows[0][key] = old
        self.inventory(root=str(self.root))
        with self.assertRaisesRegex(ValueError, "ARCHIVE_ROOT"):
            checked_archives(self.root, at=stamp(10))
        self.inventory(files={"evidence.jsonl": None})
        with self.assertRaisesRegex(ValueError, "ARCHIVE_PIN"):
            checked_archives(self.root, at=stamp(10))
        self.inventory()
        (self.proof / "evidence.jsonl").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "PRIVATE_INPUT"):
            checked_archives(self.root, at=stamp(10))
