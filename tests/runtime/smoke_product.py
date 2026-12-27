"""Run the local HTTP desk and scheduled controller on one anonymous, disposable book."""
from contextlib import closing, contextmanager
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase, main

import test_application
from test_company_handoff import first, day, lab, old, new, from_reviewed_index
from test_learn import evidence
from trading_system.core import instant
from trading_system.runtime import desk, service
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.evaluation import audit
from trading_system.slots import MINUTE

NEXT = "2026-12-29"
QUERY = "/api/result?symbol=UNIT&day=" + day
SLOT = QUERY + "&slot=0"


def market(engine):
    """Continue the fixture's opening ten minutes. Stop after the next day's first slot."""
    with engine.b.transaction():
        for session, begin, count in ((day, 10, 390), (NEXT, 0, 2)):
            start = instant(engine.dates[session]["open_at"])
            for j, symbol in enumerate(("UNIT", "MKT", "SECT")):
                for i in range(begin, count):
                    t = start + i * MINUTE
                    p = 110 + j + 0.27 + (0.63 - 0.1 * j) * (i - 9) / 380
                    engine.feed.put(
                        dict(
                            kind="minute",
                            fixture=True,
                            day=session,
                            symbol=symbol,
                            source="fixture",
                            start=t.isoformat(),
                            end=(t + MINUTE).isoformat(),
                            available_at=(t + MINUTE + timedelta(seconds=2)).isoformat(),
                            open=p - 0.01,
                            close=p,
                            low=p - 0.02,
                            high=p + 0.03,
                            volume=102 + i,
                            vwap=p,
                            spread_bps=1.0,
                            slippage_bps=0.5,
                        )
                    )
        close = et(day, "16:00:10").isoformat()
        bars = engine.feed.minutes(new, close, day, et(day, "16:00").isoformat())
        for symbol, rows in bars.items():
            engine.feed.put(
                dict(
                    kind="daily",
                    fixture=True,
                    day=day,
                    symbol=symbol,
                    source="fixture",
                    adjustment="adjusted",
                    adjustment_version="fixture",
                    available_at=close,
                    open=rows[0]["open"],
                    close=rows[-1]["close"],
                    volume=sum(r["volume"] for r in rows),
                    low=min(r["low"] for r in rows),
                    high=max(r["high"] for r in rows),
                )
            )


