"""Read-only QA replay of real, independently pinned local work requests."""
from __future__ import annotations

from trading_system.core import SafeParser
import json
import os
import re

from pathlib import Path
from statistics import median
from time import perf_counter
from urllib.parse import unquote

from upstream_summary import HANDOFF, LAST, SUMS, contents, identity, inventory, private_file, receipts
from trading_system.collection import ReadRequest, plan
from trading_system.core import canonical, check, decode, digest, instant
from trading_system.intake import EvidenceIndex, audit_article


def _load(paths, receipt, expected):
    check(len(paths) == LAST and all(not p.is_symlink() for p in [*paths, receipt]), "ARCHIVE")
    roots = [p.resolve(strict=True) for p in paths]
    receipt = receipt.resolve(strict=True)
    check(len(set(roots)) == LAST and all(p not in receipt.parents for p in roots), "ROOTS")
    pins = receipts(private_file(receipt.parent, receipt.name), expected)
    files = {}
    for i, (root, pair) in enumerate(zip(roots, pins), 1):
        inventory(root, i, pair)
        raw = private_file(root, SUMS)
        identity(raw, private_file(root, HANDOFF), pair)
        for name, sha in {**contents(raw), HANDOFF: pair[1]}.items():
            files[root / name] = sha
    return roots, files


def _bytes(files, p):
    check(p in files and p.parent.resolve(strict=True) == p.parent, "UNLISTED_INPUT")
    raw = private_file(p.parent, p.name)
    check(digest(raw) == files[p], "ARCHIVE_CHANGED")
    return raw


def _workload(roots, files):
    tasks = []
    envelopes = {root / "communicate" for root in roots}
    records = {root / "records" for root in roots}
    for p in files:
        if p.suffix != ".md":
            continue
        doc = _bytes(files, p).decode()
        for link in re.findall(r"\]\(([^)]+)\)", doc):
            target = Path(os.path.normpath(p.parent / unquote(link)))
            if target.parent in records and target.suffix == ".json":
                check(target in files, "UNRESOLVED_LINK")
                tasks.append(target)
    # Match only original received Skill1 records. Never upgrade a QA route.
    index = {}
    for f in files:
        if f.parent not in envelopes:
            continue
        env = decode(_bytes(files, f))
        if env["message_type"] == "news.article":
            path = f.parent.parent / "records" / f.name
            check(env["payload_ref"] == "records/" + f.name and path in files, "PATH_BINDING")
            check(env["consumer"] in ("qa", "skill2"), "Q02_SCOPE")
            index[path] = f
    return [p for p in tasks if p in index], index


def _read(files, index, path):
    raw = _bytes(files, index[path])
    env = decode(raw)
    check(instant(env["as_of"]) <= instant(env["effective_from"]), "ARCHIVE_CLOCK")
    data = _bytes(files, path)
    row = audit_article(raw, data, expected_ref="records/" + path.name, route=env["consumer"],
                        cutoff=env["as_of"], frozen_at=env["effective_from"])
    # Exact version, reviewed message, evidence scope and route, without displaying text.
    return (files[index[path]], digest(data), digest(canonical(row)), row["admission"],
            row["coverage"], row["revision"], env["consumer"], bool(row["duplicate_of"]))


def _shared(files, index, tasks):
    # The read source is a local controlled archive. Work is just retrieval
    # of one exact frozen object, not a request for a fresh publisher page.
    groups = plan(ReadRequest(str(i), "controlled_archive", "local_qa", str(p),
                              files[p], files[index[p]]) for i, p in enumerate(tasks))
    answers = [None] * len(tasks)
    for group in groups:
        answer = _read(files, index, tasks[int(group.request.origin)])
        for origin in group.origins:
            answers[int(origin)] = answer
    check(all(answers), "REQUEST_DROPPED")
    return answers, len(groups)


def _reject_swaps(files, index):
    """Tamper with actual routed bytes in memory. No writes or live delivery."""
    tested = set()
    for p, path in index.items():
        original, data = _bytes(files, path), _bytes(files, p)
        env, row = decode(original), decode(data)
        route = env["consumer"]
        if route in tested or row["admission"] != "evidence":
            continue
        sha = digest(data)
        auth = (route, row["publisher"], row["channel"], row["source_record_ref"],
                digest(original), sha)
        altered = canonical(dict(env, consumer="agent3", status="PARTIAL",
                                 reason_codes=["PARTIAL_COVERAGE"]))
        for changed, reason in ((original, "ARTICLE_ROUTE"), (altered, "SOURCE_NOT_APPROVED")):
            try:
                EvidenceIndex([(changed, data, env["payload_ref"])], cutoff=env["as_of"],
                              frozen_at=env["effective_from"], verified_bodies={sha},
                              conflicts=(), authorized_sources={auth})
            except ValueError as exc:
                check(str(exc) == reason, "WRONG_REJECTION")
                continue
            raise ValueError("QA_OR_REROUTE_ACCEPTED")
        tested.add(route)
        if tested == {"qa", "skill2"}:
            return
    raise ValueError("MISSING_ROUTE_PROBE")


def compare(paths, receipt, expected, repeats):
    check(type(repeats) is int and repeats > 0, "REPEATS")
    start = perf_counter()
    roots, files = _load(paths, receipt, expected)
    work, index = _workload(roots, files)
    check(work, "NO_ARTICLE_REFERENCES")
    _reject_swaps(files, index)
    # Validate the full intake once outside the timed comparison. Both paths
    # get a warmed filesystem and the same compiled schema validators.
    catalog = {p: _read(files, index, p) for p in index}
    expected_rows = [catalog[p] for p in work]
    setup = perf_counter() - start
    baseline, pooled = [], []
    unique = len(set(work))
    for i in range(repeats):
        for shared in (bool(i % 2), not bool(i % 2)):
            start = perf_counter()
            if shared:
                actual, count = _shared(files, index, work)
                pooled.append(perf_counter() - start)
                check(count == unique, "REQUEST_IDENTITY")
            else:
                actual = [_read(files, index, p) for p in work]
                baseline.append(perf_counter() - start)
            check(actual == expected_rows, "REPLAY_DIVERGED")
    start = perf_counter()
    check((roots, files) == _load(paths, receipt, expected), "ARCHIVE_CHANGED")
    return {"validated_registrations": len(catalog), "links": len(work), "reads": unique,
            "repeated_reads_avoided": len(work) - unique, "matched": len(expected_rows),
            "setup_seconds": round(setup, 4), "recheck_seconds": round(perf_counter() - start, 4),
            "rounds": repeats, "per_link_seconds": baseline, "pooled_seconds": pooled,
            "median_seconds": [median(baseline), median(pooled)],
            "scope": "local_frozen_references_only", "delivered": False}


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs=LAST)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--repeats", type=int, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.paths, args.receipts, args.receipt_sha256, args.repeats)))
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RuntimeError):
        parser.exit(1, "Local QA replay rejected. No results released.\n")


if __name__ == "__main__":
    main()
