"""Anonymous one-quarter extracts. No service, ledger, model, consensus or network."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import subprocess

from trading_system.core import canonical, decode
from trading_system.runtime.research_evidence import ref
from trading_system.runtime.revenue_guidance import compare, distance


def example():
    target = dict(symbol="UNIT", cik="1", quarter="2025Q3")
    scope = dict(
        **target,
        period_start="2025-07-01",
        period_end="2025-09-30",
        metric="revenue",
        currency="USD",
        unit="million",
        basis="consolidated_gaap"
    )

    def row(name, day, **amount):
        return dict(
            **scope,
            kind=name,
            source_kind="issuer",
            source_ref=ref(name),
            release_ref=ref(["edition", name]),
            published_at=day + "T12:00:00Z",
            received_at=day + "T12:01:00Z",
            available_at=day + "T12:05:00Z",
            **amount
        )

    prior = row("management_guidance", "2025-08-01", midpoint="100", plus_minus_pct="2.5")
    actual = row("actual", "2025-10-31", value="105.7")
    return dict(**target, rows=[prior, actual], as_of="2025-11-01T12:00:00Z")


class ManagementRevenue(TestCase):
    def test_offline_entrypoint_reads_one_edition_and_never_opens_a_workspace(self):
        packet = example()
        g, a = packet["rows"]
        mirrored = dict(
            a, source_ref=ref("exhibit"), source_kind="exhibit", received_at=a["available_at"]
        )
        packet["rows"] += [
            mirrored,
            mirrored,
            dict(g, quarter="2025Q4", midpoint="130", period_start="2025-10-01", period_end="2026-01-06"),
        ]
        with TemporaryDirectory() as tmp:
            path, home = Path(tmp) / "quarter.json", Path(tmp) / "unused"
            path.write_bytes(canonical(packet))
            path.chmod(0o600)
            out = subprocess.check_output(
                ["./trade", "revenue-guidance", "--root", home, "--file", path],
                cwd=Path(__file__).resolve().parents[2],
            )
            self.assertFalse(home.exists())
        result = decode(out)
        self.assertEqual(result, compare(packet))
        self.assertEqual(result["bounds"], ["97.5", "102.5"])
        self.assertEqual((result["position"], result["distance"]), ("above", "3.2"))
        self.assertEqual(len(result["actual_sources"]), 2)
        self.assertEqual(result["guidance_sources"][0]["source_ref"], g["source_ref"])
        self.assertEqual(result["available_at"], a["available_at"])
        self.assertNotIn("surprise", result)

    def test_last_publication_before_actual_is_not_the_latest_reprint(self):
        p = example()
        g, a = p["rows"]
        revision = dict(
            g,
            midpoint="110",
            release_ref=ref("rev"),
            source_ref=ref("new"),
            published_at="2025-09-01T11:00:00Z",
            received_at="2025-09-01T12:00:00Z",
            available_at="2025-09-01T13:00:00Z",
        )
        copy = dict(
            g,
            source_kind="exhibit",
            source_ref=ref("copy"),
            published_at="2025-10-01T12:00:00Z",
            received_at="2025-10-01T12:05:00Z",
            available_at="2025-10-01T12:06:00Z",
        )
        p["rows"] = [revision, a, copy, g]
        result = compare(p)
        self.assertEqual((result["position"], result["distance"]), ("below", "1.55"))
        p["rows"].reverse()
        self.assertEqual(compare(p), result)
        revision["available_at"] = a["published_at"]
        self.assertEqual(compare(p)["position"], "above")
        p["rows"] = [revision, a]
        self.assertEqual(compare(p)["reason"], "NO_PRIOR_GUIDANCE")

    def test_incompatible_or_missing_terms_do_not_make_a_feature(self):
        for key, value in dict(
            symbol="OTHER",
            cik="2",
            quarter="2025Q4",
            basis="constant_fx",
            currency="EUR",
            unit="billion",
            metric="segment_revenue",
            period_start="2025-06-24",
            period_end="2025-10-07",
            kind="consensus",
            published_at="2025-08-01",
            available_at=None,
            source_ref="",
            plus_minus_pct=None,
        ).items():
            with self.subTest(field=key):
                p = example()
                p["rows"][0][key] = value
                self.assertEqual(compare(p)["status"], "unknown")
        p = example()
        for r in p["rows"]:
            r.update(period_start="2025-01-01")
        self.assertEqual(compare(p)["status"], "unknown")
        p = example()
        g, a = p["rows"]
        p["as_of"] = a["received_at"]
        self.assertEqual(compare(p)["reason"], "ACTUAL_UNAVAILABLE")
        p["as_of"] = a["available_at"]
        self.assertEqual(compare(p)["status"], "research")
        g["received_at"] = g["available_at"] = "2025-11-04T00:00:00Z"
        self.assertEqual(compare(p)["status"], "unknown")

    def test_conflicts_and_fragments_never_supply_each_other(self):
        p = example()
        g, a = p["rows"]
        p["rows"].append(dict(g, midpoint="103", source_ref=ref("other")))
        self.assertEqual(compare(p)["reason"], "CONFLICTING_GUIDANCE")
        p["rows"] = [g, a, dict(a, value="104", source_ref=ref("correction"))]
        self.assertEqual(compare(p)["reason"], "CONFLICTING_ACTUAL")
        p["rows"][-1].update(release_ref=ref("changed"), published_at="2025-10-31T12:00:01Z")
        self.assertEqual(compare(p)["reason"], "CONFLICTING_ACTUAL")
        p["rows"] = [g, a, dict(g, release_ref=ref("relabeled"))]
        self.assertEqual(compare(p)["reason"], "CONFLICTING_ORIGIN")
        p["rows"] = [g, dict(a, release_ref=g["release_ref"])]
        self.assertEqual(compare(p)["reason"], "SAME_RELEASE")
        p["rows"] = [
            a,
            dict(g, bounds=["90"]),
            dict(
                g,
                bounds=["110"],
                release_ref=ref("later"),
                source_ref=ref("later"),
                published_at="2025-08-01T12:00:01Z",
            ),
        ]
        for item in p["rows"][1:]:
            del item["midpoint"], item["plus_minus_pct"]
        self.assertEqual(compare(p)["status"], "unknown")
        for value, expected in [("90", "0"), ("110", "0"), ("103", "7")]:
            result = distance(value, {"bounds": ["90", "110"]})
            self.assertEqual((result["position"], result["distance"]), ("within", expected))
