"""Chronology challenges with isolated mathematical fixtures, no business inputs."""
from datetime import date
from math import cos, exp, sin
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading_system import replay_session as r
from trading_system.core import canonical, decode, digest
from trading_system.trading_clock import calendar_rows


def panel(n, shock=()):
    calendar = calendar_rows(date(2025, 1, 2), date(2026, 12, 31),
                             available_at="2025-01-01T00:00:00Z")
    sessions = [s for s in calendar if s["open_at"]][:n]
    bars = {}
    for j, symbol in enumerate("abms", 1):
        rows = bars[symbol] = {}
        for i, s in enumerate(sessions):
            a = exp(.01*(cos(i*j/5) + sin(i*j)))
            b = exp(.01*(sin(i*j/3) + cos(i*j)) + (.01*j if i in shock else 0))
            rows[s["session_date"]] = dict(open=a, close=b, high=max(a, b), low=min(a, b), volume=1)
    return sessions, bars


def run(n, shock=(), observe=None):
    sessions, bars = panel(n, shock)
    def save(key, data):
        raw = canonical(data)
        if observe:
            observe(key, decode(raw))
        return digest(raw)

    return r._roll(sessions, bars, dict(a="g", b="g"), "m", dict(a="s", b="s"),
                   r.overlay(), {}, save, "x"*64)


class AcceleratedReplay(unittest.TestCase):
    def test_state_inheritance_and_split(self):
        pending = {}
        def observe(key, row):
            if key.endswith("forecast.json"):
                pending[row["day"]] = digest(canonical(row))
                self.assertNotIn("labels", row)
                self.assertNotIn("segments", row)
            elif key.endswith("review.json"):
                self.assertEqual(row["forecast_sha256"], pending.pop(row["day"]))
        result = run(92, observe=observe)
        rows = result["days"]
        self.assertFalse(pending)
        self.assertEqual([d["phase"] for d in rows], ["warmup"]*23 + ["development"]*8
                         + ["embargo"] + ["frozen"]*60)
        self.assertEqual(result["updates"], 10)
        for i in range(23, 31):
            self.assertEqual(rows[i]["version"], rows[i-2]["updated"])
            self.assertEqual(rows[i]["through"], rows[i-2]["day"])
        self.assertTrue(all(d["updated"] is None for d in rows[-61:]))
        self.assertEqual({d["version"] for d in rows[-60:]}, {result["final_version"]})
        self.assertEqual(result["frozen_evaluation"]["scored"], 120)

    def test_shocks_separate_inputs_outcomes_and_reservation(self):
        a = run(92)
        changed = run(92, [24])
        for row, alt in zip(a["days"][:26], changed["days"][:26]):
            self.assertEqual(row["version"], alt["version"])
        self.assertNotEqual(a["days"][26]["version"], changed["days"][26]["version"])
        self.assertEqual(a["days"][24]["forecast_sha256"], changed["days"][24]["forecast_sha256"])
        held = run(92, range(31, 92))
        self.assertEqual(a["state_sha256"], held["state_sha256"])
        self.assertEqual(a["development"], held["development"])
        self.assertNotEqual(a["frozen_evaluation"], held["frozen_evaluation"])
        self.assertEqual([d["version"] for d in a["days"]], [d["version"] for d in held["days"]])

    def test_aci_cold_boot_and_rank_have_no_early_scores(self):
        result = run(350)
        rows = result["days"]
        self.assertEqual(next(i for i, d in enumerate(rows) if d["p90"] is not None), 23+120+1)
        self.assertEqual(next(i for i, d in enumerate(rows) if d["high"] is not None), 23+252)
        self.assertEqual(result["frozen_evaluation"]["intervals"]["90"]["total"], 120)
        self.assertTrue(all(d["p80"] <= d["p90"] for d in rows if d["p80"] is not None))

    def test_append_does_not_replace_pinned_prefix(self):
        rows = [dict(seq=1, previous=""), dict(seq=2, previous="a")]
        anchor = dict(count=2, head=digest(canonical(rows[1])))
        self.assertEqual(r._history_prefix(rows + [{"seq": 3}], anchor), rows)
        for bad in (rows[:1], rows[::-1], rows[:1]+[dict(seq=2, previous="b")]):
            with self.assertRaisesRegex(ValueError, "REPLAY_ANCHOR"):
                r._history_prefix(bad, anchor)
        for n in (True, 0, 3, -1):
            with self.assertRaises(ValueError):
                r._history_prefix(rows, dict(anchor, count=n))

    def test_read_only_and_prefix_only_recovery(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            save, finish = r._pinned(path, False)
            for key in ("first", "second", "third"):
                save(key, dict(day=key))
            finish()
            (path/"second").unlink()
            for verify in (False, True):
                save, _ = r._pinned(path, verify)
                save("first", dict(day="first"))
                with self.assertRaisesRegex(ValueError, "REPLAY_MISSING_OR_EXTRA"):
                    save("second", dict(day="second"))
                self.assertFalse((path/"second").exists())
            (path/"third").unlink()
            save, finish = r._pinned(path, False)
            save("first", dict(day="first"))
            save("second", dict(day="second"))
            finish()
            save, _ = r._pinned(path, True)
            with self.assertRaises(ValueError):
                save("first", dict(day="second"))
