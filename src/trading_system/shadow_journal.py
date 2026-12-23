"""Local append-only receipts for pre-authorized communicate messages."""
from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import stat
import threading
from contextlib import closing, contextmanager
from functools import wraps
from pathlib import Path

from .core import ET, canonical, check, decode, digest, instant, validate

_FORECAST = "predictions.forecast"
_TYPES = (_FORECAST, "communicate.fault", "communicate.quality",
          "communicate.review", "communicate.view")
_DB = "journal.sqlite3"
_MARK = "initialized"
_GENESIS = "0" * 64
_SCHEMA = (
    """CREATE TABLE receipts (
       seq INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT UNIQUE NOT NULL,
       slot BLOB UNIQUE, body BLOB NOT NULL, hash TEXT NOT NULL)""",
    """CREATE TRIGGER block_replace BEFORE INSERT ON receipts
       WHEN EXISTS(SELECT 1 FROM receipts WHERE seq=NEW.seq OR message=NEW.message
                   OR slot=NEW.slot)
       BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END""",
    *("""CREATE TRIGGER block_%s BEFORE %s ON receipts
          BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END""" % (op, op)
      for op in ("UPDATE", "DELETE")),
)


def _slot(day, instrument, stamp):
    t = instant(stamp)
    check(t.astimezone(ET).date().isoformat() == day, "SLOT_DAY")
    check(type(instrument) is str and instrument.strip() == instrument and instrument,
          "INSTRUMENT")
    return instrument, t.isoformat()


def _inspect(envelope, payload):
    validate("communicate.envelope", envelope)
    kind = envelope["message_type"]
    check(envelope["is_shadow"] and kind in _TYPES, "SHADOW_ONLY")
    validate(kind, payload)
    check(envelope["snapshot_hash"] == digest(canonical(payload)), "SNAPSHOT_HASH")
    check(envelope["message_id"].strip() and envelope["run_id"].strip(), "IDENTITY")
    if kind == _FORECAST:
        check((envelope["status"] == "NO_PREDICTION") ==
              (payload["kind"] == "NO_PREDICTION"), "FORECAST_STATUS")
        return canonical(_slot(payload["target_session"], payload["instrument_id"],
                               payload["slot_end"]))
    return None


def _hash(seq, previous, body):
    return digest(canonical([seq, previous, digest(body)]))


def _tail(db):
    row = db.execute("SELECT seq, hash FROM receipts ORDER BY seq DESC LIMIT 1").fetchone()
    seq, head = row or (0, _GENESIS)
    counter = db.execute("SELECT seq FROM sqlite_sequence WHERE name='receipts'").fetchone()
    check((counter or (0,)) == (seq,), "JOURNAL_TRUNCATED")
    if seq:
        body, = db.execute("SELECT body FROM receipts WHERE seq=?", (seq,)).fetchone()
        prior = db.execute("SELECT hash FROM receipts WHERE seq=?", (seq - 1,)).fetchone()
        check((seq == 1 or prior) and head == _hash(seq, prior[0] if prior else _GENESIS,
                                                     body), "JOURNAL_CHAIN")
    return seq, head


def _private(path, directory=False):
    st = path.lstat()
    check(st.st_uid == os.getuid() and
          (stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700 if directory
           else stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600
           and st.st_nlink == 1), "JOURNAL_PERMISSIONS")
    return st.st_dev, st.st_ino


# Cache only the schema-derived slot for exact BLOBs. No mutable payloads, SQLite
# handles, caller-owned values, report totals or trust decisions survive a scan.
_WINDOW_BYTES = 32 * 1024 * 1024
_WINDOW_ROWS = 16384
_local = threading.local()


class _Window:
    def __init__(self, root, pins, active):
        self.root, self.pins, self.pid = root, pins, os.getpid()
        self.active = active
        self.files = {}
        self.rows = []
        self.size = self.seq = 0
        self.head = _GENESIS
        self.failed = False

    def clear(self):
        self.failed = True
        self.rows.clear()
        self.size = self.seq = 0
        self.head = _GENESIS
        self.files.clear()

    def bind(self):
        check(not self.failed, "JOURNAL_WINDOW_FAILED")
        check(self.root.resolve() == self.root, "JOURNAL_DIRECTORY_CHANGED")
        for path in (self.root, self.root / _DB, self.root / _MARK):
            if not path.exists():
                check(path not in self.files, "JOURNAL_WINDOW_MISSING")
                continue
            identity = _private(path, path == self.root)
            check(self.files.setdefault(path, identity) == identity, "JOURNAL_WINDOW_CHANGED")

    def checkpoint(self, db):
        # Retain the high-water mark even for uncached rows and new writes.
        if self.seq:
            prior = db.execute("SELECT hash FROM receipts WHERE seq=?", (self.seq,)).fetchone()
            check(prior == (self.head,), "JOURNAL_WINDOW_ROLLBACK")

    def inspect(self, seq, body, envelope, payload):
        if self.active is not None and not self.active():
            # Idle calls still check the chain, file identities and high-water mark.
            return _inspect(envelope, payload)
        if seq <= len(self.rows):
            raw, slot = self.rows[seq-1]
            check(raw == body, "JOURNAL_WINDOW_REWRITE")
            return slot
        slot = _inspect(envelope, payload)
        cost = len(body) + (len(slot) if slot else 0)
        if seq == len(self.rows)+1 and seq <= _WINDOW_ROWS and self.size+cost <= _WINDOW_BYTES:
            self.rows.append((body, slot))
            self.size += cost
        return slot


