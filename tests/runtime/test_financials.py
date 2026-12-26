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
        self.b = Book(self.home / "model", "fixture")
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

    def test_exact_filing_set_populates_only_a_reviewed_company(self):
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
            briefs.submit(self.b, "agent2", p, clock=lambda: clock(at))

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
