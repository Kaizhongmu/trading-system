"""Anonymous submissions bytes. No live acquisition or system clocks."""
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest
from trading_system.runtime import research_sources as src
from trading_system.runtime.sec_disclosures import indexed

START = "2026-12-27T12:00:00Z"
SEEN = "2026-12-27T12:00:01Z"
TARGET = "0000000007-26-000022"


def recent(n=22):
    return dict(
        accessionNumber=[f"0000000007-26-{i + 1:06d}" for i in range(n)],
        form=[("4", "144", "25-NSE")[i % 3] if i < 16 else "8-K" for i in range(n)],
        primaryDocument=[f"sub/doc{i}.htm" if i < 16 else f"doc{i}.htm" for i in range(n)],
        items=["2.02,9.01" if i == 21 else "7.01" for i in range(n)],
        acceptanceDateTime=[f"2026-12-24T11:{i % 60:02d}:00Z" for i in range(n)],
    )


def packet(rows):
    return canonical(dict(cik=1, name="Sample", tickers=["UNIT"], filings=dict(recent=rows)))


def read(data, **options):
    with patch.object(src, "_get", side_effect=AssertionError("no download")), patch.object(
        src, "_now", side_effect=AssertionError("no wall clock")
    ):
        return src.sec_index(data, cik="1", started_at=START, observed_at=SEEN, **options)


