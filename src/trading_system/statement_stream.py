"""Exact, ordered identities of a single issuer's cells. No amounts, I/O or read authority."""
from __future__ import annotations

from collections.abc import Mapping, MappingView, Set
from dataclasses import dataclass, fields, replace
import hashlib
import re

from .core import canonical, check, instant
from .statement_index import CellKey, _observed
from .statements import SourceDocument


_DOCUMENT = frozenset(f.name for f in fields(SourceDocument))
_CELL = frozenset(f.name for f in fields(CellKey))


@dataclass(frozen=True, repr=False)
class TablePin:
    """Independent full-table pin. The document checksum remains a separate raw-byte check."""

    document: SourceDocument
    profile: str
    cells: int
    sha256: str

    def __post_init__(self):
        check(type(self.document) is SourceDocument and vars(self.document).keys() == _DOCUMENT
              and type(self.profile) is str and self.profile == "full-v1"
              and type(self.cells) is int and self.cells > 0 and type(self.sha256) is str
              and re.fullmatch("[0-9a-f]{64}", self.sha256), "TABLE_PIN")
        object.__setattr__(self, "document", replace(self.document))


class _Table:
    """Only reaching a checked end of input produces a table identity."""

    def __init__(self):
        self.cells = 0
        self.sha256 = None

    def scan(self, rows, check_time, *, issuer=None, limit=None):
        check_time()
        check(not isinstance(rows, (str, bytes, bytearray, memoryview, Mapping, MappingView, Set)),
              "TABLE_ROWS")
        source = _observed(iter, rows, check_time, failure="TABLE_ROWS")
        stamp = hashlib.sha256(b"full-v1\n")
        while True:
            check_time()
            try:
                row = _observed(next, source, check_time, failure="TABLE_INCOMPLETE")
            except StopIteration:
                break
            check(limit is None or self.cells < limit, "TABLE_LENGTH")
            check(type(row) is CellKey and vars(row).keys() == _CELL, "TABLE_CELL")
            cell = replace(row)
            if issuer is None:
                issuer = cell.issuer_ref
            check(issuer == cell.issuer_ref, "TABLE_ISSUER")
            stamp.update(canonical(["cell", self.cells, vars(cell)]) + b"\n")
            self.cells += 1
            check_time()
            yield cell
        check(self.cells and (limit is None or self.cells == limit), "TABLE_LENGTH")
        stamp.update(canonical(["end", self.cells]) + b"\n")
        check_time()
        self.sha256 = stamp.hexdigest()


def table_digest(rows) -> str:
    """Reference full-v1 SHA-256 for an independently checked, nonempty source.

    Each line ends with LF. Start with literal full-v1, then canonical JSON
    ["cell", zero-based position, field dictionary] per row and ["end", count].
    The digest alone cannot grant permission or prove the acquisition.
    """
    table = _Table()
    for _ in table.scan(rows, lambda: None):
        pass
    return table.sha256


def _version(doc):
    return doc.publisher, doc.channel, doc.target_ref, doc.version_ref


def _stream(pin):
    return pin.document.sha256, pin.document.issuer_ref, pin.profile


class _StreamLedger:
    """One private ledger under the original coordinator's lock and monotonic clock."""

    def __init__(self):
        self._documents, self._tables = {}, {}
        self._bad_documents, self._bad_tables = set(), set()
        self._noted = set()

    def __getstate__(self):
        raise TypeError("LOCAL_TABLE_LEDGER")

    def note(self, pin):
        """Called only after independent verification of the actual original."""
        check(type(pin) is TablePin, "TABLE_PIN")
        frozen = replace(pin)
        doc = frozen.document
        key = _version(doc)
        identity = doc.sha256, doc.issuer_ref, instant(doc.disclosed_at)
        if self._documents.setdefault(key, identity) != identity:
            self._bad_documents.add(key)
        self._noted.add(frozen)
        return not self.disputed(frozen)

    def disputed(self, pin):
        return _version(pin.document) in self._bad_documents or _stream(pin) in self._bad_tables

    def rows(self, pin, observed, check_time):
        """Supply the private locator. A yielded cell cannot stand in for a complete result."""
        check(type(pin) is TablePin and callable(check_time), "TABLE_PIN")
        frozen = replace(pin)
        check(frozen in self._noted, "TABLE_ORIGINAL")
        return self._verified(frozen, observed, check_time)

    def _verified(self, pin, observed, check_time):
        check(not self.disputed(pin), "DOCUMENT_CONFLICT")
        table = _Table()
        yield from table.scan(observed, check_time, issuer=pin.document.issuer_ref, limit=pin.cells)
        check(table.sha256 == pin.sha256, "TABLE_DIGEST")
        check_time()
        key = _stream(pin)
        identity = table.cells, table.sha256
        if self._tables.setdefault(key, identity) != identity:
            self._bad_tables.add(key)
        check(not self.disputed(pin), "DOCUMENT_CONFLICT")
