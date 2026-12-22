"""Local QA only. Trace original access gaps separately from later targeted reads."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

import press_review
from archive_replay import LAST, _bytes, _load
from trading_system.core import SafeParser, canonical, check, decode
from trading_system.draft_original import load_original
from trading_system.intake import audit_article


def _followup(roots, files):
    """Use the exact archive route. This projection cannot issue an Agent 3 input."""
    root = roots[40]
    index = decode(_bytes(files, root / "登记索引.json"))
    check(index["business_use"] is False, "QA_ONLY")
    messages = {}
    for path in files:
        if path.parent != root / "communicate":
            continue
        raw = _bytes(files, path)
        env = decode(raw)
        key = env["message_type"]
        check(key not in messages, "DUPLICATE_MESSAGE")
        record = root / "records" / path.name
        data = _bytes(files, record)
        if key == "news.article":
            row = audit_article(raw, data, expected_ref="records/" + path.name,
                                route="qa", cutoff=env["as_of"], frozen_at=env["effective_from"])
            # The same single QA version and independent file pin. No new receipt,
            # processing permission, or claim that this is a complete revision chain.
            identity, revision = env["versions"]["data"].rsplit("@", 1)
            checked = load_original(data, sha256=files[record], article_id=identity,
                                    revision=int(revision))
            check(canonical(checked) == canonical(row), "QA_ORIGINAL_MISMATCH")
        else:
            row = decode(data)
        messages[key] = env, row
    check(set(messages) == {"news.article", "communicate.fault"}, "MISSING_GAP")
    msg, article = messages["news.article"]
    _, fault = messages["communicate.fault"]
    check(fault["state"] == "gap" and fault["affected_refs"] == [msg["message_id"]],
          "UNBOUND_GAP")
    return index["attempts"], msg, article


def _project(search, attempts, msg, article):
    """Record positions refer to original failed opens, never to search ranks."""
    check(search["business_use"] is False and not search["accepted"], "ORIGINAL_SCOPE")
    gaps = search["failed_opens"]
    check(all(v["result"] == "inaccessible" and v["body_read"] is False
              and v["business_use"] is False for v in gaps), "ORIGINAL_GAP")
    status = Counter(q["status"] for q in search["queries"])
    check(set(status) == {"displayed", "not_displayed"}, "QUERY_STATE")
    by_position, pending = {}, set()
    for attempt in attempts:
        i = attempt["position"]
        check(type(i) is int and 1 <= i <= len(gaps) and i not in by_position, "GAP_BINDING")
        if attempt["opened"] is False:
            check(attempt["result"] == "visible_story_other_publisher_and_title"
                  and attempt["ref"] is None, "MISSED_TARGET")
            by_position[i] = "unmatched"
            continue
        check(attempt["opened"] is True and attempt["result"] == "partial_example_only"
              and attempt["ref"] == msg["message_id"] and attempt["sha256"] == msg["snapshot_hash"]
              and attempt["publisher"] == article["publisher"]
              and article["title"] == gaps[i - 1]["title_as_shown"], "FOLLOWUP_IDENTITY")
        check(article["channel"] == "apple_news" and article["coverage"] == "partial"
              and article["evidence_level"] == "body" and article["admission"] == "pending"
              and msg["consumer"] == "qa" and msg["status"] == "REVIEW_REQUIRED", "PENDING_ONLY")
        pending.add((article["article_id"], article["revision"]))
        by_position[i] = "partial"
    outcomes = Counter(by_position.values())
    check(outcomes == {"partial": 1, "unmatched": 1}, "FOLLOWUP_COUNT")
    # Even a genuine partial read does not repair an earlier failed website visit.
    return {
        "scope": "local_qa_only",
        "search": {"queries": len(search["queries"]), "displayed": status["displayed"],
                   "not_displayed": status["not_displayed"],
                   "displayed_items": sum(q["visible_items"] for q in search["queries"])},
        "original_web": {"failed_opens": len(gaps), "remaining_gaps": len(gaps),
                         "without_followup": len(gaps) - len(by_position)},
        "apple_news": {"targeted": len(by_position), "unmatched_not_opened": outcomes["unmatched"],
                       "partial_body": outcomes["partial"], "pending_versions": len(pending)},
        "direction_eligible": False, "coverage_verified": False, "delivered": False,
    }


def _probes(search, attempts, msg, article):
    """Reject specific misuse of the real records in memory. No new registrations."""
    first, second = attempts
    visits = list(search["failed_opens"])
    matched = second["position"] - 1
    visits[matched] = dict(visits[matched], body_read=True)
    cases = (
        (dict(search, failed_opens=visits), attempts, msg, article, "ORIGINAL_GAP"),
        (dict(search, accepted=[msg["message_id"]]), attempts, msg, article, "ORIGINAL_SCOPE"),
        (search, [dict(first, ref=second["ref"]), second], msg, article, "MISSED_TARGET"),
        (search, [first, dict(second, position=first["position"])], msg, article, "GAP_BINDING"),
        (search, attempts, msg, dict(article, coverage="complete"), "PENDING_ONLY"),
        (search, attempts, msg, dict(article, admission="evidence"), "PENDING_ONLY"),
        (search, attempts, dict(msg, consumer="agent3"), article, "PENDING_ONLY"),
    )
    for *rows, reason in cases:
        try:
            _project(*rows)
        except ValueError as exc:
            check(str(exc) == reason, "WRONG_REJECTION")
        else:
            raise ValueError("MISUSE_NOT_REJECTED")
    return len(cases)


def replay(paths, receipt, expected):
    roots, files = _load(paths, receipt, expected)
    # Preserve the established semantic and historical identity checks, including
    # the lookup of each publisher, original position and independent fault.
    press_review.review(roots)
    search = decode(_bytes(files, roots[36] / "研究" / "覆盖缺口.json"))
    followup = _followup(roots, files)
    report = _project(search, *followup)
    report["misuse_rejections"] = _probes(search, *followup)
    check((roots, files) == _load(paths, receipt, expected), "ARCHIVE_CHANGED")
    return report


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs=LAST)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    args = parser.parse_args()
    try:
        result = replay(args.paths, args.receipts, args.receipt_sha256)
    except (OSError, ValueError, LookupError, TypeError, AssertionError, RuntimeError):
        parser.exit(1, "Source replay rejected. No results released.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