def _current():
    window = getattr(_local, "window", None)
    if window is not None and window.pid != os.getpid():
        window.clear()
        _local.window = None
        return None
    return window


@contextmanager
def audit_window(journal_root, plan_pin, code_pin, *, active=None):
    """One synchronous foreground batch. Caller verifies the plan/code pins and deadline.

    Use only on the observing thread. A restart or another thread takes the cold
    path. Run independent verification outside this scope. No files are created here.
    """
    root = Path(journal_root)
    check(_current() is None, "JOURNAL_WINDOW_NESTED")
    check(root.is_absolute() and root.name, "LOCAL_DIRECTORY")
    pins = (plan_pin, code_pin)
    check(all(type(pin) is str and re.fullmatch("[a-f0-9]{64}", pin) for pin in pins),
          "JOURNAL_WINDOW_PIN")
    window = _Window(root, pins, active)
    window.bind()
    _local.window = window
    try:
        # The caller can poison this exact window on a non-journal failure.
        yield window.clear
    finally:
        window.clear()
        _local.window = None


def _guarded(method):
    """Poison the entire window even when a caller catches a journal exception."""
    @wraps(method)
    def call(self, *args, **kwargs):
        window = _current()
        if window is None or self.root != window.root:
            return method(self, *args, **kwargs)
        try:
            window.bind()
            result = method(self, *args, **kwargs)
            window.bind()
            return result
        except BaseException:
            window.clear()
            raise
    return call


