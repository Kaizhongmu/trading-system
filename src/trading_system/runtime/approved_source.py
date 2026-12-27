"""External custodian inputs for the optional shadow route. This process never signs them."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import re

from .. import minute_intake, slot_flow
from ..core import canonical, check, decode, digest, instant
from ..health import Signal
from ..market_feed import _directory
from ..shadow_exchange import private_dir, private_read
from ..slots import MINUTE
from . import approved_daily, connections, minute_bridge, restrictions, flow_switch as switch
from .inputs import names, utc
from .integrity import require_environment

VERSION = "reviewed-shadow/1"
ERRORS = (
    ValueError,
    LookupError,
    ArithmeticError,
    AttributeError,
    OSError,
    TypeError,
    RecursionError,
    StopIteration,
)


def reason(exc):
    code = str(exc) if isinstance(exc, ValueError) else ""
    return code if re.fullmatch("[A-Z][A-Z0-9_]{0,89}", code) else "SHADOW_INPUT_INVALID"


def _read(path, pin=None, *, missing):
    try:
        raw = private_read(path, pin)
    except FileNotFoundError:
        raise ValueError(missing) from None
    data = decode(raw)
    check(canonical(data) == raw, "SHADOW_BYTES")
    return data


def _id(value):
    return type(value) is str and value and value == value.strip()


def _pin(value):
    return _id(value) and re.fullmatch("[0-9a-f]{64}", value)


def _location(directory):
    info = directory.stat()
    return digest(canonical([str(directory), info.st_dev, info.st_ino]))


def control_sources(plan):
    """The independent opening may allow specific feeds for comparisons only."""
    sources = plan.get("controls", {})
    check(
        type(sources) is dict
        and set(sources) <= {"best_quotes", "trade", "execution"}
        and all(
            type(pair) is list and len(pair) == 2 and all(_id(v) for v in pair)
            for pair in sources.values()
        ),
        "SHADOW_CONTROL_AUTHORITY",
    )
    return sources


def control_proof(row, verifier, mode, kind, slot, payload, ref, at):
    """The independently maintained receipt must name these exact original bytes."""
    path = verifier / (kind + "-" + str(slot) + ".json")
    proof = _read(path, missing="NO_CONTROL_REVIEW")
    require_environment(proof, mode)
    check(
        proof["schema"] == "reviewed-control/1"
        and proof["kind"] == kind
        and proof["reviewer"] == row["reviewer"]
        and proof["opening_pin"] == row["opening_pin"]
        and proof["day"] == row["day"]
        and proof["symbol"] == row["symbol"]
        and type(proof["slot"]) is int
        and proof["slot"] == slot
        and proof["complete"] is True
        and proof["review_ref"] == ref
        and proof["payload"] == digest(canonical(payload))
        and instant(row["at"]) <= instant(proof["verified_at"]) <= instant(at),
        "SHADOW_CONTROL_REVIEW",
    )
    return proof


def _profile(home, day, mode):
    cfg = connections.private_config(home, "shadow-inputs.json")
    check(day in cfg, "NO_SHADOW_DAY")
    settings = cfg[day]
    check(
        set(settings) == {"delivery", "verifier", "opening_pin", "reviewer"}
        and _pin(settings["opening_pin"])
        and _id(settings["reviewer"]),
        "SHADOW_CONFIG",
    )
    delivery, verifier = (private_dir(Path(settings[k])) for k in ("delivery", "verifier"))
    check(
        delivery != verifier and delivery not in verifier.parents and verifier not in delivery.parents,
        "SHADOW_INDEPENDENCE",
    )
    pin = settings["opening_pin"]
    plan = _read(verifier / "opening.json", pin, missing="NO_SHADOW_REVIEW")
    require_environment(plan, mode)
    control_sources(plan)
    check(
        set(plan) - {"controls", "residual_mapping", "primary_flow", "flow_pair"}
        == {
            "schema",
            "fixture",
            "day",
            "symbol",
            "producer",
            "reviewer",
            "review_ref",
            "verified_at",
            "purpose",
            "delivery",
            "verifier",
            "daily_pin",
            "model_pin",
            "minute_pin",
            "valid_until",
        }
        and plan["schema"] == VERSION
        and plan["purpose"] == "LOCAL_SHADOW"
        and plan["day"] == day
        and _id(plan["producer"])
        and _id(plan["review_ref"])
        and plan["reviewer"] == settings["reviewer"]
        and plan["reviewer"].casefold()
        not in {plan["producer"].casefold(), "part2", "data", "part1", "agent3"}
        and plan["delivery"] == _location(delivery)
        and plan["verifier"] == _location(verifier)
        and all(_pin(plan[k]) for k in ("daily_pin", "model_pin", "minute_pin")),
        "SHADOW_AUTHORITY",
    )
    return delivery, verifier, pin, plan


def confirm_models(delivery, plan):
    """Both grants are needed for the frozen quote-first rule, including after a restart."""
    try:
        private_read(delivery / "model.json", plan["model_pin"])
        if "flow_pair" in plan:
            private_read(delivery / "proxy-model.json", plan["flow_pair"]["model_pin"])
    except FileNotFoundError:
        raise ValueError("NO_VALIDATED_SLOT_MODEL") from None


@dataclass
class Opening:
    delivery: Path
    verifier: Path
    pin: str
    plan: dict
    daily: dict
    model: dict | None = None
    calculation: object = None
    proxy: bool = False
    alternate: object = None
    pair: dict | None = None

    @property
    def prefix(self):
        return switch.PREF if self.proxy else ""

    @property
    def primary(self):
        return self.plan["flow_pair"]["profile"] if self.proxy else self.plan.get("primary_flow")

    @property
    def model_pin(self):
        return (self.plan["flow_pair"] if self.proxy else self.plan)["model_pin"]

    def filename(self, index):
        return self.prefix + str(index) + ".json"

    def bind(self, home, settings, at, mode):
        """An M2 card is readable even when the matching M3 approval is missing."""
        m = _read(
            self.delivery / (self.prefix + "model.json"),
            self.model_pin,
            missing="NO_VALIDATED_SLOT_MODEL",
        )
        require_environment(dict(fixture=mode == "fixture", model=m), mode)
        if "residual_mapping" in self.plan:
            check(type(self.plan["residual_mapping"]) is dict, "R02_RESIDUAL_MAPPING")
        if "primary_flow" in self.plan:
            check(type(self.plan["primary_flow"]) is dict, "R02_FLOW_AUTHORITY")
        calc = approved_daily.part2(
            self.daily,
            **m,
            at=at,
            residual_mapping=self.plan.get("residual_mapping"),
            primary_flow=self.primary,
        )
        feeds = m["factor_review"]["feeds"]
        peers = m["factor_review"]["roster"][settings["symbol"]]["peers"]
        check(
            settings["minutes"] == m["slot_minutes"] == 2
            and sorted(settings["peers"]) == sorted(peers)
            and tuple(feeds[k]["instrument_id"] for k in ("equity", "market", "sector"))
            == names(settings)[:3],
            "SHADOW_ROSTER",
        )
        check(instant(m["as_of"]) <= instant(self.plan["verified_at"]), "SHADOW_MODEL_CLOCK")
        self.check_minute(home, settings, at, feeds)
        self.model, self.calculation = m, calc
        if not self.proxy and "flow_pair" in self.plan:
            check(
                type(self.plan["flow_pair"]) is dict and _pin(self.plan["flow_pair"].get("model_pin")),
                "R09_DUAL_APPROVAL",
            )
            self.alternate = Opening(
                self.delivery, self.verifier, self.pin, self.plan, self.daily, proxy=True
            )
            self.alternate.bind(home, settings, at, mode)
            self.pair = switch.freeze(self)

    def check_minute(self, home, settings, at, feeds):
        root, pin = connections.minute_source(home, self.plan["day"])
        check(
            pin == self.plan["minute_pin"] and root not in (self.delivery, self.verifier),
            "SHADOW_MINUTE_PIN",
        )
        with _directory(root) as fd:
            plan, _ = minute_intake._approved(fd, root, pin, instant(at))
        ids = minute_bridge._selection(plan, settings)
        for name, symbol in zip(("equity", "market", "sector"), ids):
            source = plan["feeds"][symbol]
            check(
                symbol == feeds[name]["instrument_id"]
                and all(
                    source[k] == feeds[name][k]
                    for k in ("source_ref", "venue_scope", "adjustment_version")
                ),
                "SHADOW_MINUTE_SOURCE",
            )

        return plan["valid_until"]

    def current(self, home, settings, at, mode):
        check(
            (self.delivery, self.verifier, self.pin, self.plan) == _profile(home, self.plan["day"], mode),
            "SHADOW_APPROVAL_CHANGED",
        )
        check(
            instant(at) < min(instant(self.plan["valid_until"]), instant(self.daily["valid_until"])),
            "SHADOW_EXPIRED",
        )
        private_read(self.delivery / "daily.json", self.plan["daily_pin"])
        confirm_models(self.delivery, self.plan)
        return self.check_minute(home, settings, at, self.model["factor_review"]["feeds"])

    def slot(self, feed, settings, index, end, at, *, warmed_panel=None):
        """Only a separately witnessed payload can supply references to the computation."""
        mode = feed.book.mode
        name = self.filename(index)
        witness = _read(self.verifier / name, missing="NO_SLOT_REVIEW")
        require_environment(witness, mode)
        check(
            set(witness)
            == {
                "schema",
                "fixture",
                "opening_pin",
                "reviewer",
                "review_ref",
                "verified_at",
                "valid_until",
                "slot",
                "payload",
                "receipt",
                "approved_refs",
            }
            and witness["schema"] == VERSION
            and witness["opening_pin"] == self.pin
            and witness["reviewer"] == self.plan["reviewer"]
            and _id(witness["review_ref"])
            and type(witness["slot"]) is int
            and witness["slot"] == index
            and _pin(witness["payload"])
            and _pin(witness["receipt"]),
            "SHADOW_SLOT_REVIEW",
        )
        refs = witness["approved_refs"]
        check(
            type(refs) is list and refs and all(_id(v) for v in refs) and sorted(set(refs)) == refs,
            "SHADOW_REFERENCES",
        )
        packet = _read(self.delivery / name, witness["payload"], missing="NO_FEATURE_DELIVERY")
        require_environment(packet, mode)
        check(
            set(packet) == {"schema", "fixture", "producer", "signal", "inputs"}
            and packet["schema"] == VERSION
            and packet["producer"] == self.plan["producer"],
            "SHADOW_SLOT_PRODUCER",
        )
        signal = Signal(**packet["signal"])
        check(
            signal.instrument_id == settings["symbol"]
            and signal.target_session == self.plan["day"]
            and type(signal.slot_minutes) is int
            and signal.slot_minutes == 2
            and instant(signal.slot_end) == end
            and _id(signal.quality_ref),
            "SHADOW_SLOT_SCOPE",
        )
        inputs = packet["inputs"]
        check(
            set(inputs)
            == {
                "health",
                "halted",
                "warm",
                "features",
                "cost",
                "cost_ref",
                "bucket",
                "flags",
                "at",
                "delivery",
            }
            and type(inputs["halted"]) is bool
            and type(inputs["warm"]) is bool,
            "SHADOW_SLOT_INPUTS",
        )
        from .feature_producer import PRODUCER, panel

        bound_panel = None
        required = slot_flow.needed(self.primary, index)
        supplemental = {"flow"} if required else set()
        check(required == ("flow" in inputs["delivery"]), "R02_FLOW_AUTHORITY")
        if packet["producer"] == PRODUCER:
            compact = inputs["delivery"]
            check(set(compact) == {"history_ref", "minutes"} | supplemental, "R02_DELIVERY")
            review = self.model["factor_review"]["history"]
            bound_panel = (
                digest(canonical([self.pin, index, witness["payload"], review])),
                compact["history_ref"],
            )
            if warmed_panel is not None:
                # The same ReviewedSlot has already used the fully decoded history.
                # Reopen the exact bytes and permissions again, never a derived cache file.
                check(warmed_panel == bound_panel, "R02_PANEL_PIN")
                confirm_panel(self, index, bound_panel)
            else:
                history = panel(self, 2 * index % 30, end)
                check(digest(history.raw) == compact["history_ref"], "R02_PANEL_PIN")
                inputs = dict(
                    inputs,
                    delivery=dict(
                        history=history,
                        minutes=compact["minutes"],
                        **{k: compact[k] for k in supplemental},
                    ),
                )
        cutoff, verified = instant(inputs["at"]), instant(witness["verified_at"])
        check(
            end <= cutoff <= verified <= instant(at) < instant(witness["valid_until"])
            and instant(at) - end <= timedelta(seconds=10),
            "SHADOW_RECEIPT_CLOCK",
        )
        if inputs["cost"] is None:
            check(inputs["cost_ref"] is None, "COST_REF")
        opening = instant(self.daily["session"]["open_at"])
        tape = checked_prefix(
            feed, settings, self.plan["minute_pin"], signal.target_session, opening, end, at
        )
        if required:
            material = trade_material(
                tape[settings["symbol"]][-1],
                self.verifier,
                index,
                mode,
                self.pin,
                self.plan["reviewer"],
                self.primary,
                self.prefix,
            )
            check(canonical(material) == canonical(inputs["delivery"]["flow"]), "R02_FLOW_CHANGED")
        points, anchors, expiries = {}, {}, {}
        for role, symbol in zip(("equity", "market", "sector"), names(settings)):
            originals = inputs["delivery"]["minutes"][role]
            rows = tape[symbol]
            check(len(rows) == len(originals) == (end - opening) // MINUTE, "SHADOW_MINUTE_GAP")
            for i, (item, bar) in enumerate(zip(originals, rows)):
                moment = opening + (i + 1) * MINUTE
                check(
                    bar["symbol"] == symbol
                    and bar["approval"] == self.plan["minute_pin"]
                    and bar["bar_hash"] == item["sha256"] == digest(item["raw"].encode())
                    and instant(bar["end"]) == moment
                    and instant(bar["start"]) == moment - MINUTE
                    and instant(bar["upstream_at"]) <= instant(item["frozen_at"]) <= cutoff
                    and instant(bar["available_at"]) <= verified,
                    "SHADOW_MINUTE_MISMATCH",
                )
                # The book may also hold manually supplied, unreviewed prices.
                # An M3 import receipt, not a self-declared source field, is mandatory.
                original = decode(item["raw"].encode())
                fields = ("currency", "venue_scope", "adjustment_version", "price_basis", "halt_status")
                prices = ("open", "high", "low", "close", "volume", "vwap", "spread_bps")
                if restrictions.interrupted(bar):
                    check(
                        role == "equity"
                        and bar["halt_status"] in ("halted", "resumed")
                        and not any(k in bar for k in prices),
                        "SHADOW_MINUTE_MISMATCH",
                    )
                    check(i < len(rows) - 2, "HALTED_OR_WARMUP")
                else:
                    fields += prices
                check(
                    all(bar[k] == original[k] for k in fields)
                    and original["source_ref"] == bar["source"],
                    "SHADOW_MINUTE_CHANGED",
                )
            last = rows[-1]
            check(
                last["valid_until"] is None or instant(at) < instant(last["valid_until"]),
                "SHADOW_STALE_PRICE",
            )
            anchors[role] = anchor(last)
            expiries[role] = last["valid_until"]
            points[role] = [r["bar_hash"] for r in rows]
        return (
            signal,
            dict(inputs, approved_refs=refs, receipt=witness["receipt"]),
            witness,
            anchors,
            digest(canonical(points)),
            bound_panel,
            expiries,
        )


def confirm_panel(opening, index, bound_panel):
    if bound_panel is None:
        return
    confirm_history(opening.delivery, index, bound_panel[1], opening.prefix)


def confirm_history(delivery, index, history_ref, prefix=""):
    path = delivery / (prefix + "r02-" + str(2 * index % 30) + ".json")
    try:
        raw = private_read(path)
    except FileNotFoundError:
        raise ValueError("R02_MISSING_PANEL") from None
    check(digest(raw) == history_ref, "R02_PANEL_PIN")


def expires_at(start, row, proof, validity):
    """Old receipts had three deadlines. New receipts bind the four minute deadlines as well."""
    deadlines = [start + 2 * MINUTE, instant(row["valid_until"]), instant(proof["valid_until"])]
    if validity is not None:
        check(
            type(validity) is dict
            and set(validity) == {"schema", "minute", "anchors"}
            and validity["schema"] == "minute-validity/1"
            and type(validity["anchors"]) is dict
            and set(validity["anchors"]) == {"equity", "market", "sector"},
            "SHADOW_VALIDITY",
        )
        deadlines.append(instant(validity["minute"]))
        deadlines.extend(instant(v) for v in validity["anchors"].values() if v is not None)
    return min(deadlines)


def confirm_slot(opening, index, proof, bound_panel=None):
    name = opening.filename(index)
    current = _read(opening.verifier / name, missing="NO_SLOT_REVIEW")
    check(canonical(current) == canonical(proof), "SHADOW_SLOT_CHANGED")
    private_read(opening.delivery / name, proof["payload"])
    confirm_panel(opening, index, bound_panel)


def _cost(stock, symbol, index, end, cutoff):
    """An S36 reference is a locator, never the sample or approval itself."""
    from .signal_factors import _get_cost

    total, proof = _get_cost(stock, symbol, index, end, cutoff)
    if proof is None or stock.get("spread_bps") is None:
        return None
    evidence = stock["cost_evidence"]
    median = evidence["costs"][0]
    if (
        evidence.get("minute_ref") != stock["bar_hash"]
        or instant(stock["end"]) != end
        or stock["symbol"] != symbol
        or instant(stock["available_at"]) > cutoff
    ):
        return None
    return dict(
        proof,
        slot=index,
        minute_ref=stock["bar_hash"],
        instrument_id=symbol,
        cutoff=cutoff.isoformat(),
        cost=median,
        round_trip_bps=total,
    )


def slot_cost(feed, settings, day, index, end, at, inputs):
    """Only real, independently received same-minute samples may enable direction."""
    if inputs["cost"] is None or inputs["bucket"] != str(index):
        return None
    try:
        cutoff = min(instant(inputs["at"]), instant(inputs["features"]["available_at"]))
        symbol = settings["symbol"]
        stock = feed.minutes(settings, at, day, end.isoformat())[symbol][-1]
        proof = _cost(stock, symbol, index, end, cutoff)
        if (
            proof
            and proof["verified_ref"] == inputs["cost_ref"] in inputs["approved_refs"]
            and canonical(proof["cost"]) == canonical(inputs["cost"])
        ):
            return proof
    except ERRORS:
        return None
    return None


def verify_cost(feed, row, rec, at):
    proof = rec["cost_proof"]
    end = instant(rec["end"])
    stock = feed.minutes(row["settings"], at, row["day"], rec["end"])[row["symbol"]][-1]
    check(
        _cost(stock, row["symbol"], rec["slot"], end, instant(proof["cutoff"])) == proof,
        "SHADOW_COST_CHANGED",
    )


def market_control(row, index, start, stop, slot_end, at):
    """D244/Q33 market comparison. The two market observations precede the forecast horizon."""
    from ..observations import log_bps

    opening = index == 0
    end = instant(slot_end)
    beta = row["weekly"]["baseline"]["beta_market"]["estimate"]
    instrument = row["settings"]["market"]
    check(
        all(
            start[k] == stop[k]
            for k in (
                "symbol",
                "source",
                "price_basis",
                "adjustment_version",
                "venue_scope",
                "currency",
                "approval",
            )
        )
        and stop["symbol"] == instrument
        and stop["approval"] == row["minute_pin"]
        and instant(start["end"]) == end - (1 if opening else 2) * MINUTE
        and instant(stop["end"]) == end
        and all(instant(p["available_at"]) <= instant(at) for p in (start, stop)),
        "SHADOW_MARKET_BASIS",
    )
    first = start["open" if opening else "close"]
    value = log_bps(first, stop["close"])
    return dict(
        schema="market-beta/1",
        market=instrument,
        source=start["source"],
        day=row["day"],
        slot=index,
        begin=(end - 2 * MINUTE).isoformat(),
        end=slot_end,
        basis=start["price_basis"],
        currency=start["currency"],
        venue=start["venue_scope"],
        adjustment=start["adjustment_version"],
        start_price=first,
        stop_price=stop["close"],
        first_kind="open" if opening else "close",
        start_ref=start["bar_hash"],
        stop_ref=stop["bar_hash"],
        observed_bps=value,
        beta=beta,
        baseline_id=row["prior"]["baseline_id"],
        model=row["model_digest"],
        mean_bps=beta * value,
    )


def bind_market(values, forecast):
    check(instant(forecast["slot_end"]) == instant(values["end"]), "SHADOW_MARKET_CHANGED")
    return dict(
        values,
        end=forecast["slot_end"],
        at=forecast["issued_at"],
        sigma_bps=forecast["sigma_6min_bps"],
        forecast_id=forecast["forecast_id"],
    )


def market_from_feed(feed, row, rec):
    """Read only the first known prices and the immutable market beta at issue."""
    from .approved_settlement import _bar

    i = rec["slot"]
    end = instant(rec["end"])
    symbol = row["settings"]["market"]
    at = rec["input_cutoff"]
    a = _bar(feed, row, symbol, end - (1 if i == 0 else 2) * MINUTE, at)
    b = _bar(feed, row, symbol, end, at)
    values = market_control(row, i, a, b, rec["end"], at)
    return bind_market(values, rec["forecast"]) if "forecast" in rec else values


def anchor(row):
    return {
        k: row[k]
        for k in (
            "symbol",
            "close",
            "source",
            "bar_hash",
            "end",
            "available_at",
            "approval",
            "receipt",
            "decision",
            "price_basis",
            "adjustment_version",
            "venue_scope",
            "currency",
        )
    }


def checked_prefix(feed, settings, pin, day, opening, end, at):
    """Verify the same three imports per minute in one indexed query for the entire prefix.

    A different issue or handoff always takes a fresh read. Bounded by the
    exchange session (at most 390 placeholders), including during early close.
    """
    count, tail = divmod(end - opening, MINUTE)
    check(not tail and 0 < count <= 390, "SHADOW_MINUTE_GAP")
    ids = names(settings)[:3]
    tape = feed.minutes(settings, at, day, end.isoformat(), checked=True)
    refs = []
    for i in range(count):
        moment = opening + (i + 1) * MINUTE
        refs.append(minute_bridge._reference(ids, pin, moment))
    sql = (
        "SELECT count(*) FROM imports WHERE kind='minute' AND count=3 AND ref IN ("
        + ",".join("?" for _ in refs)
        + ")"
    )
    for symbol in ids:
        rows = tape[symbol]
        check(len(rows) == count, "SHADOW_MINUTE_GAP")
        for i, bar in enumerate(rows):
            check(instant(bar["end"]) == opening + (i + 1) * MINUTE, "SHADOW_MINUTE_GAP")
            _imported_bar(feed, pin, bar)
    check(feed.db.execute(sql, refs).fetchone()[0] == count, "SHADOW_MINUTE_IMPORT")
    return tape


def _imported_bar(feed, pin, bar):
    check(
        bar["fixture"] is (feed.book.mode == "fixture")
        and bar["approval"] == pin
        and all(_pin(bar[k]) for k in ("bar_hash", "receipt", "decision", "envelope")),
        "SHADOW_MINUTE_IMPORT",
    )


def check_import(feed, settings, pin, moment, bar, at):
    # A supplemental quote has its own topic. A second price version may not
    # impersonate an independently received minute or alter an observed window.
    records = feed.db.execute(
        """SELECT sha,data FROM inputs WHERE kind='minute' AND symbol=? AND day=?
                             AND stop=? AND ready<=?""",
        (bar["symbol"], bar["day"], utc(moment.isoformat()), utc(at)),
    ).fetchall()
    check(len(records) == 1 and digest(records[0][1]) == records[0][0], "SHADOW_MINUTE_CONFLICT")
    ref = minute_bridge._reference(names(settings)[:3], pin, moment)
    check(
        feed.db.execute("SELECT kind,count FROM imports WHERE ref=?", (ref,)).fetchone() == ("minute", 3),
        "SHADOW_MINUTE_IMPORT",
    )
    _imported_bar(feed, pin, bar)


def opening(home, settings, session, at, mode):
    check(mode in ("fixture", "local"), "SHADOW_MODE")
    day = session["session_date"]
    delivery, verifier, pin, plan = _profile(home, day, mode)
    check(settings["symbol"] == plan["symbol"], "SHADOW_SCOPE")
    check(
        instant(plan["verified_at"]) <= instant(at) < instant(plan["valid_until"])
        and instant(plan["verified_at"]) < instant(session["open_at"]),
        "SHADOW_OPENING_CLOCK",
    )
    d = approved_daily.load(
        delivery / "daily.json", plan["daily_pin"], symbol=settings["symbol"], target_session=day, at=at
    )
    require_environment(dict(fixture=mode == "fixture", delivery=d), mode)
    check(
        instant(d["received_at"]) <= instant(plan["verified_at"])
        and instant(d["effective_from"]) <= instant(plan["verified_at"])
        and plan["reviewer"].casefold() not in {s.casefold() for s in d["prior_route"]}
        and all(
            session[k] == d["session"][k]
            for k in (
                "session_type",
                "open_at",
                "close_at",
                "calendar_version",
                "exchange",
                "previous_session",
                "next_session",
            )
        ),
        "SHADOW_PRIOR_SCOPE",
    )
    return Opening(delivery, verifier, pin, plan, d)


def trade_proof(verifier, index, mode, prefix=""):
    proof = _read(verifier / (prefix + "primary-flow-" + str(index) + ".json"), missing="R02_FLOW_REVIEW")
    require_environment(proof, mode)
    return proof


def trade_material(stock, verifier, index, mode, opening_pin, reviewer, profile, prefix=""):
    """The comparison receipt is never used to grant the primary model access."""
    kind = switch.PROXY_INPUT if prefix else switch.PRIMARY_INPUT
    check(kind not in stock.get("supplement_conflicts", []), "R02_FLOW_CONFLICT")
    evidence = stock.get(kind)
    check(evidence and evidence.get(slot_flow.route(profile).field), "R02_FLOW_MISSING")
    proof = trade_proof(verifier, index, mode, prefix)
    check(proof["opening_pin"] == opening_pin and proof["reviewer"] == reviewer, "R02_FLOW_PROOF")
    return dict(evidence=evidence, proof=proof)


def confirm_trade(verifier, index, proof, mode, prefix=""):
    check(canonical(trade_proof(verifier, index, mode, prefix)) == canonical(proof), "R02_FLOW_CHANGED")


def trade_observation(row, index, rows, end, sampled, packet):
    opening = instant(row["prior"]["variance_shares"][0]["bucket_start"])
    check(
        len(rows) == (end - opening) // MINUTE
        and instant(rows[-1]["end"]) == end
        and rows[-1].get(switch.topic(row)) == packet["evidence"],
        "R02_FLOW_CHANGED",
    )
    reset = max((k + 1 for k, b in enumerate(rows) if restrictions.interrupted(b)), default=0)
    return slot_flow.observation(
        row["flow_profile"],
        packet,
        day=row["day"],
        index=index,
        end=end,
        opening=opening,
        reset=reset,
        minute=rows[-1]["bar_hash"],
        cutoff=instant(sampled),
        panel=row["flow_panels"][str(2 * index % 30)],
    )


def next_supplement(feed, row, rec, after, deadline):
    """Only a clock can advance this check. No future payload reaches the model."""
    clock = feed.db.execute(
        "SELECT min(ready) FROM inputs WHERE kind IN ('flow_evidence','cost_evidence','proxy_flow_evidence') "
        "AND symbol=? AND day=? AND stop=? AND ready>? AND ready<=?",
        (row["symbol"], row["day"], utc(rec["end"]), utc(after), utc(deadline.isoformat())),
    ).fetchone()[0]
    return instant(clock) if clock else None


def check_review_flow(feed, rec, at):
    """Check the primary tape at review time, preserving the issue and original label."""
    if "primary_flow" in rec:
        check(
            not feed.changed_supplement(
                switch.PROXY_INPUT
                if rec.get("flow_choice", {}).get("branch") == switch.PROXY
                else switch.PRIMARY_INPUT,
                rec["symbol"],
                rec["day"],
                rec["end"],
                rec["at"],
                at,
                minute=rec["primary_flow"]["minute"],
            ),
            "R02_FLOW_CHANGED",
        )


def checked_trade(feed, row, rec, *, at=None, verifier=None):
    obs = rec["primary_flow"]
    cutoff = at or rec["input_cutoff"]
    end = instant(rec["end"])
    rows = feed.minutes(row["settings"], cutoff, row["day"], rec["end"])[row["symbol"]]
    check(rows and rows[-1].get(switch.topic(row)), "R02_FLOW_CHANGED")
    raw = trade_observation(
        row,
        rec["slot"],
        rows,
        end,
        rec["features"]["received_at"],
        dict(evidence=rows[-1][switch.topic(row)], proof=obs["proof"]),
    )
    check(canonical(raw) == canonical(obs), "R02_FLOW_CHANGED")
    if verifier:
        confirm_trade(verifier, rec["slot"], raw["proof"], feed.book.mode, switch.prefix(row))


def reversals_from_feed(feed, row, rec):
    """Recreate the complete prefix from the prices visible at decision time."""
    from .. import slot_reversal

    cutoff = rec["input_cutoff"]
    stock = row["symbol"]
    entries = feed.minutes(row["settings"], cutoff, row["day"], rec["end"])[stock]
    start = instant(row["prior"]["variance_shares"][0]["bucket_start"])
    reset = max((i for i, r in enumerate(entries, 1) if restrictions.interrupted(r)), default=0)
    check(
        all(
            instant(r["end"]) == start + i * MINUTE
            and not r.get("series_conflict")
            and r["approval"] == row["minute_pin"]
            and r["source"] == row["feeds"]["equity"]["source_ref"]
            and r["price_basis"] == "adjusted"
            for i, r in enumerate(entries, 1)
            if i > reset
        ),
        "R02_REVERSAL_PRICES",
    )
    return slot_reversal.readings(
        slot_reversal.required(row, rec["slot"]),
        row["reversal_panels"],
        row["prior"],
        entries,
        [r.get("bar_hash") for r in entries],
        reset,
        instant(rec["end"]),
    )


def residual_from_feed(feed, row, rec):
    """Independent from factor tapes: reload the stamped M3 prices using the issue cutoff."""
    from .. import slot_residual
    from .approved_settlement import _bar

    end = instant(rec["end"])
    cutoff = rec["input_cutoff"]
    stamps = feed.minutes(row["settings"], cutoff, row["day"], rec["end"])
    n = 2 * (rec["slot"] + 1)
    equity = stamps[row["symbol"]]
    check(len(equity) == n, "R02_RESIDUAL_CLOCK")
    reset = max((i for i, r in enumerate(equity, 1) if restrictions.interrupted(r)), default=0)
    first = n - reset == 2
    at = end - (1 if first else 2) * MINUTE
    legs = {}
    for role in slot_residual.ROLES:
        symbol = row["feeds"][role]["instrument_id"]
        start = _bar(feed, row, symbol, at, cutoff)
        stop = _bar(feed, row, symbol, end, cutoff)
        check(
            start["source"] == stop["source"] == row["feeds"][role]["source_ref"]
            and start["price_basis"]
            == stop["price_basis"]
            == ("adjusted" if role == "equity" else "index_points"),
            "R02_RESIDUAL_PRICES",
        )
        legs[role] = dict(
            start=start["open" if first else "close"],
            close=stop["close"],
            start_hash=start["bar_hash"],
            stop_hash=stop["bar_hash"],
        )
    panel = row["residual_panels"][str(2 * rec["slot"] % 30)]
    return slot_residual.observation(row["residual_basis"], panel, row["prior"], end, reset, legs)
