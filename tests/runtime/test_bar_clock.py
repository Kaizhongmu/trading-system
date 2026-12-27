"""Simulated receipt time belongs only to a tagged, sealed K-line replay."""
from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import ET, canonical, decode, digest, instant
from trading_system.runtime import bar_replay, desk, evaluation, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.inputs import Feed, names
import test_application as app


class ArchivedClock(TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.day = app.FIRST
        self.now = et("2026-12-02", "09:00").isoformat()
        self.received = et("2026-12-01", "11:00").isoformat()
        self.kw = dict(settings=app.SETTINGS, start=self.day, end=self.day, as_of=self.now)

    def catalog(self):
        with closing(Book(self.home / "fixture", "fixture")) as source:
            app.fill(Engine(source, app.FIRST, app.LAST), n=12)
            rows = [
                decode(x[0])
                for x in source.conn.execute("SELECT data FROM inputs WHERE kind IN ('daily','minute')")
            ]

        def fields(x):
            return {k: x[k] for k in ("open", "high", "low", "close", "volume")}

        symbols = names(app.SETTINGS)
        daily = {s: digest(("day/" + s).encode()) for s in symbols}
        minute = {s: digest(("min/" + s).encode()) for s in symbols[:3]}
        group = dict(settings=app.SETTINGS, daily=daily, minute=minute)
        directory = self.home / "历史行情"
        directory.mkdir(mode=0o700)
        workspace.save(
            directory / "groups.json", canonical(dict(version=bar_replay.VERSION, groups=[group]))
        )

        def days(s, *args, **kwargs):
            bars = [
                dict(fields(x), date=x["day"]) for x in rows if x["kind"] == "daily" and x["symbol"] == s
            ]
            return dict(
                status="ok",
                receipt_id=daily[s],
                source="archive",
                adjustment="raw",
                available_at=self.received,
                sha256=daily[s],
                bars=bars,
            )

        def samples(folder, s, receipt):
            self.assertEqual(receipt, minute[s])
            bars = {
                instant(x["start"]).astimezone(ET): fields(x)
                for x in rows
                if x["kind"] == "minute" and x["symbol"] == s
            }
            meta = dict(
                source="archive",
                stored_at=self.received,
                received_at=self.received,
                permission="private_evaluation",
                kind="stock" if s == symbols[0] else "etf",
                adjustment="split_adjusted",
                sha256=receipt,
            )
            return {"1min": bars, "meta": meta}

        self.enterContext(patch.object(bar_replay.market_feed, "load_latest", side_effect=days))
        self.enterContext(patch.object(bar_replay.split_sample, "read_sample", side_effect=samples))
        self.addCleanup(bar_replay._bounds.cache_clear)
        return bar_replay.available(self.home)[0]["ref"]

    def test_bar_command_selects_the_stock_and_inclusive_fortnight(self):
        from trading_system.runtime import __main__ as cli

        ref = self.catalog()
        symbol = app.SETTINGS["symbol"]
        args = [
            "trade",
            "replay",
            "--root",
            str(self.home),
            "--last",
            "2026-12-01",
            "--bar-study",
            symbol,
        ]
        with patch("sys.argv", args), patch.object(cli, "stamp", return_value=self.now), patch.object(
            cli, "replay", side_effect=StopIteration
        ) as target:
            with self.assertRaises(StopIteration):
                cli.main()
        self.assertEqual(target.call_args.args[0], self.home)
        self.assertRegex(target.call_args.args[1], f"^study-20261201-{symbol}-[0-9a-f]{{16}}$")
        kw = target.call_args.kwargs
        self.assertEqual(
            (kw["start"], kw["end"], kw["bar_study"], kw["publish"]),
            ("2026-11-18", "2026-12-01", ref, False),
        )
        self.assertEqual(kw["settings"]["symbol"], symbol)

    def test_early_close_and_receipt_are_both_required(self):
        day = "2026-11-27"
        row = bar_replay._record(
            "daily",
            "AAA",
            day,
            et(day, "13:00"),
            "archive",
            "a" * 64,
            self.received,
            dict(open=71, high=72, low=70, close=71, volume=1),
            "d" * 64,
        )
        row.update(adjustment="raw", date=day)
        origins = {
            ("daily", "AAA"): dict(
                source="archive", receipt="a" * 64, adjustment="raw", received=self.received
            )
        }
        bar_replay.check_origin(row, origins, self.now)
        for wrong in [
            dict(available_at=et(day, "12:59:59").isoformat()),
            dict(available_at=et(day, "16:00:01").isoformat()),
            dict(date="2026-11-28"),
            dict(archive_received_at=self.now),
            dict(receipt="b" * 64),
        ]:
            with self.assertRaisesRegex(ValueError, "BAR_RECEIPT_CLOCK"):
                bar_replay.check_origin(dict(row, **wrong), origins, self.now)
        with self.assertRaisesRegex(ValueError, "BAR_RECEIPT_CLOCK"):
            bar_replay.check_origin(row, origins, et(day, "18:00").isoformat())

    def test_only_the_tagged_route_can_simulate_earlier_visibility(self):
        ref = self.catalog()
        result = workspace.replay(self.home, "catalog", bar_study=ref, publish=False, **self.kw)
        self.assertEqual((result["counts"]["issued"], result["counts"]["labeled"]), (6, 3))
        self.assertEqual(workspace.replay(self.home, "catalog", resume=True), result)
        folder = self.home / "replays" / "catalog"
        with closing(Book(folder, "replay", readonly=True)) as book:
            book.verify()
            evaluation.audit(book, result)
            raw = [r[0] for r in book.conn.execute("SELECT data FROM inputs")]
        page = desk.display(
            self.home,
            dict(run=["catalog"], day=[self.day], slot=["0"]),
            None,
            lambda: instant(self.now),
            "local",
        )
        self.assertEqual(page["bar_study"]["ref"], ref)
        self.assertIsNotNone(page["live"]["prediction"]["mean_bps"])
        path = self.home / "rows.jsonl"
        path.write_bytes(b"\n".join(raw) + b"\n")
        with self.assertRaisesRegex(ValueError, "BAR_MODE"):
            workspace.replay(self.home, "normal", files=[path], **self.kw)
        self.assertFalse((self.home / "latest.json").exists())
        with closing(Book(self.home / "replays" / "normal", "replay")) as book:
            self.assertEqual(book.verify()["inputs"], 0)
            with self.assertRaisesRegex(ValueError, "BAR_MODE"):
                Feed(book).put(decode(raw[0]), received=self.now)
        # Even an otherwise valid sealed study must never become the default real-receipt report.
        workspace.save(
            self.home / "latest.json",
            canonical(dict(run="catalog", sha=digest((folder / "report.json").read_bytes()))),
        )
        with self.assertRaisesRegex(ValueError, "BAR_MODE"):
            workspace.read_report(self.home)
        for bad in ("", None, False, 0, [], "not-a-digest"):
            workspace.save(
                self.home / "latest.json", canonical(dict(run="catalog", sha=bad)), replace=True
            )
            with self.assertRaisesRegex(ValueError, "REPORT_CHANGED"):
                workspace.read_report(self.home)
        self.assertEqual(workspace.read_report(self.home, "catalog"), result)

    def test_legacy_untagged_study_is_rejected_on_verify_and_resume(self):
        # Build an old input via the private writer, without the mandatory plan binding.
        day = self.day
        row = bar_replay._record(
            "minute",
            "AAA",
            day,
            et(day, "09:31"),
            "archive",
            "a" * 64,
            self.received,
            dict(open=71, high=72, low=70, close=71, volume=1),
            "d" * 64,
        )
        row.update(start=et(day, "09:30").isoformat(), end=et(day, "09:31").isoformat())
        with closing(Book(self.home / "replays" / "old", "replay")) as book:
            Feed(book)._store(row, received=self.now, bar_ref=row["bar_catalog"])
            with self.assertRaisesRegex(ValueError, "BAR_MODE"):
                book.verify()
        with self.assertRaisesRegex(ValueError, "BAR_MODE"):
            workspace.replay(self.home, "old", resume=True)
        self.assertFalse((self.home / "latest.json").exists())
