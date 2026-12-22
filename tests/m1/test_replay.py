"""v1 replay requires controlled local records and two independent SHA-256 pins."""
from __future__ import annotations

import os
import re
import unittest
from copy import deepcopy
from datetime import date, datetime, time, timezone
from pathlib import Path

from trading_system.core import ET, check, decode, digest, instant
from trading_system.events import probe_cases
from trading_system.intake import disposition, relations
from trading_system.sessions import full_window, period


def _pinned(p, expected):
    check(p.is_file() and not p.is_symlink() and p.stat().st_nlink == 1, "LOCAL_FILE")
    raw = p.read_bytes()
    check(digest(raw) == expected, "CASE_PIN")
    return raw


def load_cases(folder, manifest_pin, projection_file, projection_pin):
    check(folder.is_dir() and not folder.is_symlink(), "EVIDENCE_DIRECTORY")
    lines = _pinned(folder / "SHA256SUMS", manifest_pin).decode().splitlines()
    check(len(lines) == 5, "V1_COUNT")
    cases = []
    for i, line in enumerate(lines, 1):
        sha, name = line.split("  ")
        check(name == f"C{i:02d}.md", "V1_ORDER")
        cases.append(_pinned(folder / name, sha).decode())
    fields = decode(_pinned(projection_file, projection_pin))["projections"]
    check(len(fields) == 3, "V1_PROJECTIONS")
    return cases, fields


def _wall(text, fmt):
    try:
        return datetime.strptime(text, fmt)
    except ValueError:
        raise ValueError("INVALID_WALL_CLOCK") from None


def _relation_records(text, fields):
    table = [[s.strip() for s in line[1:-1].split("|")]
             for line in text.splitlines() if line.startswith("|") and line.endswith("|")]
    check(len(table) == 4 and all(len(r) == 4 for r in table)
          and all(c == "---" for c in table[1]), "TABLE")
    check(len(fields) == 2 and table[2][0] != table[3][0] and relations(fields) == 1,
          "RELATION")
    for (_, source, observed, _), row in zip(table[2:], fields):
        match = re.fullmatch(r"(\d{4}-\d\d-\d\d \d\d:\d\d) (UTC|EST)(?:，折合 (\d\d:\d\d) ET)?",
                             source)
        check(match, "DISPLAYED_DATE")
        wall = _wall(match[1], "%Y-%m-%d %H:%M")
        stamp = wall.replace(tzinfo=timezone.utc if match[2] == "UTC" else ET)
        check(stamp.tzname() == match[2] and stamp == instant(row["published_at"]), "DATE")
        if match[3]:
            check(stamp.astimezone(ET).strftime("%H:%M") == match[3], "ET_CONVERSION")
        check(stamp <= _wall(observed, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET),
              "OBSERVED_TOO_EARLY")
        check(disposition(row["time_precision"], row["published_at"], row["evidence_level"],
                          related=True) == row["admission"] == "pending", "PENDING")


class ApprovedCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = ("M1_CASES", "M1_CASES_SHA", "M1_FIELDS", "M1_FIELDS_SHA")
        if not any(name in os.environ for name in names):
            raise unittest.SkipTest("v1 requires local records and independent pins")
        root, sha, fields, fields_sha = (os.environ[k] for k in names)
        cls.cases, cls.fields = load_cases(Path(root), sha, Path(fields), fields_sha)

    def test_announcement_and_amendment(self):
        result = probe_cases(*self.cases[:2])
        self.assertEqual(result["C01"], {"children": 2, "parents": 1, "replay_added": 0})
        self.assertEqual(result["C02"], {"events": 1, "revisions": 2, "old_preserved": True})

    def test_short_session(self):
        text = self.cases[2]
        found = re.search(r"(\d{4}-\d\d-\d\d) 股票市场 (\d\d:\d\d) ET", text)
        self.assertIsNotNone(found)
        day = date.fromisoformat(found[1])
        close = time.fromisoformat(found[2])
        edges = [datetime.combine(day, time(12, m), ET) for m in (54, 56, 58)]
        self.assertEqual([full_window(t, day=day, close=close) for t in edges], [True, False, False])
        at_close = datetime.combine(day, time(13), ET)
        self.assertEqual(period(at_close, day=day, close=close), "postmarket")

    def test_relation(self):
        rows = self.fields[:2]
        _relation_records(self.cases[3], rows)
        for field in ("group_ref", "actor_ref", "action_ref"):
            mutated = deepcopy(rows)
            key = "actor_ref" if field == "group_ref" else field
            mutated[1]["pending_relation"][field] = mutated[0]["pending_relation"][key]
            with self.assertRaises(ValueError):
                _relation_records(self.cases[3], mutated)
        with self.assertRaises(ValueError):
            _relation_records(self.cases[3], rows[::-1])
        mutated = deepcopy(rows)
        mutated[0]["published_at"] = "2000" + mutated[0]["published_at"][4:]
        with self.assertRaises(ValueError):
            _relation_records(self.cases[3], mutated)

    def test_historical_relationship(self):
        a, b = self.fields[:2]
        self.assertEqual(relations([a, b, a]), 1)
        with self.assertRaises(ValueError):
            relations([a, a])

    def test_update_only(self):
        row = self.fields[2]
        check(row["published_text"] in self.cases[4] and row["published_at"] is None,
              "C05_UPDATE_ONLY")
        self.assertEqual(disposition(row["time_precision"], row["published_at"],
                                     row["evidence_level"], verified=True), "pending")
