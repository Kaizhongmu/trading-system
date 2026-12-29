"""Synthetic cross-day acceptance. All generated rows require a fixture-only journal."""
from datetime import timedelta
from http.client import HTTPConnection
from math import exp, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest

from trading_system.core import canonical, decode, instant
from trading_system.runtime import desk
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et, fortnight
from trading_system.runtime.engine import Engine
from trading_system.runtime.inputs import names
from trading_system.runtime.metrics import report
from trading_system.runtime.evaluation import audit
from trading_system.slots import MINUTE

FIRST, LAST = "2026-11-27", "2026-11-30"
SETTINGS = selection("AAA", "BBB", "CCC", ["DDD", "EEE"], category="测试数据")


def fill(engine, n=210):
    feed = engine.feed
    sessions = [s for s in engine.calendar if s["open_at"] and s["session_date"] <= LAST][-72:]
    with engine.b.transaction():
        for i, s in enumerate(sessions):
            for j, symbol in enumerate(names(SETTINGS)):
                begin = 70 + 2 * j + sin(i * (0.5 + j))
                end = begin * exp(0.003 * sin((i + 1) * (1 + j)))
                feed.put(
                    dict(
                        fixture=True,
                        kind="daily",
                        day=s["session_date"],
                        symbol=symbol,
                        open=begin,
                        close=end,
                        high=max(begin, end) + 0.1,
                        low=min(begin, end) - 0.1,
                        volume=1000 + i,
                        source="fixture",
                        available_at=s["close_at"],
                        adjustment="adjusted",
                        adjustment_version="fixture-1",
                    )
                )
        for day in (FIRST, LAST):
            start = instant(engine.dates[day]["open_at"])
            for i in range(n if day == FIRST else 8):
                t = start + i * MINUTE
                for j, symbol in enumerate(names(SETTINGS)[:3]):
                    p = 75 + j + sin(i * 0.12 + j) * 0.1
                    feed.put(
                        dict(
                            fixture=True,
                            kind="minute",
                            day=day,
                            symbol=symbol,
                            start=t.isoformat(),
                            end=(t + MINUTE).isoformat(),
                            source="fixture",
                            available_at=(t + MINUTE + timedelta(seconds=2)).isoformat(),
                            open=p - 0.003,
                            close=p,
                            low=p - 0.005,
                            high=p + 0.007,
                            volume=101 + i,
                            vwap=p,
                            spread_bps=1.0,
                            slippage_bps=0.5,
                        )
                    )


