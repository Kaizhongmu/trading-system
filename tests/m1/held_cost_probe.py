"""Anonymous local work only. Compare identical scripts with each checkout's src on PYTHONPATH."""
from dataclasses import asdict
from hashlib import sha256
import json
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from trading_system.core import SafeParser, check
from trading_system.held_screen import HeldScreen
from trading_system.publisher_review import PublisherReview

if __package__:
    from . import held_probe
else:
    import held_probe


_TAILS = (None, "inspect", "first", "second")
_EXTRA = tuple(tuple(dict(publisher="outside", title=f"x{i}-{j}", target_ref=f"t{i}-{j}",
                          version_ref="v") for j in range(46)) for i in range(7))


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode("utf-8")).hexdigest()


class _Observed(PublisherReview):
    """Instrument the test provider only. Keep the original clock values and work order."""

    def __init__(self, *args, clock, **options):
        self.events, self.ticks, self.widths = [], [], []

        def sample():
            value = clock()
            self.ticks.append((len(self.events), value))
            return value

        super().__init__(*args, clock=sample, **options)

    def _record(self, name, callback):
        def call(*args):
            self.events.append(name)
            return callback(*args)
        return call

    def _rows(self, rows):
        width = 0
        for row in rows:
            self.events.append(("row", row["target_ref"], row["version_ref"]))
            width += 1
            yield row
            if width == 2:
                # Do not request the next original row until all intervening cards were read.
                for extra in _EXTRA[self.source]:
                    self.events.append(("row", extra["target_ref"], extra["version_ref"]))
                    width += 1
                    yield extra.copy()
        self.events.append("end")
        self.widths.append(width)

    def _screen(self, callback):
        def observe():
            self.events.append("observe")
            value = callback()
            if type(value) is HeldScreen:
                return HeldScreen(value.view, self._rows(value.cards), value.hold)
            view, rows = value
            return view, self._rows(rows)
        return observe

    def scan(self, position, *, search_view, observe):
        self.source = position
        self.events.append(("focus", position))
        return super().scan(position, search_view=search_view, observe=self._screen(observe))

    def sequence(self, *, verified, select, approve):
        return super().sequence(verified=verified, select=self._record("select", select),
                                approve=self._record("approve", approve))

    def inspect(self, positions, *, search, observe, bindings, **kwargs):
        return super().inspect(positions, search=self._record("focus", search),
                               observe=self._screen(observe), bindings=self._record("bind", bindings),
                               **kwargs)

    def inspect_here(self, positions, *, before, observe, bindings, **kwargs):
        return super().inspect_here(positions, before=self._record("before", before),
                                    observe=self._screen(observe), bindings=self._record("bind", bindings),
                                    **kwargs)

    def advance(self, step, *, observe):
        provider = self._record("detail", observe) if step.stage == "open" else self._screen(observe)
        return super().advance(step, observe=provider)

    def finish(self):
        report, result = super().finish()
        check(result is not None, "MISSING_RESULT")
        self.report, self.account = report, result.accounting()
        return report, result


def replay(held, tail, timed=False):
    check(type(held) is bool and tail in _TAILS, "CASE")
    books = []

    def build(*args, **kwargs):
        book = _Observed(*args, **kwargs)
        books.append(book)
        return book

    # Replace the fixture's constructor, never the production module's class.
    with patch.object(held_probe, "PublisherReview", build):
        start = perf_counter_ns() if timed else None
        counts, (actions, findings, summary, projections) = held_probe._run(held, tail)
        elapsed = (perf_counter_ns() - start) / 1_000_000 if timed else None
    book, = books
    widths = [48] * 28
    if tail:
        widths[24 + _TAILS.index(tail)] = widths[-1] = 49
    check(book.widths == widths and sum(widths) == counts["row"] + 28 * 46, "SCREEN_WIDTHS")
    account = book.account
    check(len(account["requests"]) == len(projections) == 7 and account["selected"] == 14
          and account["awaiting_registration"] == counts["receipts"]
          and account["withheld"] == counts["withdrawn"]
          and not any(account[k] for k in ("delivered", "coverage_verified", "authorized")), "LEDGER")
    for line, projection in zip(account["requests"], projections):
        check(tuple(w["cards"] for w in line["waiting"]) == projection["groups"]
              and line["conflicts"] == len(projection["conflicts"]), "PROJECTION")
    return dict(counts, row=sum(widths), extra_rows=28 * 46, clocks=len(book.ticks),
                actions_sha256=_digest((actions, book.events)), clock_sha256=_digest(book.ticks),
                results_sha256=_digest(([asdict(f) for f in findings], summary, account, projections)),
                report_sha256=_digest(book.report)), elapsed


def compare(repeat=0):
    """The untimed reference doubles as warm-up. Exclude fingerprints from each interval."""
    check(type(repeat) is int and repeat >= 0, "REPEAT")
    cases, samples = {}, {}
    for tail in _TAILS:
        name = tail or "normal"
        case = cases[name] = {}
        for path in ("ordinary", "held"):
            case[path], _ = replay(path == "held", tail)
        check(case["ordinary"]["results_sha256"] == case["held"]["results_sha256"], "PATHS")
    if not repeat:
        return dict(cases=cases)
    for _ in range(repeat):
        for tail in _TAILS:
            name = tail or "normal"
            for path, expected in cases[name].items():
                actual, elapsed = replay(path == "held", tail, timed=True)
                check(actual == expected, "REPLAY_CHANGED")
                samples.setdefault(name, {}).setdefault(path, []).append(elapsed)
    timings = {name: {path: dict(samples=values, min=min(values), median=median(values))
                      for path, values in paths.items()} for name, paths in samples.items()}
    return dict(cases=cases, timing_ms=dict(timings, repeat=repeat))


if __name__ == "__main__":
    parser = SafeParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=0)
    args = parser.parse_args()
    if args.repeat < 0:
        parser.error("REPEAT")
    print(json.dumps(compare(args.repeat), sort_keys=True))
