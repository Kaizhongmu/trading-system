"""Local Communicate journal. Each task and all its messages commit together."""
from __future__ import annotations

from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
import os
import re
import sqlite3

from . import seals
from ..core import canonical, check, decode, digest, instant

WEIGHTS = dict(barrier=25, growth=15, profitability=15, maturity=15, demand_fit=20, rule40=10)


def ticker(value):
    check(type(value) is str and re.fullmatch(r"[A-Z][A-Z0-9]{0,7}(?:[.-][A-Z])?", value), "TICKER")
    return value


def selection(
    symbol,
    market,
    sector,
    peers=(),
    weights=None,
    category="",
    minutes=2,
    weeks=3,
    daily=None,
    signal=None,
    research=None,
    safety=None,
    candle=None,
):
    names = [ticker(x) for x in (symbol, market, sector)]
    check(len(set(names)) == 3 and type(peers) in (list, tuple) and len(peers) <= 50, "UNIVERSE")
    check(len({ticker(x) for x in peers} | set(names)) == len(peers) + 3, "PEERS")
    check(type(category) is str and len(category) <= 100, "CATEGORY")
    check(type(minutes) is int and minutes in (1, 2, 3, 6), "INTERVAL")
    check(type(weeks) is int and 1 <= weeks <= 52, "FREQUENCY")
    w = WEIGHTS.copy() if weights is None else weights
    check(
        type(w) is dict
        and w.keys() == WEIGHTS.keys()
        and all(type(x) in (int, float) and 0 <= x <= 100 for x in w.values())
        and sum(Fraction(str(x)) for x in w.values()) == 100,
        "WEIGHTS",
    )
    if daily is not None:
        from .daily_data import parameters

        parameters({"daily": daily})
    if signal is not None:
        from .signal_training import parameters

        parameters({"signal": signal})
    if candle is not None:
        from .candle_signal import parameters as candle_parameters

        candle_parameters({"candle": candle})
    if research is not None:
        from .research_policy import ResearchPolicy

        check(
            type(research) is dict and research.keys() <= ResearchPolicy.__dataclass_fields__.keys(),
            "RESEARCH_OPTIONS",
        )
        ResearchPolicy(**research)
    if safety is not None:
        from .guard import thresholds

        thresholds({"safety": safety})
    return dict(
        symbol=symbol,
        market=market,
        sector=sector,
        peers=list(peers),
        weights=w,
        category=category.strip(),
        minutes=minutes,
        weeks=weeks,
        daily=daily or {},
        **{
            k: v
            for k, v in (
                ("signal", signal),
                ("candle", candle),
                ("research", research),
                ("safety", safety),
            )
            if v is not None
        },
    )


def _legacy_label(book, topic, rowid, registered, data):
    """Only older prepare jobs stored the scheduled cutoff inside a delayed label."""
    from .clock import calendar, date_at, day_tasks

    cutoff = data["available_at"]
    check(
        topic in ("slot", "daily", "event_window")
        and "input_cutoff" not in data
        and 0 < (instant(registered) - instant(cutoff)).total_seconds() < 60,
        "LABEL_TIMESTAMP",
    )
    # Find the one verified transaction that actually wrote this label. A task
    # with a matching wall time elsewhere in the book does not suffice.
    db = book.conn
    if book.job:
        # The outer write transaction already holds the writer lock. Verify its
        # committed prefix separately, never the unsealed work in progress.
        previous = Book(book.root, book.mode, readonly=True)
        try:
            previous.conn.execute("BEGIN")
            row = previous.conn.execute(
                "SELECT topic,at,body FROM labels WHERE rowid=?", (rowid,)
            ).fetchone()
            check(row == (topic, registered, canonical(data)), "LABEL_TIMESTAMP")
            return _legacy_label(previous, topic, rowid, registered, data)
        finally:
            previous.close()
    book.verify()
    bounds = dict(jobs=0, labels=0, messages=0)
    for (raw,) in db.execute("SELECT ends FROM seals ORDER BY seq"):
        end = decode(raw)
        if end["labels"] >= rowid:
            break
        bounds = end
    else:
        raise ValueError("LABEL_TIMESTAMP")
    check(end["jobs"] == bounds["jobs"] + 1, "LABEL_TIMESTAMP")
    day = date_at(cutoff)
    dates = {s["session_date"]: s for s in calendar(day, day)}
    tasks = day_tasks(day, dates, 2, deploy=book.mode != "local")
    scheduled = next((t for t in tasks if t.name == "prepare" and t.when.isoformat() == cutoff), None)
    check(scheduled, "LABEL_TIMESTAMP")
    prior = db.execute(
        "SELECT m.body FROM jobs j JOIN messages m ON m.job=j.id "
        "WHERE j.rowid=? AND j.id=? AND j.at=? AND m.topic='task' AND m.id=j.id "
        "AND m.at=j.at AND m.seq>? AND m.seq<=?",
        (end["jobs"], scheduled.key, registered, bounds["messages"], end["messages"]),
    ).fetchone()
    check(prior, "LABEL_TIMESTAMP")
    notice = decode(prior[0])
    settled = notice.get("settled", {})
    count = {
        "slot": settled.get("minutes"),
        "daily": settled.get("daily"),
        "event_window": settled.get("events", {}).get("filled"),
    }[topic]
    check(
        notice.get("task") == "prepare"
        and notice.get("part") == scheduled.part
        and notice.get("target") == scheduled.target
        and notice.get("mode") == book.mode
        and (
            notice.get("status") in ("ESTIMATED", "NO_PRIOR")
            or (
                scheduled.part == "v2"
                and notice.get("status") == "NO_V1_BASELINE"
                and notice.get("fit") is False
                and notice.get("gaps") == ["REVISION_NEEDS_BASELINE"]
            )
        )
        and instant(notice["at"]) == instant(registered)
        and type(count) is int
        and count > 0
        and count
        == db.execute(
            "SELECT count(*) FROM labels WHERE rowid>? AND rowid<=? AND topic=?",
            (bounds["labels"], end["labels"], topic),
        ).fetchone()[0],
        "LABEL_TIMESTAMP",
    )
    return dict(data, input_cutoff=cutoff, available_at=registered)