class Refresh(unittest.TestCase):
    def test_cancelled_detail_request_does_not_trigger_another_reply(self):
        from unittest.mock import Mock

        handler = desk.handler(None, None, "fixture", None, None, None, None, {})
        for failure in ("headers", "body"):
            with self.subTest(failure=failure):
                channel = Mock(close_connection=False)
                if failure == "headers":
                    channel.end_headers.side_effect = BrokenPipeError()
                else:
                    channel.wfile.write.side_effect = ConnectionResetError()
                handler.reply(channel, 200, {"ok": True})
                self.assertTrue(channel.close_connection)
                channel.send_response_only.assert_called_once_with(200)
                self.assertEqual(channel.wfile.write.call_count, int(failure == "body"))
        io = Mock()
        io.wfile.write.side_effect = OSError("other failure")
        with self.assertRaises(OSError):
            handler.reply(io, 200, {"ok": True})


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "fixture"
        self.b = Book(self.path, "fixture")
        self.addCleanup(lambda: self.b.close())
        self.engine = Engine(self.b, FIRST, LAST)
        self.now = et(FIRST, "00:00")
        self.web = desk.server(
            self.home,
            0,
            mode="fixture",
            archive=None,
            clock=lambda: self.now,
            stopped=Event(),
            notify=Event(),
            runtime={},
        )
        Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)

    def test_refresh_finishing_after_read_does_not_acknowledge_that_snapshot(self):
        from unittest.mock import patch

        self.select()
        actual = desk.display

        def concurrent(*args, **kwargs):
            result = actual(*args, **kwargs)
            kwargs["runtime"].update(status="ready", refreshed_at=self.now.isoformat())
            return result

        with patch.object(desk, "display", side_effect=concurrent):
            self.assertNotIn("refreshed_at", self.request("/api/desk")["service"])
        self.assertEqual(self.request("/api/desk")["service"]["refreshed_at"], self.now.isoformat())

    def request(self, path, body=None, headers=None, status=200):
        conn = HTTPConnection("127.0.0.1", self.web.server_port, timeout=15)
        conn.request(
            "POST" if body is not None else "GET",
            path,
            canonical(body) if body is not None else None,
            headers or {},
        )
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        self.assertEqual(r.status, status, raw[:250])
        return decode(raw)

    def select(self):
        token = self.request("/api/status")["token"]
        self.request(
            "/api/selection", SETTINGS, {"X-Desk-Token": token, "Content-Type": "application/json"}
        )
        self.assertEqual(self.request("/api/desk")["selection"], SETTINGS)

    def test_current_entry_returns_the_same_point_without_loading_unrequested_replay(self):
        from unittest.mock import patch

        self.select()
        fill(self.engine)
        self.now = et(FIRST, "09:32:08")
        self.engine.run(through=self.now.isoformat())
        with patch.object(desk, "read_report", side_effect=ValueError("REPORT_UNVERIFIED")) as report:
            home = self.request("/api/desk?view=current")
            self.assertFalse(report.called)
            self.assertIsNone(home["report"])
            self.assertEqual(home["view"], "current")
            self.assertEqual(home["live"]["prediction"], self.b.read("slot", FIRST + "/0")["prediction"])
            self.assertEqual(home["live"]["prediction"]["card_version"], home["card"]["version"])
            for view in (
                "",
                "unknown",
                "current&view=current",
                "current&slot=0",
                "current&day=" + FIRST,
                "current&study=wrong",
                "current&run=old",
            ):
                self.request("/api/desk?view=" + view, status=400)
            self.assertFalse(report.called)
            normal = self.request("/api/desk?")
            self.assertTrue(report.called)
            self.assertEqual(normal["report_error"], "REPORT_UNVERIFIED")
            self.assertEqual(normal["live"], home["live"])

    def test_live_panel_has_the_same_issue_and_never_changes_another_cursor(self):
        path = "/api/desk?view=current"
        headers = {"X-Desk-Panel": "live"}
        self.assertNotIn("panel", self.request(path, headers=headers))
        self.select()
        fill(self.engine, n=4)
        self.now = et(FIRST, "09:34:08")
        self.engine.run(through=self.now.isoformat())
        before = self.b.verify()
        full = self.request(path)
        live = self.request(path, headers=headers)
        self.assertEqual(live.pop("panel"), "live")
        self.assertIsNotNone(live["live"]["prediction"]["mean_bps"])
        for field in ("briefs", "notes", "web_index"):
            full.pop(field)
        for field in ("news", "quality", "comparisons", "observation_inputs"):
            full["research"].pop(field, None)
        full["owner_flow"].pop("news", None)
        self.assertEqual(live, full)
        self.assertNotIn("panel", self.request(path, headers={"X-Desk-Panel": "other"}))
        historic = "/api/desk?day=" + FIRST + "&slot=0"
        self.assertEqual(self.request(historic, headers=headers), self.request(historic))
        self.assertEqual(self.b.verify(), before)
        other = dict(SETTINGS, symbol="ZZZ")
        revision = self.b.select_if_current(self.now.isoformat(), other, live["selection_revision"])
        changed = self.request(path, headers=headers)
        self.assertEqual(changed["selection_revision"], revision)
        self.assertEqual(changed["chart"]["symbol"], other["symbol"])
        self.assertEqual(changed["active_settings"], SETTINGS)
        self.assertEqual(changed["live"]["symbol"], SETTINGS["symbol"])
        self.assertNotIn("news", changed["research"])

    def test_closed_bar_to_page_label_training_and_restart(self):
        self.select()
        fill(self.engine)
        self.now = et(FIRST, "09:32:08")
        self.engine.run(through=self.now.isoformat())
        data = self.request("/api/desk")
        slot = self.b.read("slot", FIRST + "/0")
        self.assertTrue(data["activated"], data["card"]["gaps"])
        self.assertEqual(data["live"]["prediction"], slot["prediction"])
        self.assertEqual(slot["prediction"]["card_version"], data["card"]["version"])
        self.assertEqual(slot["features"]["quality"]["feeds"]["symbol"]["bars"], 2)
        self.assertEqual(slot["prediction"]["status"], "RESEARCH_DRIFT")
        query = "/api/result?symbol=AAA&day=" + FIRST
        first_slot = query + "&slot=0"
        self.assertEqual(data["local_history"][0]["slots"], [[0, slot["end"], True, False]])
        self.request(first_slot + "&run=", status=400)
        self.request(first_slot + "&run=%20", status=400)
        self.request("/api/desk?run=", status=400)
        pending = self.request(first_slot)
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["points"][0]["actual_bps"])
        self.assertEqual(pending["card_version"], data["card"]["version"])
        self.assertIsNone(pending["training"])
        self.assertIsNone(pending["next_activation"])
        trial = pending["residual_comparison"]
        self.assertEqual(trial["version"], "SV133-R1")
        self.assertEqual(trial["forecast"]["mean_bps"], slot["residual_comparison"]["mean_bps"])
        self.assertEqual(trial["card_version"], pending["card_version"])
        self.assertIsNone(trial["forecast"]["error_bps"])
        close_trial = self.request(query)["residual_comparison"]
        self.assertEqual(close_trial["version"], "day-residual/1")
        self.assertIsNone(close_trial["forecast"]["error_bps"])
        self.request(query.replace("AAA", "DDD"), status=400)
        self.request(first_slot + "&slot=1", status=400)
        self.request("/api/history-point", status=404)
        self.request("/api/prior-studies", status=404)
        self.assertEqual(self.b.conn.execute("SELECT count(*) FROM labels").fetchone()[0], 0)
        self.now = et(FIRST, "09:38:08")
        self.engine.run(through=self.now.isoformat())
        self.assertEqual(next(self.b.rows("slot", self.now.isoformat(), labeled=True))[0], FIRST + "/0")
        settled = self.request(first_slot)
        self.assertEqual(settled["status"], "mature")
        index = self.request("/api/desk")["local_history"][0]
        self.assertEqual(index["symbol"], "AAA")
        self.assertEqual(index["slots"][-1], [0, slot["end"], True, True])
        self.assertNotIn("local_history", self.request("/api/desk?day=" + FIRST + "&slot=0"))
        self.assertEqual(pending["prediction_ref"], settled["prediction_ref"])
        self.assertEqual(settled["features_digest"], slot["features"]["digest"])
        self.assertEqual(len(settled["input_bars"]), 3)
        from math import log

        value = 10000 * log(settled["prices"]["last"]["close"] / settled["prices"]["base"])
        point = settled["points"][0]
        self.assertAlmostEqual(point["actual_bps"], value, places=8)
        candidate = settled["residual_comparison"]["forecast"]
        self.assertEqual(candidate["mean_bps"], trial["forecast"]["mean_bps"])
        self.assertAlmostEqual(candidate["error_bps"], value - candidate["mean_bps"], places=8)
        self.assertAlmostEqual(
            point["model"]["error_bps"], value - slot["prediction"]["mean_bps"], places=8
        )
        self.assertEqual(self.request(query)["status"], "pending")
        self.now = et(LAST, "09:32:08")
        self.engine.run(through=self.now.isoformat())
        result = report(self.b, FIRST, LAST, self.now.isoformat())
        self.assertEqual(result["counts"]["labeled"], 102)
        previous = next(x for x in self.request("/api/desk")["local_history"] if x["day"] == FIRST)
        self.assertTrue(previous["labeled"])
        self.assertEqual(sum(int(x[3]) for x in previous["slots"]), 102)
        self.assertEqual(result["counts"]["settled"], 1)
        self.assertEqual(result["counts"]["observed_days"], 1)
        self.assertEqual(result["counts"]["paired_days"], 0)
        self.assertEqual(result["live_shadow_days"], 0)
        for goal in ("intraday", "overnight", "close"):
            self.assertEqual(result[goal]["paired"]["yesterday"]["n"], 1)
        self.assertEqual(result["six_minutes"]["paired"]["frozen"]["n"], 102)
        self.assertEqual(result["six_minutes"]["paired"]["ofi"]["n"], 0)
        verified = audit(self.b, result)
        self.assertEqual(verified["pairs"]["six_minutes"], 102)
        self.assertEqual(verified["pairs"]["intraday"], 1)
        altered = decode(canonical(result))
        altered["six_minutes"]["model"]["log_score"] += 0.01
        with self.assertRaisesRegex(ValueError, "AUDIT_LOG_SCORE"):
            audit(self.b, altered)
        slot2 = self.b.read("slot", LAST + "/0")
        trained = self.b.latest("training", self.now.isoformat())
        self.assertEqual(trained["samples"], 102)
        day_view = self.request(query)
        self.assertEqual(day_view["status"], "mature")
        self.assertEqual(day_view["downstream"]["count"], 102)
        measured = day_view["residual_comparison"]
        self.assertEqual(measured["price"], close_trial["price"])
        close = next(p for p in day_view["points"] if p["target"] == "close")
        self.assertAlmostEqual(
            measured["forecast"]["error_bps"], close["actual_bps"] - measured["forecast"]["mean_bps"]
        )
        self.assertEqual(day_view["next_activation"]["card_version"], slot2["prediction"]["card_version"])
        self.assertEqual(
            day_view["next_activation"]["model_version"], slot2["prediction"]["model_version"]
        )
        self.assertEqual(day_view["next_activation"]["first_consumed"], slot2["end"])
        self.assertEqual(day_view["training"]["samples"], 102)
        self.assertTrue(self.request(first_slot)["training"]["label_known"])
        self.assertIn("R02_WARMUP", trained["gaps"])
        self.assertEqual(slot2["prediction"]["model_version"], trained["model_version"])
        self.assertEqual(self.b.read("daily", LAST)["checkpoint"]["matured_errors"], 1)
        before = self.b.verify()
        self.b.close()
        self.b = Book(self.path, "fixture")
        self.engine = Engine(self.b, FIRST, LAST)
        self.engine.run(through=self.now.isoformat())
        self.assertEqual(self.b.verify(), before)
        self.assertEqual(self.request("/api/desk")["live"]["prediction"], slot2["prediction"])
        self.assertEqual(self.request(query)["residual_comparison"], measured)
        self.assertEqual(self.request(first_slot)["residual_comparison"]["forecast"], candidate)
        with self.assertRaisesRegex(ValueError, "WRONG_ENVIRONMENT"):
            Book(self.path, "replay")

    def test_boundaries(self):
        self.select()
        self.request("/api/selection", SETTINGS, {}, 400)
        self.request("/api/status", headers={"Host": "example.invalid"}, status=400)
        with self.assertRaises(ValueError):
            selection("AAA", "BBB", "CCC", minutes=True)
        with self.assertRaises(ValueError):
            self.engine.feed.put({"kind": "news"})
        with self.assertRaises(ValueError):
            self.b.once(
                "fault",
                self.now.isoformat(),
                lambda: (self.b.send("first", "x", {}), self.b.label("absent", "x", {})),
            )
        self.assertFalse(self.b.has("fault"))
        self.assertIsNone(self.b.read("first", "x"))
        self.assertEqual(fortnight("2026-12-25T10:00:00-05:00"), ("2026-12-11", "2026-12-24"))
        self.assertEqual(fortnight("2026-12-24T12:59:59-05:00")[-1], "2026-12-23")

    def test_unobserved_and_late_bars_stop(self):
        self.select()
        fill(self.engine, n=2)
        self.now = et(FIRST, "09:34:08")
        self.engine.run(through=self.now.isoformat())
        stopped = self.request("/api/desk")["live"]["prediction"]
        self.assertEqual(stopped["status"], "NO_PREDICTION")
        self.assertIsNone(stopped["mean_bps"])
        self.assertEqual(
            len(
                self.engine.feed.minutes(
                    SETTINGS, et(FIRST, "09:31:59").isoformat(), FIRST, et(FIRST, "09:31").isoformat()
                )["AAA"]
            ),
            1,
        )
