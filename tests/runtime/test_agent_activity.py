"""Isolated local journals, real reservation / response, no network or provider calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, instant
from trading_system.runtime import agent_activity, desk, subscription
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et

DAY = "2026-11-27"
NOW = et(DAY, "20:00")
ROLE = "agent3"
SETTINGS = selection("UNIT", "MKT", "SECT", category="private_topic")


def node(flow, role=ROLE):
    return next(n for n in flow["nodes"] if n["id"] == role)


class Activity(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.book = self.enterContext(closing(Book(self.home / "local", "local")))
        self.book.select((NOW - timedelta(minutes=1)).isoformat(), **SETTINGS)
        self.revision = self.book.selection_revision()
        self.runtime = dict(status="working", job=ROLE, subscription=True)
        self.clock = NOW
        self.enterContext(
            patch(
                "trading_system.runtime.briefs.clearance",
                return_value=dict(due=True, roster="frozen", members=["UNIT"]),
            )
        )
        self.enterContext(patch.object(subscription, "preflight"))
        self.enterContext(patch.object(subscription, "_now", side_effect=lambda: self.clock.isoformat()))

    def read(self, runtime=None, params=None):
        view = desk.display(
            self.home,
            params or {"view": ["current"]},
            None,
            lambda: self.clock,
            "local",
            runtime=self.runtime if runtime is None else runtime,
        )
        flow = view["agent_flow"]
        raw = canonical(flow).decode()
        for fragment in (
            "private_topic",
            "private_text",
            "/private/",
            "example.invalid",
            "_agent_activity",
        ):
            self.assertNotIn(fragment, raw)
        return flow

    def run_once(self, role=ROLE):
        with closing(Book(self.home / "local", "local")) as b:
            return subscription.run(
                b, SETTINGS, role, runtime=self.runtime, selection_revision=self.revision
            )

    def provider(self, reply):
        def prepared(prompt, entry, stop, *, launch):
            with launch():
                if isinstance(reply, BaseException):
                    raise reply
                return reply(prompt, entry, stop)

        return patch.object(subscription, "_invoke", side_effect=prepared)

    @contextmanager
    def invoking(self):
        arrived, release = Event(), Event()

        def fake(prompt, entry, stop):
            arrived.set()
            if not release.wait(15):
                raise TimeoutError()
            return dict(
                overview="private_text",
                gaps=[],
                items=[
                    dict(
                        title="private_text",
                        publisher="fixture",
                        url="https://example.invalid/source",
                        date=DAY,
                        finding="test",
                        limitation="test",
                    )
                ],
            )

        with self.provider(fake), ThreadPoolExecutor(1) as worker:
            future = worker.submit(self.run_once)
            try:
                self.assertTrue(arrived.wait(5))
                yield future
            finally:
                release.set()

    def test_blocked_provider_completes_and_survives_restart(self):
        self.assertNotEqual(node(self.read())["state"], "running")
        with self.invoking() as future:
            self.clock = NOW + timedelta(seconds=3)
            running = self.read()
            self.assertEqual(node(running)["state"], "running")
            self.assertEqual(node(running)["started_at"], NOW.isoformat())
            self.assertIsNone(node(running)["ended_at"])
            self.assertGreater(instant(running["expires_at"]), self.clock)
            snapshot = self.runtime.copy()
            for runtime in (
                {},
                dict(snapshot, job="agent1"),
                dict(snapshot, status="ready"),
                dict(snapshot, subscription=False),
                dict(snapshot, _agent_activity=None),
            ):
                self.assertNotEqual(node(self.read(runtime))["state"], "running")
            self.assertNotEqual(node(self.read(params={"day": [DAY]}))["state"], "running")
        self.assertEqual(future.result()["status"], "leads")
        self.assertNotIn("_agent_activity", self.runtime)
        reported = self.read({})
        self.assertEqual(node(reported)["state"], "delivered")
        self.assertEqual(node(reported)["ended_at"], self.clock.isoformat())
        self.assertEqual(node(reported)["duration_ms"], 3000)
        self.assertEqual(self.read(snapshot), reported)
        self.assertIsNone(reported["expires_at"])
        self.assertEqual(self.book.verify()["messages"], 4)

    def test_timeout_does_not_keep_reporting_work(self):
        with self.invoking():
            self.clock = NOW + timedelta(seconds=251)
            self.assertNotEqual(node(self.read())["state"], "running")

    def test_same_clock_reselection_does_not_restore_activity(self):
        with self.invoking() as future:
            self.clock = NOW + timedelta(seconds=1)
            self.assertEqual(node(self.read())["state"], "running")
            stamp = self.clock.isoformat()
            self.book.select(stamp, **selection("OTHER", "MKT", "SECT"))
            self.assertNotEqual(node(self.read())["state"], "running")
            self.book.select(stamp, **SETTINGS)
            self.assertIsNone(node(self.read())["started_at"])
        self.assertEqual(future.result()["reason"], "DISPATCH_CHANGED")
        self.assertIsNone(self.book.read("research_notes", DAY + "/" + ROLE))
        self.assertIsNone(node(self.read())["ended_at"])

    def test_failure_and_unexpected_exit_do_not_leave_running_activity(self):
        with self.provider(ValueError("/private/private_text")):
            self.assertEqual(self.run_once()["status"], "failed")
        failed = node(self.read())
        self.assertEqual(failed["state"], "blocked")
        self.assertEqual(failed["duration_ms"], 0)
        self.runtime.update(job="learning")
        with self.provider(RuntimeError("crash")):
            with self.assertRaisesRegex(RuntimeError, "crash"):
                self.run_once("learning")
        self.assertNotIn("_agent_activity", self.runtime)
        self.assertIsNotNone(self.book.read("model_request", DAY + "/learning"))
        self.assertIsNone(self.book.read("usage", DAY + "/learning"))
        with patch.object(subscription, "_invoke") as provider:
            self.assertEqual(self.run_once("learning")["status"], "INTERRUPTED")
            provider.assert_not_called()
        self.assertNotEqual(node(self.read(), "learning")["state"], "running")
        self.assertNotEqual(node(self.read({}), "learning")["state"], "running")
        self.book.verify()

    def test_stale_legacy_request_and_unrelated_response_are_not_evidence(self):
        key = DAY + "/" + ROLE
        at = NOW.isoformat()
        self.book.once(
            "request/" + key,
            at,
            lambda: self.book.send(
                "model_request",
                key,
                dict(requested_at=at, role=ROLE, mode="subscription", production=False),
            ),
        )
        self.book.once(
            "response/" + key,
            at,
            lambda: self.book.send(
                "usage", key, dict(invoked_at=at, finished_at=at, role=ROLE, status="leads")
            ),
        )
        self.assertIsNone(node(self.read())["started_at"])

    def test_no_selection_and_projection_failure_leave_base_flow(self):
        with TemporaryDirectory() as folder, closing(Book(Path(folder) / "local", "local")) as blank:
            self.assertEqual(blank.selection_revision(NOW.isoformat()), "empty")
            self.assertIsNone(blank.read("selection", "empty"))
            d = desk.display(
                Path(folder), {"view": ["current"]}, None, lambda: NOW, "local", runtime=self.runtime
            )
            self.assertIsNone(d["selection"])
            self.assertFalse(d["agent_flow"]["events"])
        before = self.read()
        with patch.object(
            agent_activity, "_message", side_effect=agent_activity.sqlite3.OperationalError()
        ):
            self.assertEqual(before, self.read())

    def test_http_snapshot_excludes_internal_marker_and_binding(self):
        from test_application import Integration

        self.web = desk.server(
            self.home,
            0,
            mode="local",
            clock=lambda: self.clock,
            archive=None,
            stopped=Event(),
            notify=Event(),
            runtime=self.runtime,
        )
        Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        status = Integration.request(self, "/api/status")
        with self.invoking():
            self.assertEqual(Integration.request(self, "/api/status"), status)
            view = Integration.request(self, "/api/desk?view=current")
            self.assertNotIn("_agent_activity", view["service"])
            self.assertEqual(node(view["agent_flow"])["state"], "running")
        view = Integration.request(self, "/api/desk?view=current")
        self.assertEqual(node(view["agent_flow"])["state"], "delivered")
        self.assertTrue(set(view["usage"][0]).isdisjoint({"activity_scope", "invoked_at", "request_ref"}))

    def test_reservation_rechecks_the_durable_version_after_context_and_a_b_a(self):
        from trading_system.runtime import briefs

        real = briefs.research_context
        key = DAY + "/" + ROLE

        def race(*args, **kwargs):
            context = real(*args, **kwargs)
            other = selection("OTHER", "MKT", "SECT")
            first = self.book.select_if_current(NOW.isoformat(), other, self.revision)
            self.book.select_if_current(NOW.isoformat(), SETTINGS, first)
            return context

        with patch.object(briefs, "research_context", side_effect=race), patch.object(
            subscription, "_invoke"
        ) as invoke:
            self.assertEqual(self.run_once()["status"], "DEFERRED")
            invoke.assert_not_called()
        self.assertFalse(self.book.has("request/" + key))
        self.assertFalse(self.book.has("provider_block/" + key))
        self.assertIsNone(self.book.read("usage", key))
        self.revision = self.book.selection_revision()
        with patch.object(subscription, "_invoke", return_value=dict(overview="", items=[], gaps=[])):
            self.assertEqual(self.run_once()["status"], "no_evidence")
        self.book.verify()

    def test_preflight_crossing_end_of_window_does_not_consume_a_role(self):
        def late():
            self.clock = et(DAY, "23:00")

        with patch.object(subscription, "preflight", side_effect=late), patch.object(
            subscription, "_invoke"
        ) as invoke:
            self.assertEqual(self.run_once()["status"], "DEFERRED")
            invoke.assert_not_called()
        self.assertFalse(self.book.has("request/" + DAY + "/" + ROLE))

    def test_sleep_after_reservation_does_not_invoke_a_stale_provider(self):
        original = Book.once

        def suspend(book, key, *args, **kwargs):
            done = original(book, key, *args, **kwargs)
            if key.startswith("request/"):
                self.clock = et(DAY, "23:00")
            return done

        with patch.object(Book, "once", suspend), patch.object(subscription, "_invoke") as invoke:
            result = self.run_once()
            self.assertEqual((result["status"], result["reason"]), ("failed", "DISPATCH_CHANGED"))
            self.assertNotIn("invoked_at", result)
            invoke.assert_not_called()
        self.assertTrue(self.book.has("request/" + DAY + "/" + ROLE))
        self.book.verify()

    def test_second_login_cannot_start_after_the_window(self):
        self.clock = et(DAY, "22:59:58")

        def login():
            self.clock = et(DAY, "23:00:01")
            return "/fake/local", {}

        with patch.object(subscription, "client", side_effect=login), patch.object(
            subscription.subprocess, "Popen"
        ) as spawn:
            result = self.run_once()
            self.assertEqual(result["reason"], "DISPATCH_CHANGED")
            self.assertNotIn("invoked_at", result)
            spawn.assert_not_called()
        self.book.verify()

    def test_manual_login_rechecks_selection_before_start(self):
        def login():
            self.book.select_if_current(
                self.clock.isoformat(), selection("NEW", "MKT", "SECT"), self.revision
            )
            return "/fake/local", {}

        with patch.object(subscription, "client", side_effect=login), patch.object(
            subscription.subprocess, "Popen"
        ) as spawn:
            result = subscription.run(self.book, SETTINGS, ROLE, selection_revision=self.revision)
            self.assertEqual(result["reason"], "DISPATCH_CHANGED")
            self.assertNotIn("invoked_at", result)
            spawn.assert_not_called()
        self.book.verify()

    def test_service_dispatch_owns_the_live_invocation(self):
        from unittest.mock import Mock
        from trading_system.runtime import service, workspace

        snapshots = []

        def server(*args, runtime, notify, stopped, **kwargs):
            self.runtime = runtime
            notify.wait = lambda _: stopped.set()
            return Mock()

        def provider(prompt, entry, stop):
            snapshots.append(self.read())
            return dict(overview="", items=[], gaps=[])

        with patch.object(service, "now", return_value=NOW), patch.object(
            workspace, "now", return_value=NOW
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=server
        ), self.provider(
            provider
        ):
            service.serve(
                self.home, 0, self.home / "unused", reader=False, fetch=False, subscription=True
            )
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(node(snapshots[0], "agent1")["state"], "running")
        self.assertIsNone(self.book.latest("fault", NOW.isoformat()))
        self.assertNotIn("_agent_activity", self.runtime)
        completed = node(self.read(), "agent1")
        self.assertEqual((completed["state"], completed["duration_ms"]), ("waiting", 0))
        self.assertEqual(self.book.read("usage", DAY + "/agent1")["status"], "no_evidence")
