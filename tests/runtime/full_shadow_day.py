"""Slow anonymous system exercise. Never writes to the user workspace or requests real access."""
from datetime import timedelta
from math import isclose, log
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from trading_system.core import canonical
from trading_system.runtime.approved_view import project
from trading_system.runtime.feature_producer import PRODUCER
from trading_system.runtime.book import Book
from approved_slot_fixture import (
    DAY,
    SETTINGS,
    Sample,
    et,
    original,
    stocks,
    witness_proposal,
    deliver_panel,
)


def full_day():
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        book = Book(home / "fixture", "fixture")
        started = perf_counter()
        try:
            s = Sample(book, event="current", alter=dict(producer=PRODUCER))
            s.e.run(through=et(DAY, "09:29").isoformat())
            day = book.read("approved_day", DAY)
            assert day["slot_ready"], day["gaps"]
            timing = []
            for i in range(195):
                m, sig, ev = original(i, s.event)
                delivered = stocks.deliver(s.root, s.pin, s.e.feed, SETTINGS, ev)
                assert len(delivered) == 2
                if i >= 192:
                    s.e.execute(s.jobs["settle", str(i)])
                    continue
                task = s.jobs["slot", str(i)]
                deliver_panel(s, ev, i)
                t = perf_counter()
                s.e.shadow.prime(s.e, task.when - timedelta(seconds=6))
                a = perf_counter()
                assert s.e.shadow.delivery[1]["status"] == "AWAITING_REVIEW", s.e.shadow.delivery
                witness_proposal(s, i, m, ev)
                b = perf_counter()
                s.e.shadow.prime(s.e, task.when - timedelta(seconds=2))
                c = perf_counter()
                assert s.e.shadow.prepared and s.e.shadow.prepared[0] == DAY + "/" + str(i), i
                assert not book.read("approved_forecast", DAY + "/" + str(i))
                d = perf_counter()
                r = s.slot(i)
                u = perf_counter()
                timing.append((a - t, b - a, c - b, u - d, u - t))
                f = r["forecast"]
                assert f["kind"] == "PREDICTION", (i, f)
                assert (
                    f["prior_card_id"] == day["prior"]["prior_card_id"]
                    and f["cost"]["direction"] == "NONE"
                )
                assert f["slot_end"] == sig.slot_end
                if i == 0:
                    first = canonical(r)
                if i in (0, 1, 3, 95, 191) or i % 10 == 9:
                    print(
                        "index",
                        i,
                        "elapsed",
                        round(u - started, 2),
                        "proposal/anonymous witness/warm/issue/total",
                        [round(n, 4) for n in timing[-1]],
                        "mean",
                        round(f["r_hat_bps"], 8),
                        flush=True,
                    )
                if i == 95:
                    same = book.verify()
                    book.close()
                    book = Book(home / "fixture", "fixture")
                    s.reopen(book)
                    assert book.verify() == same
                    assert s.slot(i) == r and book.verify() == same
            s.e.run(through=et(DAY, "23:59:59").isoformat())
            at = et(DAY, "23:59:59").isoformat()
            scope = dict(day=DAY, symbol="AA")
            prior = project(book, at, **scope)
            assert prior["uses"] == 192 and prior["status"] == "mature", prior["uses"]
            assert prior["review"]["metrics"]["n"] == 192, prior["review"]
            assert prior["review"]["panel"] and not prior["review"]["missing"], prior["review"]["missing"]
            assert (
                prior["review"]["pairs"]["market"]["n"] == 192
                and not prior["review"]["pairs"]["ofi"]["n"]
            )
            (note,) = prior["training"]
            assert note["decision"] == "RETAIN", note
            assert note["panels"] == {DAY: prior["review"]["panel"]} and note["points"] == 192, note
            assert (
                note["train_days"] == 0 and note["complete"] == 1 and note["watch"][0]["day_count"] == 1
            )
            assert (
                note["study"] is None and note["day_credit"] == 0 and note["model"] == day["model_digest"]
            )
            print(
                "reviewed",
                prior["review"]["panel"],
                "training",
                note["version"],
                note["reasons"],
                flush=True,
            )
            assert canonical(book.read("approved_forecast", DAY + "/0")) == first
            for i in (0, 95, 191):
                read = project(book, at, slot=i, **scope)
                f = read["issue"]["forecast"]
                v = read["label"]
                expected = 10000 * log((102 + (2 * i + 6) / 10) / (102 + 2 * i / 10))
                assert isclose(expected, v["actual_bps"], abs_tol=1e-9)
                assert isclose(expected - f["r_hat_bps"], v["error_bps"], abs_tol=1e-9)
                print(
                    "result",
                    i,
                    "predicted,actual,error",
                    f["r_hat_bps"],
                    v["actual_bps"],
                    v["error_bps"],
                    flush=True,
                )
            before = book.verify()
            s.e.run()
            assert book.verify() == before
            print("ledger", before, "total", perf_counter() - started)
            print(
                "maxima", list(map(max, zip(*timing))), "review", prior["review"]["metrics"], flush=True
            )
        finally:
            book.close()


if __name__ == "__main__":
    full_day()
