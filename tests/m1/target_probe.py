"""One-target metadata matching only. No AX, article data, network or queue timing.

Run with PYTHONPATH=src python3 -B -S tests/m1/target_probe.py from the project root.
"""
import gc
import json
from statistics import median
import sys
from timeit import Timer
import tracemalloc

from trading_system.collection import ReadRequest
from trading_system.core import check
from trading_system.targets import _match_visible, locate


ROUNDS = 8
CALLS = 40


def _case(size, version):
    cards = tuple(dict(publisher="p", title=f"h{i}", target_ref=f"r{i}", version_ref=version)
                  for i in range(size))
    request = ReadRequest("a", channel="apple_news", state_ref="s", screen_ref="frame",
                          query="q", **cards[size // 2])
    return request, cards


def _paths(request, cards):
    # Prepare both inputs before timing. Each call receives a new one-shot iterator.
    targets = [dict(origin=request.origin, publisher=request.publisher, title=request.title,
                    target_ref=request.target_ref, version_ref=request.version_ref,
                    state_ref=request.state_ref)]

    def indexed():
        result = locate(screen_ref=request.screen_ref, query=request.query,
                        cards=iter(cards), targets=targets)
        if result.groups:
            match, = result.groups
            return match.request.target_ref, match.request.version_ref
        return None

    def single():
        return _match_visible(request, iter(cards))

    return indexed, single


def _verify(request, cards):
    i = len(cards) // 2
    item = cards[i]
    expected = request.target_ref, request.version_ref
    other = dict(item, version_ref="other")
    conflict = dict(item, publisher="other")
    cases = (
        (cards, expected),
        (cards[:i] + cards[i + 1:], None),
        (cards + (item,), expected),
        (cards + (conflict,), None),
        ((conflict,) + cards, None),
        (cards + (dict(item, title="other"),), None),
        (cards + (other,), expected if request.version_ref else None),
        (cards[:i] + (other,) + cards[i + 1:],
         None if request.version_ref else (request.target_ref, "other")),
    )
    for rows, want in cases:
        indexed, single = _paths(request, rows)
        check(indexed() == single() == want, "TARGET_PROBE_MISMATCH")
    return len(cases)


def _peak(call):
    # Clear interpreter free lists symmetrically. Trace one call only, excluding
    # input construction. This measures Python allocations, not process RSS.
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        call()
        return tracemalloc.get_traced_memory()[1] - before
    finally:
        tracemalloc.stop()


def _measure(request, cards):
    calls = _paths(request, cards)
    timers = [Timer(call) for call in calls]
    times, peaks = ([], []), ([], [])
    # Alternate the first method equally. Do not time under tracemalloc.
    for turn in range(ROUNDS):
        for i in (turn % 2, 1 - turn % 2):
            times[i].append(timers[i].timeit(number=CALLS) * 1e6 / CALLS)
    for turn in range(ROUNDS):
        for i in (turn % 2, 1 - turn % 2):
            peaks[i].append(_peak(calls[i]))
    result = dict(cards=len(cards), pinned=request.version_ref is not None)
    for i, name in enumerate(("locate", "match_visible")):
        result[name] = dict(median_us=round(median(times[i]), 3),
                            median_peak_bytes=median(peaks[i]))
    return result


def probe():
    check(not tracemalloc.is_tracing(), "RUN_WITHOUT_ALLOCATION_TRACING")
    cases = [_case(n, version) for n in (8, 48, 256) for version in (None, "v")]
    checks = sum(_verify(*case) for case in cases)
    return dict(scope="metadata_matching_only", python=sys.version.split()[0],
                equivalence_checks=checks, rounds=ROUNDS, calls_per_timing=CALLS,
                calls_per_peak=1, results=[_measure(*case) for case in cases])


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
