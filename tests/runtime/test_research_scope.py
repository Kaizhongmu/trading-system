"""The reviewed company queue and the user-chosen estimation cohort are distinct."""
from unittest import TestCase
from unittest.mock import Mock
from copy import deepcopy
from tempfile import TemporaryDirectory
from pathlib import Path

from trading_system.news_routes import APPLE
from trading_system.runtime.inputs import Feed
from trading_system.runtime.book import Book
from test_research_runtime import (
    article,
    checked,
    clock,
    company,
    run,
    ref,
    NAMES,
    SETTINGS,
    DAY,
    TARGET,
    market,
)


class Scope(TestCase):
    def test_mandate_and_discovery_use_the_same_twenty_one_et_dates(self):
        for stamp, count in ((clock("23:59", "2026-12-03"), 0), (clock("00:00", "2026-12-04"), 1)):
            proposal = article(symbols=["NEWCO"], published_at=stamp)
            out = run(checked(proposal), at=clock("15:45"))
            self.assertEqual(len(out["trend_leads"]), count)
            self.assertEqual(out["universe"]["topics"][0]["mentions"], count)
            self.assertEqual(
                sum(
                    x["scope"] == "NEWCO" and x["reason"] == "VERIFY_COMPANY_MEMBERSHIP"
                    for x in out["tasks"]
                ),
                count,
            )

    def test_research_queue_has_only_reviewed_current_sources_and_is_not_a_score(self):
        before = deepcopy(SETTINGS)
        one = article(symbols=["LEAD", "LEAD", "OTHER1", "MKT", "SECT", "1234", "A_B"])
        two = article(APPLE, symbols=["LEAD", "CROSS"], domains=["different"])
        data = checked(one) + checked(two)
        old = run(data, at=clock("13:04"))
        self.assertEqual(len(old["universe"]["companies"]), len(NAMES))
        self.assertFalse(old["universe"]["tasks"])
        self.assertFalse(run([one, two])["universe"]["tasks"])
        watcher = Mock(side_effect=AssertionError("a mention must not fetch prices"))
        now = run(data, monitor=watcher)
        group = now["universe"]
        self.assertEqual([row["scope"] for row in group["tasks"]], ["LEAD", "OTHER1"])
        self.assertTrue(all(task["article_refs"] == [ref(one)] for task in group["tasks"]))
        self.assertTrue(all(task in now["tasks"] for task in group["tasks"]))
        self.assertEqual({c["symbol"] for c in now["companies"]}, set(NAMES))
        self.assertEqual({row["symbol"] for row in now["observations"]}, set(NAMES))
        self.assertFalse(group["market_complete"])
        self.assertIsNone(group["market_denominator"])
        self.assertFalse(now["score_effective"])
        self.assertEqual(SETTINGS, before)
        different = run(data, settings=dict(SETTINGS, category="different"))
        self.assertEqual({r["scope"] for r in different["universe"]["tasks"]}, {"LEAD", "CROSS"})
        revised = dict(
            one,
            symbols=["REPLACED"],
            revision=2,
            available_at=clock("17:00"),
            updated_at=clock("14:00"),
            body_seen_at=clock("15:01"),
            first_knowable_at=clock("15:02"),
            body_sha256=ref("revision"),
        )
        updated = run(data + checked(revised))
        self.assertEqual([r["scope"] for r in updated["universe"]["tasks"]], ["REPLACED"])
        self.assertEqual(run(data + checked(revised), at=clock("13:04"))["version"], old["version"])

    def test_approved_company_monitor_uses_only_local_extra_prices_and_does_not_expand_fit(self):
        alpha = article(symbols=["EXTRA", "BENCH", "NEW"])
        beta = article(APPLE, symbols=["EXTRA", "BENCH", "NEW"])
        issuers = [
            company([alpha, beta], symbol="EXTRA"),
            company(
                [alpha, beta],
                symbol="NEW",
                start=True,
                related_to="UNIT",
                link="customer",
                transmission="fixture",
            ),
        ]
        private = company([alpha, beta], symbol="BENCH", exchange="unlisted", status="unlisted")
        private["symbol"] = None
        data = checked(alpha) + checked(beta) + checked(private)
        for item in issuers:
            data += checked(item)
        full = market()
        with TemporaryDirectory() as temp:
            b = Book(Path(temp).resolve() / "state", "fixture")
            try:
                feed = Feed(b)
                for day in ("2026-12-23", DAY):
                    raw = full[day]["UNIT"]
                    feed.put(dict(kind="daily", symbol="EXTRA", day=day, fixture=True, **raw))
                current = feed.panel(SETTINGS, clock("13:05"), TARGET)
                self.assertEqual(current, {})

                def more(symbols):
                    self.assertEqual(symbols, {"EXTRA", "NEW"})
                    return feed.panel(SETTINGS, clock("13:11"), TARGET, only=symbols)

                r = run(data, at=clock("13:11"), monitor=more, panel=current)
                self.assertEqual(current, {})
                self.assertNotIn("EXTRA", SETTINGS["peers"])
                self.assertEqual(r["universe"]["benchmarks"], ["Synthetic BENCH"])
                scope = {item["symbol"]: item for item in r["universe"]["companies"]}
                self.assertEqual(scope["NEW"]["stage"], "related")
                self.assertEqual(scope["EXTRA"]["stage"], "incomplete")
                self.assertNotIn("NEW", [row["scope"] for row in r["universe"]["tasks"]])
                last = next(row for row in r["observations"] if row["symbol"] == "EXTRA")["days"][-1]
                self.assertEqual(last["source"], "fixture")
                self.assertEqual(last["day"], DAY)
                halted = dict(
                    kind="listing",
                    symbol="EXTRA",
                    status="halted",
                    article_refs=[ref(alpha)],
                    status_ref=ref(alpha),
                    by="author",
                    available_at=clock("14:00"),
                )
                monitor = Mock(return_value={})
                after = run(data + checked(halted), monitor=monitor)
                monitor.assert_called_once_with({"NEW"})
                closed = next(x for x in after["universe"]["companies"] if x["symbol"] == "EXTRA")
                self.assertEqual(closed["stage"], "restricted")
                self.assertIsNone(closed["rank"])
            finally:
                b.close()
