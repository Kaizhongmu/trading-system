"""Read the private upstream-clock export for historical inspection only.

The later inventory authenticates earlier Skill1 registrations. It cannot
prove transport latency, a second reader's decision or permission to trade.
Neither an inventory timestamp nor publication advances a registration.
"""
from __future__ import annotations

from collections import Counter
import os
from pathlib import Path
import re

from ..core import canonical, check, decode, digest, instant
from ..intake import audit_article, complete_article
from ..news_routes import APPLE, WEB, _MAGAZINES
from ..replay_news import available
from ..shadow_exchange import private_dir, private_read
from .research_sources import _https

_ROUTES = {"apple_news": APPLE, "publisher_website": WEB, "issuer_ir": WEB}
_ARTICLE = (
    "article_id",
    "revision",
    "publisher",
    "channel",
    "published_at",
    "time_precision",
    "first_seen_at",
    "admission",
    "evidence_level",
    "claim_type",
    "coverage",
    "credibility",
    "duplicate_of",
    "missing_fields",
)
_ENVELOPE = (
    "message_id",
    "producer",
    "consumer",
    "message_type",
    "as_of",
    "ingested_at",
    "generated_at",
    "effective_from",
    "valid_until",
    "status",
    "reason_codes",
    "versions",
    "is_backfill",
    "is_shadow",
    "review_ref",
    "approval_ref",
)
_LIMITS = [
    "DECLARED_CLOCK_ONLY",
    "NO_BODY_DIGEST",
    "NO_INDEPENDENT_REVIEW",
    "NO_EVENT_PERMISSION",
    "NO_PREDICTION_PERMISSION",
]


def _pinned(path, pin):
    # private_read also supports unpinned reads. Archive indexes may not opt out.
    check(type(pin) is str and re.fullmatch("[a-f0-9]{64}", pin), "ARCHIVE_PIN")
    return private_read(path, pin)


def _batch_pins(root, batch, pin):
    check(re.fullmatch(r"\d{4}-\d{2}-\d{2}-R[1-9][0-9]*", batch), "ARCHIVE_BATCH")
    raw = _pinned(root / batch / "SHA256SUMS", pin)
    pins = {}
    for line in raw.decode("utf-8").splitlines():
        sha, _, name = line.partition("  ")
        check(name and name not in pins and re.fullmatch("[a-f0-9]{64}", sha), "ARCHIVE_PINS")
        pins[name] = sha
    return pins


def _registration(row, root, pins):
    batch = row["batch"]
    key = f"{row['article_id']}@{row['revision']}.json"
    check(not any(ch in key for ch in ("/", "\\", "\0")), "ARCHIVE_ID")

    def source(folder, name, pin):
        path = f"{folder}/{key}"
        check(row[name] == f"{batch}/{path}" and pins.get(path) == row[pin], "ARCHIVE_LINK")
        return _pinned(root / batch / path, row[pin])

    packet = source("communicate", "envelope_path", "envelope_sha256")
    data = source("records", "record_path", "source_sha256")
    stamp = row["available_at"]
    env = decode(packet)
    article = audit_article(
        packet, data, expected_ref=f"records/{key}", route=row["consumer"], cutoff=stamp, frozen_at=stamp
    )
    check(
        available(row) == instant(env["effective_from"])
        and article["available_at"] == row["article_available_at"]
        and env["available_at"] == row["envelope_available_at"]
        and all(row[k] == article[k] for k in _ARTICLE)
        and all(row[k] == env[k] for k in _ENVELOPE),
        "ARCHIVE_ORIGINAL",
    )
    for field in ("source_url", "source_record_ref"):
        value = article[field]
        check(row[field + "_sha256"] == (digest(value.encode()) if value else None), "ARCHIVE_SOURCE")
    complete = env["consumer"] == "skill2" and complete_article(env, article)
    excluded = [
        code
        for code, condition in (
            ("OTHER_ROUTE", env["consumer"] != "skill2"),
            ("NOT_READY", env["status"] != "READY"),
            ("INCOMPLETE", not complete_article(env, article)),
        )
        if condition
    ]
    check(
        row["consumer"] in ("skill2", "qa")
        and row["actual_skill2_eligible"] is complete
        and row["skill2_exclusions"] == excluded
        and article["admission"] == "evidence"
        and article["evidence_level"] == "body"
        and article["time_precision"] == "exact"
        and not article["duplicate_of"]
        and all(
            row[k] is False
            for k in ("event_eligible", "approved_for_prediction", "formal_review", "full_text_stored")
        ),
        "ARCHIVE_SCOPE",
    )
    method = article["channel"]
    check(method in _ROUTES, "ARCHIVE_METHOD")
    if _ROUTES[method] == APPLE:
        check(article["publisher"].replace("’", "'") in _MAGAZINES, "ARCHIVE_PUBLISHER")
    else:
        _https(article["source_url"])
    # Keep the original receipt pin distinct from the absent body digest.
    # No source paths, URLs, claims or article text cross the inspection boundary.
    return dict(
        kind="archive_article",
        archive_only=True,
        observation_only=True,
        channel=_ROUTES[method],
        method=method,
        title=article["title"],
        available_at=stamp,
        registered_at=stamp,
        actual_skill2_eligible=complete,
        approved_for_prediction=False,
        event_eligible=False,
        usable=False,
        limitations=[*_LIMITS, *excluded],
        **{
            k: row[k]
            for k in (
                "article_id",
                "revision",
                "publisher",
                "published_at",
                "first_seen_at",
                "article_available_at",
                "envelope_available_at",
                "ingested_at",
                "coverage",
                "consumer",
                "status",
                "missing_fields",
                "source_sha256",
                "envelope_sha256",
                "evidence_level",
                "time_precision",
                "credibility",
            )
        },
    )


