"""One isolated session through the standard worker, from an unissued draft to settlement."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from math import log
from unittest import TestCase
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __package__:
    from . import approved_slot_fixture as sf, test_prior_producer as prior
else:
    import approved_slot_fixture as sf, test_prior_producer as prior

qa = sf.qa
from trading_system.core import ET, canonical, decode, digest, instant
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime import approved_view, service, workspace, prior_poll, desk
from trading_system.runtime.clock import et
from trading_system.runtime.feature_producer import PRODUCER, ROLES
from trading_system.runtime.minute_producer_source import _packet
from trading_system.runtime.outcomes import bind
from trading_system.shadow_exchange import private_dir, private_read, store_new
from trading_system.slots import MINUTE
from trading_system.runtime.approved_source import _location

DAY = sf.DAY
SEC = timedelta(seconds=1)


def deliver_prior(home, book, settings, session, args):
    assert book.mode == "fixture"
    received = et(DAY, "08:46").isoformat()
    d = book.latest("prior_draft", received)
    assert d and d["status"] == "REVIEW_REQUIRED", d
    source = private_read(home / "prior-originals/original.json")
    body = private_read(home / "prior-drafts" / (DAY + ".AA.v1.json"))
    env = decode(args["prior"].envelope)
    env["input_snapshot_refs"].append(d["draft_pin"])
    for key in ("generated_at", "effective_from", "available_at"):
        env[key] = received
    route = args["prior_route"]
    gates = args["gate_evidence"].copy()
    gates[2] = qa.qa.mid([route, env])
    raw = prior.producer.handoff(
        source,
        d["input_pin"],
        body,
        d["draft_pin"],
        settings=settings,
        session=session,
        reviewer=prior.REVIEWER,
        mode="fixture",
        at=received,
        envelope=canonical(env),
        prior_route=route,
        gate_evidence=gates,
        received_at=received,
    )
    saved = prior.approved_daily.verify(raw, digest(raw), symbol="AA", target_session=DAY, at=received)
    return raw, saved


def supplier(home, book, stack, cfg, *, controls=None):
    settings, session, args = cfg
    raw, saved = deliver_prior(home, book, settings, session, args)
    audit = et(DAY, "08:48").isoformat()
    frozen = et(DAY, "08:50").isoformat()
    stack.enter_context(patch.object(qa.slot, "m3", partial(qa.slot.m3, asof3=frozen, audit3=audit)))
    stack.enter_context(patch.object(sf, "daily", return_value=(raw, saved)))
    sf.original.cache_clear()
    stack.callback(sf.original.cache_clear)
    options = dict(producer=PRODUCER)
    if controls:
        options["controls"] = controls
    s = sf.Sample(book, event="current", alter=options)
    plan = decode(private_read(s.root / "approval.json"))
    opening = instant(session["open_at"])
    source = private_dir(home / "minute-source", create=True)
    verify = private_dir(home / "checker", create=True)
    check = dict(
        approval=s.pin,
        fixture=True,
        reviewer="observer",
        verified_at=(opening - 2 * MINUTE).isoformat(),
        guard={},
        exports=_location(source),
        verification=_location(verify),
    )
    pin = store_new(verify / "opening.json", canonical(check))
    store_new(
        home / "minute-producer.json",
        canonical(
            {
                DAY: dict(
                    exports=str(source), verification=str(verify), opening_pin=pin, layout="by_symbol"
                )
            }
        ),
    )
    return s, source, verify, plan, opening


def exports(s, root, plan, end, minute, j, expected):
    observed = {}
    for leg in ROLES:
        bar = decode(minute[leg][j]["raw"].encode())
        symbol = bar["instrument_id"]
        row = {
            k: bar[k]
            for k in (
                "kind",
                "source_ref",
                "venue_scope",
                "currency",
                "price_basis",
                "adjustment_version",
                "corporate_action_as_of",
                "halt_status",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "vwap",
                "spread_bps",
            )
        }
        row.update(
            symbol=symbol,
            fixture=True,
            is_final=True,
            is_backfill=False,
            exchange=s.daily["session"]["exchange"],
            start=bar["bar_start"],
            end=bar["bar_end"],
            published_at=(end + 0.25 * SEC).isoformat(),
        )
        raw = canonical(row) + b"\n"
        path = root / (DAY + "." + symbol + ".jsonl")
        if not path.exists():
            path.touch(mode=0o600)
        with path.open("ab") as out:
            out.write(raw)
        _, payload, envelope = _packet(
            raw, symbol, plan, s.pin, s.daily["session"], end, True, end + SEC, end + SEC
        )
        observed[symbol] = digest(envelope)
        expected[leg].append(
            dict(raw=payload.decode(), sha256=digest(payload), frozen_at=(end + 3 * SEC).isoformat())
        )
    return observed


def repeat_line(path, *, identical):
    last = path.read_bytes().splitlines()[-1]
    if not identical:
        changed = decode(last)
        changed["volume"] += 1
        last = canonical(changed)
    with path.open("ab") as dest:
        dest.write(last + b"\n")


def phase(home, state, stack, config, conflict, withdraw=False, tail=None):
    yield et(DAY, "08:46")
    if tail:
        if __package__:
            from .test_approved_flow import ROUTES, flow_packet
        else:
            from test_approved_flow import ROUTES, flow_packet
    s, out, v, plan, opening = supplier(home, state.b, stack, config, controls=ROUTES if tail else None)
    equity = out / (DAY + ".AA.jsonl")
    yield et(DAY, "08:58")
    yield et(DAY, "09:00")
    row = state.b.read("approved_day", DAY)
    assert row and row["slot_ready"], row and row["gaps"]
    yield opening
    expected = {k: [] for k in ROLES}
    for i in range(4):
        m, sig, ev = deepcopy(sf.original(i, s.event))
        sf.deliver_panel(s, ev, i)
        if i == 0:
            yield opening + 20 * SEC
            assert state.current.shadow._history_ready == s.jobs["slot", "0"].key
            assert not (s.delivery / "0.json").exists()
        for j in range(i * 2, i * 2 + 2):
            end = opening + (1 + j) * MINUTE
            observed = exports(s, out, plan, end, ev["delivery"]["minutes"], j, expected)
            yield end + SEC
            name = end.strftime("%Y%m%dT%H%MZ")
            frozen = private_read(s.root / (name + ".capture"))
            proof = dict(
                approval=s.pin,
                end=end.isoformat(),
                reviewer="observer",
                capture=digest(frozen),
                verified_at=(end + 2 * SEC).isoformat(),
                envelopes=observed,
            )
            store_new(v / (name + ".verified"), canonical(proof))
            if j == 3 and tail == "draft":
                from trading_system.runtime import feature_producer as producer

                fn = producer._factors
                original = equity.read_bytes()

                def append(*args, **kwargs):
                    value = fn(*args, **kwargs)
                    repeat_line(equity, identical=False)
                    return value

                with patch.object(producer, "_factors", side_effect=append):
                    yield end + 3 * SEC
                assert not (s.delivery / "1.json").exists()
                # Removing the conflicting line after observation cannot erase the veto.
                equity.write_bytes(original)
                yield end + 8 * SEC
                return
            yield end + 3 * SEC
        assert instant(sig.slot_end) == end
        yield end + 4 * SEC
        ev["delivery"]["minutes"] = deepcopy(expected)
        f = ev["features"]
        refs = set(ev["approved_refs"]) - {f["market_snapshot_ref"], f["transform_audit_ref"]}
        f.update(market_snapshot_ref=bind(expected), transform_audit_ref=bind(ev["delivery"]))
        ev["approved_refs"] = refs | {f["market_snapshot_ref"], f["transform_audit_ref"]}
        for h in ev["health"].values():
            h["available_at"] = (end + 3 * SEC).isoformat()
        if tail == "prefix" and i > 1:
            assert not (s.delivery / (str(i) + ".json")).exists()
            yield end + 8 * SEC
            assert not (s.delivery / (str(i) + ".json")).exists()
            continue
        sf.witness_proposal(s, i, m, ev)
        if tail == "poll" and i:
            flow_packet(s, i, sig, ev, continuous=True)
        if tail and i == 1 and tail != "poll":
            flow_packet(s, i, sig, ev)
            if tail == "prefix":
                other = out / (DAY + ".MB.jsonl")
                original = other.read_bytes()
                repeat_line(other, identical=False)
            if tail in ("before", "same"):
                repeat_line(equity, identical=tail == "same")
        yield end + 6 * SEC
        if tail == "prefix" and i == 1:
            assert state.b.latest("minute_veto", state.now.isoformat())
            other.write_bytes(original)
            yield None
            s.reopen(state.b)
            yield end + 7 * SEC
            yield end + 8 * SEC
            continue
        if tail and i == 1 and tail != "poll":
            if tail == "after":
                repeat_line(equity, identical=False)
            yield end + 8 * SEC
            return
        if conflict and i == 3:
            repeat_line(equity, identical=False)
        if withdraw and i == 1:
            ordinary = state.current.slot

            def revoke(*args, **kwargs):
                result = ordinary(*args, **kwargs)
                proof = v / (name + ".verified")
                proof.rename(proof.with_suffix(".held"))
                return result

            with patch.object(state.current, "slot", side_effect=revoke):
                yield end + 8 * SEC
            return
        yield end + 8 * SEC
        record = state.b.read("approved_forecast", DAY + "/" + str(i))
        assert record, state.b.latest("fault", state.now.isoformat())
        forecast = record["forecast"]
        assert forecast["kind"] == ("NO_PREDICTION" if conflict and i == 3 else "PREDICTION"), forecast
        if i == 0:
            yield None
            s.reopen(state.b)
            yield end + 20 * SEC
            assert len(state.current.restored_minutes._conversions) == 6
            assert not state.current.restored_minutes.checked


def exercise(home, *, conflict=False, withdraw=False, tail=None):
    state = SimpleNamespace(b=Book(home / "fixture", "fixture"), now=et(DAY, "08:45"))
    config = prior.prepare(home)
    state.b.select(et(DAY, "00:00").isoformat(), **config[0])
    state.frames = {}
    # Advance only between service passes. Restart without reloading any in-memory objects.
    def serve(*args, stopped, notify, runtime, **kwargs):
        def tick(_):
            if runtime["status"] == "fault":
                state.error = state.b.latest("fault", state.now.isoformat())
                stopped.set()
                return
            state.frames[state.now] = runtime.copy()
            try:
                n = next(times)
            except StopIteration:
                state.finished = True
                stopped.set()
                return
            except Exception as exc:
                state.error = exc
                stopped.set()
                return
            if n is None:
                stopped.set()
            else:
                state.now = n.astimezone(ET)

        notify.wait = tick
        return Mock()

    def build(book, first, last, *, clock, intake, shadow):
        assert book.mode == "fixture"
        # The real clock is forbidden for fixtures. Retain every scheduled job.
        state.current = Engine(book, first, last, shadow=shadow)
        return state.current

    with ExitStack() as stack:
        times = phase(home, state, stack, config, conflict, withdraw, tail)
        for restart in range(3 if tail == "prefix" else 2):
            with patch.object(service, "Book", return_value=state.b), patch.object(
                service, "server", side_effect=serve
            ), patch.object(service, "Engine", side_effect=build), patch.object(
                service.signal, "signal"
            ), patch.object(
                service, "now", side_effect=lambda: state.now
            ), patch.object(
                workspace, "now", side_effect=lambda: state.now
            ), patch(
                "trading_system.minute_intake._now", side_effect=lambda: instant(state.now.isoformat())
            ), patch.object(
                service, "intake"
            ):
                service.serve(
                    home,
                    0,
                    home / "empty",
                    fetch=False,
                    reader=False,
                    stream=True,
                    features=True,
                    drafts=True,
                )
            if getattr(state, "error", None):
                if isinstance(state.error, Exception):
                    raise state.error
                raise AssertionError(state.error)
            state.b = Book(home / "fixture", "fixture")
            if not restart:
                state.now += SEC
        assert state.finished
    return state


class Handoff(TestCase):
    def run_session(self, conflict=False):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        state = exercise(home, conflict=conflict)
        book = self.book = state.b
        self.addCleanup(book.close)
        self.at = state.now.isoformat()
        self.assertEqual(book.verify()["pending"], 0)
        self.assertEqual(book.verify()["imports"], 8)
        self.assertEqual(
            desk.display(home, {}, None, lambda: state.now, "fixture", approved=True)["prior_drafts"], []
        )
        return approved_view.project(book, self.at, day=DAY, symbol="AA", slot=0)

    def test_continuous_source_conflict_never_feeds_the_flow_history(self):
        from trading_system.runtime import approved_flow as flow

        for tail in ("draft", "before", "after", "same"):
            with self.subTest(tail=tail), TemporaryDirectory() as tmp:
                state = exercise(Path(tmp).resolve(), tail=tail)
                book = state.b
                try:
                    at = state.now.isoformat()
                    day = book.read("approved_day", DAY)
                    report = approved_view.project(book, at, day=DAY, symbol="AA", slot=1)
                    topic = flow._topic(day, 1)
                    raw = book.read(topic, flow._key(day, 1))
                    self.assertEqual(raw and raw["raw"], 5.0 if tail in ("after", "same") else None)
                    kept = [(x["raw"], v["accepted"]) for _, x, v in book.rows(topic, at, labeled=True)]
                    if tail == "same":
                        self.assertEqual(kept, [(5.0, True)])
                        self.assertEqual((report["status"], report["uses"]), ("pending", 2))
                        self.assertIsNone(book.latest("minute_veto", at))
                    else:
                        self.assertFalse(kept)
                        self.assertEqual((report["status"], report["uses"]), ("stopped", 1))
                        self.assertEqual(
                            book.latest("minute_veto", at)["reason"], "MARKET_MINUTE_CONFLICT"
                        )
                    self.assertEqual(book.verify()["pending"], 0)
                finally:
                    book.close()

    def test_conflicted_market_bar_excluded_from_later_submissions_after_restart(self):
        with TemporaryDirectory() as tmp:
            state = exercise(Path(tmp).resolve(), tail="prefix")
            book = state.b
            try:
                at = state.now.isoformat()
                self.assertEqual(book.verify()["imports"], 8)
                self.assertEqual(book.latest("minute_veto", at)["reason"], "MARKET_MINUTE_CONFLICT")
                snapshot = desk.project(book, at=at)
                self.assertEqual(instant(snapshot["minute_conflict"]), et(DAY, "09:34"))
                self.assertEqual(instant(snapshot["minute_pull"]["end"]), et(DAY, "09:38"))
                for i in (1, 2, 3):
                    report = approved_view.project(book, at, day=DAY, symbol="AA", slot=i)
                    self.assertEqual((report["status"], report["uses"]), ("stopped", 1))
                    self.assertIn("MARKET_MINUTE_CONFLICT", report["issue"]["forecast"]["reason_codes"])
                first = approved_view.project(book, at, day=DAY, symbol="AA", slot=0)
                self.assertIsNone(first["label"])
                self.assertIn("MARKET_MINUTE_CONFLICT", first["settlement_gaps"])
            finally:
                book.close()

    def test_later_poll_retracts_affected_quote_on_screen_and_from_next_fit(self):
        from trading_system.runtime import connections, approved_flow as flow, minute_resume

        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            state = exercise(home, tail="poll")
            book = state.b
            t = et(DAY, "09:39") + SEC
            close = et(DAY, "09:38")
            try:
                row = book.read("approved_day", DAY)
                self.assertEqual(
                    approved_view.current(book, t.isoformat(), enabled=True)["live"]["slot"], 3
                )
                raw = home / "minute-source" / (DAY + ".AA.jsonl")
                original = raw.read_bytes()
                repeat_line(raw, identical=False)
                with patch("trading_system.minute_intake._now", return_value=t), patch.object(
                    connections, "stamp", return_value=t.isoformat()
                ):
                    failed = connections.MinutePoll(home, stream=True).tick(
                        Engine(book, DAY, DAY), t, row["settings"]
                    )
                self.assertEqual(failed["reason_codes"], ["STREAM_CONFLICT"])
                self.assertEqual(instant(failed["conflicting_end"]), close)
                raw.write_bytes(original)
            finally:
                book.close()

            after = t + SEC
            visible = desk.display(home, {}, None, lambda: after, "fixture", approved=True)["approved"]
            self.assertFalse(visible.get("live"))
            self.assertEqual(visible["gaps"], ["MARKET_MINUTE_CONFLICT"])
            b = Book(home / "fixture", "fixture", readonly=True)
            try:
                before = (t - timedelta(microseconds=1)).isoformat()
                self.assertIsNone(minute_resume.window_veto(b, close, close, before))
                self.assertEqual(
                    minute_resume.window_veto(b, close, close, t.isoformat()), "MARKET_MINUTE_CONFLICT"
                )
                first = approved_view.project(b, t.isoformat(), day=DAY, symbol="AA", slot=0)
                self.assertAlmostEqual(first["label"]["actual_bps"], 10000 * log(102.6 / 102), places=9)
                self.assertEqual(
                    approved_view.project(b, t.isoformat(), day=DAY, symbol="AA", slot=3)["uses"], 4
                )
                next_day = "2026-04-01"
                engine = Engine(b, next_day, next_day)
                tomorrow = dict(row, day=next_day, at=et(next_day, "09:00").isoformat())
                for i, count in ((1, 1), (2, 1), (3, 0)):
                    old = b.read(flow._topic(row, i), flow._key(row, i))
                    end = et(next_day, "09:30") + (2 * i + 2) * MINUTE
                    current = dict(old, day=next_day, at=(end + 6 * SEC).isoformat(), end=end.isoformat())
                    norm = flow._normalize(engine, tomorrow, current)
                    self.assertEqual(norm["observations"], count)
                self.assertEqual(b.verify()["pending"], 0)
            finally:
                b.close()

    def test_worker_observes_witness_withdrawal_between_the_two_dispatches(self):
        with TemporaryDirectory() as tmp:
            state = exercise(Path(tmp).resolve(), withdraw=True)
            book = state.b
            try:
                report = approved_view.project(book, state.now.isoformat(), day=DAY, symbol="AA", slot=1)
                self.assertEqual((report["status"], report["uses"]), ("stopped", 1))
                rec = book.read("approved_forecast", DAY + "/1")
                self.assertIn("MARKET_MINUTE_EVIDENCE", rec["forecast"]["reason_codes"])
                self.assertEqual(
                    book.read("approved_forecast", DAY + "/0")["forecast"]["kind"], "PREDICTION"
                )
                self.assertEqual(book.verify()["pending"], 0)
            finally:
                book.close()

    def test_same_prior_read_and_settled_after_worker_restart(self):
        end = self.run_session()
        book = self.book
        day = book.read("approved_day", DAY)
        draft = book.latest("prior_draft", self.at)
        self.assertFalse(draft["issued"])
        origin = end["daily"]["draft_origin"]
        self.assertEqual(origin["draft_pin"], draft["draft_pin"])
        self.assertEqual(origin["input_pin"], draft["input_pin"])
        self.assertEqual(origin["observed_at"], et(DAY, "08:45").isoformat())
        self.assertEqual(origin["released_at"], et(DAY, "08:46").isoformat())
        self.assertEqual(end["daily"]["at"], et(DAY, "09:00").isoformat())
        self.assertEqual(draft["prior"], end["daily"]["prior"])
        pending = approved_view.project(
            book, (et(DAY, "09:32") + 7 * SEC).isoformat(), symbol="AA", day=DAY
        )
        self.assertEqual(pending["uses"], 0)
        self.assertIsNone(pending["first_issue"])
        issued = approved_view.project(
            book, (et(DAY, "09:32") + 8 * SEC).isoformat(), symbol="AA", day=DAY, slot=0
        )
        self.assertEqual(issued["status"], "pending")
        self.assertIsNone(issued["label"])
        self.assertEqual(end["issue"], issued["issue"])
        self.assertEqual(end["uses"], 4)
        first = end["first_issue"]
        self.assertEqual(first, issued["first_issue"])
        self.assertEqual(first["forecast_id"], issued["issue"]["forecast"]["forecast_id"])
        self.assertEqual(first["prior_card_id"], draft["prior_card_id"])
        self.assertEqual(first["feature_snapshot_id"], end["issue"]["features"]["feature_snapshot_id"])
        self.assertEqual(end["status"], "mature")
        actual = 10000 * log(102.60 / 102)
        self.assertAlmostEqual(end["label"]["actual_bps"], actual, places=9)
        self.assertAlmostEqual(end["label"]["error_bps"], actual - first["r_hat_bps"], places=9)
        # A matching numeric card alone cannot establish a draft link.
        for key, value in (("input_snapshot_refs", []), ("generated_at", et(DAY, "08:44").isoformat())):
            mismatch = dict(day, prior_envelope=dict(day["prior_envelope"], **{key: value}))
            self.assertIsNone(prior_poll.released_draft(book, mismatch))
        self.assertIsNone(prior_poll.released_draft(book, dict(day, version="v2")))
        self.assertIsNone(
            prior_poll.released_draft(book, dict(day, settings=dict(day["settings"], peers=["BB"])))
        )
        changed = dict(day, sources=dict(day["sources"], band_pin="0" * 64))
        self.assertIsNone(prior_poll.released_draft(book, changed))

    def test_conflicting_close_preserves_the_first_issue_without_a_label(self):
        end = self.run_session(conflict=True)
        self.assertEqual(end["uses"], 3)
        self.assertIsNone(end["label"])
        self.assertEqual(end["settlement_gaps"], ["MARKET_MINUTE_CONFLICT"])
        self.assertEqual(end["first_issue"]["forecast_id"], end["issue"]["forecast"]["forecast_id"])
        latest = approved_view.project(self.book, self.at, day=DAY, symbol="AA", slot=3)
        self.assertEqual(latest["status"], "stopped")
        self.assertIn("MARKET_MINUTE_CONFLICT", latest["issue"]["forecast"]["reason_codes"])
