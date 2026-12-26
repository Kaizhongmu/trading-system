"""Synthetic metadata, disposable SQLite and an AX-free Swift parser only."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from trading_system.core import canonical, decode, instant
from trading_system.news_routes import APPLE, _MAGAZINES
from trading_system.runtime import apple_batch as batch
from trading_system.runtime.research_evidence import register

START = "2026-03-10T12:00:00Z"
NOW = "2026-03-10T13:00:00Z"


def card(i, **overrides):
    original = dict(
        id="fake-" + str(i),
        importMethod="authorized_apple_news_desktop",
        originalTitle="Anonymous check " + str(i),
        publisher=_MAGAZINES[i % 7],
        appleNewsURL="https://apple.news/ASynthetic" + str(i),
        capturedAt=START,
        rawLead="private lead",
        translatedTitle="test translation",
        readAt=NOW,
    )
    return dict(original, **overrides)


def external(i, **updates):
    item = card(i)
    return dict(
        dict(
            publisher=item["publisher"],
            title=item["originalTitle"],
            url=item["appleNewsURL"],
            first_seen_at=item["capturedAt"],
        ),
        **updates,
    )


def sample_response(request, start):
    first = int(start.timestamp()) * 1_000_000 + 100
    data = dict(
        title=request["title"],
        publisher=request["publisher"],
        url=request["url"],
        publishedLabel="",
        articleRole="article",
        paragraphs=3,
        characters=450,
        versionHash="d" * 64,
        fragmentHash="b" * 64,
    )
    receipt = dict(
        app="com.apple.news",
        bundlePath="/System/Applications/News.app",
        pid=90,
        windowRef="1",
        documentRef="5",
        tabRef="untabbed",
        firstAt=first,
        secondAt=first + 300_000,
        first=data,
        second=deepcopy(data),
        nonce=request["nonce"],
    )
    return dict(item=request["item"], opened=False, start=first - 1, receipt=receipt)


class BatchTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file, self.db = self.root / "plan", self.root / "synthetic.sqlite"
        self.now = instant(NOW)
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE ZARTICLE(ZPAYLOAD BLOB,ZISTEST INTEGER)")
        db.close()
        self.sent, self.saved = [], []
        self.edit = lambda i, data: None
        self.after = lambda row: None

        @contextmanager
        def offline(requests, mode, delay, timeout, expires):
            self.mode, self.asked = mode, requests

            def send(request):
                self.sent.append(request)
                sent = self.now
                reply = sample_response(request, sent)
                self.edit(len(self.sent), reply)
                self.now += timedelta(seconds=1)
                return reply, sent.isoformat(), self.now.isoformat(), "a" * 64, "b" * 64

            yield send

        for key, kwargs in (
            ("_session", dict(side_effect=offline)),
            ("_now", dict(side_effect=lambda: self.now.isoformat())),
        ):
            stub = patch.object(batch, key, **kwargs)
            mock = stub.start()
            self.addCleanup(stub.stop)
            if key == "_session":
                self.session = mock

    def feed(self, *cards):
        with sqlite3.connect(self.db) as db:
            for c in cards:
                db.execute(
                    "INSERT INTO ZARTICLE VALUES (?,?)", (canonical(c), int(c.get("fixture", False)))
                )
        db.close()

    def prepare(self, *extra, **kwargs):
        source = None
        if extra:
            source = self.root / "extra.jsonl"
            source.write_bytes(b"\n".join(canonical(row) for row in extra))
            source.chmod(0o600)
        self.summary = batch.prepare(self.file, since=START, reader_path=self.db, extra=source, **kwargs)
        self.approved = [r["item_id"] for r in self.summary["items"]]
        self.plan = decode(self.file.read_bytes())
        return self.summary

    def collect(self, **overrides):
        def checkpoint(row):
            self.saved.append(row)
            self.after(row)

        kw = dict(
            enabled=True, plan_id=self.summary["plan_id"], approved=self.approved, on_record=checkpoint
        )
        result = batch.collect(self.file, **dict(kw, **overrides))
        self.assertEqual(result, self.saved)
        self.saved = []
        return result

    def test_read_only_issuer_rotation_time_window_and_no_raw_text(self):
        self.feed(
            *(card(i) for i in range(7)),
            card(7, capturedAt="2026-03-10T12:59:59Z"),
            card(9, capturedAt="2026-03-10T11:59:59Z"),
            card(10, capturedAt="2026-03-10T13:00:01Z"),
            card(11, importMethod="user_shared_apple_news"),
            card(12, fixture=True),
        )
        before = self.db.read_bytes()
        summary = self.prepare(per_publisher=2)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(summary["count"], 8)
        self.assertEqual([r["publisher"] for r in summary["items"]], [*_MAGAZINES, "Forbes"])
        self.assertEqual(self.plan["items"][0]["title"], card(7)["originalTitle"])
        self.assertNotIn("Anonymous check", str(summary))
        self.assertNotIn("apple.news", str(summary))
        self.assertNotIn("private lead", str(self.plan))
        self.assertNotIn("test translation", str(self.plan))
        self.session.assert_not_called()
        with self.assertRaises(ValueError):
            batch.prepare(self.file, since=START, reader_path=self.db)

    def test_conflict_missing_url_invalid_route_and_separate_origins(self):
        self.feed(card(0), card(1), card(2, appleNewsURL=None), card(4, publisher="Unknown"))
        self.prepare(
            external(0),
            external(1, title="Other edition"),
            external(3, url="https://example.invalid/x"),
            external(4, url="https://apple.news/ATestValue?private=1"),
            external(5, raw_body="disallowed"),
            external(6, version_ref="9" * 64),
            external(6, version_ref="8" * 64),
        )
        self.assertEqual(len(self.approved), 1)
        self.assertEqual(
            {r["origin"] for r in self.plan["items"][0]["sources"]}, {"reader", "user_apple_locator"}
        )
        reasons = [r["reason"] for r in self.summary["gaps"]]
        self.assertEqual(reasons.count("AX_CARD_CONFLICT"), 2)
        self.assertEqual(reasons.count("AX_NO_CARD"), 6)
        self.assertNotIn("disallowed", str(self.plan))
        self.assertNotIn("private=1", str(self.plan))

    def test_disabled_expired_wrong_or_repeated_approvals_never_dispatch(self):
        self.feed(card(0), card(1))
        self.prepare()
        for opts in (
            dict(enabled=False),
            dict(approved=[]),
            dict(approved=["*"]),
            dict(approved=self.approved * 2),
            dict(approved=[self.approved[0], "x"]),
            dict(plan_id="a" * 64),
            dict(delay_seconds=True),
            dict(timeout_seconds=901),
            dict(open_approved="yes"),
        ):
            (response,) = self.collect(**opts)
            self.assertEqual(response["kind"], "gap")
            self.assertFalse(response["attempted"])
        self.now += timedelta(days=1)
        self.assertEqual(self.collect()[0]["reason"], "AX_PLAN_EXPIRED")
        self.session.assert_not_called()

    def test_replaced_or_unsafe_plan_refused(self):
        self.feed(card(0))
        self.prepare()
        self.file.chmod(0o644)
        self.assertEqual(self.collect()[0]["reason"], "AX_PLAN_CHANGED")
        self.file.chmod(0o600)
        self.plan["items"][0]["title"] = "new title"
        self.file.write_bytes(canonical(self.plan))
        self.assertEqual(self.collect()[0]["reason"], "AX_PLAN_CHANGED")
        self.session.assert_not_called()

    def test_confirmed_subset_is_exact_and_single_use(self):
        self.feed(*(card(i) for i in range(7)))
        self.prepare()
        approved = [self.approved[3], self.approved[0]]
        rows = self.collect(approved=approved)
        self.assertEqual([r["item"] for r in self.sent], [self.approved[0], self.approved[3]])
        self.assertEqual(self.mode, "--manual")
        observed = [r for r in rows if r.get("kind") != "gap"]
        self.assertEqual(len(observed), 2)
        self.assertTrue(
            all(
                r["observation_only"]
                and r["coverage"] == "partial"
                and not r["event_eligible"]
                and r["published_at"] is None
                for r in observed
            )
        )
        self.assertTrue(
            all(instant(r["first_seen_at"]) > instant(r["card_last_seen_at"]) for r in observed)
        )
        self.assertTrue(all("card_version_unbound" in r["missing_fields"] for r in observed))
        news, evidence, _, _, quality, errors = register(
            rows, at=self.now.isoformat(), start=instant(START)
        )
        self.assertEqual((len(news), len(evidence), len(errors)), (2, 0, 0))
        self.assertEqual(quality["routes"][APPLE]["bodies"], 2)
        self.assertEqual(self.collect()[0]["reason"], "AX_PLAN_USED")
        next(self.root.glob("*.started.json")).unlink()
        self.assertEqual(self.collect()[0]["reason"], "AX_PLAN_USED")
        self.assertEqual(len(self.sent), 2)

    def test_direct_opt_in_and_version_pin(self):
        self.prepare(external(0, version_ref="d" * 64), external(1, version_ref="c" * 64), external(2))
        self.edit = lambda i, r: r.update(opened=True)
        rows = self.collect(open_approved=True)
        self.assertEqual(self.mode, "--open-approved")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(rows[-3]["dispatch"], "direct_to_foreground")
        self.assertNotIn("card_version_unbound", rows[-3]["missing_fields"])
        self.assertEqual(rows[-2]["reason"], "AX_VERSION")
        self.assertEqual(rows[-1]["reason"], "AX_BATCH_STOPPED")
        self.assertFalse(rows[-1]["attempted"])

    def test_interrupted_session_preserves_prior_records_and_stops_unread(self):
        self.feed(card(0), card(1), card(2))
        self.prepare()

        def change(i, response):
            if i == 2:
                self.assertEqual(self.saved[-1]["item_id"], self.approved[0])
                response["receipt"]["windowRef"] = "33"

        self.edit = change
        rows = self.collect()
        self.assertEqual(rows[-2]["reason"], "AX_SESSION_CHANGED")
        self.assertEqual(rows[-1]["item_id"], self.approved[2])
        self.assertEqual(len(self.sent), 2)

    def test_lock_focus_clock_automatic_permission_and_changed_edition_fail_closed(self):
        self.feed(card(0), card(1))
        for idx, code in enumerate(
            (
                "AX_LOCKED",
                "AX_FOCUS",
                "AX_AUTOMATION",
                "AX_BATCH_LIMIT",
                "AX_CLOCK",
                "AX_EXPECTED",
                "AX_CHANGED",
                "AX_APPROVAL",
            )
        ):
            self.file = self.root / str(idx)
            self.prepare()

            def inject(_, result):
                if code == "AX_CLOCK":
                    result["start"] = 0
                elif code == "AX_EXPECTED":
                    for key in ("first", "second"):
                        result["receipt"][key]["url"] = "https://apple.news/ADifferent"
                elif code == "AX_CHANGED":
                    result["receipt"]["second"]["versionHash"] = "c" * 64
                elif code == "AX_APPROVAL":
                    result["opened"] = True
                else:
                    result.update(error=code)

            self.edit = inject
            self.sent.clear()
            rows = self.collect()
            self.assertEqual(rows[-2]["reason"], code)
            self.assertEqual(len(self.sent), 1)

    def test_plan_tampering_between_receipts_stops_before_next_send(self):
        self.feed(card(0), card(1))
        self.prepare()

        def rewrite(row):
            if row.get("item_id") == self.approved[0]:
                self.file.write_bytes(b"changed")

        self.after = rewrite
        rows = self.collect()
        self.assertEqual(rows[-2]["reason"], "AX_PLAN_CHANGED")
        self.assertEqual(rows[-1]["reason"], "AX_BATCH_STOPPED")
        self.assertEqual(len(self.sent), 1)

    def test_aborted_checkpoint_cannot_dispatch_another_item(self):
        self.feed(*(card(i) for i in range(7)))
        self.prepare()

        def fail(row):
            raise RuntimeError("private")

        self.after = fail
        with self.assertRaisesRegex(ValueError, "AX_CHECKPOINT_FAILED"):
            self.collect()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(list(self.root.glob("*.closed.json")))

    def test_stop_and_foreground_lock(self):
        self.feed(card(0), card(1))
        self.prepare()

        def interrupt(index, response):
            raise KeyboardInterrupt

        self.edit = interrupt
        rows = self.collect()
        self.assertEqual(rows[-2]["reason"], "AX_BATCH_INTERRUPTED")
        self.assertEqual(rows[-1]["reason"], "AX_BATCH_STOPPED")
        self.assertEqual(len(self.sent), 1)
        with patch.object(batch.ax, "gettempdir", return_value=str(self.root)):
            with batch.ax._foreground_lock():
                with self.assertRaisesRegex(ValueError, "AX_BUSY"):
                    with batch.ax._foreground_lock():
                        self.fail("concurrent use of the foreground")


@skipUnless(sys.platform == "darwin" and Path("/usr/bin/swiftc").is_file(), "Swift for macOS required")
class OfflineBatch(TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        cls.probe = root / "anonymous"
        source = root / "main.swift"
        source.write_bytes(batch._combined_source())
        subprocess.run(
            [
                "/usr/bin/swiftc",
                "-D",
                "CAPTURE_FIXTURE",
                "-D",
                "CAPTURE_BATCH",
                "-module-cache-path",
                str(batch.ax._module_cache()),
                str(source),
                "-o",
                str(cls.probe),
            ],
            cwd=root,
            check=True,
            stdin=subprocess.DEVNULL,
            timeout=150,
        )

    def setUp(self):
        row = external(0)
        row["title"] += " 中文"
        target = batch._request("a" * 64, dict(row, item_id="c" * 24, version_ref=None))
        mode = "--open-approved"
        nodes = [
            dict(role="AXWindow", text=row["title"], link=row["url"]),
            dict(role="AXArticle", parent=0),
            dict(role="AXHeading", text=row["title"], parent=1),
            dict(role="AXStaticText", text="Forbes", parent=1),
        ]
        for i in range(3):
            nodes.append(
                dict(
                    role="AXStaticText",
                    parent=1,
                    text=f"Synthetic paragraph {i} is only used for "
                    "offline validation with no real article available on this test machine.",
                )
            )
        self.fixture = dict(
            before=nodes,
            after=deepcopy(nodes),
            target=target,
            ticket=batch._ticket(mode, target),
            planID=target["plan"],
            mode=mode,
        )

    def inspect(self, data):
        result = subprocess.run(
            [str(self.probe)], input=canonical(data), capture_output=True, check=True, timeout=5
        )
        self.assertFalse(result.stderr)
        self.assertNotIn(b"Synthetic paragraph", result.stdout)
        return decode(result.stdout)

    def test_native_ticket_binds_plan_item_title_publisher_url_mode_and_nonce(self):
        self.assertEqual(self.inspect(self.fixture)["paragraphs"], 3)
        for key in ("plan", "item", "publisher", "title", "url", "nonce", "version"):
            copy = deepcopy(self.fixture)
            copy["target"][key] += "1"
            self.assertEqual(self.inspect(copy)["error"], "AX_APPROVAL")
        for key in ("planID", "mode"):
            self.assertEqual(self.inspect(dict(self.fixture, **{key: "changed"}))["error"], "AX_APPROVAL")

    def test_real_page_must_match_and_remain_stable(self):
        data = deepcopy(self.fixture)
        data["after"][-1]["text"] += " A change."
        self.assertEqual(self.inspect(data)["error"], "AX_CHANGED")
        for side in ("before", "after"):
            data[side][0]["link"] = "https://apple.news/AChanged"
            data[side][-1]["text"] = "controlled"
        self.assertEqual(self.inspect(data)["error"], "AX_EXPECTED")
