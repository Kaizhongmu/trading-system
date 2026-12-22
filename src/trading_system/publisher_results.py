"""One closed read-only ledger of independent source blocks. No tickets or storage."""
from __future__ import annotations

from dataclasses import replace

from .core import check
from .editorial_reads import _confirmed
from .source_accounting import _ledger
from .triage import Finding, summarize


class _SourceResults:
    def __init__(self, batch_ref, blocks, views, *, plans, sources, groups):
        self._batch_ref = batch_ref
        findings, history, spans = [], [], []
        for i, (outcome, routes, batch, targets, _) in enumerate(blocks):
            start = len(findings)
            if batch is None:
                # A timed-out source may have finished some tickets before
                # another step expired. No prefix or quarantined receipt leaves it.
                findings.extend(Finding(t, "gap", reason=outcome) for t in targets)
            else:
                rows, report = batch.checkpoint()
                check(not report.get("clock_failed"), "INVALID_CLOCK")
                check(not {"queued", "active", "retry"}.intersection(report["by_request"]),
                      "SOURCE_PENDING")
                findings.extend(rows)
                history.extend(batch._queue.history)
                routes.dispute(views.withdrawn(i))
            spans.append((start, len(findings)))
        self._spans = tuple(spans)
        self._rows = tuple(findings)
        self._pins = _confirmed(self._rows, history) if findings else {}
        self._account = _ledger(blocks, plans=plans, groups=groups, sources=sources, views=views,
                                spans=self._spans, rows=self._rows, pins=self._pins)

    def accounting(self):
        """Detached operator summary. Never send a cross-source report to an applicant."""
        view = self._account
        sources = tuple(s.copy() for s in view["sources"])
        requests = tuple(dict(r, waiting=tuple(dict(row=n, cards=cards) for n, cards in r["waiting"]))
                         for r in view["requests"])
        return dict(view, sources=sources, requests=requests)

    def __getstate__(self):
        raise TypeError("LOCAL_SOURCE_RESULTS")

    def checkpoint(self):
        """Return a detached copy, including each selected but withheld source position."""
        rows = tuple(replace(f, target=replace(f.target)) for f in self._rows)
        report = summarize(rows) if rows else dict(by_request={}, fallback_requests=0,
                                                   read_groups=0, coverage_verified=False,
                                                   delivered=False)
        return rows, dict(report, source_ranges=self._spans)

    def editorial_from_rows(self, picks, *, materials, approved, originals, as_of):
        """Apply only from this sealed ledger. Screen projections never issue grants."""
        from .editorial import _from_rows
        return _from_rows(self._pins, picks, materials=materials, approved=approved,
                          originals=originals, batch_ref=self._batch_ref, as_of=as_of)

    def editorial_work(self, requests, *, approved, originals, as_of):
        """Use only whole-ledger positions and the same independent local evidence."""
        from .editorial import _prepare
        return _prepare(self._pins, requests, approved=approved, originals=originals,
                        batch_ref=self._batch_ref, as_of=as_of)