class ProductChain(TestCase):
    request = test_application.Integration.request

    @contextmanager
    def server(self, root):
        self.notify = Event()
        self.web = desk.server(
            root,
            0,
            mode="fixture",
            archive=None,
            clock=lambda: self.now,
            stopped=Event(),
            notify=self.notify,
            runtime={},
        )
        Thread(target=self.web.serve_forever, daemon=True).start()
        try:
            yield
        finally:
            self.web.shutdown()
            self.web.server_close()

    def select(self, when, settings, *, first=False):
        self.now = et(lab.DAY, when)
        headers = {
            "X-Desk-Token": self.request("/api/status")["token"],
            "X-Selection-Revision": "empty" if first else self.request("/api/desk")["selection_revision"],
            "Content-Type": "application/json",
        }
        self.notify.clear()
        saved = self.request("/api/selection", settings, headers)
        self.assertTrue(self.notify.is_set())
        self.assertEqual(saved["effective"], "next_preparation")
        self.assertEqual(self.request("/api/desk")["selection"], settings)

    def check_research(self, engine, book):
        self.now = et(lab.DAY, "14:02")
        before = self.request("/api/desk")["research"]
        self.assertEqual((before["rank"], before["score"]), (6, 3.15))
        firm = next(c for c in before["companies"] if c["symbol"] == "UNIT")
        self.select("17:00", new)
        settings = book.latest("selection", self.now.isoformat())
        self.assertEqual(len(list(book.rows("selection", self.now.isoformat()))), 2)
        self.now = et(lab.DAY, "17:01")
        service.preview(engine, settings, self.now.isoformat())
        changed = self.request("/api/desk")["research"]
        self.assertEqual((changed["rank"], changed["score"]), (1, 5))
        self.assertEqual(changed["companies"][0]["score_version"], firm["score_version"])
        market(engine)
        self.now = et(day, "09:32:08")
        engine.run(through=self.now.isoformat())
        page = self.request("/api/desk?view=current")
        research, card = page["research"], page["card"]
        (trend,), (event,) = research["trends"], research["events"]
        self.assertEqual(trend["publisher_count"], 2)
        self.assertIn(event["source_ref"], trend["article_refs"])
        self.assertEqual(research["companies"][0]["score_version"], firm["score_version"])
        self.assertEqual(research["companies"][0]["scores"], firm["scores"])
        snapshots = {
            cp["revision"]: (key, cp) for key, cp, _ in book.rows("checkpoint", self.now.isoformat())
        }
        initial = snapshots["initialization"][1]
        (delta,) = book.read("research", initial["research"])["event_delta"]
        self.assertTrue(delta["admitted"])
        self.assertEqual(delta["version"], event["version"])
        key, cp = snapshots["v1"]
        self.assertEqual(cp, book.read("daily", day)["checkpoint"])
        review = book.read("agent3_review", key)
        self.assertTrue(review["review"]["allow_prior"])
        self.assertEqual(review["research"], cp["research"])
        fit = book.read("fit_review", snapshots["friday"][0])
        self.assertEqual(fit["baseline"], cp["baseline"])
        self.assertEqual(book.read("baseline", cp["baseline"])["version"], card["baseline_version"])
        self.assertEqual(card["research_version"], research["version"])
        self.assertEqual(book.read("prior", cp["card"])["version"], card["version"])
        (entry,) = research["event_status"]["rows"]
        receipt = entry["receipt"]
        self.assertEqual(receipt["effect"], card["events"]["impacts"][0])
        self.assertEqual(receipt["card"], card["version"])
        self.assertEqual(receipt["effect"]["event_id"], event["event_id"])
        self.assertEqual(receipt["effect"]["mode"], "NO_COLD_AMPLITUDE")
        return event, receipt, page

    def check_forecast(self, engine, book, receipt, page):
        slot = book.read("slot", day + "/0")
        prediction = slot["prediction"]
        self.assertEqual(prediction, page["live"]["prediction"])
        self.assertEqual(prediction["card_version"], page["card"]["version"])
        self.assertEqual(prediction["status"], "RESEARCH_DRIFT")
        self.assertEqual((prediction["ofi_mode"], prediction["direction"]), ("MISSING", "NONE"))
        self.assertFalse(prediction["production"] or prediction["orders"] or page["shadow_days"])
        pending = self.request(SLOT)
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["points"][0]["actual_bps"])
        self.assertEqual(pending["features_digest"], slot["features"]["digest"])
        self.assertEqual(pending["basis"]["tracked_events"][0]["version"], receipt["input"])
        self.assertCountEqual([row["symbol"] for row in pending["input_bars"]], ["UNIT", "MKT", "SECT"])
        self.assertEqual(pending["prediction_ref"], prediction["digest"])
        for bar in pending["input_bars"]:
            self.assertLessEqual(instant(bar["end"]), instant(bar["available_at"]))
            self.assertLessEqual(instant(bar["available_at"]), instant(prediction["input_cutoff"]))
        self.assertEqual(instant(prediction["horizon_end"]), instant(slot["end"]) + 6 * MINUTE)
        self.assertFalse(list(book.rows("slot", self.now.isoformat(), labeled=True)))
        self.now = et(day, "09:38:08")
        engine.run(through=self.now.isoformat())
        settled = self.request(SLOT)
        self.assertEqual(settled["status"], "mature")
        self.assertEqual(settled["label_at"], self.now.isoformat())
        self.assertEqual(settled["prediction_ref"], prediction["digest"])
        self.assertEqual(settled["event_results"][0]["reason"], "BEFORE_CLOSE")
        actual = 10000 * log(110.21 / 110.03)
        point = settled["points"][0]
        self.assertAlmostEqual(point["actual_bps"], actual)
        self.assertAlmostEqual(point["model"]["error_bps"], actual - prediction["mean_bps"])
        return prediction, point

    def check_cycle(self, engine, book, event, prediction):
        self.now = et(day, "16:01")
        engine.run(through=self.now.isoformat())
        result = self.request(QUERY)
        self.assertEqual(result["status"], "mature")
        (label,) = result["event_results"]
        self.assertEqual((label["event_id"], label["status"]), (event["event_id"], "mature"))
        review = book.read("review", day)
        counts = review["counts"]
        self.assertEqual(audit(book, review)["pairs"]["six_minutes"], 192)
        self.assertEqual(review["six_minutes"]["paired"]["ofi"]["n"], 0)
        self.assertEqual(review["live_shadow_days"], 0)
        self.assertEqual([counts[k] for k in ("planned", "issued", "labeled")], [192] * 3)
        self.assertIsNone(result["training"])
        engine.feed.put(
            dict(
                kind="learning",
                fixture=True,
                record=evidence(),
                available_at=et(day, "16:05").isoformat(),
            )
        )
        self.now = et(NEXT, "09:32:08")
        engine.run(through=self.now.isoformat())
        final = self.request(SLOT)
        train, activation = final["training"], final["next_activation"]
        self.assertEqual(train["samples"], 192)
        self.assertTrue(train["label_known"])
        self.assertFalse(train["active"] or train["shadow"])
        (proposal,) = book.latest("learning", self.now.isoformat())["cards"]
        self.assertEqual(
            train["decisions"],
            [
                dict(
                    candidate_id=proposal["candidate_id"],
                    status="PENDING",
                    reasons=["S31_S34_WARMUP"],
                )
            ],
        )
        next_slot = book.read("slot", NEXT + "/0")
        self.assertEqual(train["model_version"], activation["model_version"])
        self.assertEqual(activation["errors_used"], 1)
        self.assertEqual(activation["first_consumed"], next_slot["end"])
        self.assertEqual(activation["card_version"], next_slot["prediction"]["card_version"])
        self.assertEqual(train["model_ref"], book.read("daily", NEXT)["checkpoint"]["model"])
        self.assertEqual(next_slot["prediction"]["model_version"], prediction["model_version"])
        return final, next_slot

    def test_product(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.now = et(lab.DAY, "13:00")
        with self.server(root):
            self.select("13:00", old, first=True)
            # The helper replays the same selection and supplies synthetic reviewed packets.
            with closing(from_reviewed_index(root, alerts=True).b) as book:
                engine = Engine(book, first, NEXT)
                event, receipt, page = self.check_research(engine, book)
                prediction, point = self.check_forecast(engine, book, receipt, page)
                final, next_slot = self.check_cycle(engine, book, event, prediction)
                summary = book.verify()
                head = "SELECT version FROM seals ORDER BY seq DESC LIMIT 1"
                seal = book.conn.execute(head).fetchone()
        with self.server(root), closing(Book(root / "fixture", "fixture")) as restarted:
            resume = Engine(restarted, first, NEXT)
            resume.run(through=self.now.isoformat())
            self.assertEqual(restarted.verify(), summary)
            self.assertEqual(restarted.conn.execute(head).fetchone(), seal)
            self.assertEqual(self.request(SLOT), final)
            self.assertEqual(self.request("/api/desk")["live"]["prediction"], next_slot["prediction"])
            self.now = et(NEXT, "09:34:08")
            resume.run(through=self.now.isoformat())
            stop = self.request("/api/desk")["live"]["prediction"]
            self.assertEqual(stop, restarted.read("slot", NEXT + "/1")["prediction"])
            self.assertEqual(stop["status"], "NO_PREDICTION")
            self.assertIsNone(stop["mean_bps"])
            self.assertIn("SYMBOL_MISSING_OR_DUPLICATE_MINUTE", stop["gaps"])
            restarted.verify()
        print(
            f"fixture {prediction['issued_at']} event={event['event_id'][:12]} "
            f"prior={receipt['card'][:12]} prediction={prediction['digest'][:12]} "
            f"mean_bps={prediction['mean_bps']} actual_bps={point['actual_bps']} "
            f"error_bps={point['model']['error_bps']}"
        )
        active = final["next_activation"]
        print(
            f"{final['training']['decisions']} next={active['first_consumed']} "
            f"model={active['model_version'][:12]} next_prior={active['card_version'][:12]} "
            f"stop={stop['gaps']} before_restart={summary}"
        )


if __name__ == "__main__":
    main()
