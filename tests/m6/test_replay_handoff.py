"""Pure arithmetic and private archive checks, without price samples or provisioning."""
from copy import deepcopy
from fractions import Fraction
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from desktop import build, replay_projection
from trading_system import replay_handoff as hand
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import store_new


def version(n):
    model = dict(coefficient=n)
    return dict(model=model, version=digest(canonical(model)))


class Checkpoint(unittest.TestCase):
    def test_no_new_fit_on_load_restore_rational_rates(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            leaf = folder/"locked"
            a, b = version(1), version(2)
            b["parent"] = a["version"]
            state = dict(queued=[a, b], through="d", version=b["version"], eligible=False,
                         orders=False, day_credit=0, aci=dict(a=dict(rates={"80": "1/5"},
                                                                    clipped={"80": 2})))
            seal = store_new(folder/"training-state.json", canonical(state))
            obj = dict(schema="HIST-03-HANDOFF", mode="research_only", day_credit=0,
                       eligible=False, orders=False, released=False, reserved_through="r",
                       daily_state_sha256=seal, daily_version=b["version"],
                       daily_through="d", minute_state=version(3))
            pin = store_new(leaf, canonical(obj))
            restored = hand.restore(leaf, pin, folder)
            self.assertEqual(restored["daily"]["aci"]["a"]["rates"], {80: Fraction(1, 5)})
            self.assertEqual(restored["minute"], version(3))
            with self.assertRaises(ValueError):
                hand.restore(leaf, "e"*64, folder)
            for k, changes in enumerate([dict(day_credit=1), dict(eligible=True), dict(orders=True),
                                         dict(daily_through="z"), dict(minute_state=dict(
                                             version(3), model=version(4)["model"]))]):
                bad = folder/f"bad-{k}"
                key = store_new(bad, canonical(dict(obj, **changes)))
                with self.assertRaises(ValueError):
                    hand.restore(bad, key, folder)

    def test_first_day_embargo_and_source_identity(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            plan = dict(minute_days=[1, 1, 1, 1, 1], archive_pin="a"*64)
            pin = store_new(folder/"protocol.json", canonical(dict(
                archive_pin=plan["archive_pin"], slot_minutes=2, target="return_6min_bps")))
            last = dict(version(3), through="3")
            review = store_new(folder/"3.review.json", canonical(dict(update=last)))
            frozen = dict(day="5", version=last["version"], added_rows=0, updated_version=None)
            doc = dict(protocol_sha256=pin, warmup_days=["1"], days=[dict(day="3", review_sha256=review)],
                       embargo_days=["2", "4"], frozen_days=["5"], final_version=last["version"],
                       frozen_evaluation=dict(days=[frozen]))
            self.assertEqual(hand._minute_boundary(plan, doc, folder), last)
            for p, m in [(dict(plan, archive_pin="b"*64), doc),
                         (dict(plan, minute_days=[1, 1, 2, 1, 1]), doc),
                         (plan, dict(doc, embargo_days=["2", "5"])),
                         (plan, dict(doc, frozen_days=[]))]:
                with self.assertRaises(ValueError):
                    hand._minute_boundary(p, m, folder)
            frozen["updated_version"] = last["version"]
            with self.assertRaises(ValueError):
                hand._minute_boundary(plan, doc, folder)

    def test_cluster_weights_and_mean_of_daily_rmse(self):
        def row(n, day, loss):
            return dict(day=day, scored=n, metrics=dict(
                model=dict(rmse_bps=loss), zero=dict(rmse_bps=1),
                mean_daily_log_gain_nats=loss if n else None))
        result = hand._paired([row(1, "a", 1), row(0, "b", None), row(8, "c", 3)])
        self.assertEqual(result["daily_log_score_comparison"]["excluded_sessions"], ("b",))
        self.assertEqual(result["daily_log_score_comparison"]["mean"], 2)
        self.assertEqual(result["mean_of_daily_rmse_bps"]["model"], 2)
        self.assertNotEqual(result["mean_of_daily_rmse_bps"]["model"], sqrt(73/9))

    def test_aggregate_only_and_inert_template(self):
        data = dict(test="</template><script>window.invalid()</script>")
        base = build.HERE/"review.html"
        self.assertEqual(build.resource_bytes(base), base.read_bytes())
        rendered = build.resource_bytes(base, canonical(data))
        self.assertEqual(rendered.count(b"</template>"), 1)
        self.assertNotIn(b"<script>window.invalid", rendered)
        self.assertIn(b"&lt;/template&gt;", rendered)
        self.assertIn(b"connect-src 'none'", rendered)
        live = build.WEB/"live.html"
        self.assertEqual(build.resource_bytes(live, canonical(data)), live.read_bytes())
        m = dict(mae_bps=2, rmse_bps=3, direction_hits=2, direction_total=3)
        r = dict(day="a", phase="frozen", version="a"*64, through="b", issued=4, scored=4,
                 holdings="unexportable", labels=[1, 2], raw="unexportable",
                 metrics=dict(model=m, zero=m, mean_daily_log_gain_nats=0.0))
        out = replay_projection._row(deepcopy(r))
        self.assertEqual(out["version"], "a"*12)
        self.assertNotIn("unexportable", canonical(out).decode())
        self.assertNotIn("labels", out)
