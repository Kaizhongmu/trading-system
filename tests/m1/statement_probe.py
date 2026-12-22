"""Count local cell-key traversals only. No filings, amounts, network or elapsed timing.

Run PYTHONPATH=src python3 -B -S tests/m1/statement_probe.py from the project root.
"""
from collections import Counter
from dataclasses import replace
import json

from trading_system.core import check, digest
from trading_system.search_batch import SearchBatch
from trading_system.statements import FieldRequest, SourceDocument
from trading_system.triage import Target

if __package__:
    from .test_statement_index import KEY
else:
    from test_statement_index import KEY


RAW = b"opaque-cell-key-sequence"
Q2 = replace(KEY, column_ref="c2", period_start="2024-04-01", period_end="2024-06-30")
Q3 = replace(KEY, column_ref="c3", period_start="2024-07-01", period_end="2024-09-30")
Q4 = replace(KEY, column_ref="c4", period_start="2024-10-01", period_end="2024-12-31")
YTD = replace(Q2, span="ytd", period_start=KEY.period_start)
POINT = replace(Q4, span="point", period_start=None)
WANTED = (Q3, KEY, Q2, Q4, Q2, YTD, POINT, replace(KEY, unit="other"))
CELLS = (Q2, replace(Q4, unit="other"), Q3, YTD, replace(Q2, column_ref="other"),
         KEY, POINT, Q4, replace(Q3, currency="other"), Q2)


def _document():
    return SourceDocument(issuer_ref="i", publisher="p", channel="web", target_ref="d",
                          version_ref="v", state_ref="s", sha256=digest(RAW),
                          disclosed_at="2025-01-23T18:00:00Z", available_at="2025-01-23T18:01:00Z")


def _sheet(keys):
    return tuple(FieldRequest(Target(str(i), "p", "web", "s", "d", version_ref="v"),
                              _document(), replace(key), "2025-01-23T18:02:00Z")
                 for i, key in enumerate(keys))


class _Table:
    """Both paths receive the same ordered, repeatable metadata after a single read."""

    def __init__(self, positions):
        self.positions = positions
        self.counts = Counter()

    def read(self, positions):
        self.counts["reads"] += 1
        check(positions == self.positions, "ORIGINAL_POSITIONS")
        return _document(), "r", RAW

    def extract(self, raw):
        self.counts["extractions"] += 1
        check(raw == RAW, "WRONG_INPUT")
        return self

    def __iter__(self):
        self.counts["traversals"] += 1
        for cell in CELLS:
            self.counts["cell_visits"] += 1
            yield cell
        self.counts["completed"] += 1


def compare(keys=WANTED):
    positions = tuple(range(len(keys)))
    before, after = _Table(positions), _Table(positions)
    source, _, raw = before.read(positions)
    check(source == _document() and digest(raw) == source.sha256, "DOCUMENT")
    cells = before.extract(raw)
    expected = tuple(tuple(i for i, cell in enumerate(cells) if key == cell) for key in keys)

    requests, approved = _sheet(keys), _sheet(keys)
    targets = tuple(r.target for r in requests)
    batch = SearchBatch.from_sheet(targets, approved=tuple(r.target for r in approved),
                                   source_started={"p": 0}, batch_started=0, source_seconds=300,
                                   batch_seconds=3600, retries=1, clock=lambda: 1,
                                   ax_window_ref=None, ax_tab_ref=None)
    step = batch.take(ax=False)
    check(step and step.positions == positions and step.stage == "read", "SHARED_STEP")
    report = batch.inspect_fields(step, requests=requests, approved=approved,
                                  read=after.read, extract=after.extract)
    check(report["status"] == "inspected" and report["positions"] == positions
          and report["matches"] == expected, "CELL_DRIFT")
    check(report["missing"] == tuple(i for i, hits in enumerate(expected) if not hits)
          and report["ambiguous"] == tuple(i for i, hits in enumerate(expected) if len(hits) > 1),
          "GAP_DRIFT")
    findings, summary = batch.checkpoint()
    check(all(not r["delivered"] and not r["coverage_verified"] for r in (report, summary))
          and tuple(f.target for f in findings) == targets and summary["read_groups"] == 1
          and all(f.state == "awaiting_registration" and f.record_ref == "r" for f in findings),
          "REGISTRATION_BOUNDARY")
    for counts, passes in ((before.counts, len(keys)), (after.counts, 1)):
        check(counts["reads"] == counts["extractions"] == 1
              and counts["traversals"] == counts["completed"] == passes
              and counts["cell_visits"] == passes * len(CELLS), "TRAVERSAL_DRIFT")
    return dict(requests=len(keys), missing=len(report["missing"]),
                ambiguous=len(report["ambiguous"]), baseline=before.counts,
                indexed=after.counts), report["matches"]


def probe():
    return compare()[0]


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
