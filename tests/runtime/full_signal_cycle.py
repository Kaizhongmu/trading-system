"""Generated feature packets for an isolated walk-forward and next-session check.

No real prices, application home, reviews, or live day receipts. Deliberately
positive factor relationship to test whether an eligible trial reaches the desk.
"""
from argparse import ArgumentParser
from pathlib import Path
from datetime import timedelta
from math import sin, exp, log, isclose
from time import monotonic

from trading_system.core import instant, canonical, digest
from trading_system.runtime import signal
from trading_system.runtime.book import selection, Book
from trading_system.runtime.engine import Engine
from trading_system.runtime import result
from trading_system.runtime.inputs import names
from trading_system.runtime.clock import calendar, et
from trading_system.runtime.signal_factors import scope, pin
from trading_system.runtime.signal_training import SEED
from trading_system.slots import MINUTE, HORIZON
from test_signal import prior, minutes
from test_signal_review import example

CLOSE = "2026-11-20"
TARGET = "2026-11-23"
SETTINGS = selection("TEST", "MKT", "SEC", minutes=6)
SCHEDULE = calendar("2025-01-02", TARGET)


def batches():
    """Compact synthetic feed of already converted, frozen features and outcomes."""
    width = SETTINGS["minutes"]
    universe = scope(SETTINGS)
    for j, s in enumerate(r for r in SCHEDULE if r["open_at"] and r["session_date"] <= CLOSE):
        day = s["session_date"]
        start, close = instant(s["open_at"]), instant(s["close_at"])
        duration = (close - start) // MINUTE
        card = prior(day, duration, width, mu=0, sigma=90)
        card["version"] = "fixture-" + day
        frozen = (start - timedelta(hours=1)).isoformat()
        model = dict(
            scope=universe,
            fit_at=frozen,
            orders=False,
            production=False,
            seasonal={},
            factor_pool=[*SEED, "ofi"],
            gaps=[],
            seasonal_version="unit",
            version="unit",
        )
        model["digest"] = pin(model)
        for i in range((duration - 6) // width):
            end = start + (i + 1) * width * MINUTE
            at = (end + timedelta(seconds=2)).isoformat()
            regime = j % 2 == 1
            quality = dict(restart_minute=0, global_stop=False, cost_receipt=None)
            raw = dict(
                volume=100 + i,
                market_bps=0.0,
                c2_doji_body_ratio=regime,
                c2_upper_long=(j + i) % 5 == 1,
                c2_lower_long=(j + i) % 3 == 2,
                ofi=None,
            )
            if i:
                raw["ofi"] = float((j + 2 * i) % 7 - 3)
                quality["flow_receipt"] = dict(
                    reference="anon", source="test", venue="x", version=pin([day, i, raw["ofi"]])
                )
            # No execution needed in the warm-up prefix.
            y = (1 if regime else -1) * (6 + j % 7 * 0.2)
            execution = cost = None
            if j >= 305 and i:
                tick = example(day, s, j, index=(i + 1) * width // 2 - 1)
                execution = tick["row"]["execution"]
                execution.update(slot=i, symbol="TEST")
                for part in [*execution["costs"], *execution["samples"]]:
                    part["time_bucket"] = str(i)
                cost = tick["cost"]
                quality["cost_receipt"] = dict(
                    digest=pin([execution["costs"], execution["samples"]]),
                    valid_until=(end + MINUTE).isoformat(),
                    verified_ref="fixture",
                )
            f = dict(
                slot=i,
                slot_end=end.isoformat(),
                day=day,
                duration=duration,
                scope=universe,
                raw=raw,
                gaps=[],
                cost_bps=cost,
                available_at=at,
                quality=quality,
                card_version=card["version"],
                card_digest=pin(card),
                transform_at=frozen,
                r_sofar_bps=0.0,
                close=100.0,
                ofi_mode="TRUE_OFI" if i else "MISSING",
            )
            f["digest"] = pin(f)
            p = signal.predict(
                settings=SETTINGS, at=at, session=s, slot=i, features=f, card=card, model=model
            )
            assert p["mean_bps"] == 0, p
            yield dict(
                day=day,
                slot=i,
                features=f,
                card=card,
                actual_bps=y,
                prediction=p,
                cost_bps=cost,
                execution=execution,
                matured_at=(end + HORIZON + timedelta(seconds=3)).isoformat(),
            )


TUESDAY = "2026-11-24"


class FixtureEngine(Engine):
    """Prehistory only. Every new slot, quote, training job and label uses the app."""

    def __init__(self, b, rows):
        assert b.mode == "fixture"
        super().__init__(b, CLOSE, TUESDAY)
        self.past = rows

    def _samples(self, settings, at):
        assert settings == SETTINGS and instant(at) >= et(CLOSE, "23:59")
        return self.past + super()._samples(settings, at)

    def _observed(self, settings, at):
        yield from (p["features"] for p in self.past)
        yield from super()._observed(settings, at)


def populate(e):
    ss = [s for s in SCHEDULE if s["open_at"] and s["session_date"] <= TUESDAY]
    with e.b.transaction():
        for i, s in enumerate(ss[-82:]):
            for j, sym in enumerate(names(SETTINGS)):
                begin = 70 + 2 * j + sin(i * (0.5 + j))
                end = begin * exp(0.003 * sin((i + 1) * (1 + j)))
                e.feed.put(
                    dict(
                        fixture=True,
                        kind="daily",
                        day=s["session_date"],
                        symbol=sym,
                        open=begin,
                        close=end,
                        high=max(begin, end) + 0.1,
                        low=min(begin, end) - 0.1,
                        volume=1000 + i,
                        source="fixture",
                        available_at=s["close_at"],
                        adjustment="adjusted",
                        adjustment_version="fixture-1",
                    )
                )
        for day, size in [(TARGET, 390), (TUESDAY, 24)]:
            s = e.dates[day]
            feeds = minutes(s, size)
            width = SETTINGS["minutes"]
            for i in range(1, (size - 6) // width):
                row = feeds["TEST"][(i + 1) * width - 1]
                end = instant(row["end"])
                known = (end + timedelta(seconds=6)).isoformat()
                quotes = []
                for k in (0, 1):
                    t = (end - (width + 1 - k) * MINUTE).isoformat()
                    quotes.append(
                        canonical(
                            dict(
                                kind="best_quotes",
                                instrument_id="TEST",
                                venue_scope="fixture",
                                source_ref="test",
                                exchange_at=t,
                                sequence=1 + k,
                                available_at=t,
                                bid_price=99.0,
                                ask_price=101.0,
                                bid_size=100 + k * ((i % 5) - 2),
                                ask_size=200,
                            )
                        )
                    )
                row["flow_evidence"] = dict(
                    verified_ref="q" + str(i),
                    instrument_id="TEST",
                    slot_end=end.isoformat(),
                    available_at=known,
                    manifests={"best_quotes": ["fixture", "test", list(map(digest, quotes))]},
                    quotes=[q.decode() for q in quotes],
                )
                tape = example(day, s, i, index=i)["row"]["execution"]
                row["cost_evidence"] = dict(
                    verified_ref="f" + str(i),
                    source="unit",
                    instrument_id="TEST",
                    slot=i,
                    slot_end=end.isoformat(),
                    effective_at=end.isoformat(),
                    valid_until=(end + MINUTE).isoformat(),
                    available_at=known,
                    costs=tape["costs"],
                    samples=tape["samples"],
                )
                row["available_at"] = known
                if i + 2 >= size // width:
                    continue
                entry = end + timedelta(seconds=9)
                for point, time in zip(tape["points"], (entry, entry + HORIZON)):
                    point["at"] = time.isoformat()
                tape.update(
                    symbol="TEST",
                    available_at=(entry + HORIZON).isoformat(),
                    complete_through=(entry + HORIZON).isoformat(),
                )
                e.feed.put(
                    dict(kind="execution", fixture=True, available_at=tape["available_at"], record=tape)
                )
            for series in feeds.values():
                for bar in series:
                    e.feed.put(dict(bar, kind="minute", day=day, fixture=True))


def run(home):
    home.mkdir(mode=0o700)
    start = monotonic()
    rows = list(batches())
    print("prehistory", len(rows), round(monotonic() - start, 2), flush=True)
    b = Book(home / "fixture", "fixture")
    try:
        b.select(et(CLOSE, "18:00").isoformat(), **SETTINGS)
        e = FixtureEngine(b, rows)
        populate(e)
        friday = next(t for t in e.tasks(CLOSE, SETTINGS) if t.part == "friday")
        e.execute(friday)
        cp = b.read("checkpoint", friday.key)
        model = b.read("model", cp["model"])
        print(
            "training",
            round(monotonic() - start, 2),
            model["training"]["complete_sessions"],
            model["training"]["exclusions"],
            model["gaps"],
            flush=True,
        )
        for item in model["candidate_decisions"]:
            print(
                item["candidate_id"],
                item["status"],
                item["reasons"],
                item.get("review", {}).get("common_sessions"),
                flush=True,
            )
        assert model["effective_from"] == TARGET and model["shadow"] and not model["active"]
        assert (
            model["shadow"]["candidate_id"] == "seed"
            and model["shadow"]["validation"]["common_sessions"] >= 60
        )
        assert not model["production"] and not model["orders"]
        for d in ("2026-11-21", "2026-11-22", TARGET, TUESDAY):
            for task in e.tasks(d, SETTINGS):
                if task.when > et(TUESDAY, "09:54:08"):
                    break
                e.execute(task)
                if task.name == "activate":
                    day = b.read("daily", d)
                    print("activate", d, day["issued"], day["gaps"][:3], flush=True)
                if task.name == "slot" and task.part in ("0", "1", "63"):
                    a = b.read("slot", d + "/" + task.part)["prediction"]
                    print(
                        "slot",
                        d,
                        task.part,
                        a["mean_bps"],
                        a.get("controls"),
                        (a.get("shadow") or {}).get("mean_bps"),
                        a["gaps"][:3],
                        flush=True,
                    )
                if task.name == "prepare":
                    train = b.read("training", task.key)
                    if train:
                        r = train["review"]
                        print(
                            task.key,
                            r["complete_sessions"],
                            r["shadow_days"],
                            r["live_day_credit"],
                            flush=True,
                        )
            if d == TARGET:
                before = b.verify()
                b.close()
                b = Book(home / "fixture", "fixture")
                assert b.verify() == before
                e = FixtureEngine(b, rows)
        at = et(TUESDAY, "09:54:08").isoformat()
        response = lambda i: result.project(b, at, symbol="TEST", day=TARGET, slot=i)
        first = response(0)
        assert first["candidate"]["status"] == "opening" and first["status"] == "mature", first.get(
            "status"
        )
        value = response(1)
        trial = value["candidate"]
        ledger = value["training"]["candidate"]
        actual = 10000 * log(value["prices"]["last"]["close"] / value["prices"]["base"])
        assert (
            trial["status"] == "mature"
            and trial["version"] == model["shadow"]["version"] == ledger["version"]
        )
        assert isclose(trial["point"]["error_bps"], actual - trial["point"]["mean_bps"], abs_tol=1e-8)
        assert ledger["primary"] == 64 and ledger["paired"] == 63 and ledger["credited"] == 0, ledger
        assert instant(value["next_activation"]["first_consumed"]) == et(TUESDAY, "09:36")
        week = value["training"]["last_decision"]
        assert not value["training"]["decisions"]
        assert instant(week["at"]) == et(CLOSE, "23:59")
        assert week["candidate_version"] == trial["version"]
        assert week["decisions"][1]["status"] == "REJECTED"
        assert week["decisions"][1]["reasons"] == ["NET_INCREMENT_DID_NOT_PASS"]
        assert result.project(b, at, symbol="TEST", day=TUESDAY, slot=1)["last_decision"] == week
        print(
            "verified",
            trial["version"][:12],
            value["card_version"][:12],
            actual,
            trial["point"]["error_bps"],
            ledger,
            flush=True,
        )
        print(b.verify(), flush=True)
    finally:
        b.close()


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    run(parser.parse_args().out)
