"""Disposable third-party delivery and witness. No code in the application signs a slot."""
from functools import lru_cache
from pathlib import Path

from trading_system.core import canonical, instant, check
from trading_system.runtime.approved_daily import dump
from trading_system.runtime.approved_source import VERSION, _location
from trading_system.runtime.approved_shadow import Session
from trading_system.runtime.book import selection
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.shadow_exchange import private_dir, store_new

if __package__:
    from . import approved_minute_fixture as stocks, test_approved_daily as qa
else:
    import approved_minute_fixture as stocks, test_approved_daily as qa


DAY = "2026-03-31"
SETTINGS = selection("AA", "MB", "SC", ["BB", "CC"], category="g")


@lru_cache(maxsize=3)
def daily(event):
    raw = dump(**qa.package(symbol="AA", event=event))
    return raw, qa.read(raw, symbol="AA")


@lru_cache(maxsize=9)
def original(index, event):
    return qa._slot_inputs(daily(event)[1], index, rising=True)


class Sample:
    def __init__(self, book, event=False, *, alter=None):
        check(book.mode == "fixture", "FIXTURE_ONLY")
        self.home = Path(book.root.parent).resolve()
        self.event = event
        self.raw, self.daily = daily(event)
        self.root, self.pin = stocks.prepare(self.home, self.daily)
        self.delivery = private_dir(self.home / "features", create=True)
        self.verifier = private_dir(self.home / "independent", create=True)
        m = original(0, event)[0]
        self.model_pin = store_new(self.delivery / "model.json", canonical(m))
        self.daily_pin = store_new(self.delivery / "daily.json", self.raw)
        self.plan = dict(
            schema=VERSION,
            fixture=True,
            day=DAY,
            symbol="AA",
            producer="features",
            reviewer="outside",
            review_ref="opening",
            purpose="LOCAL_SHADOW",
            delivery=_location(self.delivery),
            verifier=_location(self.verifier),
            daily_pin=self.daily_pin,
            model_pin=self.model_pin,
            minute_pin=self.pin,
            valid_until=et(DAY, "16:00").isoformat(),
            verified_at=et(DAY, "08:58").isoformat(),
        )
        if alter:
            self.plan.update(alter)
        self.op = store_new(self.verifier / "opening.json", canonical(self.plan))
        store_new(
            self.home / "shadow-inputs.json",
            canonical(
                {
                    DAY: dict(
                        delivery=str(self.delivery),
                        verifier=str(self.verifier),
                        opening_pin=self.op,
                        reviewer=self.plan["reviewer"],
                    )
                }
            ),
        )
        book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        self.reopen(book)

    def reopen(self, book):
        self.e = Engine(book, DAY, DAY, shadow=Session(self.home))
        self.jobs = {(task.name, task.part): task for task in self.e.tasks(DAY, SETTINGS)}

    def activate(self):
        self.e.execute(self.jobs["activate", ""])
        return self.e.b.read("approved_day", DAY)

    def deliver(self, index, *, review=True, prices=True, witness=None, changes=None):
        m, signal, ev = original(index, self.event)
        check(self.e.b.mode == "fixture", "FIXTURE_ONLY")
        if prices:
            stocks.deliver(self.root, self.pin, self.e.feed, SETTINGS, ev)
        packet = dict(
            schema=VERSION,
            fixture=True,
            producer="features",
            signal=vars(signal),
            inputs={k: v for k, v in ev.items() if k not in ("guard", "receipt", "approved_refs")},
        )
        if changes:
            changes(packet)
        name = str(index) + ".json"
        payload = store_new(self.delivery / name, canonical(packet))
        proof = dict(
            schema=VERSION,
            fixture=True,
            opening_pin=self.op,
            reviewer=self.plan["reviewer"],
            review_ref="check-" + name,
            slot=index,
            payload=payload,
            receipt=ev["receipt"],
            approved_refs=sorted(ev["approved_refs"]),
            verified_at=instant(ev["at"]).isoformat(),
            valid_until=et(DAY, "16:00").isoformat(),
        )
        if witness:
            proof.update(witness)
        if review:
            store_new(self.verifier / name, canonical(proof))

    def slot(self, index):
        task = self.jobs["slot", str(index)]
        self.e.execute(task)
        return self.e.b.read("approved_forecast", DAY + "/" + str(index))
