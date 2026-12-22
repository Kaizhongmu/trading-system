"""In-process, single-sheet supplements. Never reconstruct a missing decision from a projection."""
from __future__ import annotations

from threading import Lock

from .core import check, instant
from .editorial import _source_gaps, _text
from .editorial_review import (Answer, Approval, _index, _initial, _inspect, _problem,
                               _project, answer_digest)


def _clock(value):
    check(_text(value), "EDITORIAL_SUPPLEMENT_CLOCK")
    return instant(value)


def _recheck(task, previous, start, end):
    """Recheck the private answer, original completion and all accepted proofs each time."""
    if previous.issue not in (None, "AWAITING_REVIEW"):
        return
    answer, proof = previous.answer, previous.proof
    check(answer.task is task and (proof is None or proof.task is task)
          and previous.pin == answer_digest(answer)
          and _problem(task, answer, proof, start, end) == previous.issue,
          "EDITORIAL_SUPPLEMENT_STATE")


def _merge(task, prior, answer, approval, start, last, end, as_of):
    if prior.issue == "NO_ANSWER":
        check(answer is not None, "ORPHAN_EDITORIAL_REVIEW")
        check(last < _clock(answer.completed_at) <= end, "EDITORIAL_SUPPLEMENT_CLOCK")
    else:
        check(prior.issue == "AWAITING_REVIEW" and answer is None and approval is not None,
              "EDITORIAL_SUPPLEMENT_LOCKED")
        answer = prior.answer
    if approval is not None:
        check(last < _clock(approval.reviewed_at) <= end, "EDITORIAL_SUPPLEMENT_CLOCK")
    new = _inspect(task, answer, approval, start, end, retain=True, received_at=as_of)
    check(new.issue is None or (approval is None and new.issue == "AWAITING_REVIEW"),
          "EDITORIAL_SUPPLEMENT_INVALID")
    return new


_SESSION_FACTORY = object()


class _Session:
    """Single writer. A failed update publishes nothing and cannot enlarge any deadline."""

    def __init__(self, work, answers, approvals, originals, as_of, content, registration, freeze,
                 *, _factory=None):
        # Only review_session may initialize a fresh instance under the sheet lock.
        check(_factory is _SESSION_FACTORY and not hasattr(self, "_lock")
              and work._session_lock.locked() and not work._session_opened,
              "EDITORIAL_SESSION_FACTORY")
        self._lock = Lock()
        self._work = work
        self._deadlines = tuple(map(_clock, (content, registration, freeze)))
        limit, close, frozen = self._deadlines
        check(limit <= close <= frozen and _clock(as_of) <= close
              and all(instant(src.available_at) <= limit for src in work._sources.values()),
              "EDITORIAL_SUPPLEMENT_CUTOFF")
        self._gaps = _source_gaps(work._sources, originals)
        self._gaps.update(work._gaps)
        entries, end = _initial(work._rows, work.tasks, self._gaps, answers, approvals,
                                as_of, retain=True)
        self._commit(entries, end)

    def _commit(self, entries, end):
        work = self._work
        result = _project(work._rows, work.tasks, self._gaps, entries, end, self._deadlines)
        self._entries, self._end, self._result = entries, end, result
        return result

    @property
    def result(self):
        return self._result

    def __getstate__(self):
        raise TypeError("LOCAL_EDITORIAL_SESSION")

    def supplement(self, answers, *, approvals, originals, as_of):
        """Submit only new fields or proofs, never edit or resend a prior answer."""
        with self._lock:
            work = self._work
            start, end = instant(work._rows[0].as_of), _clock(as_of)
            check(self._end < end <= self._deadlines[1], "EDITORIAL_SUPPLEMENT_CLOCK")
            check(not _source_gaps(work._sources, originals),
                  "EDITORIAL_SUPPLEMENT_ORIGINALS")
            live = {id(t) for t in work.tasks}
            supplied = _index(answers, Answer, live)
            signed = _index(approvals, Approval, live)
            check(supplied or signed, "EMPTY_EDITORIAL_SUPPLEMENT")
            next_entries = self._entries.copy()
            for task in work.tasks:
                prior = self._entries[task]
                _recheck(task, prior, start, self._end)
                if task in supplied or task in signed:
                    next_entries[task] = _merge(task, prior, supplied.get(task), signed.get(task),
                                                start, self._end, end, as_of)
            return self._commit(next_entries, end)
