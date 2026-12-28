"""Never use real filings, a real account or a deployment during these checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, decode
from trading_system.runtime import financials, briefs, brief_material, desk
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed
from test_briefs import report, write, readings
from test_research_runtime import SETTINGS, clock, run
import test_sec_facts as samples


class FinancialPackets(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name).resolve()
        self.b = Book(self.home / "fixture", "fixture")
        self.addCleanup(self.b.close)
        self.b.select(clock("13:00"), **SETTINGS)
        self.f = Feed(self.b)
        src = samples.Projection()
        src.setUp()
        src.sub["tickers"] = ["UNIT"]
        for year in (2024, 2025):
            for q in range(1, 5):
                item = src.filing(year, q)
                start, _ = samples.bounds(year, q)
                for tag, value in ((samples.REV, 120 if year == 2025 else 100), (samples.OPEX, 24)):
                    src.add(item, tag, value, start=start)
        self.raw = (src.sub, src.facts)
        self.files = [write(self.home / str(i), data) for i, data in enumerate(self.raw)]
        self.options = dict(symbol="UNIT", cik="7", files=self.files, clock=lambda: clock("13:05"))

    def test_files_confirm_receipt_and_lock_real_availability(self):
        received = financials.receive(self.b, **self.options)
        self.assertEqual(len(received["quarters"]), 4)
        self.assertTrue(received["review_required"])
        self.assertEqual(len(self.f.records("news", clock("13:04"))), 0)
        self.assertEqual(len(self.f.records("news", clock("13:05"))), 4)
        self.assertTrue(
            all(
                x["status"] == "unverified" and x["rank"] is None
                for x in run(self.f.records("news", clock("13:10")))["companies"]
            )
        )
        self.assertEqual(financials.current(self.b, clock("13:04")), [])
        board = desk.project(self.b, at=clock("13:06"))
        self.assertEqual(board["financials"][0]["version"], received["version"])
        self.assertNotIn("origins", board["financials"][0])
        stable = self.b.verify()
        again = financials.receive(self.b, **dict(self.options, clock=lambda: clock("13:08")))
        self.assertEqual(again, received)
        self.assertEqual(stable, self.b.verify())
        receipt = self.b.root / "financial-receipts" / (received["facts_sha256"] + ".json")
        self.assertEqual(canonical(self.raw[1]), receipt.read_bytes())
        self.assertEqual(receipt.stat().st_mode & 0o077, 0)

    def filing_proposal(self):
        received = financials.receive(self.b, **self.options)
        keys = list(received["lead_refs"].values())
        for i, k in enumerate(keys):
            path = write(self.home / ("body" + str(i)), f"<body>report {i}</body>".encode())
            brief_material.acquire(
                self.b, k, clock=lambda: clock("13:06"), path=path, published_at=clock("13:01")
            )
        data = report("agent2")
        data["readings"] = readings(4)
        for x in data["readings"]:
            x["topic"] = "SEC"
        data["company"][0].update(quarters=[], sources=[0, 1, 2, 3])

        def send(at):
            p = write(
                self.home / "packet",
                dict(
                    role="agent2",
                    mode="fixture",
                    symbol="UNIT",
                    lead_refs=keys,
                    findings=["a", "b", "c", "d"],
                    research=data,
                ),
            )
            return briefs.submit(self.b, "agent2", p, clock=lambda: clock(at))["drafts"][0]

        return received, data, send

    def new_pair(self, at, *, revenue=120):
        from copy import deepcopy

        facts = deepcopy(self.raw[1])
        gaap = facts["facts"]["us-gaap"]
        final = gaap[samples.REV]["units"]["USD"][-1]
        final["val"] = revenue
        gaap[samples.CFO] = {"units": {"USD": [dict(final, val=28)]}}
        newer = write(self.home / "updated-facts", facts, at)
        return financials.receive(
            self.b, **dict(self.options, clock=lambda: clock(at), files=[self.files[0], newer])
        )

    def reviewer(self):
        from test_briefs import Packets

        p = Packets()
        p.b, p.f, p.root = self.b, self.f, self.home
        return p

    def test_exact_filing_set_populates_only_a_reviewed_company(self):
        received, data, send = self.filing_proposal()
        send("13:07")
        row = briefs.advance(self.b, clock("13:08"))["rows"][0]
        self.assertEqual(row["status"], "awaiting_review", row)
        packet = decode((self.b.root / "research-packets" / (row["packet"] + ".json")).read_bytes())
        self.assertEqual(packet["financials"]["version"], received["version"])
        self.assertEqual(len(packet["job"]["quarters"]), 4)
        self.assertTrue(
            all(
                x["status"] == "unverified" and x["rank"] is None
                for x in run(self.f.records("news", clock("13:08")))["companies"]
            )
        )
        folder = self.b.root / "research-reviews"
        receipt = decode((folder / (row["packet"] + ".template")).read_bytes())
        write(
            folder / (row["packet"] + ".json"),
            dict(
                receipt,
                decision="approved",
                reviewer="independent_qa",
                complete_originals=True,
                evidence_matches=True,
                note="fixture",
                reviewed_at=clock("13:09"),
            ),
            "13:09",
        )
        state = briefs.advance(self.b, clock("13:11"))["rows"][0]
        self.assertEqual(state["status"], "delivered", state)
        item = next(
            r for r in run(self.f.records("news", clock("13:11")))["companies"] if r["symbol"] == "UNIT"
        )
        self.assertEqual(item["detail"]["financials"]["rule40"], 40)
        self.assertEqual(item["detail"]["financials"]["profitability"], 20)
        data["company"][0]["quarters"] = report("agent2")["company"][0]["quarters"]
        send("13:12")
        check = briefs.advance(self.b, clock("13:13"))["rows"][0]
        self.assertEqual(check["reason"], "SEC_VALUES_DISAGREE")

    def test_later_snapshot_replaces_pending_packet_and_needs_its_own_review(self):
        from copy import deepcopy
        from trading_system.runtime.research_companies import _quarters
        from trading_system.runtime.research_evidence import ref
        from trading_system.runtime.service import preview
        from test_company_handoff import Engine, first, day

        old, _, send = self.filing_proposal()
        p = self.reviewer()
        key = send("13:07")
        previous = p.row(key, "13:08")["packet"]
        p.review(previous, "13:09")
        new = self.new_pair("13:10")
        self.assertNotEqual(old["version"], new["version"])
        self.assertEqual(
            briefs.queue(self.b, clock("13:10"))["rows"][0]["reason"], "DRAFT_SOURCE_CHANGED"
        )
        row = p.row(key, "13:11")
        self.assertEqual(row["status"], "awaiting_review", row)
        self.assertNotEqual(previous, row["packet"])
        packet = decode((self.b.root / "research-packets" / (row["packet"] + ".json")).read_bytes())
        self.assertEqual(packet["financials"]["id"], new["id"])
        self.assertFalse(self.b.read("research_delivery", key))
        self.assertFalse(self.b.read("research_decision", previous))
        docs = {ref(q): q for q in packet["articles"]}
        job = dict(packet["job"], available_at=packet["at"])
        rows, metrics, band = _quarters(job, docs)
        self.assertEqual((len(rows), metrics["rule40"], band), (4, 40, 3))
        self.assertEqual(rows[-1]["cash_from_operations"], "28")
        stamp = rows[-1]["financial_clock"]
        self.assertEqual(
            (stamp["original_at"], stamp["received_at"], stamp["basis_at"]),
            (clock("13:07"), clock("13:10"), clock("13:10")),
        )
        self.assertEqual(rows[-1]["disclosed_at"], clock("13:01"))
        for field, t in (("basis_at", "13:07"), ("received_at", "13:12"), ("original_at", "13:06")):
            invalid = deepcopy(job)
            invalid["quarters"][-1]["financial_clock"][field] = clock(t)
            with self.assertRaisesRegex(ValueError, "QUARTER_CLOCK"):
                _quarters(invalid, docs)
        for missing in ("financial_version", "financial_receipt"):
            invalid = deepcopy(job)
            del invalid[missing]
            with self.assertRaisesRegex(ValueError, "QUARTER_CLOCK"):
                _quarters(invalid, docs)
        with self.assertRaisesRegex(ValueError, "QUARTER_CLOCK"):
            _quarters(dict(job, available_at=clock("13:09")), docs)
        p.review(row["packet"], "13:12")
        self.assertEqual(p.row(key, "13:13")["status"], "delivered")
        preview(Engine(self.b, first, day), SETTINGS, clock("13:14"))
        panel = desk.project(self.b, at=clock("13:15"))
        (item,) = panel["financials"]
        self.assertEqual(item["version"], new["version"])
        (link,) = item["usage"]
        self.assertTrue(link["profile"] and link["scored"])
        self.assertEqual((link["packet"], link["rule40_points"]), (row["packet"], 3))
        self.assertEqual(
            financials.current(self.b, clock("13:09"), companies=panel["research"]["companies"])[0][
                "usage"
            ],
            [],
        )
        self.b.verify()

    def initial_company(self):
        from test_company_handoff import lab, Engine, first, day, news_in, add_history, service

        engine = Engine(self.b, first, day)
        a, b = lab.article(), lab.article(lab.APPLE)
        bundle = lab.checked(a) + lab.checked(b)
        old, data, send = self.filing_proposal()
        for i, name in enumerate(lab.NAMES[1:], 1):
            peer = lab.company([a, b], symbol=name, index=i)
            for q, source in zip(peer["quarters"], old["quarters"]):
                q.update(quarter=source["quarter"], period_end=source["period_end"], unit=source["unit"])
            bundle += lab.checked(peer)
        news_in(engine, bundle)
        add_history(engine)
        key = send("13:07")
        p = self.reviewer()
        pending = p.row(key, "13:08")
        p.review(pending["packet"], "13:09")
        self.assertEqual(p.row(key, "13:11")["status"], "delivered")
        service.preview(engine, SETTINGS, clock("13:12"))
        before = desk.project(self.b, at=clock("13:13"))
        (record,) = before["financials"]
        self.assertTrue(record["usage"][0]["scored"])
        return engine, data, send, key, p, before

    def revised_company(self):
        from trading_system.runtime import service

        engine, _, _, key, p, before = self.initial_company()
        record = before["financials"][0]
        updated = self.new_pair("13:25", revenue=160)
        queue = briefs.advance(self.b, clock("13:26"))["rows"]
        (next_row,) = (r for r in queue if r["status"] == "awaiting_review")
        self.assertEqual([r["status"] for r in queue], ["awaiting_review", "superseded"])
        self.assertNotEqual(next_row["draft"], key)
        self.assertEqual(p.row(next_row["draft"], "13:27")["packet"], next_row["packet"])
        self.assertEqual(p.row(key, "13:27")["replacement"], next_row["draft"])
        interim = desk.project(self.b, at=clock("13:27"))
        self.assertEqual(interim["financials"][0]["usage"], [])
        self.assertEqual(interim["financials"][1]["usage"], record["usage"])
        self.assertEqual(interim["financials"][0]["version"], updated["version"])
        p.review(next_row["packet"], "13:28")
        self.assertEqual(p.row(next_row["draft"], "13:29")["status"], "delivered")
        service.preview(engine, SETTINGS, clock("13:30"))
        return engine, before

    def test_approved_snapshot_can_update_current_financials_without_changing_frozen_score(self):
        from test_company_handoff import et, day, result

        engine, before = self.revised_company()
        end = et(day, "09:38:08").isoformat()
        preview = desk.project(self.b, at=clock("13:31"))
        new, old = preview["financials"]
        self.assertTrue(new["latest"] and not old["latest"])
        (fresh,), (prior,) = new["usage"], old["usage"]
        self.assertEqual(
            (fresh["profile"], fresh["scored"], prior["profile"], prior["scored"]),
            (True, False, False, True),
        )
        firm = next(c for c in preview["research"]["companies"] if c["symbol"] == "UNIT")
        self.assertEqual(firm["detail"]["financial_version"], new["version"])
        self.assertEqual(firm["scores"]["rule40"], 3)
        self.assertAlmostEqual(firm["detail"]["financials"]["rule40"], 30 + 100 * 96 / 520)
        self.assertEqual(firm["score_source"], prior["company_version"])
        self.assertEqual(firm["source_version"], fresh["company_version"])
        self.assertEqual(firm["score_version"], before["financials"][0]["usage"][0]["score_version"])
        self.assertEqual(preview["research"]["score"], before["research"]["score"])
        self.assertEqual(preview["research"]["score"], 3.9)
        # A saved preview never seeds the scheduled cycle. Its first scheduled
        # assessment sees the revised and independently approved four quarters.
        engine.run(through=end)
        after = desk.project(self.b, at=end)
        (sheet,) = after["financials"]
        self.assertEqual(sheet["id"], new["id"])
        (linked,) = sheet["usage"]
        self.assertTrue(linked["profile"] and linked["scored"])
        self.assertEqual(linked["company_version"], fresh["company_version"])
        self.assertEqual(linked["rule40_points"], 4)
        point = result.project(self.b, end, symbol="UNIT", day=day, slot=0)
        self.assertEqual(point["status"], "mature")
        self.assertEqual(point["card_version"], after["card"]["version"])
        self.assertEqual(point["basis"]["company"]["score"], 4)
        self.assertEqual(point["basis"]["company"]["score_version"], linked["score_version"])
        self.assertEqual(point["basis"]["company"]["score_source"], fresh["company_version"])
        self.b.verify()
        reopened = Book(self.b.root, "fixture", readonly=True)
        try:
            self.assertEqual(desk.project(reopened, at=end)["financials"], after["financials"])
        finally:
            reopened.close()

    def recheck_older_company(self, scenario):
        from test_company_handoff import lab, news_in, service, et, day, result

        e, data, send, key, p, _ = self.initial_company()
        new_key = None
        if scenario == "listing":
            older = next(
                x
                for x in self.f.records("news", clock("13:12"))
                if x.get("kind") == "company" and x.get("symbol") == "UNIT"
            )
            notice = dict(
                kind="listing",
                symbol="UNIT",
                article_refs=[older["status_ref"]],
                status_ref=older["status_ref"],
                status="halted",
                by="author",
                available_at=clock("13:15"),
            )
            news_in(e, lab.checked(notice, when=clock("13:17")))
        else:
            firm = data["company"][0]
            firm.update(name="Newer firm", status="halted" if scenario == "halt" else "active")
            if scenario == "profile":
                firm["basis"][0].update(
                    stage="multiple_customers_and_advantage", customers=["A", "B"], advantage="broader"
                )
            new_key = send("13:14")
            p.review(p.row(new_key, "13:15")["packet"], "13:16")
            self.assertEqual(p.row(new_key, "13:17")["status"], "delivered")
        service.preview(e, SETTINGS, clock("13:18"))
        self.new_pair("13:25", revenue=160)
        queue = briefs.advance(self.b, clock("13:26"))["rows"]

        def renewal(k):
            nxt = next(x["replacement"] for x in queue if x["draft"] == k)
            return next(x for x in queue if x["draft"] == nxt)

        if scenario == "profile":
            latest = renewal(new_key)
            p.review(latest["packet"], "13:27")
            self.assertEqual(p.row(latest["draft"], "13:28")["status"], "delivered")
        returned = renewal(key)
        p.review(returned["packet"], "13:30")
        if scenario == "listing":
            # Reproduce the original journal, then read it again under the upgraded consumer.
            with patch.object(briefs, "declared_at", side_effect=lambda b, d: d["at"]):
                self.assertEqual(p.row(returned["draft"], "13:31")["status"], "delivered")
        else:
            self.assertEqual(p.row(returned["draft"], "13:31")["status"], "delivered")
        end = et(day, "09:38:08").isoformat()
        records = self.f.records("news", clock("13:32"))
        proof = next(
            x
            for x in records
            if x.get("kind") == "verification"
            and x.get("packet_ref") == returned["packet"]
            and x.get("statement_at")
        )
        self.assertEqual(
            (proof["statement_at"], proof["packet_at"], proof["available_at"]),
            (clock("13:07"), clock("13:26"), clock("13:31")),
        )
        service.preview(e, SETTINGS, clock("13:32"))
        e.run(through=end)
        d = desk.project(self.b, at=end)
        c = next(x for x in d["research"]["companies"] if x["symbol"] == "UNIT")
        slot = result.project(self.b, end, symbol="UNIT", day=day, slot=0)
        if scenario == "profile":
            self.assertEqual(
                (c["detail"]["name"], c["scores"]["barrier"], c["total"], c["rank"]),
                ("Newer firm", 5, 4.25, 2),
            )
            self.assertEqual(slot["status"], "mature")
            self.assertEqual(slot["basis"]["company"]["score"], 4.25)
            self.assertEqual(d["financials"][0]["usage"][0]["declared_at"], clock("13:14"))
        else:
            self.assertEqual(
                (c["status"], c["rank"], d["card"], slot["status"]), ("halted", None, None, "stopped")
            )
            self.assertFalse(d["research"]["review"]["allow_prior"])
        self.b.verify()

    def test_financial_renewal_cannot_clear_later_listing_stop_in_older_journal(self):
        self.recheck_older_company("listing")

    def test_earlier_automatic_filing_review_cannot_reactivate_halted_company(self):
        self.recheck_older_company("halt")

    def test_review_order_does_not_override_newer_company_declaration(self):
        self.recheck_older_company("profile")

    def test_partial_filing_set_checks_every_claim_before_acceptance(self):
        from trading_system.runtime.research_companies import _AMOUNTS

        received = financials.receive(self.b, **self.options)
        rows = received["quarters"][:3]
        keys = [received["lead_refs"][q["source_ref"]] for q in rows]
        original = []
        for i, k in enumerate(keys):
            body = write(self.home / ("filing" + str(i)), f"<body>filing {i}</body>".encode())
            brief_material.acquire(
                self.b, k, clock=lambda: clock("13:06"), path=body, published_at=clock("13:01")
            )
            q = rows[i]
            base = {name: q[name] for name in ("quarter", "period_end", "unit")}
            original.append(
                dict(
                    base,
                    source=i,
                    disclosed_at=clock("13:01"),
                    **{k: None if q.get(k) is None else str(q[k]) for k in _AMOUNTS},
                )
            )

        def submit(**change):
            data = report("agent2")
            data["readings"] = readings(3)
            for row in data["readings"]:
                row["topic"] = "SEC"
            data["company"][0].update(
                sources=[0, 1, 2], quarters=[dict(original[0], **change), *original[1:]]
            )
            path = write(
                self.home / "new",
                dict(
                    mode="fixture",
                    role="agent2",
                    symbol="UNIT",
                    lead_refs=keys,
                    findings=["one", "two", "three"],
                    research=data,
                ),
            )
            return briefs.submit(self.b, "agent2", path, clock=lambda: clock("13:07"))["drafts"][0]

        invalid = [
            submit(revenue="990"),
            submit(quarter="2024Q4"),
            submit(unit="test money"),
            submit(source=1),
            submit(period_end="2024-12-30"),
        ]
        early = submit(disclosed_at=clock("12:57"))
        good = submit()
        results = {r["draft"]: r for r in briefs.advance(self.b, clock("13:08"))["rows"]}
        for key in invalid:
            self.assertEqual(results[key].get("reason"), "SEC_VALUES_DISAGREE", results[key])
        self.assertEqual(results[early]["reason"], "SEC_FILING_CLOCK")
        self.assertEqual(results[good]["status"], "awaiting_review", results[good])
        item = decode(
            (self.b.root / "research-packets" / (results[good]["packet"] + ".json")).read_bytes()
        )
        self.assertFalse(item["financials"]["complete"])
        self.assertEqual(len(item["financials"]["missing_documents"]), 1)
        self.assertEqual(len(item["job"]["quarters"]), 3)

    def test_return_to_identical_bytes_requires_review_and_never_backdates(self):
        old, _, send = self.filing_proposal()
        review = self.reviewer()
        key = send("13:07")
        original = review.row(key, "13:08")["packet"]
        review.review(original, "13:09")
        updated = self.new_pair("13:10", revenue=160)
        middle = review.row(key, "13:11")["packet"]
        path = self.b.root / "research-packets"

        def get(ident):
            return decode((path / (ident + ".json")).read_bytes())

        self.assertEqual(get(middle)["job"]["quarters"][-1]["revenue"], "160")
        restored = financials.receive(self.b, **dict(self.options, clock=lambda: clock("13:12")))
        self.assertEqual(restored["first_received_at"], old["received_at"])
        self.assertEqual(restored["facts_sha256"], old["facts_sha256"])
        self.assertEqual(restored["replaced_version"], updated["version"])
        self.assertEqual(restored["received_at"], clock("13:12"))
        self.assertEqual(financials.current(self.b, clock("13:11"))[0]["version"], updated["version"])
        again = financials.receive(self.b, **dict(self.options, clock=lambda: clock("13:13")))
        self.assertEqual(again, restored)
        row = review.row(key, "13:14")
        self.assertEqual(row["status"], "awaiting_review")
        self.assertNotIn(row["packet"], (original, middle))
        waiting = get(row["packet"])
        self.assertEqual(waiting["financials"]["version"], restored["version"])
        q = waiting["job"]["quarters"][-1]
        self.assertEqual((q["revenue"], q["financial_clock"]["basis_at"]), ("120", clock("13:12")))
        self.assertFalse(self.b.read("research_delivery", key))
        self.assertEqual(len(self.f.records("news", clock("13:14"))), 4)
        review.review(row["packet"], "13:15")
        self.assertEqual(review.row(key, "13:16")["status"], "delivered")
        self.b.verify()

    def test_no_quarters_prevents_review_until_original_data_return(self):
        old, _, send = self.filing_proposal()
        review = self.reviewer()
        key = send("13:07")
        packet = review.row(key, "13:08")["packet"]
        review.review(packet, "13:09")
        missing = write(self.home / "blank", dict(self.raw[1], facts={"us-gaap": {}}), "13:10")
        financials.receive(
            self.b, **dict(self.options, files=[self.files[0], missing], clock=lambda: clock("13:10"))
        )
        self.assertEqual(
            briefs.queue(self.b, clock("13:10"))["rows"][0]["reason"], "DRAFT_SOURCE_CHANGED"
        )
        self.assertEqual(review.row(key, "13:11")["status"], "blocked")
        restored = financials.receive(self.b, **dict(self.options, clock=lambda: clock("13:12")))
        self.assertNotEqual(old["version"], restored["version"])
        new = review.row(key, "13:13")
        self.assertEqual(new["status"], "awaiting_review")
        self.assertNotEqual(new["packet"], packet)
        self.assertEqual(
            desk.project(self.b, at=clock("13:14"))["financials"][0]["version"], restored["version"]
        )

    def scheduled_company(
        self,
        *,
        fail_night=False,
        missed=False,
        empty=False,
        recovered=False,
        first_missed=False,
        switched=False,
    ):
        from trading_system.core import instant
        from datetime import timedelta
        from unittest.mock import Mock
        from trading_system.runtime import connections, service, workspace
        from trading_system.runtime.clock import et

        b = Book(self.home / "local", "local")
        self.addCleanup(b.close)
        day = "2026-12-26"
        # Exercise an actual startup index outside the now-protected intake window.
        cursor = et(day, "07:00")
        timeline = [et(day, t) for t in ("07:10", "07:10:03", "23:50", "23:50:09", "23:50:15")]
        if missed or switched:
            timeline = timeline[:2] + [et(day, t) for t in ("20:00", "23:59:05", "23:59:30", "23:59:45")]
        if first_missed:
            timeline = [et(day, t) for t in ("07:19:01", "07:19:05", "07:19:15")]
        if recovered:
            timeline += [et("2026-12-27", t) for t in ("07:10", "07:10:03")]
        b.select(cursor.isoformat(), **SETTINGS)
        cfg = dict(
            ciks=["7"], issuers=[], agent="Research sample@example.invalid", financials={"UNIT": "7"}
        )
        write(self.home / "sources.json", cfg)
        calls = []

        def server(*a, stopped, notify, **kw):
            def tick(_):
                nonlocal cursor
                if not timeline:
                    stopped.set()
                    return
                cursor = timeline.pop(0)
                if switched and cursor.hour == 20:
                    b.select(cursor.isoformat(), **dict(SETTINGS, symbol="NEXT", peers=[]))
                    write(self.home / "sources.json", dict(cfg, financials={"NEXT": "7"}))

            notify.wait = tick
            return Mock()

        def get(url, agent, **kw):
            nonlocal cursor
            pair = "companyfacts" in url
            self.assertEqual(agent, cfg["agent"])
            self.assertTrue(url.startswith("https://data.sec.gov/"))
            calls.append((cursor.strftime("%H:%M:%S"), pair))
            cursor += timedelta(milliseconds=100)
            if pair and fail_night and cursor.hour == 23:
                raise OSError("upstream-private-message")
            if pair and (empty or recovered) and cursor.hour == 23:
                return canonical(dict(self.raw[1], facts={"us-gaap": {}}))
            return canonical(self.raw[int(pair)])

        def start():
            with patch.object(workspace, "now", side_effect=lambda: cursor), patch.object(
                service, "now", side_effect=lambda: cursor
            ), patch.object(service.signal, "signal"), patch.object(
                service, "server", side_effect=server
            ), patch.object(
                financials, "sleep"
            ), patch.object(
                connections.sources, "_now", side_effect=workspace.stamp
            ), patch.object(
                connections.sources, "_get", side_effect=get
            ):
                service.serve(self.home, 0, self.home / "empty", fetch=False, reader=False, filings=True)

        start()
        expected = [("07:00:00", False), ("07:10:00", False), ("07:10:00", True)]
        if first_missed:
            expected = expected[:1]
        elif not (missed or switched):
            expected += [("23:50:00", False), ("23:50:00", True)]
        if recovered:
            expected += [("07:10:00", False), ("07:10:00", True)]
        self.assertEqual(calls, expected)
        restart = cursor.strftime("%H:%M:%S")
        start()
        # The 07:19:15 restart is outside the reservation. The others occur
        # during a protected intake or night preparation and must not re-fetch.
        self.assertEqual(calls, [*expected, (restart, False)] if first_missed else expected)
        end = cursor.isoformat()
        self.assertFalse(b.latest("fault", end))
        if first_missed:
            report = desk.project(b, at=end)
            (one,) = report["financial_intake"]
            self.assertEqual(
                (one["status"], one["planned"], one["symbol"]),
                ("missed", et(day, "07:10").isoformat(), "UNIT"),
            )
            self.assertNotIn("previous", one)
            self.assertEqual(report["financials"], [])
            b.verify()
            return cursor
        record, *later = [x for _, x, _ in b.rows("financial_review", end)]
        self.assertEqual(len(later), 2 if recovered else 1 if empty else 0)
        self.assertEqual(record["received_at"], et(day, "07:10").replace(microsecond=200000).isoformat())
        self.assertEqual(len(record["lead_refs"]), 4)
        self.assertEqual(len(Feed(b).records("news", end)), 8)
        for key in record["lead_refs"].values():
            lead, ready = brief_material.source(b, key, end)
            self.assertEqual(lead["method"], "sec_submissions")
            self.assertLess(instant(ready), instant(record["received_at"]))
        morning = desk.project(b, at=et(day, "07:10:03").isoformat())
        self.assertEqual(morning["financial_intake"][0]["fresh"], True)
        self.assertEqual(morning["financials"][0]["usage"], [])
        self.assertEqual(morning["research"]["at"], et(day, "07:10:03").isoformat())
        after = desk.project(b, at=end)
        if not (empty or recovered):
            self.assertEqual(after["financials"], morning["financials"])
        self.assertIsNone(after["research"]["score"])
        self.assertEqual(
            sum(1 for t, _, _ in b.rows("task", end) if "/intake/" in t), 3 if recovered else 2
        )
        last = after["financial_intake"][0]
        if empty or recovered:
            night = desk.project(b, at=et(day, "23:50:09").isoformat())
            self.assertEqual(night["financials"][0]["quarters"], [])
            self.assertEqual(night["financial_intake"][0]["previous"]["version"], record["version"])
            self.assertEqual(last["version"], after["financials"][0]["version"])
            if recovered:
                self.assertEqual(last["first_received_at"], record["received_at"])
                self.assertEqual(last["received_at"], later[1]["received_at"])
                self.assertEqual((last["quarters"], last["fresh"]), (4, True))
                self.assertNotEqual(last["version"], record["version"])
        elif switched:
            self.assertEqual(
                (last["status"], last["symbol"], last["planned"]),
                ("missed", "NEXT", et(day, "23:50").isoformat()),
            )
            self.assertNotIn("previous", last)
        elif missed:
            self.assertEqual((last["status"], last["reason"]), ("missed", "DEADLINE"))
            self.assertEqual(last["previous"]["version"], record["version"])
            self.assertEqual(last["planned"], et(day, "23:50").isoformat())
        elif fail_night:
            self.assertEqual(last["reason"], "SEC_UNAVAILABLE_OR_INVALID")
            self.assertNotIn("version", last)
        else:
            self.assertEqual(last["version"], record["version"])
            self.assertFalse(last["fresh"])
        self.assertNotIn("upstream-private-message", canonical(after).decode())
        self.assertNotIn("sample@example.invalid", canonical(after).decode())
        b.verify()
        return cursor

    def test_first_late_attempt_with_no_previous_receipt(self):
        self.scheduled_company(first_missed=True)

    def test_missed_intake_uses_its_own_selection_after_switch_and_restart(self):
        self.scheduled_company(switched=True)

    def test_late_intake_does_not_show_the_morning_attempt_as_current(self):
        self.scheduled_company(missed=True)

    def test_scheduled_restore_reuses_leads_and_preserves_prior_usable_time(self):
        self.scheduled_company(recovered=True)

    def test_index_and_statements_share_first_source_and_restart(self):
        self.scheduled_company()

    def test_failed_second_download_does_not_reissue_morning_snapshot(self):
        self.scheduled_company(fail_night=True)

    def test_scheduled_index_is_independent_of_quarterly_failures_and_issuer_rename(self):
        from trading_system.runtime import connections

        cfg = dict(
            ciks=["7"], issuers=[], agent="Research sample@example.invalid", financials={"UNIT": "7"}
        )
        local = Book(self.home / "local", "local")
        self.addCleanup(local.close)
        local.select(clock("13:00"), **SETTINGS)
        feed = Feed(local)
        initial = financials.receive(local, **dict(self.options, clock=lambda: clock("13:01")))

        def receive(when, *responses, profile=cfg):
            write(self.home / "sources.json", profile)
            at = clock(when)
            with patch.object(connections, "stamp", return_value=at), patch.object(
                connections.sources, "_now", return_value=at
            ), patch.object(financials, "sleep"), patch.object(
                connections.sources, "_get", side_effect=responses
            ) as fetch:
                result = connections.receive_public(feed, self.home, at, scheduled=True)
            self.assertEqual(fetch.call_count, len(responses))
            return result, desk.project(local, at=at)["financial_intake"]

        sub, facts = self.raw
        first, seen = receive("13:03", canonical(sub), canonical(facts))
        self.assertEqual((first["hits"], first["rows"]), (8, 4))
        self.assertEqual(seen[0]["version"], initial["version"])
        renamed, latest = receive(
            "13:05",
            canonical(dict(sub, name="New issuer")),
            canonical(dict(facts, entityName="New issuer")),
        )
        self.assertEqual((renamed["hits"], renamed["rows"]), (8, 0))
        self.assertNotEqual(latest[0]["version"], initial["version"])
        self.assertEqual(
            set(local.latest("financial_review", clock("13:05"))["lead_refs"].values()),
            set(initial["lead_refs"].values()),
        )
        self.assertEqual(len(feed.records("news", clock("13:05"))), 8)
        failed, view = receive("13:07", profile=dict(cfg, financials={"UNIT": "9"}))
        self.assertEqual(
            (failed["hits"], view[0]["finished"], view[0]["reason"]),
            (0, clock("13:07"), "FINANCIAL_CONFIG"),
        )
        _, view = receive("13:08", canonical(sub), profile=dict(cfg, financials={"OUT": "7"}))
        self.assertEqual(view, [])
        missing, view = receive("13:09", canonical(sub), OSError())
        self.assertEqual((missing["hits"], view[0]["status"]), (8, "unavailable"))
        missing, view = receive("13:10", OSError())
        self.assertEqual((missing["hits"], view[0]["reason"]), (0, "SEC_SUBMISSIONS_MISSING"))
        local.verify()

    def test_only_authorized_selected_financials_can_request_companyfacts(self):
        from trading_system.runtime import connections

        cfg = dict(
            ciks=["7"], issuers=[], agent="Research sample@example.invalid", financials={"UNIT": "7"}
        )
        local = Book(self.home / "local", "local")
        self.addCleanup(local.close)
        local.select(clock("13:00"), **SETTINGS)
        feed = Feed(local)

        def deliver(data, when):
            write(self.home / "sources.json", data)
            with patch.object(connections, "stamp", return_value=clock(when)), patch.object(
                connections.sources, "_now", return_value=clock(when)
            ):
                return connections.receive_public(feed, self.home, clock(when), scheduled=True)

        with patch.object(connections.sources, "_get", return_value=canonical(self.raw[0])) as get:
            self.assertIn(
                "FINANCIAL_CONFIG", deliver(dict(cfg, financials={"UNIT": "9"}), "13:01")["gaps"]
            )
            self.assertIn("SEC_CONTACT_REQUIRED", deliver(dict(cfg, agent="No contact"), "13:02")["gaps"])
            self.assertFalse(get.called)
            for t, who in [("13:03", {}), ("13:04", {"OUTSIDE": "7"})]:
                row = deliver(dict(cfg, financials=who), t)
                self.assertNotIn("financials", row)
            self.assertEqual(get.call_count, 2)
            self.assertTrue(all("submissions" in call.args[0] for call in get.call_args_list))
        self.assertFalse(local.latest("financial_review", clock("13:09")))

    def test_scope_rechecked_at_transmission_after_rate_limit(self):
        from trading_system.runtime import connections

        cfg = dict(
            ciks=["7"], issuers=[], agent="Research sample@example.invalid", financials={"UNIT": "7"}
        )
        b = Book(self.home / "local", "local")
        self.addCleanup(b.close)
        f = Feed(b)
        b.select(clock("13:00"), **SETTINGS)
        for when, reason in (("13:01", "CIK_SCOPE"), ("13:03", "FINANCIAL_SCOPE")):
            path = write(self.home / "sources.json", cfg)
            at = clock(when)

            def pause(_):
                if reason == "CIK_SCOPE":
                    write(path, dict(cfg, financials={}))
                else:
                    b.select(at, **dict(SETTINGS, symbol="OTHER", peers=[]))

            with patch.object(connections, "stamp", return_value=at), patch.object(
                connections.sources, "_now", return_value=at
            ), patch.object(financials, "sleep", side_effect=pause), patch.object(
                connections.sources, "_get", return_value=canonical(self.raw[0])
            ) as get:
                report = connections.receive_public(f, self.home, at, scheduled=True)
            self.assertEqual(get.call_count, 1)
            self.assertIn("submissions", get.call_args.args[0])
            self.assertEqual(report["financials"][0]["reason"], reason)
            self.assertIsNone(b.latest("financial_review", at))

        path = write(self.home / "sources.json", dict(cfg, ciks=["7", "9"]))
        with patch.object(connections, "sleep", side_effect=lambda _: write(path, cfg)), patch.object(
            connections.sources, "_get", return_value=canonical(self.raw[0])
        ) as get:
            result = connections.public_filings(self.home)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(result[-1]["reason"], "SOURCE_CONFIG_CHANGED")
        b.verify()

    def test_no_inferred_cik_or_automatic_external_access(self):
        for kw, code in (
            (dict(cik="6"), "SEC_CIK_MISMATCH"),
            (dict(symbol="OTHER"), "FINANCIAL_SCOPE"),
            (dict(files=[]), "SEC_PAIR_REQUIRED"),
            (dict(download=True, files=[]), "OFFLINE_ONLY"),
        ):
            with self.assertRaisesRegex(ValueError, code):
                financials.receive(self.b, **dict(self.options, **kw))
        self.assertFalse(self.b.latest("financial_review", clock("13:07")))

    def test_public_client_whitelist_order_agent_scope_and_no_test_data_in_local(self):
        local = Book(self.home / "local", "local")
        self.addCleanup(local.close)
        local.select(clock("13:00"), **SETTINGS)
        data = dict(ciks=["7"], issuers=[], agent="Contact invalid")
        opts = dict(self.options, files=[], download=True)
        path = write(self.home / "sources.json", data)
        with patch.object(
            financials.sources, "_get", side_effect=list(map(canonical, self.raw))
        ) as get, patch.object(financials, "sleep"):
            with self.assertRaisesRegex(ValueError, "SEC_CONTACT_REQUIRED"):
                financials.receive(local, **opts)
            write(path, dict(data, agent="Research sample@example.invalid"))
            with self.assertRaisesRegex(ValueError, "CIK_SCOPE"):
                financials.receive(local, **dict(opts, cik="999"))
            self.assertFalse(get.called)
            item = financials.receive(local, **opts)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(
                get.call_args_list[0].args[0], "https://data.sec.gov/submissions/CIK0000000007.json"
            )
            self.assertEqual(
                get.call_args_list[1].args[0],
                "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000007.json",
            )
            self.assertNotIn("example.invalid", canonical(item).decode())
        write(self.files[1], dict(self.raw[1], provenance=dict(isFixture=True)))
        with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
            financials.receive(local, **self.options)

    def test_cli_private_import_and_courier_waits_for_off_session(self):
        from datetime import timedelta
        from subprocess import run as execute
        from trading_system.runtime.workspace import stamp, REPO
        from trading_system.core import instant

        home = self.home / "isolated"

        def trade(*opts):
            proc = execute(
                [str(REPO / "trade"), *opts, "--root", str(home)],
                cwd=REPO,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-200:])
            return decode(proc.stdout)

        trade("select", "--symbol", "UNIT", "--market", "MKT", "--sector", "SECT", "--category", "test")
        info = trade(
            "financials",
            "--symbol",
            "UNIT",
            "--cik",
            "7",
            "--file",
            str(self.files[0]),
            "--file",
            str(self.files[1]),
        )["financials"]
        self.assertTrue(info["review_required"])
        key = next(iter(info["lead_refs"].values()))
        file = write(self.home / "article", b"<html><body>isolated material</body></html>")
        material = trade(
            "material", "--lead", key, "--file", str(file), "--published-at", "2025-01-01T00:00:00Z"
        )
        self.assertFalse(material["approved"])
        proposal = report("learning")
        proposal["paper"][0]["year"] = 2024
        payload = dict(
            mode="local",
            role="learning",
            symbol="UNIT",
            lead_refs=[key],
            findings=["x"],
            research=proposal,
        )
        p = write(self.home / "paper", payload)
        entry = trade("draft", "--role", "learning", "--file", str(p))["research"]["rows"][0]
        self.assertEqual(entry["status"], "awaiting_review", entry)
        b = Book(home / "local", "local")
        self.addCleanup(b.close)
        courier = briefs.Courier()
        self.assertFalse(courier.tick(b, stamp()))
        registry = home / "research-reviews"
        blank = decode((registry / (entry["packet"] + ".template")).read_bytes())
        proof = dict(
            blank,
            decision="approved",
            reviewer="independent_qa",
            complete_originals=True,
            evidence_matches=True,
            note="Isolated check",
            reviewed_at=stamp(),
        )
        path = registry / (entry["packet"] + ".json")
        path.write_bytes(canonical(proof))
        path.chmod(0o600)
        clock2 = instant(stamp()) + timedelta(seconds=10)
        self.assertFalse(courier.tick(b, clock2.isoformat(), session_open=True))
        self.assertFalse(Feed(b).records("learning", clock2.isoformat()))
        at = (clock2 + timedelta(seconds=5)).isoformat()
        self.assertTrue(courier.tick(b, at))
        self.assertEqual(len(Feed(b).records("learning", at)), 1)
        self.assertFalse(courier.tick(b, (clock2 + timedelta(seconds=20)).isoformat()))
        correction = (clock2 + timedelta(seconds=30)).isoformat()
        revised = write(self.home / "edited", b"<html><body>revised study</body></html>")
        brief_material.acquire(
            b, key, clock=lambda: correction, path=revised, published_at="2025-01-01T00:00:00Z"
        )
        # An external client has already processed the withdrawal. No new delivery is necessary.
        briefs.advance(b, correction)
        self.assertTrue(courier.tick(b, correction))
        self.assertFalse(Feed(b).records("learning", correction))
        self.assertFalse(courier.tick(b, (clock2 + timedelta(seconds=40)).isoformat()))
        self.assertTrue(b.verify()["messages"])
