"""Synthetic inputs and loopback desk only. No real mandate or production release."""
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from test_company_census import census_records
from test_company_handoff import add_history, news_in, new
import test_research_runtime as lab
from trading_system.core import instant
from trading_system.runtime import company_census, desk
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine

SUNDAY = "2026-12-27"


def reopen(root):
    return Engine(Book(root / "fixture", "fixture"), lab.DAY, lab.TARGET)


def seed(root, *, complete=True, selected=True):
    engine = reopen(root)
    rows = census_records(("test", "second"), complete=complete)
    news_in(engine, rows + lab.checked(lab.event([rows[0]])))
    add_history(engine)
    if selected:
        engine.b.select(lab.clock("14:00"), **lab.SETTINGS)
    intake = next(
        t for t in engine.tasks(lab.DAY, lab.SETTINGS) if t.name == "intake" and t.when.hour == 23
    )
    engine.execute(intake)
    return engine


class OwnerFlowTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.at = lab.clock("23:51")
        self.engine = None
        self.addCleanup(self.close_book)

    def close_book(self):
        if self.engine:
            self.engine.b.close()

    @contextmanager
    def server(self):
        web = desk.server(
            self.root,
            0,
            mode="fixture",
            archive=None,
            clock=lambda: instant(self.at),
            stopped=Event(),
            notify=Event(),
            runtime={},
        )
        self.address = web.server_address
        thread = Thread(target=web.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            web.shutdown()
            web.server_close()
            thread.join()

    def request(self, body=None, status=200, route="/api/owner-choice"):
        client = HTTPConnection(*self.address, timeout=5)
        try:
            if body is None:
                client.request("GET", "/api/desk")
            else:
                client.request("POST", route, json.dumps(body), self.headers)
            response = client.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, status, data.get("error"))
            return data
        finally:
            client.close()

    def view(self):
        data = self.request()
        self.headers = {
            "Content-Type": "application/json",
            "X-Desk-Token": data["token"],
            "X-Selection-Revision": data["selection_revision"],
        }
        return data["owner_flow"]

    def handoff(self, settings=lab.SETTINGS):
        view = self.view()
        book = self.engine.b
        self.assertTrue(view["automatic"])
        self.assertEqual(view["choice"], view["handoff"])
        row = book.read("direction_handoff", view["handoff"])
        self.assertEqual(row["actor"], "communicate")
        self.assertEqual(row["proposal"], view["proposal"])
        self.assertEqual(row["weights"], settings["weights"])
        self.assertEqual(len(view["directions"]), 2)
        self.assertCountEqual(row["directions"], [d["ref"] for d in view["directions"]])
        self.assertEqual(view["selected"], row["directions"])
        self.assertEqual(book.read("company_census", view["census"])["choice"], row["version"])
        self.assertEqual(book.read("desk_notice", view["proposal"])["status"], "reviewed")
        self.assertEqual(book.read("desk_notice", view["handoff"])["status"], "handed-to-agent2")
        self.assertIsNone(book.latest("direction_choice", self.at))
        return dict(proposal=view["proposal"], directions=row["directions"])

    @staticmethod
    def company(view, category, symbol):
        group = next(g for g in view["groups"] if g["category"] == category)
        return next(c for c in group["companies"] if c["symbol"] == symbol)

    def choose(self):
        view = self.view()
        self.assertEqual(view["status"], "awaiting-company-selection")
        self.assertEqual(len(view["groups"]), 2)
        for group in view["groups"]:
            self.assertEqual(group["denominator"], 7)
            self.assertEqual(group["included"], sorted(lab.NAMES))
            self.assertEqual(len(group["excluded"]), 1)
            for company in group["companies"]:
                self.assertEqual(set(company["scores"]), set(lab.SETTINGS["weights"]))
                self.assertEqual(company["weights"], lab.SETTINGS["weights"])
                self.assertEqual(len(company["detail"]["quarters"]), 4)
        self.assertFalse(view["members"])
        body = dict(census=view["census"], symbols=["UNIT", "OTHERA"])
        self.request(dict(body, census="0" * 64), 409)
        # Even an existing chart category matching a profile is not a choice.
        self.request(body, 400)
        chosen = {s: self.company(view, "test", s) for s in body["symbols"]}
        body["profiles"] = {s: r["score_version"] for s, r in chosen.items()}
        receipt = self.request(body)
        retry = dict(body, symbols=body["symbols"][::-1], profiles=dict(reversed(body["profiles"].items())))
        self.assertEqual(receipt, self.request(retry))
        other = self.company(view, "second", "UNIT")["score_version"]
        self.request(dict(body, profiles=dict(body["profiles"], UNIT=other)), 409)
        frozen = self.engine.b.read("company_roster", receipt["version"])
        self.assertEqual(frozen["profiles"], chosen)
        self.assertEqual(frozen["company_versions"], {s: r["source_version"] for s, r in chosen.items()})
        self.assertEqual(receipt["effective"], "next_night")
        return receipt["version"]

    def test_same_category_does_not_authorize_excluded_subsector(self):
        from trading_system.runtime import briefs, owner_flow

        self.engine = reopen(self.root)
        rows = census_records()
        extra = dict(rows[0], article_id="different", source_url="https://fixture.invalid/out",
                     facts=["UNIT outside B"], body_sha256=lab.ref("outside B"))
        first = next(r for r in rows if r.get("kind") == "trend")
        second = dict(first, subsector="different")
        directory = next(r for r in rows if r.get("kind") == "directory")
        members = [dict(m, matches=False, source_ref=lab.ref(extra), reason=extra["facts"][0])
                   if m["symbol"] == "UNIT" else m for m in directory["members"]]
        rows += lab.checked(extra) + lab.checked(second) + lab.checked(dict(
            directory, trend_ref=lab.ref(second), members=members,
            article_refs=directory["article_refs"] + [lab.ref(extra)],
        ))
        news_in(self.engine, rows)
        b = self.engine.b
        owner_flow.refresh(b, self.at)
        with self.server():
            self.handoff()
            view = self.view()
            self.assertEqual(sorted(len(g["included"]) for g in view["groups"]), [5, 6])
            self.assertFalse(view["gaps"])
            state = owner_flow.clearance(b, owner_flow.discovery_settings(), self.at)
            one = briefs.binding("agent2", state, "UNIT")
            self.assertEqual(one["directions"], [lab.ref(first)])
            self.assertEqual(set(briefs.binding("agent2", state, "OTHERA")["directions"]),
                             {lab.ref(first), lab.ref(second)})

    def test_revised_directory_blocks_dispatch_even_before_refresh(self):
        from test_company_census import dual_directory_records, replace_job
        from trading_system.runtime import owner_flow, subscription

        self.engine = reopen(self.root)
        rows = dual_directory_records()
        profile = next(r for r in rows if r.get("symbol") == "UNIT")
        news_in(self.engine, replace_job(rows, profile, kind="listing"))
        book = self.engine.b
        at = lab.clock("20:00")
        owner_flow.refresh(book, at)
        settings = owner_flow.discovery_settings()
        view = owner_flow.project(book, settings, at)
        self.assertTrue(view["automatic"])
        before = owner_flow.clearance(book, settings, at)
        self.assertTrue(subscription.allowed("agent2", before, "UNIT"))
        manifest = next(r for r in rows if "directory_manifest" in r)
        update = dict(manifest, revision=2, updated_at=lab.clock("20:01"), body_seen_at=lab.clock("20:02"),
                      first_knowable_at=lab.clock("20:03"), available_at=lab.clock("20:04"),
                      body_sha256=lab.ref("correction"))
        news_in(self.engine, lab.checked(update, reviewer="directory-checker"))
        at = lab.clock("20:15")
        stale = owner_flow.clearance(book, settings, at)
        self.assertFalse(subscription.allowed("agent2", stale, "UNIT"))
        self.assertIn("CENSUS_RECHECK_REQUIRED", stale["gaps"])
        owner_flow.refresh(book, at)
        self.assertFalse(subscription.allowed("agent2", owner_flow.clearance(book, settings, at), "UNIT"))
        self.assertEqual(owner_flow.project(book, settings, at)["status"], "awaiting-directory")

    def test_one_malformed_legacy_origin_isolated_across_preview_and_night(self):
        from trading_system.runtime import service

        self.engine = reopen(self.root)
        self.engine.b.select(lab.clock("14:00"), **lab.SETTINGS)
        rows = lab.checked(lab.article())
        for i, fields in enumerate((dict(source_event="—"), dict(original_publisher="!!!"),
                                    dict(source_event=[]), dict(original_publisher=False))):
            rows += lab.checked(lab.article(article_id=f"bad-{i}", domains=["unrelated"],
                                            body_sha256=lab.ref(i), **fields))
        news_in(self.engine, rows)
        at = lab.clock("20:10")
        service.preview(self.engine, lab.SETTINGS, at)
        result = self.engine.b.read("preview", at)
        self.assertEqual(len(result["news"]), 5)
        self.assertEqual([r["ref"] for r in result["news"] if r["usable"]], [lab.ref(rows[0])])
        self.close_book()
        self.engine = reopen(self.root)
        task = next(t for t in self.engine.tasks(lab.DAY, lab.SETTINGS)
                    if t.name == "prepare" and t.when.hour == 23)
        self.assertTrue(self.engine.execute(task))
        self.assertFalse(self.engine.execute(task))
        checkpoint = self.engine.b.read("checkpoint", task.key)
        night = self.engine.b.read("research", checkpoint["research"])
        self.assertEqual([r["ref"] for r in night["news"] if r["usable"]], [lab.ref(rows[0])])

    def test_invalid_packet_cannot_reopen_an_old_direction_after_restart(self):
        from trading_system.runtime import owner_flow

        self.engine = seed(self.root)
        book = self.engine.b
        view = owner_flow.project(book, lab.SETTINGS, self.at)
        owner_flow.decide(book, dict(restart=view["revision"]), lambda: instant(self.at),
                          book.selection_revision())
        base = next(r for r in census_records(("test", "second")) if r.get("kind") == "trend")
        at = lab.clock("23:52")
        for bad in ([], ["bad"], {"key": 1}, "", "stale", False, None):
            news_in(self.engine, lab.checked(dict(base, packet_ref=bad, available_at=at)))
        owner_flow.refresh(book, at)
        self.assertEqual(owner_flow.project(book, lab.SETTINGS, at)["status"], "awaiting-evidence")
        later = lab.clock("23:53")
        fresh = dict(base, available_at=later)
        news_in(self.engine, lab.checked(fresh))
        owner_flow.refresh(book, later)
        valid = owner_flow.project(book, lab.SETTINGS, later)
        self.assertEqual(valid["status"], "awaiting-directory")
        self.assertTrue(valid["automatic"])
        self.assertEqual([d["ref"] for d in valid["directions"]], [lab.ref(fresh)])

    def test_clock_rollback_cannot_fork_owner_decisions(self):
        from trading_system.runtime import owner_flow, subscription

        self.engine = seed(self.root)
        with self.server():
            ballot = self.handoff()
            old = self.view()
            self.at = lab.clock("23:49")
            owner_flow.refresh(self.engine.b, self.at)
            self.assertIsNone(self.engine.b.latest("direction_handoff", self.at))
            self.request(ballot, 400)
            self.request(dict(restart=old["revision"]), 409)
            self.at = lab.clock("23:55")
            view = self.view()
            self.assertEqual(old["handoff"], view["handoff"])
            confirm = dict(census=view["census"], symbols=["UNIT"],
                           profiles={"UNIT": self.company(view, "test", "UNIT")["score_version"]})
            frozen = self.request(confirm)
            self.close_book()
            self.engine = reopen(self.root)
            self.at = lab.clock("23:54")
            inactive = owner_flow.clearance(self.engine.b, lab.SETTINGS, self.at)
            self.assertIn("OWNER_CLOCK_ROLLBACK", inactive["gaps"])
            self.assertFalse(any(subscription.allowed(role, inactive, "UNIT")
                                 for role in ("agent1", "agent2", "agent3")))
            self.request(dict(confirm, symbols=["OTHERB"],
                              profiles={"OTHERB": self.company(view, "test", "OTHERB")["score_version"]}), 409)
            self.request(dict(restart=view["revision"]), 409)
            self.assertEqual(self.request(confirm), frozen)
            self.at = lab.clock("23:57")
            self.assertEqual(self.view()["members"], ["UNIT"])
            self.assertEqual(len(list(self.engine.b.rows("company_roster", self.at))), 1)
            self.assertEqual(len(list(self.engine.b.rows("direction_handoff", self.at))), 1)
            self.assertIsNone(self.engine.b.latest("direction_restart", self.at))

    def test_multiple_profiles_without_chart_require_explicit_valid_version(self):
        self.engine = seed(self.root, selected=False)
        with self.server():
            self.handoff()
            view = self.view()
            self.assertIsNone(self.request()["selection"])
            body = dict(census=view["census"], symbols=["UNIT"])
            row = self.company(view, "second", "UNIT")
            token = row["score_version"]
            wrong = self.company(view, "second", "OTHERA")["score_version"]
            self.request(body, 400)
            for profiles in (None, [], {}, {"UNIT": None}, {"UNIT": True}, {"UNIT": "not-a-version"},
                             {"UNIT": "0" * 64}, {"UNIT": wrong}, {"UNIT": row["source_version"]},
                             {"UNIT": token, "OTHERA": wrong}):
                with self.subTest(profiles=profiles):
                    self.request(dict(body, profiles=profiles), 400)
            self.assertIsNone(self.engine.b.latest("company_roster", self.at))
            body["profiles"] = {"UNIT": token}
            receipt = self.request(body)
            self.assertEqual(self.engine.b.read("company_roster", receipt["version"])["profiles"], {"UNIT": row})
        self.close_book()
        self.engine = reopen(self.root)
        with self.server():
            self.assertEqual(self.view()["roster"], receipt["version"])
            self.assertEqual(self.request(body), receipt)
            self.assertIsNone(self.request()["selection"])
            self.assertEqual(len(list(self.engine.b.rows("company_roster", self.at))), 1)
            tasks = self.engine.tasks(lab.DAY, None)
            self.assertEqual([t.name for t in tasks], ["intake", "intake", "agent3"])
            self.assertTrue(self.engine.execute(tasks[-1]))
            self.assertFalse(self.engine.execute(tasks[-1]))
            self.at = lab.clock("23:59")
            result = self.view()
            self.assertEqual(result["last_night"]["status"], "ROSTER_SETTINGS_REQUIRED")
            self.assertEqual(result["last_night"]["roster"], receipt["version"])
            self.assertIsNone(result["last_night"]["events"])
            self.assertFalse(result["last_night"]["delivered"])
            for topic in ("roster_handoff", "roster_gate", "daily", "checkpoint", "selection"):
                self.assertIsNone(self.engine.b.latest(topic, self.at))
            self.assertIsNone(self.request()["selection"])

    def legacy_proposal(self):
        """Reconstruct the old immutable document from synthetic evidence, before any refresh."""
        from trading_system.runtime import owner_flow

        self.engine = reopen(self.root)
        news_in(self.engine, census_records(("test", "second")))
        b = self.engine.b
        at = lab.clock("23:48")
        directions = owner_flow._known(b, at, owner_flow.discovery_settings())[0]
        self.assertEqual(len(directions), 2)
        body = dict(at=at, restart=None, weeks=3, expires_at=lab.clock("23:48", "2027-01-14"),
                    directions=directions, status="awaiting-owner-selection")
        version = lab.ref(["direction_proposal", body])
        b.once("legacy-proposal", at,
               lambda: b.send("direction_proposal", version, dict(body, version=version)))
        return dict(proposal=version, directions=sorted(d["ref"] for d in directions))

    def test_open_legacy_proposal_requires_fresh_check_and_no_click(self):
        from trading_system.runtime import owner_flow

        old = self.legacy_proposal()
        book = self.engine.b
        with self.server():
            self.assertIsNone(self.view()["handoff"])
            self.request(old, 400)
            self.assertIsNone(book.latest("company_census", self.at))
            owner_flow.refresh(book, self.at)
            self.assertEqual(self.view()["selected"], old["directions"])
            self.assertTrue(self.view()["automatic"])
            self.assertFalse(self.view()["members"])
            self.assertEqual(len(list(book.rows("company_census", self.at))), 1)

    def test_signed_legacy_subset_is_preserved_without_resigning(self):
        from trading_system.runtime import owner_flow

        old = self.legacy_proposal()
        book = self.engine.b
        subset = dict(old, directions=old["directions"][:1])
        request = lab.ref(subset)
        at = lab.clock("23:49")
        row = dict(subset, at=at, weights=lab.SETTINGS["weights"])
        version = lab.ref(["direction_choice", row])
        receipt = dict(at=at, request=request, version=version, action="proposal", effective="research")

        def legacy_choice():
            book.send("direction_choice", version, dict(row, version=version))
            book.send("owner_receipt", request, receipt)

        book.once("owner/" + request, at, legacy_choice)
        owner_flow.refresh(book, self.at)
        self.close_book()
        self.engine = reopen(self.root)
        book = self.engine.b
        self.at = lab.clock("23:52")
        owner_flow.refresh(book, self.at)
        with self.server():
            view = self.view()
            self.assertEqual(view["choice"], version)
            self.assertEqual(view["selected"], subset["directions"])
            self.assertEqual([g["trend_ref"] for g in view["groups"]], subset["directions"])
            self.assertFalse(view["automatic"])
            self.assertIsNone(view["handoff"])
            before = book.verify()
            self.assertEqual(self.request(subset), receipt)
            self.request(old, 400)
            self.assertEqual(book.verify(), before)
            self.assertEqual(len(list(book.rows("direction_choice", self.at))), 1)
            self.assertIsNone(book.latest("direction_handoff", self.at))
            body = dict(census=view["census"], symbols=["UNIT"])
            self.request(dict(body, profiles={"UNIT": "0" * 64}), 400)
            receipt = self.request(body)
            self.assertEqual(self.request(dict(body, profiles={})), receipt)
            self.assertEqual(self.view()["members"], ["UNIT"])

    def test_chart_cannot_override_mixed_profile_choice_or_bypass_cohort_check(self):
        self.engine = seed(self.root)
        with self.server():
            self.handoff()
            view = self.view()
            chosen = {s: self.company(view, cat, s) for s, cat in (("UNIT", "second"), ("OTHERA", "test"))}
            receipt = self.request(dict(census=view["census"], symbols=list(chosen),
                                        profiles={s: r["score_version"] for s, r in chosen.items()}))
            task = self.night(lab.DAY)
            self.assertEqual(self.engine.b.read("company_roster", receipt["version"])["profiles"], chosen)
            self.assertTrue(self.view()["last_night"]["delivered"])
            self.assertFalse(self.view()["last_use"]["eligible"])
            self.assertIn("MIXED_COHORT", self.engine.b.read("task", task.key)["gaps"])

    def test_unavailable_alternates_are_not_selectable(self):
        build = company_census.build

        def alternatives(*args, **kwargs):
            result = build(*args, **kwargs)
            for symbol, changes in (("UNIT", {"status": "halted"}), ("OTHERA", {"start": True}),
                                    ("OTHERB", {"source_version": None})):
                self.company(result, "test", symbol).update(changes)
            self.company(result, "second", "UNIT")["score_version"] = None
            return result

        with patch.object(company_census, "build", alternatives):
            self.engine = seed(self.root)
        with self.server():
            self.handoff()
            view = self.view()
            body = dict(census=view["census"], symbols=["UNIT", "OTHERA", "OTHERB"])
            for symbol in body["symbols"]:
                token = self.company(view, "test", symbol)["score_version"]
                self.request(dict(body, profiles={symbol: token}), 400)
            unscored = self.company(view, "second", "UNIT")
            receipt = self.request(dict(body, profiles={"UNIT": unscored["source_version"]}))
            frozen = self.engine.b.read("company_roster", receipt["version"])
            self.assertEqual(frozen["profiles"], {s: self.company(view, "second", s) for s in body["symbols"]})

    def night(self, day):
        tasks = [
            t
            for t in self.engine.tasks(day, lab.SETTINGS)
            if t.when.hour == 23 and t.when.minute == 59 and t.name in ("agent3", "prepare")
        ]
        self.assertEqual([t.name for t in tasks], ["agent3", "prepare"])
        for task in tasks:
            self.assertTrue(self.engine.execute(task))
            self.assertFalse(self.engine.execute(task))
        self.at = lab.clock("23:59", day)
        return tasks[1]

    def test_bad_packet_refs_are_isolated_before_night_and_preopen(self):
        from trading_system.runtime import owner_flow

        self.engine = seed(self.root)
        book = self.engine.b

        def choose(**body):
            owner_flow.decide(book, body, lambda: instant(self.at), book.selection_revision())

        view = owner_flow.project(book, lab.SETTINGS, self.at)
        choose(census=view["census"], symbols=["UNIT"],
               profiles={"UNIT": self.company(view, "test", "UNIT")["score_version"]})
        source = lab.article(article_id="checked-legacy", body_sha256=lab.ref("other source"))
        news_in(self.engine, lab.checked(source))
        for day, when, phase, count in ((SUNDAY, "23:55", "v1", 5), (lab.TARGET, "07:01", "v2", 10)):
            # Unreviewed malformed references cannot crash a scheduled job.
            # Even reviewed empty references cannot become direct receipts.
            for i, bad in enumerate((["bad"], {"x": 1}, "", None, False)):
                event = lab.event([source], available_at=lab.clock(when, day), document_id=f"{phase}-{i}",
                                  type="product", packet_ref=bad)
                news_in(self.engine, [event] if i < 2 else lab.checked(event))
            if phase == "v1":
                task = self.night(day)
            else:
                task = next(t for t in self.engine.tasks(day, lab.SETTINGS) if t.part == "v2")
                self.assertTrue(self.engine.execute(task))
            saved = book.read("checkpoint", task.key)
            self.assertEqual(saved["revision"], phase)
            report = book.read("research", saved["research"])
            self.assertEqual(report["quality"]["errors"]["INVALID_PACKET_REF"], count)
            self.assertEqual([r["type"] for r in report["events"]], ["earnings"])

    def test_approval_and_night(self):
        self.engine = seed(self.root)
        with self.server():
            ballot = self.handoff()
            census = self.view()["census"]
            self.assertTrue(self.engine.b.read("company_census", census))
            self.assertFalse(self.engine.b.latest("company_roster", self.at))
        self.close_book()
        self.engine = reopen(self.root)
        with self.server():
            self.assertEqual(self.handoff(), ballot)
            self.assertEqual(self.view()["census"], census)
            self.request(dict(ballot, proposal="0" * 64), 400)
            self.request(ballot, 400)
            self.request(dict(ballot, directions=ballot["directions"][:1]), 400)
            self.assertEqual(self.handoff(), ballot)
            version = self.choose()
            for day in (lab.DAY, SUNDAY):
                task = self.night(day)
                view = self.view()
                b = self.engine.b
                night, use = view["last_night"], view["last_use"]
                self.assertEqual(night["symbols"], ["OTHERA", "UNIT"])
                self.assertEqual((night["events"], night["usable"]), (int(day == lab.DAY), 1))
                self.assertTrue(night["delivered"])
                self.assertEqual(night["coverage"], "partial")
                self.assertEqual(use["roster"], version)
                self.assertEqual(use["revision"], "initial" if day == lab.DAY else "v1")
                self.assertEqual(use["research"], night["research"])
                report = b.read("research", night["research"])
                self.assertEqual(report["roster"], version)
                self.assertFalse(report["review"]["production"])
                frozen = b.read("company_roster", version)["profiles"]
                for row in report["companies"]:
                    for key in ("rank", "weights", "scores", "score_version"):
                        self.assertEqual(row[key], frozen[row["symbol"]][key])
                self.assertEqual(b.read("task", task.key)["day_credit"], 0)
                review = b.read("roster_review", self.at)
                handoff = b.read("roster_handoff", self.at)
                gate = b.read("roster_gate", self.at)
                self.assertEqual(review["decision"], "research_only")
                self.assertEqual(handoff["review"], lab.ref(review))
                self.assertEqual(gate["handoff"], lab.ref(handoff))
                self.assertEqual(gate["research"], use["research"])
                self.assertTrue(use["eligible"])
                self.assertEqual(use["card"], b.read("checkpoint", task.key)["card"])
                self.assertEqual(use["card"], lab.ref(b.read("prior", use["card"])))
                if day == lab.DAY:
                    initial = use
                    self.at = lab.clock("12:00", "2026-12-25")
                    self.request(new, route="/api/selection")
                    self.view()
                    self.request(dict(restart=self.view()["revision"]))
                    intake = next(
                        t
                        for t in self.engine.tasks("2026-12-25", new)
                        if t.name == "intake" and t.when.hour == 23
                    )
                    self.engine.execute(intake)
                    self.at = intake.when.isoformat()
                    self.assertEqual(self.view()["status"], "awaiting-evidence")
                    self.assertEqual(self.view()["roster"], version)
                    # Reopening the question is not a fresh research result.
                    # Only a new assessment can produce the next handoff.
                    from trading_system.runtime.owner_flow import refresh

                    self.at = lab.clock("23:52", "2026-12-25")
                    for row in census_records(("test", "second")):
                        if row.get("kind") == "trend":
                            news_in(self.engine, lab.checked(dict(
                                row, available_at=self.at, logic="New assessment"
                            )))
                    refresh(b, self.at)
                    self.assertNotEqual(self.handoff(new)["proposal"], ballot["proposal"])
                    self.assertEqual(b.read("company_roster", version)["profiles"], frozen)
                    self.assertEqual(self.view()["roster"], version)
                else:
                    self.assertEqual(lab.ref(b.read("prior", initial["card"])), initial["card"])
                    self.assertEqual(len(list(b.rows("company_roster", self.at))), 1)
                    self.assertEqual(len(list(b.rows("direction_handoff", self.at))), 2)
                    self.assertFalse(b.latest("direction_choice", self.at))
            self.at = lab.clock("07:30", lab.TARGET)
            self.request(dict(new, symbol="HAND"), route="/api/selection")
        self.close_book()
        self.engine = reopen(self.root)
        with self.server():
            self.assertEqual(self.view()["roster"], version)
            revision = next(t for t in self.engine.tasks(lab.TARGET, new) if t.part == "v2")
            self.engine.execute(revision)
            self.at = revision.when.isoformat()
            inherited = self.view()["last_use"]
            self.assertEqual((inherited["revision"], inherited["symbol"]), ("v2", "UNIT"))
            self.assertEqual(inherited["roster"], version)
            self.assertEqual(self.engine.b.read("checkpoint", revision.key)["parent"], use["card"])
            self.assertEqual(lab.ref(self.engine.b.read("prior", use["card"])), use["card"])
            outside = self.night(lab.TARGET)
            self.assertIn("OUTSIDE_FROZEN_ROSTER", self.engine.b.read("task", outside.key)["gaps"])
            self.assertIsNone(self.engine.b.read("roster_consumed", outside.key))

    def test_incomplete_directory_and_expiry(self):
        self.engine = seed(self.root, complete=False)
        with self.server():
            self.handoff()
            view = self.view()
            self.assertEqual(view["status"], "awaiting-directory")
            self.assertFalse(view["eligible"])
            self.request(dict(census=view["census"], symbols=["UNIT"]), 409)
            self.at = view["expires_at"]
            self.assertEqual(self.view()["status"], "expired")
            self.request(dict(census=view["census"], symbols=["UNIT"]), 409)
            self.assertIsNone(self.engine.b.latest("company_roster", self.at))

    def supersede(self):
        article = census_records(("test", "second"))[0]
        corrected = dict(
            article,
            revision=2,
            updated_at=lab.clock("23:52"),
            body_seen_at=lab.clock("23:53"),
            first_knowable_at=lab.clock("23:54"),
            available_at=lab.clock("23:55"),
            body_sha256=lab.ref("correction"),
        )
        news_in(self.engine, lab.checked(corrected))
        self.at = lab.clock("23:56")

    def test_superseded_support_before_choice(self):
        self.engine = seed(self.root)
        with self.server():
            self.handoff()
            view = self.view()
            self.supersede()
            self.request(dict(census=view["census"], symbols=["UNIT"],
                              profiles={"UNIT": self.company(view, "test", "UNIT")["score_version"]}), 409)
            self.assertIsNone(self.engine.b.latest("direction_choice", self.at))
            self.assertIsNone(self.engine.b.latest("company_roster", self.at))

    def test_lost_support_after_freeze_has_no_release(self):
        self.engine = seed(self.root)
        with self.server():
            self.handoff()
            version = self.choose()
            self.supersede()
            task = self.night(lab.DAY)
            b = self.engine.b
            self.assertEqual(self.view()["roster"], version)
            self.assertFalse(self.view()["last_night"]["delivered"])
            self.assertEqual(b.read("roster_review", self.at)["decision"], "return")
            self.assertTrue(b.read("roster_rework", self.at))
            for topic in ("roster_handoff", "roster_gate"):
                self.assertIsNone(b.read(topic, self.at))
            self.assertIn("AGENT3_BLOCKED", b.read("task", task.key)["gaps"])
            self.assertIsNone(b.read("checkpoint", task.key))

    def test_complete_directory_cannot_be_confirmed_at_expiry(self):
        self.engine = seed(self.root)
        with self.server():
            self.handoff()
            view = self.view()
            self.assertIn("UNIT", view["eligible"])
            self.assertLess(instant(view["census_expires_at"]), instant(view["expires_at"]))
            self.at = view["census_expires_at"]
            self.assertFalse(self.view()["eligible"])
            self.request(dict(census=view["census"], symbols=["UNIT"]), 409)
            self.assertIsNone(self.engine.b.latest("company_roster", self.at))
