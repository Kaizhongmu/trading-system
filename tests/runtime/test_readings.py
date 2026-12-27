"""Synthetic anchor map for the owner-only research source pipeline."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from trading_system.core import canonical
from trading_system.runtime import library, learn
from trading_system.runtime.book import Book
from trading_system.runtime.clock import calendar
from trading_system.runtime.inputs import Feed
from trading_system.runtime.signal_checks import planned
from trading_system.runtime.signal_factors import value
from trading_system.runtime.study_map import EXTRA, PLAN, CONFIRM
from test_connections import START, END, DAY, CFG


def make(path, omit=None):
    pages = {}
    starts = [13, 18, 85, 202, 238, 253, 295, 317]
    for start in starts:
        pages[start] = ["fixture-only"]
    for row in (*library.PASSAGES, *EXTRA, *PLAN):
        page, terms = row[-4], row[-2]
        pages.setdefault(page, []).extend(k for k in terms if k != omit)
    with ZipFile(path, "w") as z:
        z.writestr(
            "content.opf",
            "<package><metadata><title>日本蜡烛图技术新解 测试</title>"
            "<creator>尼森 测试</creator><date>2018</date></metadata></package>",
        )
        z.writestr(
            "toc.ncx",
            "<root>"
            + "".join(
                f'<navPoint><navLabel><text>第{i}章</text></navLabel><content src="index_split_001.html#p{n}"/></navPoint>'
                for i, n in enumerate(starts, 1)
            )
            + "</root>",
        )
        z.writestr(
            "index_split_001.html",
            "".join(f'<a id="p{i}"/>' + "".join(s) for i, s in sorted(pages.items())),
        )
    return path


class Readings(TestCase):
    def setUp(self):
        box = TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.path = make(self.root / "sample.epub")
        self.b = Book(self.root / "local", "local")
        self.addCleanup(self.b.close)

    def test_incomplete_topic_is_a_gap_not_a_reference(self):
        make(self.path, omit="流星")
        source = library.inspect(self.path)
        self.assertFalse(source["index"][2]["checked"])
        self.assertNotIn("c2_confirmed_shooting_star", [x["factor"] for x in source["topics"]])

    def test_upgrade_preserves_first_known_and_cap_and_has_no_paragraphs(self):
        feed = Feed(self.b)
        old = library.inspect(self.path)

        def prior():
            for x in old["topics"][:4]:
                feed.put(
                    dict(
                        kind="learning",
                        available_at=START,
                        record=dict(x, first_known_at=START, verified_at=START),
                    ),
                    received=START,
                )
            self.b.send("library", old["book"], dict(at=START, candidates=4))

        self.b.once("library/" + old["book"], START, prior)
        result = library.register(self.b, self.path, lambda: END)
        self.assertEqual(result["inserted"], 9)
        self.assertEqual(result, library.register(self.b, self.path, lambda: END))
        self.assertEqual(self.b.read("library", old["book"])["candidates"], 4)
        self.assertTrue(all(r["checked"] for r in result["index"]))
        self.assertNotIn(b"fixture-only", canonical(result))
        self.assertEqual(len(feed.records("learning", START)), 4)
        sources = feed.records("learning", END)
        self.assertEqual(len(sources), 13)
        self.assertEqual(sum(x["first_known_at"] == START for x in sources), 4)
        cal = calendar(DAY, DAY)
        cards = learn.propose(settings=CFG, at=END, calendar=cal, previous=None, sources=sources)
        self.assertEqual(len(cards), 3)
        for x in sources:
            if x["factor"] not in {k[0] for k in EXTRA}:
                continue
            cards = learn.propose(settings=CFG, at=END, calendar=cal, previous=None, sources=[x])
            self.assertEqual(cards[0]["thresholds"]["status"], "DEFINED")
            self.assertEqual(cards[0]["candidate_id"], x["factor"])

    def test_no_target_or_early_confirmation_in_fixed_plan(self):
        def ready(name, slot):
            return planned(dict(row=dict(features=dict(scope=["X", "Y", "Z", 2])), slot=slot), [name])

        for key, (size, _, _) in CONFIRM.items():
            first = 16 if size == 1 else 17
            self.assertFalse(ready(key, first - 1))
            self.assertTrue(ready(key, first))
            self.assertIsNone(value({}, key))
        for key, slot in (
            ("c2_doji_body_ratio_x_momentum_15m", 7),
            ("c2_doji_body_ratio_x_ma10_distance", 9),
        ):
            self.assertFalse(ready(key, slot - 1))
            self.assertTrue(ready(key, slot))
            self.assertIsNone(value(dict(c2_doji_body_ratio=True), key))
            self.assertEqual(value({"c2_doji_body_ratio": True, key.split("_x_")[1]: -1.5}, key), -1.5)

    def test_evening_star_research_threshold_has_own_identity_and_later_confirmation(self):
        from datetime import timedelta
        from trading_system.core import instant
        from trading_system.runtime import signal_factors as q
        from trading_system.runtime.book import selection

        self.assertEqual(q.evening_ratio(CFG), 0.25)
        with self.assertRaisesRegex(ValueError, "EVENING_RATIO"):
            selection("TEST", "MKT", "SECT", signal={"evening_ratio": 0.8})
        self.assertNotEqual(q.scope(CFG), q.scope(dict(CFG, signal={"evening_ratio": 0.2})))
        bars = [q._shape(100, 102, 99, 101)] * 14
        bars.extend(
            [q._shape(100, 109, 99, 108), q._shape(109, 112, 108, 111), q._shape(108, 109, 102, 103)]
        )
        ends = [instant(START) + timedelta(minutes=i * 2) for i in range(19)]

        def read(ratio):
            return q._shape_fields(bars, ends[: len(bars)], 2, ends[len(bars) - 1], ratio=ratio)[0]

        self.assertEqual(read(0.25)["weak_evening_star"], -0.25)
        self.assertEqual(read(0.249)["weak_evening_star"], 0)
        bars.append(q._shape(101, 102, 97, 98))
        self.assertEqual(read(0.25)["confirmed_evening_star"], 0)
        bars.append(q._shape(98, 100, 97, 99))
        self.assertEqual(read(0.25)["confirmed_evening_star"], -1)
        self.assertEqual(read(0.249)["confirmed_evening_star"], 0)
