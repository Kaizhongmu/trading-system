"""Point-in-time replay reader, not a performance dataset."""
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import horizon_study as study
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import Feed, utc
from trading_system.runtime.outcomes import settle_minutes
from trading_system.slots import HORIZON

from test_horizon_model import sample_slot
from test_signal import calendar, minutes

DAYS = ("2026-11-24", "2026-11-25", "2026-11-27")
H = (6, 17, 30, 60)
TARGET = DAYS[-1]


def create(folder):
    sessions = {r["session_date"]: r for r in calendar()}
    with closing(Book(folder, "fixture")) as book:
        feed = Feed(book)
        for day in DAYS:
            tape = minutes(sessions[day], 132)
            with book.transaction():
                for bars in tape.values():
                    for bar in bars:
                        feed.put(dict(bar, kind="minute", fixture=True, day=day))
            for n in range(32, 64, 2):
                raw, daily = sample_slot(day, size=n)
                if n == 32:
                    book.once(day, daily["at"], lambda: book.send("daily", day, daily))
                key = day + "/" + str(raw["slot"])

                def issue():
                    book.send("slot", key, raw)
                    end = instant(raw["end"])
                    book.conn.execute(
                        "INSERT INTO pending VALUES (?,?,?,?,?,?)",
                        (
                            key,
                            day,
                            raw["symbol"],
                            raw["end"],
                            raw["features"]["close"],
                            utc((end + HORIZON).isoformat()),
                        ),
                    )

                book.once(key, raw["at"], issue)
            at = (instant(sessions[day]["close_at"]) + timedelta(minutes=1)).isoformat()
            book.once("review/" + day, at, lambda: settle_minutes(book, feed, at, day=day))
    return dict(
        first=DAYS[0], last=TARGET, as_of=et(TARGET, "23:40").isoformat(), settings=daily["settings"]
    )


def score(folder, plan, **args):
    with closing(Book(folder, "fixture", readonly=True)) as book:
        return study.evaluate(book, plan, first=TARGET, last=TARGET, horizons=H, **args)


class HorizonStudy(TestCase):
    def test_paired_freeze_then_labels_with_half_day_and_missing_inputs(self):
        with TemporaryDirectory() as d:
            folder = Path(d) / "run"
            plan = create(folder)
            baseline = score(folder, plan)
            self.assertFalse(baseline["promoted"])
            self.assertEqual(baseline["live_shadow_days"], 0)
            self.assertEqual(baseline["fits"][TARGET]["6"]["dates"], list(DAYS[:2]))
            self.assertEqual(baseline["fits"][TARGET]["6"]["n"], 32)
            scores = baseline["scores"]
            self.assertEqual(scores["common"]["planned"], 75)
            self.assertEqual(scores["horizons"]["6"]["planned"], 102)
            self.assertEqual(scores["common"]["issued"], 16)
            self.assertEqual(scores["common"]["probability_n"], 16)
            self.assertEqual(scores["paired"]["original"]["probability_n"], 16)
            self.assertEqual(scores["paired"]["w6"]["probability_n"], 14)
            self.assertEqual(baseline["factors"]["residual"]["6"]["probability_n"], 16)
            self.assertEqual(baseline["factors"]["ofi"]["6"]["probability_n"], 0)
            self.assertIsNone(baseline["factors"]["ofi"]["6"]["gain"])
            self.assertEqual(baseline["factors"]["ofi"]["6"]["input_missing"], 16)
            self.assertEqual(baseline["factors"]["ofi"]["6"]["core_issued"], 16)
            with closing(Book(folder, "fixture")) as b:
                feed = Feed(b)
                bar = feed.price("TEST", TARGET, plan["as_of"], end=et(TARGET, "10:54").isoformat())
                # A correction after the review may not change the original target.
                feed.put(dict(bar, available_at=et(TARGET, "14:00").isoformat(), close=123, high=124))
            self.assertEqual(score(folder, plan), baseline)
            with closing(Book(folder, "fixture")) as b:
                feed = Feed(b)
                feed.put(dict(bar, available_at=et(TARGET, "12:30").isoformat(), halted=True))
            revised = score(folder, plan)
            self.assertEqual(revised["predictions_ref"], baseline["predictions_ref"])
            self.assertEqual(revised["fits"], baseline["fits"])
            self.assertGreater(revised["scores"]["common"]["halted"], 0)
            self.assertLess(revised["scores"]["common"]["probability_n"], 16)
            self.assertEqual(revised["scores"]["horizons"]["6"], scores["horizons"]["6"])

    def test_missing_group_retains_the_true_denominator_and_single_group_has_a_control(self):
        with TemporaryDirectory() as d:
            folder = Path(d) / "run"
            plan = create(folder)
            missing = score(folder, plan, groups=["residual", "ofi"], probe=["ofi"])
            base = missing["fits"][TARGET]["6"]
            self.assertEqual((base["available_n"], base["n"]), (32, 0))
            self.assertEqual((base["reason"], base["missing_counts"]), ("MISSING_GROUPS", {"ofi": 32}))
            self.assertEqual(missing["gaps"]["6"]["MISSING_GROUPS"], 16)
            self.assertEqual(missing["factors"]["ofi"]["6"]["probability_n"], 0)
            single = score(folder, plan, groups=["residual"])
            self.assertEqual(single["factors"]["residual"]["6"]["probability_n"], 16)
            self.assertEqual(single["fits"][TARGET]["6"]["controls"]["residual"]["n"], 32)

    def test_no_live_or_unsealed_access_and_no_implicitly_chosen_windows(self):
        with TemporaryDirectory() as d:
            folder = Path(d) / "run"
            for mode in ("local", "fixture"):
                with closing(Book(folder / mode, mode)) as b:
                    with self.assertRaisesRegex(ValueError, "HORIZON_READ_ONLY"):
                        study.evaluate(b, {}, first=TARGET, last=TARGET, horizons=H)
                with closing(Book(folder / mode, mode, readonly=True)) as b:
                    for h in ((30, 60), (6, 6), (6, 0), (6, True)):
                        with self.assertRaisesRegex(ValueError, "HORIZON_READ_ONLY|HORIZON_SET"):
                            study.evaluate(b, {}, first=TARGET, last=TARGET, horizons=h)
            with patch.object(study, "read_report", side_effect=ValueError("REPORT_CHANGED")):
                with self.assertRaisesRegex(ValueError, "REPORT_CHANGED"):
                    study.study(folder, "absent", first=TARGET, last=TARGET, horizons=H)
