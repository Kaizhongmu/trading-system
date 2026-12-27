"""An isolated 390-minute market day, with only two deliberately issued test slots."""

from contextlib import closing
from copy import deepcopy
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system.core import canonical, digest, instant
from trading_system.runtime import approved_settlement, approved_view, minute_resume
from trading_system.runtime.inputs import utc
from trading_system.slots import MINUTE
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et

if __package__:
    from .approved_slot_fixture import DAY, SETTINGS, Sample, original, stocks
else:
    from approved_slot_fixture import DAY, SETTINGS, Sample, original, stocks


class ApprovedClose(unittest.TestCase):
    def test_daily_label_checks_endpoints_even_without_an_intraday_issue(self):
        scope = dict(symbol=SETTINGS["symbol"], day=DAY)
        with TemporaryDirectory() as home:
            path = Path(home).resolve() / "fixture"
            with closing(Book(path, "fixture")) as book:
                sample = Sample(book)
                self.assertTrue(sample.activate()["issued"])
                final = original(194, sample.event)[2]
                stocks.deliver(sample.root, sample.pin, sample.e.feed, SETTINGS, final)
                task = sample.jobs["settle", "194"]
                session = sample.e.dates[DAY]
                end = instant(session["close_at"])
                called = []

                def conflict(b, when, at):
                    called.append(when)
                    if when == end:
                        reason = "MARKET_MINUTE_CONFLICT"
                        b.send(
                            "minute_veto",
                            utc(session["close_at"]),
                            dict(end=session["close_at"], at=at, reason=reason),
                        )
                        return reason

                with patch.object(minute_resume, "stream_veto", side_effect=conflict):
                    sample.e.execute(task)
                self.assertEqual(called, [instant(session["open_at"]) + MINUTE, end])
                self.assertEqual(book.verify()["labels"], 0)
            with closing(Book(path, "fixture")) as book:
                sample.reopen(book)
                review = sample.jobs["review", ""]
                sample.e.execute(review)
                result = approved_view.project(book, review.when.isoformat(), **scope)
                self.assertEqual(result["status"], "missing")
                self.assertEqual(result["uses"], 0)
                self.assertIsNone(result["label"])
                self.assertEqual(result["settlement_gaps"], ["MARKET_MINUTE_CONFLICT"])
                self.assertEqual(result["review"]["missing"]["DISPUTED_MINUTE"], 1)
                self.assertIsNone(result["review"]["panel"])
                self.assertEqual(book.verify()["labels"], 0)

    def test_original_issue_event_and_both_labels_survive_restart_and_close(self):
        scope = dict(symbol=SETTINGS["symbol"], day=DAY)
        before_close = et(DAY, "15:59:59").isoformat()
        with TemporaryDirectory() as home:
            path = Path(home).resolve() / "fixture"
            with closing(Book(path, "fixture")) as book:
                sample = Sample(book, event="current")
                daily = sample.activate()
                self.assertTrue(daily["issued"] and daily["slot_ready"])
                sample.deliver(0)
                first = sample.slot(0)
                frozen = canonical(first)
                self.assertEqual(first["forecast"]["kind"], "PREDICTION")
                self.assertEqual(instant(first["end"]), instant(et(DAY, "09:32").isoformat()))
                opening = approved_view.project(book, first["at"], slot=0, **scope)
                self.assertEqual(opening["status"], "pending")
                self.assertIsNone(opening["label"])

            with closing(Book(path, "fixture")) as book:
                sample.reopen(book)
                sample.deliver(3)
                observed = sample.slot(3)
                minute = approved_view.project(book, observed["at"], slot=0, **scope)
                self.assertEqual(minute["status"], "mature")
                self.assertEqual(minute["issue"], opening["issue"])
                label = minute["label"]
                self.assertEqual(label["forecast_id"], first["forecast"]["forecast_id"])
                self.assertEqual(instant(label["end"]), instant(et(DAY, "09:38").isoformat()))
                actual = 10000 * log(102.6 / 102)
                self.assertAlmostEqual(label["actual_bps"], actual)
                self.assertAlmostEqual(label["error_bps"], actual - first["forecast"]["r_hat_bps"])

                # Receive the remaining prices without fabricating intermediate forecasts.
                final = original(194, sample.event)[2]
                added = stocks.deliver(sample.root, sample.pin, sample.e.feed, SETTINGS, final)
                self.assertEqual(len(added), 390 - 8)
                self.assertIsNone(approved_view.project(book, before_close, **scope)["label"])
                task = sample.jobs["settle", "194"]
                sample.e.execute(task)
                at = task.when.isoformat()
                self.assertEqual(canonical(book.read("approved_forecast", DAY + "/0")), frozen)
                self.assertEqual(approved_view.project(book, at, slot=0, **scope)["label"], label)
                self.assertIsNone(approved_view.project(book, before_close, **scope)["label"])
                report = approved_view.project(book, at, **scope)
                self.assertEqual(
                    (report["status"], report["uses"], report["day_credit"]), ("mature", 2, 0)
                )
                self.assertFalse(report["production"] or report["orders"])
                card = report["daily"]["prior"]
                sources = report["daily"]["source"]
                (event,) = sources["records"]
                self.assertEqual(len(event["blind_ballot_refs"]), 3)
                self.assertTrue(event["point_digest"])
                (article,) = event["article_refs"]
                self.assertEqual(sources["articles"][article]["admission"], "evidence")
                (curve,) = report["daily"]["weekly"]["responses"]
                self.assertEqual(curve["response_id"], event["response_id"])
                self.assertEqual(card["response_refs"], [curve["response_id"]])
                result = report["label"]
                self.assertEqual(result["prior_card_id"], card["prior_card_id"])
                self.assertEqual(result["previous_close"], sources["previous_close"]["close"])
                self.assertEqual((result["open"], result["close"]), (100, 140.8))
                intraday = 10000 * log(140.8 / 100)
                self.assertAlmostEqual(result["realized"]["intraday"], intraday)
                self.assertAlmostEqual(result["errors"]["intraday"], intraday - card["mu_id_bps"])
                after = sample.jobs["review", ""]
                sample.e.execute(after)
                stamp = after.when.isoformat()
                recap = approved_view.project(book, stamp, slot=0, **scope)["review"]
                self.assertEqual((recap["metrics"]["n"], recap["planned"], recap["issued"]), (2, 192, 2))
                self.assertEqual(recap["pairs"]["market"]["n"], 2)
                self.assertIsNone(recap["pairs"]["ofi"]["delta_log_score"])
                self.assertEqual(recap["missing"], {"INCOMPLETE_DAY": 190})
                self.assertIsNone(recap["panel"])
                self.assertNotIn("review", approved_view.project(book, at, slot=0, **scope))
                old = sample.e.dates[DAY]["previous_session"]
                from trading_system.runtime.metrics import scores

                old_at = et(old, "16:01").isoformat()
                old_review = dict(
                    day=old,
                    symbol=SETTINGS["symbol"],
                    at=old_at,
                    metrics=scores([]),
                    model=daily["model_digest"],
                    day_credit=0,
                    gaps=[],
                    orders=False,
                    production=False,
                )
                book.once(
                    "previous_review", old_at, lambda: book.send("approved_review", old, old_review)
                )
                overnight = sample.jobs["prepare", "v1"]
                sample.e.execute(overnight)
                midnight = overnight.when.isoformat()
                late = approved_view.project(book, midnight, slot=0, **scope)
                (note,) = late["training"]
                self.assertEqual(note["decision"], "RETAIN", note)
                self.assertEqual(book.read("approved_review", old), old_review)
                self.assertEqual(note["model"], late["daily"]["model_digest"])
                self.assertIn("NO_COMPLETE_SESSION", note["reasons"])
                self.assertEqual((note["points"], note["train_days"], note["complete"]), (0, 0, 0))
                self.assertEqual(note["excluded"], {DAY: "INCOMPLETE_DAY"})
                self.assertNotIn("training", approved_view.project(book, stamp, slot=0, **scope))
                self.assertFalse(sample.e.execute(overnight))
                ledger = book.verify()
                self.assertEqual((ledger["imports"], ledger["inputs"]), (390, 1170))

                # A different adjustment must still fail with a matching local bar digest.
                wrong = deepcopy(daily)
                bar = wrong["sources"]["previous_close"]
                bar["adjustment_version"] = "other"
                wrong["sources"]["previous_close_digest"] = digest(canonical(bar))
                with self.assertRaisesRegex(ValueError, "SHADOW_LABEL_BASIS"):
                    approved_settlement.daily_label(sample.e.feed, wrong, sample.e.dates[DAY], at)
                self.assertEqual(book.verify(), ledger)