class Book:
    def __init__(self, folder, mode, *, readonly=False):
        check(mode in ("local", "replay", "fixture"), "MODE")
        self.root = Path(folder)
        repo = Path(__file__).resolve().parents[3]
        check(repo not in (self.root.resolve(), *self.root.resolve().parents), "PRIVATE_OUTSIDE_REPO")
        if not readonly:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        check(
            not self.root.is_symlink()
            and self.root.stat().st_uid == os.getuid()
            and not self.root.stat().st_mode & 0o077,
            "PRIVATE_FOLDER",
        )
        path = self.root / "journal.sqlite3"
        check(
            not path.is_symlink()
            and (not path.exists() or (path.stat().st_uid == os.getuid() and path.stat().st_nlink == 1)),
            "UNSAFE_DATABASE",
        )
        self.job = self.at = None
        self.notices = None
        self.notice_pending = False
        self.notice_floor = None
        self.mode = mode
        from . import archived_replay

        if mode == "replay" and archived_replay.marked(self.root):
            check(readonly, "ARCHIVE_READ_ONLY")
            self.conn = archived_replay.connect(self.root)
        else:
            source = path.absolute().as_uri() + "?mode=ro" if readonly else path
            self.conn = sqlite3.connect(source, uri=readonly, isolation_level=None, timeout=15)
        self.conn.execute("PRAGMA trusted_schema=OFF")
        self.conn.execute("PRAGMA foreign_keys=ON")
        if readonly:
            self.conn.execute("PRAGMA query_only=ON")
            self._check_mode()
            return
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(
            """
        CREATE TABLE IF NOT EXISTS run(mode TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages(
          seq INTEGER PRIMARY KEY, job TEXT REFERENCES jobs(id), topic TEXT NOT NULL,
          id TEXT NOT NULL, at TEXT NOT NULL, body BLOB NOT NULL, version TEXT NOT NULL,
          UNIQUE(topic,id));
        CREATE INDEX IF NOT EXISTS by_time ON messages(topic,at,seq);
        CREATE TABLE IF NOT EXISTS labels(
          topic TEXT NOT NULL, id TEXT NOT NULL, at TEXT NOT NULL, body BLOB NOT NULL,
          PRIMARY KEY(topic,id), FOREIGN KEY(topic,id) REFERENCES messages(topic,id));
        """
            + seals.SCHEMA
        )
        try:
            with self.transaction():
                if not self.conn.execute("SELECT 1 FROM run").fetchone():
                    self.conn.execute("INSERT INTO run VALUES (?)", (mode,))
                self._check_mode()
        except BaseException:
            self.close()
            raise

    def _check_mode(self):
        check(self.conn.execute("SELECT mode FROM run").fetchall() == [(self.mode,)], "WRONG_ENVIRONMENT")

    @contextmanager
    def transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            before = seals.begin(self.conn)
            closed = self.mode == "replay" and self.read("result", "final") is not None
            marker = self.conn.total_changes
            yield
            check(not closed or self.conn.total_changes == marker, "REPLAY_SEALED")
            seals.commit(self.conn, before)
            self.conn.execute("COMMIT")
        except BaseException:
            self.notice_pending = False
            self.conn.rollback()
            raise
        if self.notice_pending:
            # Wake the sender only after both the message and its seal are durable.
            from .lifecycle import committed

            committed(self)

    def once(self, job, at, work):
        with self.transaction():
            t = instant(at).isoformat(timespec="microseconds")
            old = self.conn.execute("SELECT at FROM jobs WHERE id=?", (job,)).fetchone()
            if old:
                check(old[0] == t, "JOB_CLOCK_CONFLICT")
                return False
            self.conn.execute("INSERT INTO jobs VALUES (?,?)", (job, t))
            self.job, self.at = job, t
            try:
                work()
                if self.notice_pending:
                    self.notices.finalize(self)
            finally:
                self.notice_floor = None
                self.job = self.at = None
        return True

    def advance(self, at):
        """Move the current job's visibility forward without moving earlier receipts."""
        stamp = instant(at).isoformat(timespec="microseconds")
        check(self.job and stamp >= self.at, "BACKWARDS_JOB_CLOCK")
        self.at = stamp

    def send(self, topic, key, body):
        raw = canonical(body)
        check(type(body) is dict and self.job, "MESSAGE")
        version = digest(canonical([topic, key, self.at, body]))
        row = self.conn.execute(
            "INSERT INTO messages(job,topic,id,at,body,version) VALUES (?,?,?,?,?,?)",
            (self.job, topic, key, self.at, raw, version),
        )
        if self.notices is not None and self.notice_floor is None:
            self.notice_floor = row.lastrowid
        return version

    def label(self, topic, key, body):
        check(self.job and type(body) is dict, "LABEL")
        t = self.conn.execute("SELECT at FROM messages WHERE topic=? AND id=?", (topic, key)).fetchone()
        check(t and self.at >= t[0], "LABEL_BEFORE_SOURCE")
        self.conn.execute("INSERT INTO labels VALUES (?,?,?,?)", (topic, key, self.at, canonical(body)))

    def read(self, topic, key):
        row = self.conn.execute(
            "SELECT body FROM messages WHERE topic=? AND id=?", (topic, key)
        ).fetchone()
        return decode(row[0]) if row else None

    def training_parts(self, key):
        """Join the original learning and checkpoint messages at the training receipt.

        A previously stored content-addressed model or prior may be reused.
        A later job cannot complete the original task, even at the same wall time.
        """
        parts = self.conn.execute(
            """SELECT c.body, l.body, t.at, t.seq FROM messages t
               JOIN messages c ON c.topic='checkpoint' AND c.id=t.id AND c.job=t.job AND c.at<=t.at
               JOIN messages l ON l.topic='learning' AND l.id=t.id AND l.job=t.job AND l.at<=t.at
               WHERE t.topic='training' AND t.id=? AND t.job=t.id""",
            (key,),
        ).fetchone()
        if not parts:
            return None, None
        cp, learning, received, seq = parts
        cp, learning = decode(cp), decode(learning)
        for topic, field in (("model", "model"), ("prior", "card")):
            if not self.conn.execute(
                "SELECT 1 FROM messages WHERE topic=? AND id=? AND at<=? AND (job=? OR seq<?)",
                (topic, cp.get(field), received, key, seq),
            ).fetchone():
                return None, None
        return cp, learning

    def history(self, topic, at, limit=1):
        t = instant(at).isoformat(timespec="microseconds")
        rows = self.conn.execute(
            "SELECT body FROM messages WHERE topic=? AND at<=? " "ORDER BY at DESC,seq DESC LIMIT ?",
            (topic, t, limit),
        )
        return [decode(row[0]) for row in rows]

    def selection_revision(self, at=None):
        sql = "SELECT id FROM messages WHERE topic='selection'"
        params = ()
        if at is not None:
            sql += " AND at<=?"
            params = (instant(at).isoformat(timespec="microseconds"),)
        row = self.conn.execute(sql + " ORDER BY at DESC,seq DESC LIMIT 1", params).fetchone()
        return row[0] if row else "empty"

    def select_if_current(self, at, config, expected):
        """Compare against the cursor inside BEGIN IMMEDIATE, including same-clock A→B→A."""
        check(self.mode in ("local", "fixture"), "LOCAL_SELECTION_ONLY")
        data = selection(**config)
        key = (
            digest(canonical([at, data]))
            if expected == "empty"
            else digest(canonical(["selection/2", expected, at, data]))
        )

        def save():
            check(
                self.selection_revision() == expected == self.selection_revision(at), "SELECTION_CHANGED"
            )
            self.send("selection", key, data)

        self.once("select/" + key, at, save)
        check(self.selection_revision() == key, "SELECTION_CHANGED")
        return key

    def select(self, at, **settings):
        config = selection(**settings)
        key = digest(canonical([at, config]))
        return self.once("select/" + key, at, lambda: self.send("selection", key, config))

    def close(self):
        self.conn.close()

    def latest(self, topic, at):
        return next(iter(self.history(topic, at)), None)

    def outcome(self, topic, rowid, registered, raw, *, strict=False):
        data = decode(raw)
        if strict or (topic in ("daily", "event_window", "slot") and "available_at" in data):
            check("available_at" in data, "LABEL_TIMESTAMP")
            if instant(data["available_at"]).isoformat(timespec="microseconds") != registered:
                try:
                    return _legacy_label(self, topic, rowid, registered, data)
                except ValueError as exc:
                    if strict or str(exc) != "LABEL_TIMESTAMP":
                        raise
                    # An unproven old timestamp cannot supply a training or
                    # scoring target. The individual result reports the error.
                    return None
        return data

    def recorded(self, topic, key, at):
        row = self.conn.execute(
            "SELECT rowid,at,body FROM labels WHERE topic=? AND id=? AND at<=?",
            (topic, key, instant(at).isoformat(timespec="microseconds")),
        ).fetchone()
        if row:
            return self.outcome(topic, *row, strict=True)

    def rows(
        self, topic, at, *, labeled=None, after=None, descending=False, limit=-1, include_rejected=False
    ):
        """A feature-only query never joins a target table."""
        t = instant(at).isoformat(timespec="microseconds")
        fields = "m.id,m.body"
        table = "messages m"
        params = []
        condition = ""
        if labeled is not None:
            fields += ",l.rowid,l.at,l.body"
            table += " LEFT JOIN labels l ON l.id=m.id AND l.topic=m.topic AND l.at<=?"
            params.append(t)
            condition += " AND l.id IS " + ("NOT NULL" if labeled else "NULL")
        params.extend([topic, t])
        if after:
            params.append(instant(after).isoformat(timespec="microseconds"))
            condition += " AND m.at>=?"
        order = "DESC" if descending else "ASC"
        params.append(limit)
        sql = (
            f"SELECT {fields} FROM {table} WHERE m.topic=? AND m.at<=?{condition}"
            f" ORDER BY m.at {order}, m.seq {order} LIMIT ?"
        )
        for key, body, *label in self.conn.execute(sql, params):
            value = self.outcome(topic, *label) if label and label[0] else None
            if labeled is True and value is None and not include_rejected:
                continue
            yield key, decode(body), value

    def unsettled(self, topic, at):
        """Write queue only. Never use a later label as a feature or write it twice."""
        check(self.job, "SETTLEMENT_OUTSIDE_JOB")
        t = instant(at).isoformat(timespec="microseconds")
        return [
            (key, decode(body))
            for key, body in self.conn.execute(
                "SELECT m.id,m.body FROM messages m WHERE m.topic=? AND m.at<=? AND NOT EXISTS "
                "(SELECT 1 FROM labels l WHERE l.topic=m.topic AND l.id=m.id) ORDER BY m.at,m.seq",
                (topic, t),
            )
        ]

    def has(self, job):
        return bool(self.conn.execute("SELECT 1 FROM jobs WHERE id=?", (job,)).fetchone())

    def verify(self):
        if self.conn.in_transaction:
            return self._verify()
        self.conn.execute("BEGIN")
        try:
            return self._verify()
        finally:
            self.conn.rollback()

    def _verify(self):
        check(
            self.conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            and not self.conn.execute("PRAGMA foreign_key_check").fetchall(),
            "BROKEN_JOURNAL",
        )
        for topic, key, stamp, data, version in self.conn.execute(
            "SELECT topic,id,at,body,version FROM messages"
        ):
            check(digest(canonical([topic, key, stamp, decode(data)])) == version, "MESSAGE_CHANGED")
        from .integrity import require_environment

        bar_ref = None
        if self.mode == "replay":
            from .bar_replay import study_receipts, check_origin

            plan = self.read("plan", "plan") or {}
            bar_ref, origins = study_receipts(plan)
        for sha, raw in self.conn.execute("SELECT sha,data FROM inputs"):
            check(digest(raw) == sha, "INPUT_CHANGED")
            row = decode(raw)
            require_environment(row, self.mode, bar_ref=bar_ref)
            if bar_ref is not None:
                check_origin(row, origins, plan["as_of"])
        counts = seals.verify(self.conn)
        if self.mode == "replay":
            seals.verify_terminal(self.conn, counts)
        return counts