class Journal:
    """Use a dedicated private directory on the host's local data volume."""

    def __init__(self, root: Path):
        self.root = root
        self._initialize(root)

    @_guarded
    def _initialize(self, root):
        check(root.is_absolute() and root == root.resolve() and root.name,
              "LOCAL_DIRECTORY")
        check(not {"CloudStorage", "Mobile Documents", "Dropbox"}.intersection(root.parts)
              and not any((p / ".git").exists() for p in (root, *root.parents))
              and Path(__file__).resolve().parents[2] not in (root, *root.parents),
              "CONTROLLED_DIRECTORY")
        local = Path("/private/tmp") if Path("/private/tmp").exists() else Path("/tmp")
        check(root.parent.stat().st_dev == local.stat().st_dev, "LOCAL_VOLUME")
        root.mkdir(mode=0o700, exist_ok=True)
        self.identity = _private(root, True)
        check(self.identity[0] == local.stat().st_dev, "LOCAL_VOLUME")
        with self._open(initial=True):
            pass

    @contextmanager
    def _open(self, initial=False):
        root = self.root
        check(root.resolve() == root and _private(root, True) == self.identity,
              "JOURNAL_DIRECTORY_CHANGED")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            check(os.path.samestat(os.fstat(fd), root.lstat()), "JOURNAL_DIRECTORY_CHANGED")
            names = set(os.listdir(fd))
            check(names <= {_DB, _MARK, _DB + "-journal"}, "JOURNAL_DIRECTORY_CONTENT")
            for name in names:
                _private(root / name)
            path = root / _DB
            if initial and not names:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL, 0o600))
            check(path.name in names or (initial and not names), "JOURNAL_MISSING")
            identity = _private(path)
            if not initial:
                check(identity == self.database and _MARK in names, "JOURNAL_CHANGED")
            self.database = identity
            check(_MARK not in names or path.stat().st_size > 0, "JOURNAL_EMPTY_FILE")
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
                db.execute("PRAGMA fullfsync=ON")
                db.execute("PRAGMA synchronous=EXTRA")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("BEGIN IMMEDIATE")
                with db:
                    schema = tuple(sql for sql, in db.execute(
                        "SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY rowid"))
                    if initial and _MARK not in names and not schema:
                        for statement in _SCHEMA:
                            db.execute(statement)
                    else:
                        check(schema == _SCHEMA, "JOURNAL_SCHEMA")
                    yield db
            if initial and _MARK not in names:
                os.close(os.open(root / _MARK, os.O_CREAT | os.O_EXCL, 0o600))
                os.fsync(fd)
        finally:
            os.close(fd)

    @_guarded
    def record(self, envelope: dict, payload: dict) -> dict:
        body = canonical({"envelope": envelope, "payload": payload})
        item = decode(body)
        slot = _inspect(**item)
        key = item["envelope"]["message_id"]
        with self._open() as db:
            window = _current()
            if window is not None and window.root == self.root:
                window.checkpoint(db)
            else:
                window = None
            seq, previous = _tail(db)
            prior = db.execute("SELECT seq, body, hash FROM receipts WHERE message=?",
                               (key,)).fetchone()
            if prior:
                check(prior[1] == body, "MESSAGE_CONFLICT")
                return dict(sequence=prior[0], digest=prior[2], duplicate=True)
            check(not db.execute("SELECT 1 FROM receipts WHERE slot=?", (slot,)).fetchone(),
                  "SLOT_CONFLICT")
            head = _hash(seq + 1, previous, body)
            db.execute("INSERT INTO receipts(message,slot,body,hash) VALUES(?,?,?,?)",
                       (key, slot, body, head))
            if window is not None:
                window.seq, window.head = seq+1, head
            return dict(sequence=seq + 1, digest=head, duplicate=False)

    def _audit(self, day=None, anchors=None):
        window = _current()
        if window is not None and window.root != self.root:
            window = None
        counts = dict.fromkeys(_TYPES, 0)
        runs, observed, withheld = set(), set(), set()
        pending = dict(anchors or {})
        n, head = 0, _GENESIS
        with self._open() as db:
            check(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                  "JOURNAL_INTEGRITY")
            if window is not None:
                window.checkpoint(db)
            for seq, key, slot, body, chain in db.execute("SELECT * FROM receipts ORDER BY seq"):
                check(seq == n + 1 and _hash(seq, head, body) == chain, "JOURNAL_CHAIN")
                n, head = seq, chain
                item = decode(body)
                e, p = item["envelope"], item["payload"]
                if head in pending:
                    check(pending.pop(head) == e["run_id"], "ANCHOR_RUN_MISMATCH")
                check(key == e["message_id"] and slot == (
                    _inspect(e, p) if window is None else window.inspect(seq, body, e, p)
                ), "JOURNAL_INDEX")
                kind = e["message_type"]
                if day is not None:
                    if kind == _FORECAST:
                        if p["target_session"] != day:
                            continue
                        pair = _slot(day, p["instrument_id"], p["slot_end"])
                        observed.add(pair)
                        if e["status"] != "READY" or e["is_backfill"] or e["missing_fields"]:
                            withheld.add(pair)
                    else:
                        stamp = p["detected_at"] if kind == "communicate.fault" else e["as_of"]
                        if instant(stamp).astimezone(ET).date().isoformat() != day:
                            continue
                counts[kind] += 1
                runs.add(e["run_id"])
            check((n, head) == _tail(db), "JOURNAL_TAIL")
        check(not pending, "JOURNAL_ROLLBACK")
        if anchors is not None:
            check((not n or head in anchors) and runs == set(anchors.values()), "UNSEALED_RUN")
        if window is not None:
            window.seq, window.head = n, head
        report = dict(counts=counts, run_count=len(runs), record_count=sum(counts.values()),
                      head=head, effective_sessions=0, backup_verified=False,
                      gaps=["INDEPENDENT_COPY_UNVERIFIED", "MATURE_REVIEW_REQUIRED"])
        return report, observed, withheld

    @_guarded
    def verify(self, *, anchors=None) -> dict:
        """If supplied, match every previous sealed run, including the newest journal head."""
        return self._audit(anchors=anchors)[0]

    @_guarded
    def reconcile(self, session: str, expected) -> dict:
        """Compare with externally supplied (instrument_id, slot_end) calendar grid."""
        grid = [_slot(session, *pair) for pair in expected]
        needed = set(grid)
        check(grid and len(grid) == len(needed), "EXPECTED_GRID")
        report, seen, withheld = self._audit(session)
        report.update(session=session, expected_count=len(grid), missing=sorted(needed - seen),
                      unexpected=sorted(seen - needed), withheld=sorted(withheld))
        for name in ("missing", "unexpected", "withheld"):
            if report[name]:
                report["gaps"].append(name.upper())
        if report["counts"]["communicate.fault"]:
            report["gaps"].append("FAULT_RECORDED")
        return report
