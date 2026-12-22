"""Local Skill1 work planning after a confirmed read. Never executes a model or creates a message."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, fields
import re
from threading import Lock
from typing import NamedTuple, Optional

from .core import canonical, check, digest, instant
from .triage import Target


def _text(value):
    if type(value) is not str or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


@dataclass(frozen=True, repr=False)
class Material:
    """One verified article within a physical receipt, not the entire response."""

    batch_ref: str
    leader: str
    attempt: int
    record_ref: str
    article_ref: str
    publisher: str
    channel: str
    target_ref: str
    version_ref: Optional[str]
    state_ref: str
    title: str
    sha256: str
    level: str
    time_precision: str
    published_at: Optional[str]
    first_seen_at: str
    available_at: str

    def __post_init__(self):
        check(all(_text(v) for k, v in vars(self).items()
                  if k not in ("attempt", "version_ref", "published_at"))
              and type(self.attempt) is int and self.attempt in (1, 2)
              and (self.version_ref is None or _text(self.version_ref))
              and re.fullmatch("[0-9a-f]{64}", self.sha256)
              and self.level in ("headline", "lead", "body"), "EDITORIAL_SOURCE")
        check(self.time_precision in ("unknown", "approximate", "exact")
              and (self.published_at is None or _text(self.published_at))
              and (self.published_at is not None) == (self.time_precision == "exact"),
              "EDITORIAL_PUBLICATION")
        seen = instant(self.first_seen_at)
        check(seen <= instant(self.available_at)
              and (self.published_at is None or instant(self.published_at) <= seen),
              "EDITORIAL_SOURCE_CLOCK")

    @property
    def key(self):
        return self.record_ref, self.article_ref


@dataclass(frozen=True, repr=False)
class EditorialRequest:
    """An independent processing scope, bound to one target and one article."""

    position: int
    target: Target
    source: Material
    as_of: str
    method_ref: str
    permission_ref: str
    fields: tuple[str, ...]
    title_exemption_ref: Optional[str] = None

    def __post_init__(self):
        check(type(self.position) is int and self.position >= 0 and type(self.target) is Target
              and type(self.source) is Material and _text(self.method_ref) and _text(self.permission_ref)
              and _text(self.as_of) and instant(self.source.available_at) <= instant(self.as_of),
              "EDITORIAL_SCOPE")
        check(type(self.fields) is tuple and self.fields
              and all(_text(k) and k in ("translated_title", "domains", "body") for k in self.fields)
              and len(set(self.fields)) == len(self.fields)
              and ("body" not in self.fields or self.source.level == "body"), "EDITORIAL_FIELDS")
        exempt = self.title_exemption_ref
        check((exempt is None and "translated_title" in self.fields)
              or (_text(exempt) and "translated_title" not in self.fields), "EDITORIAL_TRANSLATION")


@dataclass(frozen=True, repr=False)
class RowPick:
    """Applicant input only. Row indexes the closed reading ledger, never a screen or task."""
    row: int
    record_ref: str
    article_ref: str
    method_ref: str
    permission_ref: str
    fields: tuple[str, ...]
    title_exemption_ref: Optional[str] = None


class FieldTask(NamedTuple):
    """One field, one exact scope. Positions index the editorial sheet, not the reading queue."""
    field: str
    positions: tuple[int, ...]
    scope_sha256: str

    def __repr__(self):
        return "<local field task>"


def _data(value, cls):
    """Check names before attribute access, even for sparse or modified input records."""
    check(type(value) is cls and type(vars(value)) is dict, "EDITORIAL_FIELD_SET")
    pairs = tuple(vars(value).items())
    check(all(type(k) is str for k, _ in pairs), "EDITORIAL_FIELD_SET")
    data = dict(pairs)
    check(data.keys() == {f.name for f in fields(cls)}, "EDITORIAL_FIELD_SET")
    return data


def _copy(row):
    data = _data(row, EditorialRequest)
    target = _data(data["target"], Target)
    check(all(v is None or _text(v) for v in target.values()), "EDITORIAL_TARGET")
    data["target"] = Target(**target)
    data["source"] = Material(**_data(data["source"], Material))
    return EditorialRequest(**data)


def _table(rows, cls):
    check((type(rows) is tuple or type(rows) is list) and rows
          and all(type(r) is cls for r in rows), "EDITORIAL_SHEET")
    return tuple(rows)


def _exact(rows):
    return tuple(_copy(r) for r in _table(rows, EditorialRequest))


def _from_rows(pins, picks, *, materials, approved, originals, batch_ref, as_of):
    """Rebuild only the application. Approval is an independent full sheet, never a lookup."""
    check(picks is not approved and _text(as_of), "EDITORIAL_PERMISSION")
    sources = {}
    for item in _table(materials, Material):
        src = Material(**_data(item, Material))
        check(src.key not in sources, "EDITORIAL_MATERIAL")
        sources[src.key] = src

    rows, used = [], set()
    for item in _table(picks, RowPick):
        data = _data(item, RowPick)
        position = data.pop("row")
        key = data.pop("record_ref"), data.pop("article_ref")
        check(type(position) is int and position >= 0 and all(map(_text, key)), "EDITORIAL_PICK")
        pin = pins.get(position)
        check(pin is not None and pin.position == position and pin.record_ref == key[0],
              "EDITORIAL_RECEIPT")
        check(key in sources, "EDITORIAL_MATERIAL")
        rows.append(EditorialRequest(position, pin.target, sources[key], as_of, **data))
        used.add(key)
    check(used == sources.keys(), "EDITORIAL_MATERIAL")
    return _prepare(pins, rows, approved=approved, originals=originals,
                    batch_ref=batch_ref, as_of=as_of)


def _source_gaps(sources, originals):
    """Rehash once per distinct original in this pass. Never keep the bytes."""
    check(type(originals) is dict, "EDITORIAL_ORIGINALS")
    items = tuple(originals.items())
    check(all(type(k) is tuple and len(k) == 2 and all(map(_text, k)) for k, _ in items),
          "EDITORIAL_ORIGINALS")
    originals = dict(items)
    gaps = {}
    for key, expected in sources.items():
        raw = originals.get(key)
        if raw is None:
            gaps[key] = "NO_ORIGINAL"
        elif type(raw) is not bytes or not raw.strip() or digest(raw) != expected.sha256:
            gaps[key] = "ORIGINAL_MISMATCH"
    return gaps


def _authorize(pins, rows, batch_ref, as_of):
    seen, sources = set(), {}
    revisions, publications, earliest = {}, {}, {}
    for row in rows:
        pin, src = pins.get(row.position), row.source
        check(pin is not None and pin.target == row.target and row.as_of == as_of
              and src.batch_ref == batch_ref and pin.position == row.position
              and (pin.leader, pin.attempt, pin.record_ref, pin.observed_version)
              == (src.leader, src.attempt, src.record_ref, src.version_ref), "EDITORIAL_RECEIPT")
        t = pin.target
        check((src.publisher, src.channel, src.target_ref, src.state_ref)
              == (t.publisher, t.channel, t.target_ref, t.state_ref)
              and (t.version_ref is None or t.version_ref == src.version_ref)
              and (t.title is None or t.title == src.title), "EDITORIAL_SOURCE_SCOPE")
        key = row.position, src.article_ref
        check(key not in seen, "REPEATED_EDITORIAL_ITEM")
        seen.add(key)
        check(sources.setdefault(src.key, src) == src, "EDITORIAL_CONFLICT")
        if src.version_ref is not None:
            version = src.publisher, src.channel, src.target_ref, src.version_ref, src.article_ref
            # A version pin detects conflicts across receipts. It never grants
            # permission to combine them or fill unknown times from another row.
            fixed = src.sha256, src.title
            check(revisions.setdefault(version, fixed) == fixed, "EDITORIAL_CONFLICT")
            observed = instant(src.first_seen_at)
            earliest[version] = min(observed, earliest.get(version, observed))
            if src.published_at is not None:
                when = instant(src.published_at)
                check(publications.setdefault(version, when) == when, "EDITORIAL_CONFLICT")
    check(all(when <= earliest[v] for v, when in publications.items()), "EDITORIAL_CONFLICT")
    return sources


def _prepare(pins, requests, *, approved, originals, batch_ref, as_of):
    """Only confirmed reads supply actual observed editions, leaders and source outcomes."""
    check(_text(batch_ref) and _text(as_of) and requests is not approved, "EDITORIAL_PERMISSION")
    rows = _exact(requests)
    check(rows == _exact(approved), "EDITORIAL_PERMISSION")
    sources = _authorize(pins, rows, batch_ref, as_of)
    gaps = _source_gaps(sources, originals)
    by_field = {}
    for i, row in enumerate(rows):
        if row.source.key in gaps:
            continue
        for field in row.fields:
            # No crossing leaders, physical reads, methods or processing permissions.
            key = (field, row.source.key, row.method_ref, row.permission_ref, row.title_exemption_ref)
            by_field.setdefault(key, []).append(i)

    # Bind the exact checked request list once. No bodies or private source text in a task.
    stamp = digest(canonical([asdict(r) for r in rows]))
    tasks = tuple(FieldTask(k[0], tuple(indices), digest(canonical([stamp, k[0], indices])))
                  for k, indices in by_field.items())
    return _Work(rows, sources, tasks, gaps)


class _Work:
    """In-process index only. No permission to access bytes or send a task."""

    def __init__(self, rows, sources, tasks, gaps):
        self._sources = sources
        self._rows = rows
        self._tasks = tasks
        self._gaps = gaps
        self._session_lock = Lock()
        self._session_opened = False

    def __getstate__(self):
        raise TypeError("LOCAL_EDITORIAL_WORK")

    @property
    def tasks(self):
        return self._tasks

    def summary(self):
        return dict(requests=len(self._rows), originals=len(self._sources),
                    requested_fields=sum(len(r.fields) for r in self._rows),
                    held_fields=sum(len(r.fields) for r in self._rows if r.source.key in self._gaps),
                    planned_fields=len(self._tasks),
                    by_field=dict(Counter(t.field for t in self._tasks)),
                    original_gaps=dict(Counter(self._gaps.values())),
                    registered=False, delivered=False)

    def review(self, answers, *, approvals, originals, as_of):
        from .editorial_review import _review
        # A missing or changed original cannot be filled by a later result.
        gaps = _source_gaps(self._sources, originals)
        gaps.update(self._gaps)
        return _review(self._rows, self._tasks, gaps, answers, approvals, as_of)

    def review_session(self, answers, *, approvals, originals, as_of, content_cutoff,
                       registration_cutoff, frozen_at):
        """Start one coordinator-only review with fixed deadlines. Legacy review stays stateless."""
        from .editorial_supplement import _SESSION_FACTORY, _Session
        with self._session_lock:
            check(not self._session_opened, "EDITORIAL_SESSION_EXISTS")
            session = _Session(self, answers, approvals, originals, as_of,
                               content_cutoff, registration_cutoff, frozen_at,
                               _factory=_SESSION_FACTORY)
            self._session_opened = True
            return session