class SecIndex(TestCase):
    def test_target_after_bad_paths_matches_the_bounded_row_byte_for_byte(self):
        data = packet(recent(1000))
        page = read(data, limit=22)
        self.assertEqual(len(page), 22)
        for i, row in enumerate(page[:16], 1):
            self.assertEqual((row["reason"], row["index_position"]), ("SEC_DOCUMENT", i))
            self.assertNotIn("source_url", row)
            self.assertEqual(row["request_sha256"], digest(data))
            self.assertEqual(row["available_at"], SEEN)
        self.assertTrue(all(indexed(r) for r in page[16:]))
        (target,) = read(data, accession=TARGET)
        self.assertEqual(target, page[21])
        self.assertEqual(target["item_202"], "original")
        self.assertEqual(target["acceptance_text"], "2026-12-24T11:21:00Z")
        self.assertEqual(
            target["source_url"],
            "https://www.sec.gov/Archives/edgar/data/1/000000000726000022/doc21.htm",
        )
        self.assertEqual(target["request_sha256"], digest(data))
        self.assertEqual(
            (target["started_at"], target["first_seen_at"], target["available_at"]), (START, SEEN, SEEN)
        )
        self.assertEqual(target["admission"], "lead")
        self.assertIsNone(target["published_at"])
        self.assertIsNone(target["body_seen_at"])

    def test_public_adapter_keeps_the_original_limit_and_receipt(self):
        rows = recent(1000)
        rows["primaryDocument"][9] = "ok.htm"
        data = packet(rows)
        snapshot = {}
        with patch.object(src, "_get", return_value=data) as fetch, patch.object(
            src, "_now", side_effect=[START, SEEN]
        ):
            page = src.sec_records("1", agent="sample", snapshot=snapshot)
        fetch.assert_called_once_with("https://data.sec.gov/submissions/CIK0000000001.json", "sample")
        self.assertEqual(len(page), 10)
        self.assertEqual(page, read(data))
        self.assertEqual(page[9]["accession"], rows["accessionNumber"][9])
        self.assertNotIn(TARGET, [r.get("accession") for r in page])
        self.assertEqual(snapshot, {"submissions": data})

    def test_disallowed_documents_never_become_leads_or_poison_neighbors(self):
        rows = recent()
        for doc in (
            "..",
            ".",
            "../safe.htm",
            "x/./safe.htm",
            "dir/safe.htm",
            "x..htm",
            "https://example.org/doc.htm",
            "//other.org/name",
            "doc.htm?q=1",
            "doc.htm#part",
            r"dir\safe.htm",
            "%2e%2e%2fsafe.htm",
            "doc%20name.htm",
            None,
            [],
            0,
            "",
        ):
            with self.subTest(doc=doc):
                rows["primaryDocument"][21] = doc
                data = packet(rows)
                (bad,) = read(data, accession=TARGET)
                self.assertEqual(bad["reason"], "SEC_DOCUMENT")
                self.assertNotIn("source_url", bad)
                self.assertTrue(indexed(read(data, limit=22)[20]))

    def test_duplicate_even_outside_prefix_is_not_a_unique_match(self):
        rows = recent(1000)
        rows["accessionNumber"][-1] = TARGET
        for doc in ("conflict.htm", "doc21.htm", "../invalid"):
            rows["primaryDocument"][-1] = doc
            raw = packet(rows)
            self.assertEqual(read(raw, accession=TARGET)[0]["reason"], "SEC_ACCESSION_CONFLICT")
            page = read(raw, limit=22)
            self.assertEqual(page[21]["reason"], "SEC_ACCESSION_CONFLICT")
            self.assertTrue(indexed(page[20]))

    def test_no_fallback_for_unknown_scope_missing_or_misaligned_columns(self):
        data = packet(recent())
        self.assertEqual(
            read(data, accession="0000000007-26-000099")[0]["reason"], "SEC_ACCESSION_NOT_FOUND"
        )
        for key in ("", "22", TARGET.replace("-", ""), TARGET + " ", True, []):
            self.assertEqual(read(data, accession=key)[0]["reason"], "SEC_ACCESSION")
        for key in ("items", "acceptanceDateTime", "form", "primaryDocument"):
            rows = recent()
            rows[key].pop(0)
            self.assertEqual(read(packet(rows), accession=TARGET)[0]["reason"], "SEC_COLUMN_LENGTH")
            del rows[key]
            self.assertEqual(read(packet(rows), accession=TARGET)[0]["reason"], "SEC_COLUMN_LENGTH")
        for key in ("items", "acceptanceDateTime"):
            rows = recent()
            rows[key][21] = None
            self.assertEqual(read(packet(rows), accession=TARGET)[0]["reason"], "SEC_INDEX_INCOMPLETE")
        with self.assertRaisesRegex(ValueError, "SEC_CLOCK"):
            src.sec_index(data, cik="1", started_at=SEEN, observed_at=START, accession=TARGET)
        self.assertEqual(
            src.sec_index(data, cik="2", started_at=START, observed_at=SEEN, accession=TARGET)[0][
                "reason"
            ],
            "SEC_CIK_MISMATCH",
        )

    def test_unrelated_bad_accession_and_form_remain_local(self):
        rows = recent()
        rows["accessionNumber"][0] = []
        rows["form"][1] = None
        page = read(packet(rows), limit=22)
        self.assertEqual(page[0]["reason"], "SEC_ACCESSION")
        self.assertEqual(page[1]["reason"], "SEC_FORM")
        self.assertTrue(indexed(page[-1]))

    def test_malformed_response_or_unsafe_scope_never_expands_the_request(self):
        with patch.object(src, "_get", side_effect=AssertionError("invalid request")):
            for cik, limit in [("1/2", 10), ("1", True), ("1", 0), ("1", 101)]:
                with self.assertRaisesRegex(ValueError, "SEC_SCOPE"):
                    src.sec_records(cik, limit=limit, agent="sample")
        for raw in [b"{", b'{"cik": 1, "cik": 2}', b'{"cik": 1, "name": "x", "filings": []}']:
            (row,) = read(raw, accession=TARGET)
            self.assertEqual(row["reason"], "SEC_UNAVAILABLE_OR_INVALID")
            self.assertEqual(row["request_sha256"], digest(raw))
            self.assertEqual(row["observed_at"], SEEN)

    def test_offline_cli_selects_one_receipt_without_opening_the_application(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json
        from trading_system.runtime import __main__ as cli

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "response.json"
            path.write_bytes(packet(recent()))
            path.chmod(0o600)
            argv = ["trade", "sec-index", "--file", str(path), "--cik", "1", "--accession", TARGET]
            out = StringIO()
            with patch("sys.argv", argv), patch.object(
                src, "_get", side_effect=AssertionError("no network")
            ), patch.object(
                cli, "_managed_workspace", side_effect=AssertionError("no app")
            ), redirect_stdout(
                out
            ):
                cli.main()
            receipt = json.loads(out.getvalue())
            self.assertEqual(receipt["lead"]["accession"], TARGET)
            self.assertEqual(receipt["review"], "not_reviewed")
            self.assertIsNone(receipt["lead"]["published_at"])
            self.assertFalse(receipt["production"])

    def test_nested_prefix_does_not_erase_the_full_index_for_authorized_financials(self):
        data = packet(recent())
        snapshot = {}
        with patch.object(src, "_get", return_value=data):
            rows = src.sec_records("1", agent="sample", snapshot=snapshot)
        self.assertTrue(all(r["reason"] == "SEC_DOCUMENT" for r in rows))
        self.assertEqual(snapshot["submissions"], data)
        for t in ("tomorrow", "2027-03-13T10:00:00Z"):
            cols = recent()
            cols["acceptanceDateTime"][-1] = t
            self.assertEqual(read(packet(cols), accession=TARGET)[0]["reason"], "SEC_ACCEPTANCE_CLOCK")
        from trading_system.runtime.sec_disclosures import _attachment

        folder = "https://www.sec.gov/Archives/edgar/data/1/000000000726000022/"
        for href in (".", "..", "x/../file.htm", folder + ".", folder + "%2E", folder + "doc.htm?src=1"):
            self.assertIsNone(_attachment(href, folder, folder + "doc.htm"))


class SystemTLSTest(TestCase):
    def test_system_trust_one_bounded_request_and_contact_only_on_stdin(self):
        from subprocess import CompletedProcess

        agent = "Synthetic Research contact-placeholder"
        for url in (
            "https://data.sec.gov/submissions/CIK0000000001.json",
            "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json",
            "https://www.sec.gov/Archives/edgar/data/1/000000000726000022/doc.htm",
        ):
            with patch.object(src.sys, "platform", "darwin"), patch(
                "subprocess.run", return_value=CompletedProcess([], 0, b"abc\n\n200")
            ) as run:
                self.assertEqual(src._get(url, agent, limit=4), b"abc\n")
            (cmd,) = run.call_args.args
            kw = run.call_args.kwargs
            self.assertEqual(cmd[:2], ["/usr/bin/curl", "-q"])
            self.assertEqual(cmd[-1], url)
            self.assertEqual(cmd[cmd.index("--proto") + 1], "=https")
            self.assertEqual(cmd[cmd.index("--max-filesize") + 1], "4")
            self.assertEqual(cmd[cmd.index("--max-redirs") + 1], "0")
            self.assertEqual(kw["input"], ("User-Agent: " + agent + "\n").encode())
            self.assertNotIn(agent, repr(cmd) + repr(kw["env"]))
            self.assertFalse(set(cmd) & {"-k", "--insecure", "--location", "-L", "--retry", "--config"})
            self.assertEqual(run.call_count, 1)

    def test_errors_do_not_fall_back_or_follow_redirects(self):
        from subprocess import CompletedProcess, TimeoutExpired

        url = "https://data.sec.gov/submissions/CIK0000000001.json"
        with patch.object(src.sys, "platform", "darwin"), patch.object(
            src, "HTTPSConnection", side_effect=AssertionError
        ):
            for status, body, code in [
                (60, b"", "SEC_TLS"),
                (63, b"", "SOURCE_SIZE"),
                (0, b"abc\n302", "SOURCE_STATUS"),
                (0, b"\n200", "SOURCE_SIZE"),
                (0, b"long\n200", "SOURCE_SIZE"),
            ]:
                with patch("subprocess.run", return_value=CompletedProcess([], status, body)) as run:
                    with self.assertRaisesRegex(ValueError, code):
                        src._get(url, "test", limit=3)
                    self.assertEqual(run.call_count, 1)
            with patch("subprocess.run", side_effect=TimeoutExpired("curl", 18)):
                with self.assertRaisesRegex(ValueError, "SEC_TRANSPORT"):
                    src._get(url, "test")
            with patch("subprocess.run", side_effect=AssertionError):
                for bad in (url + "?more", url + "/.", url.replace("/CIK", "/%2fCIK")):
                    with self.assertRaises(ValueError):
                        src._get(bad, "test")
                with self.assertRaises(ValueError):
                    src._get(url, "bad\ncontact")
