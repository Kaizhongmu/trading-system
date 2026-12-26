"""Synthetic archive, retaining only the fields required by the read-only view."""
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from desktop import refresh_release as rr
from trading_system.core import canonical, digest
from trading_system.runtime import past_results as old
from trading_system.shadow_exchange import store_new
from trading_system.stock_scale_metrics import SIDES

AT = "2026-12-20T05:00:00-05:00"
EXPIRES = "2026-12-23T00:00:00-05:00"
EARLY = "2026-12-19T23:00:00-05:00"


def body():
    def sample(n):
        metric = dict(
            log_score=-2,
            mae=1,
            mse=4,
            rmse=2,
            coverage80=0.8,
            coverage90=0.9,
            width80=1,
            width90=2,
            score80=2,
            score90=2,
            hits=1,
            votes=n,
            hit_rate=1 / n,
        )
        return dict(n=n, active_n=n, side={k: metric for k in SIDES})

    days = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"]
    series = [
        dict(day=d, phase="warmup", through=None, issued=0, scored=0, hits=0, votes=0) for d in days[:2]
    ]
    stock = []
    for i, day in enumerate(days[2:]):
        n = 1 + 2 * i
        series.append(
            dict(
                day=day,
                phase="development",
                through=days[i],
                issued=n + 1,
                scored=n,
                gain=0.01 * n,
                mae=n,
                rmse=n + 1,
                zero_mae=4,
                zero_rmse=5,
                hits=1,
                votes=n,
            )
        )
        stock.append(dict(day=day, through=days[i], all=sample(n), fixed6=sample(1)))
    return dict(
        schema="HIST-03",
        risk={},
        eligible=False,
        day_credit=0,
        midpoint_quality="S57",
        stock=stock,
        minute=series,
        midpoint=series,
        depth=[dict(x, depth_gain=0.01) for x in series],
    )


class Archive(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "anonymous"
        self.folder.mkdir(mode=0o700)
        self.config = self.root / "网页版" / "配置.json"
        self.config.parent.mkdir(mode=0o700)
        self.review = store_new(
            self.folder / "review.json", canonical(dict(private_field="DO_NOT_EXPOSE"))
        )
        self.read = patch.object(rr, "_verify_app")
        self.verify = self.read.start()
        self.addCleanup(self.read.stop)

    def install(self, data=None, **changes):
        source = canonical(data or body())
        page = b'<template id="replay-data">' + escape(source.decode()).encode() + b"</template>"
        self.verify.return_value = {"Contents/Resources/Web/review.html": page}
        record = dict(
            schema=1,
            run_id=self.folder.name,
            mode="shadow",
            app=rr.APP,
            effective_sessions=0,
            as_of=EARLY,
            runtime_as_of=EARLY,
            valid_until=EXPIRES,
            files={},
            review=dict(sha256=self.review, batch="audit"),
            replay=dict(day_credit=0, projection_sha256=digest(source)),
        )
        record.update(changes)
        manifest = store_new(self.folder / "manifest.json", canonical(record))
        store_new(self.config, canonical(dict(release=str(self.folder), manifest=manifest)))

    def view(self, *times):
        it = iter(times or (AT, AT))
        return old.historical(self.root, lambda: next(it))

    def test_verified_projection_exposes_equal_day_anonymous_control_only(self):
        self.install()
        result = self.view()
        self.assertEqual(result["status"], "verified")
        self.assertNotIn("DO_NOT_EXPOSE", str(result))
        self.assertNotIn(str(self.root), str(result))
        self.assertEqual(
            (result["orders"], result["production"], result["day_credit"]), (False, False, 0)
        )
        self.assertEqual([x["n"] for x in result["stock"]], [4, 2])
        ax = result["groups"][0]
        self.assertEqual((ax["mae"], ax["issued"], ax["scored"]), (2, 6, 4))
        self.assertAlmostEqual(ax["gain"], 0.02)
        self.assertAlmostEqual(ax["rmse"], 10**0.5)
        self.assertEqual(result["groups"][-1]["depth_days"], 2)
        self.assertEqual(
            [x["control"] for x in result["stock"][0]["controls"]], ["base", "base_zero", "base_beta"]
        )

    def test_expiry_and_clock_rollback_during_verification(self):
        self.assertEqual(self.view(), {"status": "missing"})
        self.install()
        self.assertEqual(self.view(EXPIRES), {"status": "expired"})
        self.assertEqual(self.view(AT, EXPIRES), {"status": "expired"})
        self.assertEqual(self.view(AT, EARLY), {"status": "unverified"})
        self.assertEqual(self.view()["status"], "verified")

    def test_review_is_rechecked_even_when_previously_available(self):
        self.install()
        self.assertEqual(self.view()["status"], "verified")
        (self.folder / "review.json").write_bytes(b"{}")
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_config_replaced_during_read(self):
        self.install()

        def altered(*args):
            self.config.write_bytes(b"{}")
            return self.verify.return_value

        self.verify.side_effect = altered
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_projection_pin(self):
        self.install()
        self.verify.return_value["Contents/Resources/Web/review.html"] = b""
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_wrong_mode(self):
        self.install(mode="production")
        self.assertEqual(self.view(), {"status": "unverified"})
        self.verify.assert_not_called()

    def test_cannot_credit(self):
        self.install(effective_sessions=1)
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_earlier_midpoint_missing_correction(self):
        self.install(dict(body(), midpoint_quality="S54"))
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_ineligible_date_in_anonymous_aggregate(self):
        b = body()
        b["minute"][-1]["through"] = b["stock"][-1]["through"] = b["minute"][-2]["day"]
        self.install(b)
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_identical_interval_but_different_stock_date_is_rejected(self):
        b = body()
        b["stock"][1]["day"] = "2026-12-18"
        self.install(b)
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_reject_malformed_day(self):
        b = body()
        b["minute"][-1]["hits"] = 4
        self.install(b)
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_stock_scope_cannot_outnumber_parent(self):
        src = body()
        src["stock"][0]["all"]["n"] += 1
        self.install(src)
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_warmup_cannot_resume_after_development(self):
        src = body()
        src["depth"][-1]["phase"] = "warmup"
        self.install(src)
        self.assertEqual(self.view(), {"status": "unverified"})

    def test_zero_day_has_no_gain(self):
        rows = [dict(phase="development", day="2026-12-15", issued=9, scored=0, hits=0, votes=0, gain=0)]
        x = old._aggregate(rows, "development")
        self.assertIsNone(x["gain"])
        self.assertEqual((x["scored_days"], x["scored"], x["issued"]), (0, 0, 9))