def checked_archives(archive_root, *, at):
    """Check existing records against the adjacent private original batches, as of at."""
    end = instant(at)
    root = Path(os.path.abspath(archive_root))
    proof = root / "上游时间取证-01"
    if not proof.exists() and not proof.is_symlink():
        return []
    private_dir(root)
    manifest = decode(private_read(proof / "manifest.json"))
    check(manifest["version"] == "upstream-clock-01", "ARCHIVE_VERSION")
    raw = _pinned(proof / "evidence.jsonl", manifest["files"]["evidence.jsonl"])
    lines = raw.splitlines()
    check(len(set(lines)) == len(lines) == manifest["counts"]["evidence"], "ARCHIVE_COUNT")
    rows = [r for r in map(decode, lines) if instant(r["available_at"]) <= end]
    if not rows:
        return []
    # Never follow an absolute source path provided by the imported manifest.
    originals = private_dir(root.parent / "上游研究")
    check(manifest["root"] == str(originals), "ARCHIVE_ROOT")
    index = _pinned(proof / "articles.jsonl", manifest["files"]["articles.jsonl"])
    check(set(lines) <= set(index.splitlines()), "ARCHIVE_SUBSET")
    batches = {r["batch"]: r["manifest_sha256"] for r in manifest["batches"]}
    check(len(batches) == len(manifest["batches"]), "ARCHIVE_BATCHES")
    pins, results, observed = {}, [], set()
    for row in sorted(rows, key=lambda r: (instant(r["available_at"]), r["source_sha256"])):
        batch = row["batch"]
        check(batches[batch] == row["batch_manifest_sha256"], "ARCHIVE_BATCH_PIN")
        if batch not in pins:
            pins[batch] = _batch_pins(originals, batch, batches[batch])
        item = _registration(row, originals, pins[batch])
        key = item["article_id"], item["revision"]
        check(key not in observed, "ARCHIVE_DUPLICATE")
        observed.add(key)
        results.append(item)
    return results


def archive_item(record):
    eligible = (
        record["consumer"] == "skill2"
        and record["status"] == "READY"
        and record["coverage"] == "complete"
        and record["missing_fields"] == []
    )
    check(
        record["archive_only"] is True
        and record["observation_only"] is True
        and record["channel"] == _ROUTES[record["method"]]
        and record["consumer"] in ("skill2", "qa")
        and record["actual_skill2_eligible"] is eligible
        and record["evidence_level"] == "body"
        and record["time_precision"] == "exact"
        and record["limitations"][: len(_LIMITS)] == _LIMITS
        and all(re.fullmatch("[a-f0-9]{64}", record[k]) for k in ("source_sha256", "envelope_sha256"))
        and record["usable"] is record["event_eligible"] is record["approved_for_prediction"] is False
        and instant(record["published_at"])
        <= instant(record["first_seen_at"])
        <= instant(record["article_available_at"])
        <= instant(record["ingested_at"])
        <= instant(record["envelope_available_at"])
        <= instant(record["registered_at"])
        == instant(record["available_at"]),
        "ARCHIVE_DISPLAY",
    )
    return dict(
        ref=digest(canonical(record)),
        **{
            k: record[k]
            for k in (
                "channel",
                "method",
                "publisher",
                "title",
                "published_at",
                "first_seen_at",
                "article_available_at",
                "registered_at",
                "coverage",
                "consumer",
                "status",
                "actual_skill2_eligible",
                "missing_fields",
                "limitations",
                "article_id",
                "revision",
                "usable",
                "archive_only",
            )
        },
    )


def archive_display(items):
    """A separate inspection column. Never contribute to current coverage or claims."""
    items.sort(key=lambda r: (instant(r["registered_at"]), r["ref"]), reverse=True)
    counts = Counter(r["channel"] for r in items)
    return dict(
        items=items,
        count=len(items),
        by_channel={k: counts[k] for k in (APPLE, WEB)},
        skill2_complete=sum(r["actual_skill2_eligible"] is True for r in items),
        qa_only=sum(r["consumer"] == "qa" for r in items),
    )
