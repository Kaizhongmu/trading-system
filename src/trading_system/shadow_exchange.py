"""Local shadow exchange. Typed M0 handoffs; no network, order, or production route."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import stat

from .core import ET, canonical, check, decode, digest, instant, validate
from .intake import publication_order


# Each message has one sender and one addressed recipient. No labels in this process.
_ROUTES = {
    "markets.session": ("calendar", ("data", "agent3", "part1", "part2")),
    "markets.bar": ("data", ("agent3", "part1")),
    "news.article": ("skill1", ("agent3",)),
    "news.score": ("agent2", ("review",)),
    "news.observation": ("agent3", ("review",)),
    "communicate.fault": ("monitor", ("coordinator",)),
    "communicate.quality": ("coordinator", ("part2", "review")),
    "predictions.forecast": ("part2", ("review",)),
    "communicate.view": ("review", ("local_desk",)),
}
_PERSIST = {"communicate.fault", "communicate.quality", "predictions.forecast", "communicate.view"}


def timestamp():
    return datetime.now(ET).isoformat(timespec="microseconds")


def private_dir(root: Path, *, create=False):
    """Caller chooses a local, non-repository root. Never repair permissions on input."""
    check(root.is_absolute() and root == root.resolve()
          and not {"Mobile Documents", "CloudStorage", "Dropbox"}.intersection(root.parts)
          and not any((p / ".git").exists() for p in (root, *root.parents))
          and Path(__file__).resolve().parents[2] not in (root, *root.parents), "LOCAL_DIRECTORY")
    if create:
        root.mkdir(mode=0o700)
    info = root.lstat()
    check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
          and stat.S_IMODE(info.st_mode) == 0o700, "PRIVATE_DIRECTORY")
    return root


def private_read(path: Path, expected=None):
    private_dir(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
              and stat.S_IMODE(info.st_mode) == 0o600, "PRIVATE_INPUT")
        raw = handle.read()
    check(len(raw) == info.st_size and (expected is None or digest(raw) == expected), "INPUT_PIN")
    return raw


def store_new(path: Path, raw: bytes):
    private_dir(path.parent)
    check(type(raw) is bytes and raw, "EMPTY_OBJECT")
    fd = os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    pin = digest(raw)
    check(private_read(path, pin) == raw, "LOCAL_WRITE")
    return pin


def inspect_packet(envelope, payload, *, role, run_id, now):
    """Check identity, hash, clocks and permissions before exposing any local payload."""
    validate("communicate.envelope", envelope)
    e = envelope
    kind = e["message_type"]
    check(kind in _ROUTES and e["is_shadow"] and e["run_id"] == run_id
          and e["consumer"] == role and _ROUTES[kind][0] == e["producer"]
          and role in _ROUTES[kind][1], "SHADOW_ROUTE")
    pin = digest(canonical(payload))
    check(pin == e["snapshot_hash"] and e["payload_ref"] == "local:" + pin, "PAYLOAD_PIN")
    validate(kind, payload)
    check(instant(e["as_of"]) <= instant(e["generated_at"]) <= instant(e["ingested_at"])
          <= instant(e["available_at"]) <= instant(e["effective_from"]) <= instant(now)
          and (e["valid_until"] is None or instant(now) < instant(e["valid_until"])), "EXCHANGE_CLOCK")
    if kind in ("markets.session", "markets.bar", "news.article"):
        check(instant(payload["available_at"]) <= instant(e["as_of"]), "LATE_INPUT")
    if kind == "news.article":
        publication_order(payload)
        check(e["status"] == "REVIEW_REQUIRED" and e["missing_fields"] == payload["missing_fields"],
              "ARTICLE_SCOPE")
    if kind == "news.score":
        check(payload["mode"] == "preview" and not payload["precision_eligible"], "SCORE_SCOPE")
    if kind == "news.observation":
        check(e["as_of"] == payload["as_of"] and all(n["direction"] is None for n in payload["news"]),
              "OBSERVATION_SCOPE")
    if kind == "predictions.forecast":
        check(e["status"] == payload["kind"] == "NO_PREDICTION"
              and payload["reason_codes"] == e["reason_codes"]
              and instant(payload["slot_end"]) <= instant(payload["observed_at"]) <= instant(e["as_of"])
              and payload["quality_ref"] == e["quality_ref"], "SHADOW_STOP_ONLY")
    return kind


class Exchange:
    """Validated in-process bytes, no caller-owned mutable records or global queue."""

    def __init__(self, *, run_id, calendar_version, versions, journal):
        self.run_id = run_id
        self._calendar = calendar_version
        self._versions = canonical(versions)
        self._journal = journal
        self._packets = {}
        self._keys = {}
        self._notices = {}

    def send(self, producer, consumer, kind, payload, *, as_of, key, reasons=(),
             status="READY", quality=None, dependencies=(), inputs=(), missing=()):
        check(kind in _ROUTES and type(key) is str and key.strip(), "MESSAGE_SCOPE")
        identity = (producer, consumer, kind, key)
        mid = "msg-" + digest(canonical((self.run_id, *identity)))
        check(all(dep in self._packets for dep in dependencies), "MISSING_PARENT")
        data = canonical(payload)
        sha = digest(data)
        args = canonical([sha, as_of, reasons, status, quality, dependencies, inputs, missing])
        if mid in self._keys:
            check(self._keys[mid] == args, "MESSAGE_CONFLICT")
            return mid
        stamp = timestamp()
        envelope = dict(
            message_id=mid, run_id=self.run_id, parent_run_id=None, producer=producer,
            consumer=consumer, message_type=kind, schema_version="0.1.0",
            payload_ref="local:"+sha, snapshot_hash=sha, as_of=as_of, available_at=stamp,
            generated_at=stamp, ingested_at=stamp, effective_from=stamp, valid_until=None,
            time_zone=ET.key, calendar_version=self._calendar, versions=decode(self._versions),
            input_snapshot_refs=list(inputs), status=status, reason_codes=list(reasons),
            missing_fields=list(missing), quality_ref=quality, is_backfill=False, is_shadow=True,
            review_ref=None, approval_ref=None, depends_on=list(dependencies))
        checked = decode(data)
        inspect_packet(envelope, checked, role=consumer, run_id=self.run_id, now=stamp)
        if kind in _PERSIST:
            self._journal.record(envelope, checked)
        self._packets[mid] = canonical(envelope), data
        self._keys[mid] = args
        return mid

    def receive(self, mid, role, kind):
        check(mid in self._packets, "MISSING_PARENT")
        raw, body = self._packets[mid]
        e, p = decode(raw), decode(body)
        check(e["message_id"] == mid and e["message_type"] == kind, "WRONG_MESSAGE")
        inspect_packet(e, p, role=role, run_id=self.run_id, now=timestamp())
        return p

    def notice(self, report):
        """Review-only attachments, never a way to send a model or training input."""
        raw = canonical(report)
        ref = "review-" + digest(raw)
        self._notices[ref] = raw
        return ref

    def projection(self, view_id):
        """Render only notices explicitly bound by this run's read-only view."""
        view = self.receive(view_id, "local_desk", "communicate.view")
        check(view["mode"] in ("unavailable", "degraded"), "REVIEW_MODE")
        out = []
        for ref in view["notice_refs"]:
            raw = self._notices[ref]
            check("review-" + digest(raw) == ref, "NOTICE_PIN")
            out.append(decode(raw))
        return out

    def export(self):
        """Controlled replay archive. No identifiers or content are emitted to stdout."""
        return canonical(dict(run_id=self.run_id,
                              messages=[dict(envelope=decode(e), payload=decode(p))
                                        for e, p in self._packets.values()],
                              notices={k: decode(v) for k, v in self._notices.items()}))
