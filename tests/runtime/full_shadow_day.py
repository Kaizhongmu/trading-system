"""Slow anonymous system exercise. Never writes to the user workspace or requests real access."""
from datetime import timedelta
from math import isclose, log, expm1, fsum
from argparse import ArgumentParser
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


def full_day(controls=False):
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        book = Book(home / "fixture", "fixture")
        started = perf_counter()
        try:
            scope_settings = dict(producer=PRODUCER)
            if controls:
                from approved_slot_fixture import qa
                from test_approved_cost import cost_packet
                from test_approved_flow import flow_packet, trained, ROUTES
                from test_approved_execution import evidence

                scope_settings["controls"] = dict(ROUTES, execution=["A", "executable"])
            s = Sample(book, event="current", alter=scope_settings)
            if controls:
                assert trained(book, s, full=True)["train_days"] == 60
            s.e.run(through=et(DAY, "09:29").isoformat())
            day = book.read("approved_day", DAY)
            assert day["slot_ready"], day["gaps"]
            timing = []
            for i in range(195):
                m, sig, ev = (
                    qa._slot_inputs(s.daily, i, rising=True, spread=0.01)
                    if controls
                    else original(i, s.event)
                )
                delivered = stocks.deliver(s.root, s.pin, s.e.feed, SETTINGS, ev)
                assert len(delivered) == 2
                if i >= 192:
                    s.e.execute(s.jobs["settle", str(i)])
                    continue
                task = s.jobs["slot", str(i)]
                deliver_panel(s, ev, i)
                verified = None
                if controls:
                    verified, _, costs = cost_packet(i, sig, ev, 0.01)
                    s.e.feed.put(costs)
                    if i:
                        flow_packet(s, i, sig, ev, continuous=True)
                t = perf_counter()
                s.e.shadow.prime(s.e, task.when - timedelta(seconds=6))
                a = perf_counter()
                assert s.e.shadow.delivery[1]["status"] == "AWAITING_REVIEW", s.e.shadow.delivery
                witness_proposal(s, i, m, ev, verified_cost=verified)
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
                assert f["prior_card_id"] == day["prior"]["prior_card_id"] and f["cost"]["direction"] == (
                    "DOWN" if controls else "NONE"
                ), f
                assert f["slot_end"] == sig.slot_end
                if controls:
                    assert r["cost_proof"]["round_trip_bps"] == 0.03
                    c0 = r["ofi_control"]
                    assert c0["mode"] == ("TRUE_OFI" if i else "MISSING"), c0
                    if i:
                        assert c0["mean_bps"] is not None, c0
                    if i < 191:
                        # Every executable counterfactual has a distinct receipt.
                        # Only non-overlapping trades may count in the book.
                        evidence(s, r, level=102 + i / 5 + 1 / 60)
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
            assert prior["review"]["pairs"]["market"]["n"] == 192 and prior["review"]["pairs"]["ofi"][
                "n"
            ] == (191 if controls else 0)
            if controls:
                summary = prior["executions"]
                rounds = summary["execution"]
                print("fixture execution", rounds, summary["net_return"], flush=True)
                exact = book.read("approved_execution_review", DAY + "/night")
                assert len(exact["slots"]) == 191, len(exact["slots"])
                assert rounds["completed"] == 48 and not rounds["gaps"]
                assert rounds["counts"]["overlap_skipped"] == 143 and summary["reasons"] == {
                    "NO_EXIT_WINDOW": 1
                }
                assert project(book, at, slot=1, **scope)["excluded_execution"] == "OVERLAP"
                assert project(book, at, slot=191, **scope)["excluded_execution"] == "NO_EXIT_WINDOW"

                def net(i):
                    entry = 102 + i / 5 + 1 / 60
                    return -log((entry + 0.6) / entry) - 0.03 / 10000

                assert isclose(
                    summary["net_return"], expm1(fsum(net(i) for i in range(0, 191, 4))), abs_tol=1e-12
                )
                before = project(book, et(DAY, "16:02").isoformat(), **scope)
                assert before["executions"]["net_return"] is None
            (note,) = prior["training"]
            assert note["decision"] == "RETAIN", note
            print("coverage before embargo", note["coverage"], flush=True)
            assert note["coverage"] == (
                dict(cost=192, execution=191, flow=191) if controls else dict(cost=0, execution=0, flow=0)
            ), note["coverage"]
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
    parser = ArgumentParser()
    parser.add_argument("--controls", action="store_true")
    full_day(parser.parse_args().controls)
