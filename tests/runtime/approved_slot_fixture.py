"""Disposable third-party delivery and witness. No code in the application signs a slot."""
from functools import lru_cache
from datetime import timedelta
from pathlib import Path

from trading_system.core import canonical, instant, check, decode, digest
from trading_system.runtime.approved_daily import dump
from trading_system.runtime.approved_source import VERSION, _location
from trading_system.runtime.approved_shadow import Session
from trading_system.runtime.book import selection
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.outcomes import bind
from trading_system.shadow_exchange import private_dir, store_new, private_read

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


def witnessed(model, signal, values, refs):
    """Reconstruct the independently admitted input sequence in anonymous tests only."""
    check(model["model"]["run_id"] == "run" and signal["instrument_id"] == "AA", "FIXTURE_ONLY")
    return bind(
        [
            model["verified_digest"],
            signal,
            *[
                values[k]
                for k in ("health", "halted", "warm", "features", "cost", "cost_ref", "bucket", "flags")
            ],
            sorted(refs),
            values["at"],
            values["delivery"],
        ]
    )


def witness_proposal(s, index, m, ev, *, time=5, verified_cost=None, prefix=""):
    """Only tests can act as an external party. Recheck independently supplied sources."""
    name = prefix + str(index) + ".json"
    check(s.e.b.mode == "fixture" and s.plan["fixture"] is True, "FIXTURE_ONLY")
    raw = private_read(s.delivery / name)
    packet = decode(raw)
    keys = packet["inputs"]
    features = keys["features"]
    assert keys["delivery"]["history_ref"] == bind(ev["delivery"]["history"])
    assert keys["delivery"]["minutes"] == ev["delivery"]["minutes"]
    for field in (
        "factors",
        "slot_end",
        "r_sofar_bps",
        "market_snapshot_ref",
        "transform_audit_ref",
        "prior_card_id",
    ):
        assert features[field] == ev["features"][field], field
    assert all(keys[k] == ev[k] for k in ("health", "halted", "warm", "flags"))
    assert not features["flag_updates"]
    if verified_cost:
        assert all(keys[k] == verified_cost[k] for k in ("cost", "cost_ref", "bucket"))
    else:
        assert keys["cost"] is None
    assert "receipt" not in keys and "approved_refs" not in keys
    assert s.plan["producer"] == packet["producer"] == "local-r02/1"
    refs = sorted((set(ev["approved_refs"]) - {"o"}) | {features["order_flow_quality_ref"]})
    if verified_cost:
        refs = sorted(set(refs) | {verified_cost["cost_ref"]})
    values = dict(keys, delivery=ev["delivery"])
    receipt = witnessed(m, packet["signal"], values, refs)
    proof = dict(
        schema=VERSION,
        fixture=True,
        opening_pin=s.op,
        reviewer=s.plan["reviewer"],
        review_ref="qa-" + name,
        slot=index,
        payload=digest(raw),
        receipt=receipt,
        approved_refs=refs,
        verified_at=(instant(ev["at"]) + timedelta(seconds=time)).isoformat(),
        valid_until=s.plan["valid_until"],
    )
    return store_new(s.verifier / name, canonical(proof))


def deliver_panel(s, ev, index):
    path = s.delivery / ("r02-" + str(2 * index % 30) + ".json")
    if not path.exists():
        store_new(path, canonical(ev["delivery"]["history"]))


def propose(s, index, *, verify=True, with_panel=True, precomputed=None):
    m, sig, ev = precomputed or original(index, s.event)
    task = s.jobs["slot", str(index)]
    assert instant(sig.slot_end) == task.when - timedelta(seconds=8)
    if with_panel:
        deliver_panel(s, ev, index)
    stocks.deliver(s.root, s.pin, s.e.feed, SETTINGS, ev)
    s.e.shadow.prime(s.e, task.when - timedelta(seconds=6))
    if verify:
        assert s.e.shadow.delivery[1]["status"] == "AWAITING_REVIEW", s.e.shadow.delivery
        witness_proposal(s, index, m, ev)
        s.e.shadow.prime(s.e, task.when - timedelta(seconds=2))
        assert s.e.shadow.prepared and s.e.shadow.prepared[0] == DAY + "/" + str(index)
    assert not s.e.b.read("approved_forecast", DAY + "/" + str(index))
    return s.e.shadow.delivery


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
        self.e = Engine(
            book, DAY, DAY, shadow=Session(self.home, produce=self.plan["producer"] == "local-r02/1")
        )
        self.jobs = {(task.name, task.part): task for task in self.e.tasks(DAY, SETTINGS)}

    def activate(self):
        self.e.execute(self.jobs["activate", ""])
        return self.e.b.read("approved_day", DAY)

    def deliver(self, index, *, review=True, prices=True, witness=None, changes=None, source=None):
        m, signal, ev = source or original(index, self.event)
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
