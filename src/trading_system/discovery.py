"""Bound a live, independently authorized initial observation. No GUI or I/O."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .collection import AXView, _ObservedViews, _batch_deadline, _deadline, _number, _present
from .core import check
from .targets import _locate, _observation_pair, _results_surface
from .triage import Target, _planned


class _Expired(Exception):
    pass


class _LostSurface(ValueError):
    pass


class _InvalidClock(ValueError):
    pass


class _Guard:
    """Carry the same monotonic clock through observation, binding and ticket issue."""

    def __init__(self, clock, source_start, options):
        self._clock = clock
        self.last = options["batch_started"]
        self.batch_end = _batch_deadline(self.last, options["batch_seconds"],
                                         options["source_seconds"], options["retries"])
        self.source_end = _deadline(source_start, options["source_seconds"])
        # The initial scan can still belong to a joint review. Honor its
        # earliest cutoff for every action until transfer. The queue then
        # uses the selected publisher's unchanged original start.
        # A handed-off foreground keeps the original observation history along
        # with the clock. There is no history shared by independent work orders.
        self.views = clock.views if type(clock) is _Guard else _ObservedViews()
        if type(clock) is _Guard:
            self.source_end = min(self.source_end, clock.source_end)
            self.batch_end = min(self.batch_end, clock.batch_end)
        self.watch = clock.watch if type(clock) is _Guard else None
        self.cards = 0
        self._review_timing = None
        self.empty = False
        self._count_fault = False
        self._unverified_row = False
        self.seen = set()
        self.screen = None

    def __call__(self):
        try:
            now = self._clock()
        except Exception:
            raise _InvalidClock("DISCOVERY_CLOCK") from None
        if not _number(now) or now < self.last:
            raise _InvalidClock("DISCOVERY_CLOCK")
        self.last = now
        return now

    def check(self):
        if self() >= min(self.source_end, self.batch_end):
            raise _Expired
        if self.watch is not None and not self.watch.intact():
            raise _LostSurface("AX_SURFACE")

    def foreground_failed(self, cause):
        # A source timeout alone says nothing about the state of another
        # window. A simultaneous observation fault does invalidate the lane.
        return (self.empty or self._count_fault or self._unverified_row
                or not isinstance(cause, _Expired))

    def stream(self, cards, tracked, *, view, batch, state):
        from .ax_cards import _items
        observed = _items(cards, view, self.views, batch, state, self._raw)
        return self._track(observed, tracked)

    def _track(self, observed, tracked):
        for row in observed:
            self.views.track(row)
            if type(row) is dict and row.get("target_ref") in tracked:
                self.seen.add(row["target_ref"])
            yield row

    def _raw(self, cards, total):
        self.check()
        check(not isinstance(cards, (str, bytes, dict)), "AX_CARDS")
        before = self.cards
        it = iter(cards)
        while True:
            self.check()
            try:
                row = next(it)
            except StopIteration:
                self.empty = self.cards == before
                self._count_fault = total is not None and self.cards - before != total
                self.check()
                # The raw screen wrapper reports the first missing position.
                check(total is not None or not self.empty, "AX_EMPTY_SCREEN")
                return
            self.cards += 1
            self._count_fault = total is not None and self.cards - before > total
            # A newly returned row could contradict an earlier independent
            # publisher. At cutoff neither inspect it nor export a prefix.
            self._unverified_row = self.views._seen is not None
            self.check()
            self._unverified_row = False
            yield row


@dataclass(frozen=True, repr=False)
class Discovery:
    targets: tuple
    approved: frozenset
    verified: tuple
    missing: tuple
    ambiguous: tuple
    held: dict
    report: dict
    clock: _Guard


def _scope(targets, approved, origins, missing, ambiguous, starts, options):
    planned = _planned(targets)
    check(type(origins) in (tuple, list) and origins and len(set(origins)) == len(origins)
          and set(origins) <= planned.keys(), "DISCOVERY_TARGETS")
    chosen = tuple(planned[key] for key in origins)
    prior = (*missing, *ambiguous)
    check(len(prior) == len(set(prior)) and not set(prior).intersection(origins)
          and all(key in planned and planned[key] in approved for key in prior), "CONFLICTING_MATCH")
    first = chosen[0]
    check(first.query and all(t in approved and t.channel == "apple_news" and not t.fallback_for
          and (t.publisher, t.query, t.state_ref) == (first.publisher, first.query, first.state_ref)
          for t in chosen), "DISCOVERY_SCOPE")
    check(len({t.screen_ref for t in chosen if t.screen_ref is not None}) <= 1
          and _present(options["ax_window_ref"]) and _present(options["ax_tab_ref"]), "AX_SURFACE")
    check(first.publisher in starts and starts.keys() <= {t.publisher for t in targets if t in approved}
          and all(_number(v) for v in starts.values()), "SOURCE_START")
    return chosen


def _surface(view, first, options, *, search):
    if type(view) is not AXView:
        return False
    window, tab = options["ax_window_ref"], options["ax_tab_ref"]
    if search:
        return (view.window_ref == window and view.tab_ref == tab and view.frontmost is True
                and view.publisher == first.publisher and view.surface == "search"
                and view.query_focused is True and view.opened_from is None and view.query == first.query)
    return (_present(view.screen_ref)
            and _results_surface(view, window=window, tab=tab, publisher=first.publisher,
                                 query=first.query, screen=view.screen_ref))


def _match(chosen, search_view, observe, guard, options, *, hold=None, claimed=False):
    first = chosen[0]
    # A sequence claims a returned observation before its first deadline
    # check, so a timed-out source cannot lend the same object to the next.
    check((guard.views.owns(search_view) if claimed else guard.views.claim(search_view))
          and _surface(search_view, first, options, search=hold is None)
          and (hold is None or hold.matches(search_view)), "AX_SEARCH")
    guard.check()
    # Validate the returned identity even if observation used the last
    # instant. Do not touch its card stream until the new deadline check.
    view, cards = _observation_pair(observe())
    check(guard.views.claim(view) and _surface(view, first, options, search=False)
          and (hold is None or hold.matches(view))
          and all(t.screen_ref is None or t.screen_ref == view.screen_ref for t in chosen),
          "AX_SURFACE")
    tracked, selectors = set(), {}
    observed = guard.stream(cards, tracked, view=view, batch=options.get("batch_ref"),
                            state=first.state_ref)
    guard.check()
    guard.screen = view.screen_ref
    for t in chosen:
        if t.target_ref is not None:
            tracked.add(t.target_ref)
        pattern = t.target_ref is not None, t.version_ref is not None
        selectors.setdefault((t.publisher, t.title), set()).add(pattern)
    wanted = (dict(origin=t.origin, publisher=t.publisher, title=t.title, state_ref=t.state_ref,
                   target_ref=t.target_ref, version_ref=t.version_ref) for t in chosen)
    guard.check()
    matched = _locate(screen_ref=view.screen_ref, query=first.query,
                      cards=observed, targets=wanted, selectors=selectors,
                      unique_revision=options["unique_revision"])
    if hold is not None:
        check(hold.matches(search_view) and hold.matches(view), "AX_SURFACE")
    guard.check()
    return matched


def _bind(targets, matched, bindings, guard):
    """Match the independent final sheet. Never infer approval from observed metadata."""
    hits = {r.origin: r for group in matched.groups for r in group.requests}
    changes = {}
    for i, t in enumerate(targets):
        hit = hits.get(t.origin)
        if hit is not None:
            final = replace(t, target_ref=hit.target_ref, version_ref=hit.version_ref,
                            screen_ref=hit.screen_ref)
            if t != final:
                changes[i] = final
    resolved = {}
    if changes and bindings is not None:
        guard.check()
        answers = bindings(tuple(changes))  # Only original positions leave the matcher.
        guard.check()
        check(type(answers) in (tuple, list), "BINDING_LIST")
        sought = {t.origin: t for t in changes.values()}
        for t in answers:
            guard.check()
            check(type(t) is Target and t.origin not in resolved and sought.get(t.origin) == t,
                  "BINDING_MISMATCH")
            resolved[t.origin] = t
    held = {t.origin: "BINDING_REQUIRED" for t in changes.values() if t.origin not in resolved}
    final = tuple(resolved.get(t.origin, t) for t in targets)
    verified = tuple(hits[t.origin] for t in final if t.origin in hits and t.origin not in held)
    guard.check()
    return final, verified, held


def inspect_screen(targets, approved, origins, *, search_view, observe, bindings, starts,
                   missing, ambiguous, clock, options):
    """One complete screen for one authorized search, before dispatch.

    Callers supply the actual selected search field observed before submission,
    a fresh results observer and (optionally) a separate final binding reader.
    """
    return _inspect_screen(targets, approved, origins, search_view=search_view, observe=observe,
                           bindings=bindings, starts=starts, missing=missing, ambiguous=ambiguous,
                           clock=clock, options=options, hold=None)


def _inspect_screen(targets, approved, origins, *, search_view, observe, bindings, starts,
                    missing, ambiguous, clock, options, hold, claimed=False):
    """The ordinary API always requires the search field. Only a sealed sequence may resume."""
    check(callable(observe) and (bindings is None or callable(bindings)), "DISCOVERY_OBSERVER")
    chosen = _scope(targets, approved, origins, missing, ambiguous, starts, options)
    first = chosen[0]
    guard = _Guard(clock, starts[first.publisher], options)
    started = guard()
    check(all(options["batch_started"] <= v <= started for v in starts.values()), "SOURCE_START")
    scanned = None
    halted = False
    error = "AX_MISMATCH"
    # Only a live review can supply the sink. Preserve the completed scan
    # if binding or queue construction subsequently loses its clock.
    timing = clock._review_timing if type(clock) is _Guard else None
    if timing is not None:
        timing.start("new_scan", started)
    try:
        # _match validates the supplied search field before checking
        # time, then checks time before the first provider call.
        matched = _match(chosen, search_view, observe, guard, options, hold=hold, claimed=claimed)
        scanned = guard.last
        if timing is not None:
            timing.end(scanned)
            timing.start("binding", scanned)
        error = "BINDING_REQUIRED"
        final, verified, held = _bind(targets, matched, bindings, guard)
        actual = frozenset(t for old, t in zip(targets, final) if old in approved)
        missed = set(matched.missing)
        changed = {t.origin for t in chosen if t.origin in missed and t.target_ref in guard.seen}
        absent = tuple(o for o in matched.missing if o not in changed)
        held.update(dict.fromkeys(changed, "CHANGED"))
        guard.check()
        error = None
    except _InvalidClock:
        raise
    except Exception as exc:
        # A provider failure still invalidates the foreground if the same
        # observation also exceeded its deadline. A pure timeout does not.
        if isinstance(exc, _LostSurface) or (hold is not None and not hold.intact()):
            error = "AX_MISMATCH"
            halted = True
        else:
            halted = error == "AX_MISMATCH" and guard.foreground_failed(exc)
        now = guard()
        if now >= guard.batch_end:
            error = "BATCH_TIMEOUT"
        elif now >= guard.source_end:
            error = "SOURCE_TIMEOUT"
    finally:
        if timing is not None:
            timing.counts["new_cards"] = guard.cards
    if timing is not None:
        timing.end(guard.last, interrupted=error is not None)
    if error:
        final, actual, verified, absent, ambiguous_here = targets, approved, (), (), ()
        held = dict.fromkeys(origins, error)
    else:
        ambiguous_here = matched.ambiguous
    # An unscanned alias (including a fallback) cannot revive a dropped
    # version through the older sheet path. Preserve prior misses as such.
    handled = set(origins) | set(missing) | set(ambiguous)
    for t in targets:
        if t.channel != "apple_news" or t not in approved or t.origin in handled:
            continue
        if halted:
            held[t.origin] = "AX_HALTED"
        elif error == "BATCH_TIMEOUT" or (error == "SOURCE_TIMEOUT" and t.publisher == first.publisher):
            held[t.origin] = error
        elif guard.screen is not None and t.screen_ref == guard.screen:
            held[t.origin] = "DISCOVERY_REQUIRED"
    report = dict(status=error or "inspected", foreground_halted=halted,
                  requested=len(chosen), cards_fetched=guard.cards,
                  bound=len(verified), missing=len(absent), ambiguous=len(ambiguous_here),
                  held=sum(key in held for key in origins),
                  not_scanned=sum(reason == "DISCOVERY_REQUIRED" for reason in held.values()),
                  prior_elapsed_seconds=started - starts[first.publisher],
                  scan_seconds=(scanned if scanned is not None else guard.last) - started,
                  binding_seconds=None if scanned is None else guard.last - scanned)
    if timing is not None:
        timing.discovery(report)
    guard.seen.clear()
    guard.screen = None
    return Discovery(final, actual, verified, (*missing, *absent), (*ambiguous, *ambiguous_here),
                     held, report, guard)
