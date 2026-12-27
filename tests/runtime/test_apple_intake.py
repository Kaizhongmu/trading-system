"""No desktop access. Python stubs and a separate Swift build with AX compiled out."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch

from trading_system.core import canonical, decode, instant
from trading_system.news_routes import APPLE, WEB, _MAGAZINES
from trading_system.runtime import apple_intake as ax
from trading_system.runtime.research_evidence import register

URL = "https://apple.news/ASyntheticExample"
TITLE = "Demonstration of a local inspection"
LABEL = "Published: 2026-03-10T12:59:00Z"
OPEN = "2026-03-10T13:00:00Z"
END = "2026-03-10T13:00:02Z"
START_US = int(instant(OPEN).timestamp()) * 1_000_000


def projection(**updates):
    values = dict(
        publisher="Forbes",
        title=TITLE,
        url=URL,
        publishedLabel=LABEL,
        versionHash="a" * 64,
        fragmentHash="b" * 64,
        paragraphs=3,
        characters=400,
        articleRole="article",
    )
    return dict(values, **updates)


def packet(nonce, data, **updates):
    receipt = dict(
        nonce=nonce,
        app="com.apple.news",
        bundlePath="/System/Applications/News.app",
        pid=18,
        windowRef="34",
        documentRef="9",
        tabRef="untabbed",
        firstAt=START_US + 1,
        secondAt=START_US + 250_000,
        first=data,
        second=deepcopy(data),
    )
    return dict(receipt, **updates)


class PythonAdapter(TestCase):
    def setUp(self):
        clock = patch.object(ax, "_now", return_value=OPEN)
        clock.start()
        self.addCleanup(clock.stop)
        native = patch.object(ax, "_native")
        self.native = native.start()
        self.addCleanup(native.stop)
        self.stub()

    def stub(self, data=None, **updates):
        def execute(nonce, delay):
            return packet(nonce, data or projection(), **updates), OPEN, END, "c" * 64, "d" * 64

        self.native.side_effect = execute

    def collect(self, **kwargs):
        (row,) = ax.collect(enabled=True, **kwargs)
        return row

    def test_no_implicit_or_invalid_capture(self):
        for enabled in (None, False, 1, "yes"):
            self.assertEqual(ax.collect(enabled=enabled)[0]["reason"], "AX_DISABLED")
        for kwargs in (
            dict(delay_seconds=-1),
            dict(delay_seconds=True),
            dict(delay_seconds=31),
            dict(expected_title=" "),
            dict(publisher="Not a publication"),
            dict(expected_url="https://apple.news@invalid.test/ASyntheticExample"),
            dict(expected_url="https://apple.news/TChannelOnly"),
        ):
            self.assertEqual(self.collect(**kwargs)["reason"], "AX_OPTIONS")
        self.native.assert_not_called()

    def test_single_original_never_closes_the_magazine_or_review(self):
        for name in _MAGAZINES:
            self.stub(projection(publisher=name))
            row = self.collect(publisher=name.replace("'", "’"), expected_title=TITLE, expected_url=URL)
            self.assertEqual((row["channel"], row["publisher"], row["source_url"]), (APPLE, name, URL))
            self.assertEqual(
                (row["evidence_level"], row["coverage"], row["admission"]), ("body", "partial", "pending")
            )
            self.assertEqual(row["published_at"], "2026-03-10T12:59:00Z")
            self.assertIn("article_end_unverified", row["missing_fields"])
            self.assertFalse(
                row["event_eligible"] or row["approved_for_prediction"] or row["full_text_stored"]
            )
            self.assertTrue(instant(row["first_seen_at"]) < instant(row["body_seen_at"]) < instant(END))
            self.assertNotIn("body_sha256", row)
            self.assertEqual(row["observed_fragment_sha256"], "b" * 64)
            news, evidence, _, _, quality, errors = register([row], at=END, start=instant(OPEN))
            self.assertEqual((len(news), len(evidence), len(errors)), (1, 0, 0))
            self.assertEqual(len(quality["routes"][APPLE]["without_body"]), 6)
            self.assertEqual(register([row], at=OPEN, start=instant(OPEN))[0], [])

    def test_distinct_capture_and_stable_original_do_not_forge_revision(self):
        a, b = self.collect(), self.collect()
        self.assertNotEqual(a["article_id"], b["article_id"])
        self.assertEqual(a["dedup_key"], b["dedup_key"])
        result = register([a, b, b], at=END, start=instant(OPEN))
        self.assertFalse(result[-1])
        self.assertEqual(
            (len(result[0]), result[4]["candidate_matches"], result[4]["duplicates"]), (2, 1, 1)
        )

    def test_no_body_from_title_lead_or_short_text(self):
        for count, length, expected in (
            (0, 0, "headline"),
            (1, 600, "lead"),
            (2, 400, "lead"),
            (3, 359, "lead"),
        ):
            self.stub(
                projection(
                    paragraphs=count,
                    characters=length,
                    fragmentHash="b" * 64 if count else "",
                    publishedLabel="",
                )
            )
            row = self.collect()
            self.assertEqual(row["evidence_level"], expected)
            self.assertIsNone(row["body_seen_at"])
            self.assertIsNone(row["published_at"])
            self.assertIn("body_unverified", row["missing_fields"])

    def test_never_substitute_claimed_link_or_minute_precision(self):
        self.stub(projection(url="", publishedLabel="Published: March 10, 2026 8:30 AM ET"))
        row = self.collect()
        self.assertIsNone(row["published_at"])
        self.assertIn("source_url", row["missing_fields"])
        self.assertEqual(self.collect(expected_url=URL)["reason"], "AX_EXPECTED")
        self.stub(projection(url="", articleRole="document"))
        self.assertEqual(self.collect()["reason"], "AX_ORIGINAL")
        self.stub(projection(url="https://apple.news/ASyntheticExample?token=x"))
        self.assertEqual(self.collect()["reason"], "AX_ORIGINAL")

    def test_read_failure_has_bounded_recovery_and_no_sensitive_output(self):
        for stop in (
            "AX_FOCUS",
            "AX_LOCKED",
            "AX_TAB",
            "AX_WINDOW",
            "AX_PERMISSION",
            "AX_LIMIT",
            "AX_OVERLAY",
            "AX_RESTRICTED",
            "AX_CHANGED",
            "private source text",
        ):
            self.native.side_effect = lambda nonce, _: (
                dict(nonce=nonce, error=stop),
                OPEN,
                END,
                "c" * 64,
                "d" * 64,
            )
            row = self.collect()
            self.assertEqual(row["kind"], "gap")
            self.assertTrue(row["recovery"])
            self.assertEqual(row["reason"], stop if stop.startswith("AX_") else "AX_STRUCTURE")
            self.assertNotIn("private source text", str(row))
        self.native.side_effect = subprocess.TimeoutExpired("untrusted", 1)
        self.assertEqual(self.collect()["reason"], "AX_LIMIT")

    def test_forged_receipt_changed_page_late_clock_and_conflicting_target(self):
        for updates in (
            dict(app="other"),
            dict(bundlePath="/tmp/News.app"),
            dict(tabRef=""),
            dict(firstAt=START_US - 1),
            dict(secondAt=START_US + 2_000_001),
            dict(secondAt=START_US + 1),
            dict(second=projection(title="another")),
            dict(second=projection(versionHash="e" * 64)),
            dict(second=projection(publisher="Reuters")),
        ):
            self.stub(**updates)
            self.assertEqual(self.collect()["kind"], "gap")
        for data in (
            projection(publisher="Unknown"),
            projection(publishedLabel="Published: 2027-01-01T11:01:00Z"),
            projection(paragraphs=True),
            projection(fragmentHash=""),
            projection(raw_text="private"),
        ):
            self.stub(data)
            self.assertEqual(self.collect()["kind"], "gap")
        self.stub()
        self.assertEqual(self.collect(publisher="Bloomberg")["reason"], "AX_EXPECTED")
        self.assertEqual(self.collect(expected_title="Other headline")["reason"], "AX_EXPECTED")

    def test_independent_parallel_search_has_no_access_to_apple_content(self):
        ready, searched = Event(), Event()

        def read(nonce, delay):
            ready.set()
            self.assertTrue(searched.wait(3))
            return packet(nonce, projection()), OPEN, END, "c" * 64, "d" * 64

        def search(topic):
            self.assertTrue(ready.wait(3))
            self.assertNotIn(TITLE, topic)
            searched.set()
            raise OSError("failure")

        self.native.side_effect = read
        out = ax.collect_routes(enabled=True, search=search)
        self.assertEqual(out[APPLE][0]["evidence_level"], "body")
        self.assertTrue(out[WEB])
        self.assertTrue(all(r["reason"] == "SEARCH_FAILED" for r in out[WEB]))


@skipUnless(sys.platform == "darwin" and Path("/usr/bin/swiftc").is_file(), "Swift for macOS required")
class OfflineSwift(TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        cls.fixture = root / "fixture-only"
        subprocess.run(
            [
                "/usr/bin/swiftc",
                "-D",
                "CAPTURE_FIXTURE",
                "-module-cache-path",
                str(ax._module_cache()),
                str(ax._SOURCE),
                "-o",
                str(cls.fixture),
            ],
            cwd=root,
            check=True,
            timeout=150,
            stdin=subprocess.DEVNULL,
        )

    def page(self):
        page = [
            dict(role="AXWindow", text=TITLE, link=URL),
            dict(role="AXArticle", parent=0),
            dict(role="AXHeading", text=TITLE, parent=1),
            dict(role="AXStaticText", text="Forbes", parent=1),
            dict(role="AXStaticText", text=LABEL, parent=1),
        ]
        for i in range(4):
            page.append(
                dict(
                    role="AXStaticText",
                    parent=1,
                    text=(
                        f"Invented paragraph {i} contains only synthetic material, strictly for testing "
                        "the privacy of a short-lived local article document."
                    ),
                )
            )
        return page

    def inspect(self, page):
        read = subprocess.run(
            [str(self.fixture)],
            input=canonical(page),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=5,
        )
        self.assertFalse(read.stderr)
        self.assertNotIn(b"Invented paragraph", read.stdout)
        return decode(read.stdout)

    def test_digest_changes_on_revision_and_raw_paragraphs_never_leave_helper(self):
        page = self.page()
        first = self.inspect(page)["projection"]
        self.assertEqual(
            (first["title"], first["paragraphs"], first["publishedLabel"]), (TITLE, 4, LABEL)
        )
        page[-1]["text"] += " This invented line changes a detail."
        other = self.inspect(page)["projection"]
        self.assertNotEqual(first["versionHash"], other["versionHash"])
        self.assertNotEqual(first["fragmentHash"], other["fragmentHash"])

    def test_ambiguous_header_tab_overlay_and_paywall_stop(self):
        for extra, code in (
            (dict(role="AXSheet", parent=0), "AX_OVERLAY"),
            (dict(role="AXButton", text="Subscribe to read more", parent=1), "AX_RESTRICTED"),
            (dict(role="AXLink", text="Reuters", parent=1), "AX_ARTICLE"),
            (dict(role="AXTab", parent=0, selected=False, text=TITLE), "AX_TAB"),
            (dict(role="AXTab", parent=0, selected=True, text="Other"), "AX_ARTICLE"),
        ):
            self.assertEqual(self.inspect([*self.page(), extra])["error"], code)
        page = self.page()
        page[1]["role"] = "AXGroup"
        self.assertEqual(self.inspect(page)["error"], "AX_ARTICLE")

    def test_skip_caption_image_sidebar_duplicate_and_related_cards(self):
        page = self.page()
        page += [
            dict(role="AXImage", parent=1, text=page[5]["text"]),
            dict(role="AXSidebar", parent=1),
            dict(role="AXStaticText", text="Reuters", parent=10),
            dict(page[7]),
            dict(role="AXCaption", parent=1),
            dict(page[8], parent=13),
            dict(role="AXHeading", parent=1, text="Read next"),
            dict(page[5], text=page[5]["text"] + " X"),
        ]
        self.assertEqual(self.inspect(page)["projection"]["paragraphs"], 3)
