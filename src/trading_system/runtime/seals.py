"""Transaction receipts over immutable rows, including their SQL query keys.

An accidental edit, missing row, or truncated receipt chain must fail verification.
This is local integrity checking. It is not an external signature or backup.
"""
from __future__ import annotations

import hashlib

from ..core import canonical, check, decode, digest

TABLES = ("run", "jobs", "messages", "labels", "inputs", "imports", "pending")
GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS inputs(
  sha TEXT PRIMARY KEY, kind TEXT, symbol TEXT, day TEXT, stop TEXT, ready TEXT,
  data BLOB NOT NULL, UNIQUE(kind,symbol,day,stop,ready));
CREATE INDEX IF NOT EXISTS asof_feed ON inputs(kind,day,ready,symbol);
CREATE INDEX IF NOT EXISTS receipt_time ON inputs(kind,ready);
CREATE TABLE IF NOT EXISTS imports(
  ref TEXT PRIMARY KEY, kind TEXT, count INTEGER, errors TEXT);
CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY,day TEXT,symbol TEXT,
  start TEXT,base REAL,due TEXT);
CREATE INDEX IF NOT EXISTS due ON pending(due);
CREATE TABLE IF NOT EXISTS seals(
  seq INTEGER PRIMARY KEY, ends BLOB NOT NULL, previous TEXT NOT NULL, version TEXT NOT NULL);
"""


def _empty():
    return dict.fromkeys(TABLES, 0)


def _ends(db):
    return {t: db.execute(f"SELECT coalesce(max(rowid),0) FROM {t}").fetchone()[0] for t in TABLES}


def _version(db, seq, previous, start, end):
    check(end.keys() == start.keys() and end != start, "RECEIPT_RANGE")
    h = hashlib.sha256(canonical([seq, previous, start, end]))
    for table in TABLES:
        left = start[table]
        right = end[table]
        check(type(right) is int and right >= left, "RECEIPT_RANGE")
        if left == right:
            continue
        rows = db.execute(
            f"SELECT rowid,* FROM {table} WHERE rowid>? AND rowid<=? ORDER BY rowid", (left, right)
        )
        counter = left
        for row in rows:
            counter += 1
            check(row[0] == counter, "MISSING_JOURNAL_ROW")
            h.update(canonical([table, *[{"blob": digest(v)} if type(v) is bytes else v for v in row]]))
        check(counter == right, "MISSING_JOURNAL_ROW")
    return h.hexdigest()


def _height(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def begin(db):
    head = db.execute("SELECT seq,ends,version FROM seals ORDER BY seq DESC LIMIT 1").fetchone()
    seq, ends, previous = (head[0], decode(head[1]), head[2]) if head else (0, _empty(), GENESIS)
    check(_height(db) == seq, "MISSING_RECEIPT")
    if seq:
        check(ends == _ends(db), "UNSEALED_JOURNAL")
    else:
        # Compatibility is limited to the original empty / preview-only workspace.
        check(
            not db.execute("SELECT 1 FROM labels UNION ALL SELECT 1 FROM pending LIMIT 1").fetchone()
            and not db.execute(
                "SELECT 1 FROM messages WHERE topic NOT IN " "('selection','intake','preview') LIMIT 1"
            ).fetchone(),
            "UNSEALED_JOURNAL",
        )
    return seq, ends, previous


def commit(db, before):
    seq, start, previous = before
    end = _ends(db)
    if start == end:
        return
    seq += 1
    version = _version(db, seq, previous, start, end)
    db.execute("INSERT INTO seals VALUES (?,?,?,?)", (seq, canonical(end), previous, version))
    db.execute(f"PRAGMA user_version={seq}")


def verify(db):
    index, start, last = 0, _empty(), GENESIS
    for seq, raw, previous, version in db.execute("SELECT * FROM seals ORDER BY seq"):
        index += 1
        end = decode(raw)
        check(
            index == seq and previous == last and version == _version(db, seq, last, start, end),
            "RECEIPT_CHANGED",
        )
        start, last = end, version
    check(index > 0 and index == _height(db) and start == _ends(db), "MISSING_RECEIPT")
    for table in TABLES:
        check(
            db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == start[table], "JOURNAL_ROW_COUNT"
        )
    return {**start, "receipts": index}


def verify_terminal(db, counts):
    """A replay's final result must be the very last transaction, in its entirety."""
    row = db.execute("SELECT job,at,body FROM messages WHERE topic='result' AND id='final'").fetchone()
    if row is None:
        check(not db.execute("SELECT 1 FROM jobs WHERE id='seal/result'").fetchone(), "TERMINAL_MISSING")
        return
    job, at, raw = row
    before = decode(raw).get("before")
    check(
        isinstance(before, dict)
        and before.keys() == counts.keys()
        and job == "seal/result"
        and all(
            type(before[k]) is int and n == before[k] + int(k in ("jobs", "messages", "receipts"))
            for k, n in counts.items()
        ),
        "TERMINAL_COUNT",
    )
    check(
        db.execute("SELECT id,at FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone() == (job, at)
        and db.execute("SELECT topic,id FROM messages ORDER BY rowid DESC LIMIT 1").fetchone()
        == ("result", "final")
        and db.execute("SELECT count(*) FROM messages WHERE job=?", (job,)).fetchone() == (1,),
        "TERMINAL_MESSAGE",
    )
    previous = db.execute("SELECT ends FROM seals WHERE seq=?", (before["receipts"],)).fetchone()
    check(previous and decode(previous[0]) == {k: before[k] for k in TABLES}, "TERMINAL_TRANSACTION")
