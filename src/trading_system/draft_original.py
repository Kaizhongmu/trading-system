"""Local checks of independently pinned draft bytes. No envelope or registration."""
from __future__ import annotations

from .core import check, decode, digest, instant, validate
from .intake import _revision, usable_claims


def _version(row):
    check(type(row) is dict and type(row["revision"]) is int and row["revision"] > 0
          and all(type(row[k]) is str and row[k].strip() for k in ("article_id", "publisher"))
          and not any(c in row["article_id"] for c in "/\\\0"), "DRAFT_ID")
    seen = instant(row["first_seen_at"])
    check(seen <= instant(row["available_at"]) and
          (row["published_at"] is None or instant(row["published_at"]) <= seen), "DRAFT_CLOCK")


def _fields(row, article_id, revision):
    """Apply intake's payload checks without constructing a placeholder envelope."""
    _version(row)
    check(type(article_id) is str and type(revision) is int
          and (row["article_id"], row["revision"]) == (article_id, revision), "DRAFT_ID")
    check(all(row[k].strip() for k in ("title", "source_record_ref", "channel"))
          and usable_claims(row), "DRAFT_TEXT")


def load_original(raw, *, sha256, article_id, revision) -> dict:
    """Check the independent pin before decoding. Never return the parser's diagnostics."""
    try:
        check(type(raw) is bytes and type(sha256) is str and digest(raw) == sha256, "DRAFT_HASH")
        row = decode(raw)
        validate("news.article", row)
        _fields(row, article_id, revision)
        return row
    except Exception:
        # Parser and schema exceptions can contain the original data or local paths.
        raise ValueError("DRAFT_ORIGINAL") from None


def check_history(current, previous) -> None:
    """Require all earlier independently loaded versions, in their supplied order.

    The verifier separately confirms which version is current at the cutoff.
    A contiguous prefix cannot establish that no later correction is known.
    """
    try:
        check(type(previous) in (list, tuple), "DRAFT_CHAIN")
        prior = None
        for row in (*previous, current):
            _version(row)
            check(prior is None or row["article_id"] == prior["article_id"], "DRAFT_CHAIN")
            _revision(row, prior)
            prior = row
    except (ValueError, KeyError, TypeError, OverflowError):
        raise ValueError("DRAFT_HISTORY") from None
