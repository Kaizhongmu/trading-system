"""Seal independently verified cell locations by source, reconcile once per batch."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, astuple, fields, replace
import json
from threading import Lock
from time import monotonic
from typing import NamedTuple

from .collection import _ClockFault, _document_id
from .core import canonical, check, instant
from .editorial_reads import _confirmed
from .search_batch import SearchBatch, Step
from .statement_index import CellKey
from .statement_stream import TablePin, _StreamLedger
from .statements import FieldRequest, SourceDocument
from .triage import Target


def _fields(value, cls):
    check(type(value) is cls and vars(value).keys() == {f.name for f in fields(cls)},
          "FIELD_SHAPE")


def _request(row):
    _fields(row, FieldRequest)
    _fields(row.target, Target)
    _fields(row.document, SourceDocument)
    _fields(row.cell, CellKey)
    check(all(v is None or type(v) is str for v in vars(row.target).values()), "FIELD_SHAPE")
    return replace(row, target=replace(row.target), document=replace(row.document),
                   cell=replace(row.cell))


def _table(pin):
    _fields(pin, TablePin)
    _fields(pin.document, SourceDocument)
    return replace(pin, document=replace(pin.document))


def _report(status, **counts):
    return dict(status=status, coverage_verified=False, delivered=False, **counts)


class _End(Exception):
    """The applicable absolute deadline arrived while preparing an internal copy."""


class _Sealed(NamedTuple):
    authority: tuple
    cell: bytes
    document: bytes

    def __repr__(self):
        return "<local sealed field>"


class FieldReview:
    """Entire pre-approved non-AX plan. No ordinary reads, backups or new authorizations."""

    def __init__(self, requests, *, approved, tables, batch_ref, as_of, source_started,
                 batch_started, source_seconds, batch_seconds, retries, clock=monotonic,
                 routes=None, approved_routes=None):
        check(not hasattr(self, "_gate"), "FIELD_INITIALIZED")
        self._gate = Lock()
        check(type(requests) in (tuple, list) and requests and requests is not approved
              and type(approved) in (tuple, list) and type(tables) in (tuple, list)
              and type(batch_ref) is str and batch_ref.strip(), "FIELD_PLAN")
        self._rows = tuple(map(_request, requests))
        self._approved = tuple(map(_request, approved))
        cutoff = instant(as_of)
        check(self._rows == self._approved and all(instant(r.as_of) == cutoff for r in self._rows),
              "FIELD_PERMISSION")
        self._pins = {p.document: p for p in map(_table, tables)}
        check(len(self._pins) == len(tables) and self._pins.keys() == {r.document for r in self._rows},
              "TABLE_PERMISSIONS")
        groups = {}
        for i, row in enumerate(self._rows):
            groups.setdefault(row.target.publisher, []).append(i)
        check(type(source_started) is dict and source_started.keys() == groups.keys(), "SOURCE_START")
        self._sources = {tuple(positions): publisher for publisher, positions in groups.items()}
        self._batch_ref, self._as_of = batch_ref, as_of
        self._routes = ()
        if routes is not None or approved_routes is not None:
            from .fiscal_routes import _routes
            self._routes = _routes(routes, approved_routes, self._approved,
                                   batch_ref=batch_ref, as_of=as_of)
            check(self._routes, "FISCAL_ROUTES")
        self._fault = None
        self._closed = False
        self._observed = {}
        self._sealed = {}
        self._complete = {}
        self._seen, self._duplicates = set(), set()
        self._ledger = _StreamLedger()

        def sample():
            try:
                return clock()
            except Exception:
                raise
            except BaseException:
                # Do not try to timestamp an interrupted read with the same clock.
                self._fault = "INTERRUPTED"
                if hasattr(self, "_batch"):
                    self._batch._queue._lose_clock()
                raise

        self._batch = SearchBatch.from_sheet(
            tuple(r.target for r in self._rows), approved=tuple(r.target for r in self._approved),
            source_started=dict(source_started), batch_ref=batch_ref, batch_started=batch_started,
            source_seconds=source_seconds, batch_seconds=batch_seconds, retries=retries,
            ax_window_ref=None, ax_tab_ref=None, clock=sample)
        check(not self._batch._queue.clock_failed, "INVALID_CLOCK")

    def __getstate__(self):
        raise TypeError("LOCAL_FIELD_REVIEW")

    def sources(self):
        """The entire ordered set of request positions for each source. No cell positions."""
        return tuple(self._sources)

    @contextmanager
    def _access(self, *, closing=False):
        check(self._gate.acquire(False), "FIELD_BUSY")
        try:
            check(not self._closed, "FIELD_CLOSED")
            check(closing or not self._fault, "FIELD_STOPPED")
            try:
                yield
            except _ClockFault:
                self._fault = "INVALID_CLOCK"
                raise
            except BaseException as exc:
                if not isinstance(exc, ValueError):
                    self._fault = self._fault or "INTERRUPTED"
                raise
            finally:
                if self._batch._queue.clock_failed:
                    self._fault = self._fault or "INVALID_CLOCK"
        finally:
            self._gate.release()

    def take(self):
        with self._access():
            return self._batch.take(ax=False)

    def ready(self, step):
        with self._access():
            return self._batch.ready(step)

    def fail(self, step, reason):
        with self._access():
            self._batch.fail(step, reason)

    def inspect_fields(self, step, *, read, extract):
        """One original provider visit. The independent table pin precedes this read."""
        with self._access():
            b = self._batch
            check(type(step) is Step and step in b._pending and callable(read)
                  and callable(extract), "INVALID_STEP")
            ticket = b._pending[step]
            positions = tuple(b._positions[o] for o in ticket.group.origins)
            check(step.positions == positions and all(type(i) is int for i in step.positions),
                  "INVALID_STEP")
            rows = tuple(self._rows[i] for i in positions)
            pins = tuple(self._approved[i] for i in positions)
            table = self._pins[rows[0].document]

            repeated = False

            def original(indices):
                nonlocal repeated
                observed = read(indices)
                if type(observed) is tuple and len(observed) == 3:
                    record = observed[1]
                    if type(record) is str and record.strip():
                        if record in self._seen:
                            self._duplicates.add(record)
                            repeated = True
                            raise ValueError("REPEATED_FIELD_RECEIPT")
                        self._seen.add(record)
                return observed

            def check_time():
                check(b._queue._current(ticket) < ticket.deadline, "FIELD_TIMEOUT")

            def stream(raw):
                check(self._ledger.note(table), "DOCUMENT_CONFLICT")
                check_time()
                return self._ledger.rows(table, extract(raw), check_time)

            info = b.inspect_fields(step, requests=rows, approved=pins, read=original, extract=stream)
            status = info["status"]
            if status == "inspected":
                # Keep the original search result separate from the mutable hit index.
                for i, matches in zip(positions, info["matches"]):
                    if len(matches) == 1:
                        self._observed[i] = matches[0]
            if status not in ("INVALID_CLOCK", "BATCH_TIMEOUT", "SOURCE_TIMEOUT"):
                if self._ledger.disputed(table):
                    status = "DOCUMENT_CONFLICT"
                elif repeated:
                    status = "REPEATED_FIELD_RECEIPT"
            return _report(status, requests=len(positions), missing=len(info["missing"]),
                           ambiguous=len(info["ambiguous"]))

    def _deadline(self, deadline):
        q = self._batch._queue
        now = q._now()
        if now >= deadline:
            raise _End(q._timeout(now))

    def _current(self):
        rows, _ = self._batch.checkpoint()
        if self._batch._queue.clock_failed:
            raise _ClockFault("INVALID_CLOCK")
        return rows

    def _authority(self, i, hit, read):
        """Compare to independent acquisition metadata, not a caller-supplied summary."""
        b, request = self._batch, self._approved[i]
        q, doc = b._queue, request.document
        check(hit.request == request == self._rows[i]
              and hit.record_ref == read.record_ref and hit.record_ref in b._receipts
              and read.target == request.target and read.observed_version == doc.version_ref
              and q._pinned_documents.get(_document_id(request.target)) == doc.sha256
              and type(hit.position) is int and 0 <= hit.position < self._pins[doc].cells
              and hit.position == self._observed.get(i)
              and hit.deadline == q._deadlines[request.target.publisher]
              and instant(request.as_of) == instant(self._as_of), "FIELD_OWNER")
        return (self._batch_ref, self._as_of, i, astuple(request), astuple(self._pins[doc]),
                read.leader, read.attempt, read.record_ref, read.observed_version,
                hit.position, hit.deadline)

    def _disputed(self, i, hit):
        return (hit.record_ref in self._duplicates
                or self._ledger.disputed(self._pins[self._approved[i].document]))

    def _freeze(self, positions, rows, deadline):
        q = self._batch._queue
        self._deadline(deadline)
        local = _confirmed((rows[i] for i in positions), q.history)
        sealed = {}
        for n, i in enumerate(positions):
            self._deadline(deadline)
            hit = self._batch._field_hits.get(i)
            if n not in local or hit is None or self._disputed(i, hit):
                continue
            proof = self._authority(i, hit, local[n])
            data = dict(record_ref=hit.record_ref, position=hit.position, cell=asdict(hit.request.cell))
            sealed[i] = _Sealed(proof, canonical(data), canonical(asdict(hit.request.document)))
        self._deadline(deadline)
        return sealed

    def seal_source(self, positions):
        """Only this source must be terminal. No provider, cell or receipt is returned."""
        with self._access():
            check(type(positions) is tuple and all(type(i) is int for i in positions)
                  and positions in self._sources and positions not in self._complete, "FIELD_SOURCE")
            try:
                rows = self._current()
                check(all(rows[i].state not in ("queued", "active", "retry") for i in positions),
                      "FIELD_PENDING")
                deadline = self._batch._queue._deadlines[self._sources[positions]]
                try:
                    part = self._freeze(positions, rows, deadline)
                except _ClockFault:
                    raise
                except ValueError:
                    self._fault = "FIELD_REJECTED"
                    return _report(self._fault, requests=len(positions), sealed=0)
            except _End as exc:
                reason = exc.args[0]
                if reason == "BATCH_TIMEOUT":
                    self._fault = reason
                self._complete[positions] = reason
                return _report(reason, requests=len(positions), sealed=0)
            except _ClockFault:
                self._fault = "INVALID_CLOCK"
                return _report(self._fault, requests=len(positions), sealed=0)
            self._sealed.update(part)
            self._complete[positions] = "sealed"
            return _report("sealed", requests=len(positions), sealed=len(part))

    def _reconcile(self):
        """Only compare historical results and copy bytes sealed inside the source deadline."""
        rows = self._current()
        q = self._batch._queue
        self._deadline(q._end)
        current = _confirmed(rows, q.history)
        inputs, originals = {}, {}
        for i, frozen in sorted(self._sealed.items()):
            self._deadline(q._end)
            hit = self._batch._field_hits.get(i)
            check(hit is not None, "FIELD_OWNER")
            if rows[i].reason == "DOCUMENT_CONFLICT" or self._disputed(i, hit):
                continue
            check(i in current and self._authority(i, hit, current[i]) == frozen.authority,
                  "FIELD_OWNER")
            data = json.loads(frozen.cell)
            record = data["record_ref"]
            doc = json.loads(frozen.document)
            check(originals.setdefault(record, doc) == doc, "FIELD_OWNER")
            inputs[i] = data
        self._deadline(q._end)
        return dict(inputs=inputs, originals=originals)

    def finish(self):
        """One final batch-only release for independent verification. No late sealing."""
        return self._finish(fiscal=False)

    def finish_fiscal(self):
        """Use instead of finish, and only for independently routed work."""
        return self._finish(fiscal=True)

    def _finish(self, *, fiscal):
        with self._access(closing=True):
            check(fiscal == bool(self._routes), "FIELD_ROUTE_MODE")
            result, included, extra = None, 0, {}
            if not self._fault:
                check(len(self._complete) == len(self._sources), "FIELDS_UNSEALED")
                try:
                    manifest = self._reconcile()
                    if fiscal:
                        from .fiscal_drafts import _prepare
                        packet, counts = _prepare(
                            self._routes, manifest, lambda: self._deadline(self._batch._queue._end))
                        self._deadline(self._batch._queue._end)
                        result, included = packet, counts.pop("released")
                        extra = counts
                    else:
                        result, included = manifest, len(manifest["inputs"])
                except _End:
                    self._fault = "BATCH_TIMEOUT"
                except _ClockFault:
                    self._fault = "INVALID_CLOCK"
                except ValueError:
                    self._fault = "FIELD_REJECTED"
            self._closed = True
            total = len(self._rows)
            report = _report(self._fault or "complete", requests=total, released=included,
                             withheld=total-included, source_states=dict(Counter(self._complete.values())),
                             **extra)
            self._sealed.clear()
            return report, result
