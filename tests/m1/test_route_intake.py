"""Generated relationship and clock probes. No archival or production material."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from trading_system.core import canonical, decode, digest
from trading_system.intake import audit_article
from trading_system.news_routes import APPLE, WEB, merge_routes
from trading_system.route_intake import audit_route_intake, build_route_intake

SEEN = "2026-03-20T12:00:00Z"
BODY = "2026-03-20T12:01:00Z"
END = "2026-03-20T12:02:00Z"
NOW = "2026-03-20T12:03:00Z"
FINISH = "2026-03-20T12:03:01Z"
RUN = dict(run_id="qa-test", code_version="test")


def line(channel, name, **overrides):
    row = dict(channel=channel, publisher="Reuters" if channel == APPLE else "source",
               article_id=name, title="title", locator="loc", first_seen_at=SEEN,
               revision=1, coverage="partial", evidence_level="body", body_seen_at=BODY,
               credibility="media", claim_type="fact", domains=["domain"], dedup_key="hint")
    if channel == WEB:
        row.update(source_url="https://example.invalid/story", credibility="official")
    return canonical(dict(row, **overrides))


def originals(apple, web, **changes):
    report = canonical(merge_routes(apple, web, cutoff=END, **changes)) + b"\n"
    return apple, web, report


def build(data, **overrides):
    with patch("trading_system.route_intake.timestamp", side_effect=[NOW, FINISH]):
        return build_route_intake(*data, **dict(dict(RUN, report_sha256=digest(data[2])),
                                                **overrides))


def audit(packet, data, **overrides):
    with patch("trading_system.route_intake.timestamp", return_value=FINISH):
        args = dict(RUN, packet_sha256=digest(canonical(packet)), report_sha256=digest(data[2]))
        return audit_route_intake(packet, *data, **dict(args, **overrides))


class RouteIntakeTests(unittest.TestCase):
    def setUp(self):
        self.a = line(APPLE, "a", pending_relation={"group_ref": "hint"},
                      claim_type="opinion", summary="private")
        self.w = line(WEB, "b", published_at=SEEN, time_precision="exact",
                      facts=["not approved"], first_knowable_at=BODY, available_at=END)
        self.data = originals(self.a, self.w)

    def test_all_messages_pass_exact_qa_contract_but_cannot_move_to_agent(self):
        p = build(self.data)
        self.assertEqual(p["candidate_matches"], {"hint": sorted(map(digest, (self.a, self.w)))})
        self.assertEqual((p["source_cutoff"], p["cutoff"], p["frozen_at"]), (END, NOW, FINISH))
        self.assertEqual(p["quarantine"], [])
        self.assertEqual(p["sources"][digest(self.a)]["pending_relation"], {"group_ref": "hint"})
        self.assertIsNone(p["sources"][digest(self.a)]["source_available_at"])
        self.assertIsNone(p["sources"][digest(self.a)]["first_knowable_at"])
        self.assertEqual(p["sources"][digest(self.w)]["source_available_at"], END)
        for item in p["items"]:
            env, row, ref = item["envelope"], item["payload"], item["expected_ref"]
            self.assertEqual(env["consumer"], "qa")
            self.assertEqual(env["status"], "REVIEW_REQUIRED")
            self.assertEqual(row["available_at"], NOW)
            self.assertEqual(row["first_seen_at"], SEEN)
            self.assertEqual(row["claim_type"], "unverified")
            self.assertFalse(row["facts"] or row["attributed_opinions"] or row["summary"])
            self.assertIsNone(row["duplicate_of"])
            self.assertNotIn("pending_relation", row)
            params = dict(expected_ref=ref, cutoff=NOW, frozen_at=FINISH)
            self.assertEqual(audit_article(canonical(env), canonical(row), route="qa", **params), row)
            with self.assertRaisesRegex(ValueError, "ARTICLE_ROUTE"):
                audit_article(canonical(env), canonical(row), route="agent3", **params)
        self.assertEqual(audit(decode(canonical(p)), self.data),
                         dict(checked=2, quarantined=0, source_rows=2, admitted=0, business_use=False))

    def test_latest_headline_does_not_inherit_body_or_exact_time(self):
        revision = line(APPLE, "a", revision=2, evidence_level="headline", body_seen_at=None,
                        first_seen_at=END, published_text="yesterday", time_precision="relative")
        lead = line(WEB, "b", time_precision="exact", published_at=SEEN,
                    evidence_level="title_or_snippet", body_seen_at=None)
        data = originals(self.a+b"\n"+revision, lead)
        p = build(data)
        self.assertFalse(p["sources"][digest(self.a)]["latest"])
        old, new, web = [i["payload"] for i in p["items"]]
        self.assertEqual(old["evidence_level"], "body")
        self.assertEqual((new["revision"], new["evidence_level"], new["time_precision"],
                          new["published_at"], new["admission"]), (2, "headline", "unknown", None, "pending"))
        self.assertEqual((web["admission"], web["evidence_level"]), ("lead", "lead"))
        self.assertEqual(audit(p, data)["checked"], 3)

    def test_invalid_mapping_is_local_and_paths_cannot_overwrite(self):
        raw = b"\n".join([self.a, line(APPLE, "../bad"), line(APPLE, "d", domains=[]),
                           line(APPLE, "e", credibility="trade_press")])
        data = originals(raw, line(WEB, "A")+b"\n"+self.w)
        p = build(data)
        self.assertEqual(len(p["items"]), 1)
        self.assertEqual(p["items"][0]["payload"]["article_id"], "b")
        self.assertEqual([q["reason"] for q in p["quarantine"]],
                         ["ARTICLE_PATH_COLLISION", "UNSAFE_ARTICLE_ID", "MISSING_DOMAINS",
                          "UNRESOLVED_TIER", "ARTICLE_PATH_COLLISION"])
        self.assertEqual(audit(p, data)["source_rows"], 6)

    def test_byte_replacement_and_group_injection(self):
        a, w, report = self.data
        with self.assertRaisesRegex(ValueError, "ROUTE_REPORT_PIN"):
            build((a, w, report.rstrip()), report_sha256=digest(report))
        for changed in (a+b"\n", a.replace(b"loc", b"renamed"), line(APPLE, "renamed")):
            with self.assertRaises(ValueError):
                build((changed, w, report))
        forged = decode(report)
        forged["candidate_matches"] = {}
        with self.assertRaisesRegex(ValueError, "ROUTE_REPORT_MISMATCH"):
            build((a, w, canonical(forged)))
        with self.assertRaisesRegex(ValueError, "RELATION_NOT_SUPPORTED"):
            build(self.data, relations={}, relations_sha256=digest(canonical({})))

    def test_mutation_even_after_rehash(self):
        p = build(self.data)
        original_pin = digest(canonical(p))
        for change in ("rename", "routing", "field", "side", "omission", "issue"):
            altered = deepcopy(p)
            item = altered["items"][0]
            if change == "rename":
                item["expected_ref"] = item["envelope"]["payload_ref"] = "records/new@1.json"
            elif change == "routing":
                item["envelope"]["consumer"] = "agent3"
            elif change == "field":
                item["payload"]["title"] = "other"
                item["envelope"]["snapshot_hash"] = digest(canonical(item["payload"]))
            elif change == "side":
                altered["sources"][digest(self.a)]["first_knowable_at"] = SEEN
            elif change == "omission":
                altered["items"].pop()
            else:
                altered["candidate_matches"] = {}
            with self.assertRaisesRegex(ValueError, "INTAKE_PIN"):
                audit(altered, self.data, packet_sha256=original_pin)
            with self.assertRaisesRegex(ValueError, "INTAKE_REPLAY"):
                audit(altered, self.data)

    def test_clocks_and_future_publication(self):
        for times in ([BODY, FINISH], [NOW, END]):
            with patch("trading_system.route_intake.timestamp", side_effect=times):
                with self.assertRaisesRegex(ValueError, "INTAKE_CLOCK"):
                    build_route_intake(*self.data, **RUN, report_sha256=digest(self.data[2]))
        p = build(self.data)
        p["frozen_at"] = "2026-03-20T12:03:01.000001Z"
        with self.assertRaisesRegex(ValueError, "INTAKE_CLOCK"):
            audit(p, self.data)
        with self.assertRaisesRegex(ValueError, "FUTURE_PUBLICATION"):
            build((self.a, line(WEB, "b", published_at=BODY, time_precision="exact"), self.data[2]))

    def test_failed_route_not_backfilled(self):
        failure = dict(channel=APPLE, publisher="Reuters", reason="gap", observed_at=END)
        data = originals(b"", self.w, failures=[failure])
        p = build(data)
        self.assertEqual(p["failures"], {APPLE: 1, WEB: 0})
        self.assertEqual(p["items"][0]["payload"]["channel"], WEB)
        self.assertEqual(audit(p, data)["checked"], 1)
