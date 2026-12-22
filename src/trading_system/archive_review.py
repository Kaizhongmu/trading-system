"""One local QA pass over independently pinned, already routed registrations.

No file access, articles, credentials, display projections or release tokens.
The caller authenticates and locks archive membership, root and original names.
Every revisit must supply both freshly reread originals from that same scope.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from typing import NamedTuple

from .core import canonical, check, digest
from .intake import _audit, complete_article


class Scope(NamedTuple):
    batch_hash: str
    expected_ref: str
    route: str
    cutoff: str
    frozen_at: str
    envelope_hash: str
    payload_hash: str

    def __repr__(self):
        return "Scope(<local>)"


class Review(NamedTuple):
    envelope_hash: str
    payload_hash: str
    normalized_hash: str
    recorded_admission: str
    coverage: str
    revision: int
    route: str
    duplicate: bool
    complete_receipt: bool


def _originals(scope, envelope, payload):
    check(type(scope) is Scope and scope.route in ("qa", "skill2"), "ARCHIVE_ROUTE")
    check(all(type(v) is str and v.strip() for v in scope)
          and len(scope.batch_hash) == 64 and set(scope.batch_hash) <= set("0123456789abcdef"),
          "ARCHIVE_SCOPE")
    check(digest(envelope) == scope.envelope_hash and digest(payload) == scope.payload_hash,
          "ARCHIVE_BYTES")


def _first_review(scope, envelope, payload):
    _originals(scope, envelope, payload)
    env, row = _audit(envelope, payload, expected_ref=scope.expected_ref, route=scope.route,
                      cutoff=scope.cutoff, frozen_at=scope.frozen_at)
    check(env["as_of"] == scope.cutoff and env["effective_from"] == scope.frozen_at,
          "ARCHIVE_CLOCK")
    return Review(scope.envelope_hash, scope.payload_hash, digest(canonical(row)),
                  row["admission"], row["coverage"], row["revision"], scope.route,
                  bool(row["duplicate_of"]), complete_article(env, row))


@contextmanager
def review_pass(items):
    """Yield a lookup for this pass only. Invalid input closes the entire pass.

    Each item is (Scope, original envelope bytes, original payload bytes).
    A lookup receives a Scope and a no-argument reader returning the two fresh
    originals. No fallback, self-registration, disk cache or global state.
    """
    table = {}
    try:
        for scope, envelope, payload in items:
            answer = _first_review(scope, envelope, payload)
            check(scope not in table, "ARCHIVE_DUPLICATE")
            table[scope] = answer
        check(table, "EMPTY_REVIEW")
        del items, scope, envelope, payload

        def lookup(key: Scope, reread: Callable[[], tuple[bytes, bytes]]) -> Review:
            try:
                check(type(key) is Scope and key in table, "ARCHIVE_MISS")
                _originals(key, *reread())
                return table[key]
            except Exception:
                table.clear()
                raise

        yield lookup
    finally:
        table.clear()
