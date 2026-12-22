"""Read-only QA replay of real, independently pinned local work requests."""
from __future__ import annotations

import json
import os
import re

from pathlib import Path
from statistics import median
from time import perf_counter
from urllib.parse import unquote

from upstream_summary import HANDOFF, LAST, SUMS, contents, identity, inventory, private_file, receipts
from trading_system.archive_review import Scope, review_pass
from trading_system.collection import ReadRequest, plan
from trading_system.core import SafeParser, canonical, check, decode, digest, instant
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
            row["coverage"], row["revision"], env["consumer"], bool(row["duplicate_of"]),
            env["status"] == "READY" and row["coverage"] == "complete"
            and not (env["missing_fields"] or row["missing_fields"]))


def _originals(files, index, scopes):
    for path, envelope in index.items():
        raw = _bytes(files, envelope)
        env = decode(raw)
        scope = Scope(files[path.parent.parent / HANDOFF], "records/" + path.name,
                      env["consumer"], env["as_of"], env["effective_from"],
                      files[envelope], files[path])
        scopes[path] = scope
        yield scope, raw, _bytes(files, path)


def _shared(files, index, tasks, *, lookup=None, scopes=None):
    # The read source is a local controlled archive. Work is just retrieval
    # of one exact frozen object, not a request for a fresh publisher page.
    groups = plan(ReadRequest(str(i), "controlled_archive", "local_qa", str(p),
                              files[p], files[index[p]]) for i, p in enumerate(tasks))
    answers = [None] * len(tasks)
    for group in groups:
        path = tasks[int(group.request.origin)]
        if lookup is None:
            answer = _read(files, index, path)
        else:
            answer = lookup(scopes[path], lambda: (_bytes(files, index[path]), _bytes(files, path)))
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


def _reject_stale_reviews(files, index):
    """Use one verified pair in memory. Only rejection cases change inputs."""
    path = next(iter(index))
    original = next(_originals(files, {path: index[path]}, {}))
    scope, envelope, payload = original

    def reread():
        return _bytes(files, index[path]), _bytes(files, path)

    def rejected(lookup, key, read, reason):
        try:
            lookup(key, read)
        except ValueError as exc:
            check(str(exc) == reason, "WRONG_REVIEW_REJECTION")
            return
        raise ValueError("STALE_REVIEW_ACCEPTED")

    other = "qa" if scope.route == "skill2" else "skill2"
    probes = [(scope._replace(**{k: v}), reread, "ARCHIVE_MISS") for k, v in (
        ("batch_hash", digest(b"")), ("expected_ref", scope.expected_ref + " "),
        ("route", other), ("cutoff", scope.cutoff + " "), ("frozen_at", scope.frozen_at + " "),
        ("envelope_hash", digest(envelope + b" ")), ("payload_hash", digest(payload + b" ")))]
    probes.extend(((scope, lambda: (envelope + b" ", payload), "ARCHIVE_BYTES"),
                   (scope, lambda: (envelope, payload + b" "), "ARCHIVE_BYTES")))
    for key, read, reason in probes:
        with review_pass([original]) as lookup:
            rejected(lookup, key, read, reason)
            rejected(lookup, scope, reread, "ARCHIVE_MISS")
    with review_pass([original]) as lookup:
        lookup(scope, reread)
    rejected(lookup, scope, reread, "ARCHIVE_MISS")
    return 2 * len(probes) + 1


def _measure_calls(files, index, work, scopes, lookup, expected_rows):
    """Count real invocations in separate, untimed passes without changing the reader."""
    from cProfile import Profile
    from trading_system.core import validate

    observed = {}
    for name, review in (("pooled", None), ("indexed", lookup)):
        profile = Profile()
        actual, count = profile.runcall(_shared, files, index, work, scopes=scopes, lookup=review)
        check(actual == expected_rows and count == len(set(work)), "REPLAY_DIVERGED")
        measured = {v.code: v.callcount for v in profile.getstats()}
        observed[name] = {"original_reads": measured.get(_bytes.__code__, 0),
                          "schema_checks": measured.get(validate.__code__, 0)}
        check(observed[name]["original_reads"] == 2 * count, "ORIGINAL_READ_COUNT")
    return observed


def compare(paths, receipt, expected, repeats, *, measure_calls=False):
    check(type(repeats) is int and repeats > 0, "REPEATS")
    start = perf_counter()
    roots, files = _load(paths, receipt, expected)
    work, index = _workload(roots, files)
    check(work, "NO_ARTICLE_REFERENCES")
    _reject_swaps(files, index)
    rejected = _reject_stale_reviews(files, index)
    # Warm the same archive and schema validators. Build the transient index
    # during its initial complete pass. Control answers come from the original
    # independent, per-link reader, never from the index under test.
    scopes, expected_rows = {}, None
    baseline, pooled, revisited = [], [], []
    unique = len(set(work))
    with review_pass(_originals(files, index, scopes)) as lookup:
        setup = perf_counter() - start
        for i in range(repeats):
            start = perf_counter()
            actual = [_read(files, index, p) for p in work]
            baseline.append(perf_counter() - start)
            if expected_rows is None:
                expected_rows = actual
            check(actual == expected_rows, "REPLAY_DIVERGED")
            for indexed in (bool(i % 2), not bool(i % 2)):
                start = perf_counter()
                actual, count = _shared(files, index, work, scopes=scopes,
                                        lookup=lookup if indexed else None)
                (revisited if indexed else pooled).append(perf_counter() - start)
                check(count == unique, "REQUEST_IDENTITY")
                check(actual == expected_rows, "REPLAY_DIVERGED")
        calls = (_measure_calls(files, index, work, scopes, lookup, expected_rows)
                 if measure_calls else None)
    start = perf_counter()
    check((roots, files) == _load(paths, receipt, expected), "ARCHIVE_CHANGED")
    return {"validated_registrations": len(scopes), "links": len(work), "reads": unique,
            "repeated_reads_avoided": len(work) - unique, "matched": len(expected_rows),
            "setup_seconds": round(setup, 4), "recheck_seconds": round(perf_counter() - start, 4),
            "rounds": repeats, "per_link_seconds": baseline, "pooled_seconds": pooled,
            "median_seconds": [median(baseline), median(pooled)],
            "indexed_seconds": revisited, "indexed_median_seconds": median(revisited),
            "review_rejections": rejected, "untimed_calls": calls,
            "scope": "local_frozen_references_only", "delivered": False}


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs=LAST)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--repeats", type=int, required=True)
    parser.add_argument("--measure-calls", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.paths, args.receipts, args.receipt_sha256, args.repeats,
                                 measure_calls=args.measure_calls)))
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RuntimeError):
        parser.exit(1, "Local QA replay rejected. No results released.\n")


if __name__ == "__main__":
    main()
