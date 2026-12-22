"""Synthetic aggregate tests. No local samples, account or service access."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest

from desktop.shadow_report import render


def snapshot():
    route = dict(planned=7, covered=2, full=1, failed=1, attempts=5,
                 partial=1, leads=2, admitted=0)
    return dict(as_of="2025-04-01T22:00:00Z", target_day="2025-04-01",
                collection_days=3, baseline_days=0, paired_days=0, common_days=0, streak=0,
                slots=dict(as_of="2025-04-01T13:00:00-04:00", expected=15, withheld=2,
                           missing=13, anomalous=0, observed=0),
                history=dict(symbols=4, min_days=202, max_days=250, matched=390, total=400),
                apple=route, web=dict(route, planned=None),
                gates=dict(minutes=False, ofi=False, prior=None, model=False, backup=False))


def evidence():
    s = snapshot()
    s.update(baseline_days=1, paired_days=1, common_days=1, streak=1)
    day = s["target_day"]
    series = dict(total=1, current=1, longest=1, dates=[day], missing=[])
    controls = dict(overnight="zero_return previous_volatility market_beta",
                    close_to_close="zero_return previous_volatility market_beta",
                    return_6min_bps="zero_prediction market_beta ofi_only")
    objects = {target: dict(target=target, common=series, benchmarks={
        key: dict(matured=series, paired=series) for key in keys.split()
    }) for target, keys in controls.items()}
    return s, dict(first_day=day, through=day, as_of=s["as_of"], registry_verified=True,
                   released=False, production_changed=False, closed=[day], objects=objects,
                   system=dict(series, status="COMPLETE", missing_targets=[]))


def pin(report):
    return sha256(json.dumps(report, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Report(unittest.TestCase):
    def test_read_only(self):
        s = snapshot()
        before = deepcopy(s)
        page = render(s).decode()
        self.assertEqual(s, before)
        for term in ("18:00:00 ET · EDT", "13:00:00 ET · EDT", "启动条件未齐", "停报</dt><dd>2",
                     "未观察</dt><dd>13", "390 / 400", "不下单", "入口总数待核",
                     "default-src 'none'", "prefers-color-scheme", "max-width:700px"):
            self.assertIn(term, page)
        for term in ("<script", "href=", "src=", "http:", "https:", "url("):
            self.assertNotIn(term, page)

    def test_unknown(self):
        s = snapshot()
        s.update(as_of="2025-01-02T15:00:00Z", slots=None, apple=None, web=None,
                 history=None, streak=None, common_days=None)
        page = render(s).decode()
        for term in ("待核", "10:00:00 ET · EST", "尚未核对日志", "缺少本路采集回执"):
            self.assertIn(term, page)

    def test_conflict(self):
        for key, value in (("as_of", "2025-01-01T10:00:00"),
                           ("as_of", "2999-01-01T00:00:00Z"),
                           ("target_day", "<script>"), ("collection_days", True),
                           ("paired_days", 1), ("private", "restricted"),
                           ("slots.observed", 2), ("slots.missing", -1),
                           ("slots.as_of", "2025-04-01T22:00:00.000001Z"),
                           ("history.max_days", 1), ("history.matched", 401),
                           ("apple.failed", 6), ("apple.admitted", 3), ("web.partial", 1.5),
                           ("apple.covered", 8), ("gates.model", 1), ("gates.backup", "yes")):
            s = snapshot()
            parent, _, leaf = key.rpartition(".")
            (s[parent] if parent else s)[leaf] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "^SHADOW_REPORT$"):
                render(s)

    def test_receipt_and_intersection(self):
        s, live = evidence()
        with self.assertRaises(ValueError):
            render(s)
        with self.assertRaises(ValueError):
            render(s, live=live, verified_digest="f" * 64)
        page = render(s, live=live, verified_digest=pin(live)).decode()
        self.assertIn("正在累计有效日", page)
        self.assertNotIn("overnight", page)
        for bad in (dict(live, registry_verified=False), dict(live, objects={}),
                    dict(live, system=dict(live["system"], current=0))):
            with self.assertRaises(ValueError):
                render(s, live=bad, verified_digest=pin(bad))
        live["objects"]["overnight"]["benchmarks"]["market_beta"]["paired"] = dict(total=0, dates=[])
        with self.assertRaises(ValueError):
            render(s, live=live, verified_digest=pin(live))
