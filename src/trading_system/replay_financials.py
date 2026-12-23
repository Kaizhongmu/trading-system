"""Read only the evidenced intersections of issuer releases and historical exhibits.

The caller independently verifies archive membership, archive version, source
attribution, row/column locations, comparison sets and wire text. No wire time
is inferred from a filing. Numeric cells here are cross-checked against both
the dated exhibit and the reviewed release. No live envelope or price input.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import re

from .core import canonical, check, digest
from .research_scores import rule40


def number(source, cell):
    """Bind a positive or negative decimal to its zero-based row and numeric column."""
    line, column, label = cell
    lines = source.splitlines()
    check(type(line) is int and 0 <= line < len(lines) and type(column) is int
          and column >= 0 and type(label) is str and label, "EXHIBIT_COORDINATE")
    values = [v.replace("\u200b", "").replace("$", "").strip()
              for v in lines[line].split("|")]
    tokens = [v for v in values[1:] if v]
    check(values[0] == label and column < len(tokens), "EXHIBIT_ROW")
    value = tokens[column]
    check(re.fullmatch(r"(?:-?\d+|-?\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value),
          "EXHIBIT_AMOUNT")
    return value.replace(",", "")


def compare(quarter, attachment):
    """A wire publication minute attaches to matching facts, never the whole exhibit."""
    check(quarter["text_hash"] == attachment["text_hash"]
          and attachment["text_status"] == "read"
          and digest(attachment["text"].encode()) == quarter["text_hash"], "QUARTER_EDITION")
    source = attachment["text"]
    fields = quarter["fields"]
    check(set(fields) == {"revenue", "operating_income", "prior_revenue"}
          and len({(c[0], c[1]) for c in fields.values()}) == 3, "QUARTER_FIELDS")
    values = {field: number(source, cell) for field, cell in fields.items()}
    check(values == quarter["wire_amounts"] and quarter["unit"] in ("USD million", "USD thousand"),
          "WIRE_COMPARISON")
    end = date.fromisoformat(quarter["period_end"])
    check((end.month, end.day) in ((3,31), (6,30), (9,30), (12,31)), "QUARTER_END")
    bridge = quarter.get("presentation")
    if bridge is not None:
        # A later table may move a gain into operating income. Never add it twice.
        check(len(bridge) == 4, "BRIDGE_PERIODS")
        for entry in bridge:
            check(len(entry["cells"]) == 3 and len({(c[0], c[1]) for c in entry["cells"]}) == 3,
                  "BRIDGE_CELLS")
            row = [number(source, cell) for cell in entry["cells"]]
            check(row == entry["comparison"] and Decimal(row[0])+Decimal(row[1]) == Decimal(row[2]),
                  "BRIDGE_IDENTITY")
    return dict(period=end.year*4+end.month//3, end=end.isoformat(), values=values,
                unit=quarter["unit"], bridge=bridge, proof=digest(canonical(quarter)))


def component(quarters):
    """One as-of T01 diagnostic. Missing inputs never get a score or weight."""
    if len(quarters) < 4:
        return None
    tail = sorted(quarters, key=lambda q: q["period"])[-4:]
    start = tail[0]["period"]
    if [q["period"] for q in tail] != list(range(start, start+4)):
        return None
    check(len({q["unit"] for q in tail}) == 1, "MIXED_UNITS")
    series = {k: [q["values"][k] for q in tail]
              for k in ("revenue", "operating_income", "prior_revenue")}
    original_pct, original_band = rule40(series)
    bridge = tail[-1]["bridge"]
    check(not any(q["bridge"] for q in tail[:-1]) or bridge, "PRESENTATION_GAP")
    sensitivity = None
    if bridge:
        check([r["end"] for r in bridge] == [q["end"] for q in tail], "BRIDGE_ORDER")
        rows = [r["comparison"] for r in bridge]
        check(all(amount in (r[0], r[2]) for amount,r in zip(series["operating_income"], rows))
              and rows[-1][2] == series["operating_income"][-1], "BRIDGE_BASE")
        before, band = rule40(dict(series, operating_income=[r[0] for r in rows]))
        sensitivity = dict(before_pct=float(before), before_band=band)
        series = dict(series, operating_income=[r[2] for r in rows])
    pct, band = rule40(series)
    return dict(through=tail[-1]["end"], as_presented_pct=float(pct), band=band,
                original_pct=float(original_pct), original_band=original_band,
                sensitivity=sensitivity, evidence=[q["proof"] for q in tail],
                provisional=True, precision_eligible=False, rank=None, total=None)
