"""Opaque metadata probes only. No article, market sample, approval or backup."""
from copy import deepcopy
import unittest

from trading_system.core import canonical, digest
from trading_system.recovery import audit_backup, audit_restore


DAY = "2000-01-01"
AT = DAY + "T12:00:00-05:00"
LATER = "2000-01-02T12:00:00-05:00"


def _hash(value):
    return digest(canonical(value))


def _metadata():
    items = {name: dict(version="v", count=int(name not in ("events", "prediction_log")),
                        sha256=_hash(name))
             for name in ("events", "DECISIONS.md", "PROGRESS.md", "MEMORY.md",
                          "parameters", "prediction_log")}
    checks = dict(count=1, suite_sha256=_hash("suite"), result_sha256=_hash("output"))
    manifest = dict(site_ref="s", objects=items, started_at=AT, captured_at=AT, regression=checks)
    copies = {key: dict(kind=kind, site_ref=key, objects=deepcopy(items), independent=True,
                        controlled=True, encryption="INDEPENDENT_ARCHIVE", custodian="MU",
                        manifest_sha256=_hash(manifest), attempts=1, sealed_at=AT,
                        copied_at=AT, verified_at=AT)
              for key, kind in (("external", "EXTERNAL_DISK"), ("remote", "CONTROLLED_REMOTE"))}
    restore = dict(site_ref="r", clean=True, isolated=True, copy_sha256=_hash(copies["remote"]),
                   objects=deepcopy(items), started_at=LATER, restored_at=LATER, verified_at=LATER,
                   attempts=1, regression=deepcopy(checks), passed=1)
    return dict(manifest=manifest, **copies, restore=restore)


def _probe(rows, restoring=True, as_of=None, day=DAY, pins=None):
    keys = {"manifest", "external", "remote"}
    if restoring:
        keys.add("restore")
    raw = {key: canonical(value) for key, value in rows.items() if key in keys}
    if pins is None:
        pins = {k: digest(v) for k, v in raw.items()}
    if restoring:
        return audit_restore(records=raw, verified_digests=pins, as_of=as_of or LATER, backup_day=day)
    return audit_backup(records=raw, verified_digests=pins, as_of=as_of or AT)


class Recovery(unittest.TestCase):
    def gap(self, rows, restoring=True, **args):
        result = _probe(rows, restoring, **args)
        self.assertEqual(result["alarm"], "RESTORE_FAILED" if restoring else "BACKUP_FAILED")
        self.assertEqual(result["evidence"], "GAP")

    def test_match_is_read_only_and_never_a_release(self):
        for key in ("external", "remote"):
            rows = _metadata()
            rows["restore"]["copy_sha256"] = _hash(rows[key])
            for restoring in (True, False):
                result = _probe(rows, restoring)
                self.assertEqual(result["evidence"], "MATCH")
                self.assertIsNone(result["alarm"])
                self.assertEqual(result["policy_hold"], "R03")
                for name in ("transfer_allowed", "deletion_allowed", "production_changed"):
                    self.assertIs(result[name], False)

    def test_missing_receipt_or_substitution(self):
        for key in _metadata():
            rows = _metadata()
            pins = {k: _hash(v) for k, v in rows.items()}
            rows[key]["site_ref"] = "new"
            self.gap(rows, pins=pins)
            del rows[key]
            self.gap(rows, key == "restore")
        rows = _metadata()
        rows["restore"]["copy_sha256"] = _hash("other")
        self.gap(rows)
        rows = _metadata()
        rows["remote"]["manifest_sha256"] = _hash("other")
        self.gap(rows, False)

    def test_inventory_and_content_integrity(self):
        for name in ("external", "remote", "restore"):
            for field, bad in (("count", 1), ("version", "new"), ("sha256", _hash("other")),
                               ("count", False), ("count", 0.0)):
                rows = _metadata()
                rows[name]["objects"]["events"][field] = bad
                self.gap(rows, name == "restore")
            for item in _metadata()["manifest"]["objects"]:
                rows = _metadata()
                del rows[name]["objects"][item]
                self.gap(rows, name == "restore")

    def test_isolation_custody_and_clean_destination(self):
        for name, field, bad in (("external", "site_ref", "s"), ("remote", "site_ref", "external"),
                                 ("external", "kind", "CONTROLLED_REMOTE"), ("external", "independent", 1),
                                 ("remote", "controlled", False), ("remote", "encryption", "VOLUME"),
                                 ("remote", "custodian", "other"), ("restore", "site_ref", "remote"),
                                 ("restore", "clean", False), ("restore", "isolated", 1)):
            rows = _metadata()
            rows[name][field] = bad
            self.gap(rows, name == "restore")

    def test_regression_not_just_a_pass_flag(self):
        for field, value in (("suite_sha256", _hash("other")), ("result_sha256", _hash("other")),
                             ("count", True), ("count", 0)):
            rows = _metadata()
            rows["restore"]["regression"][field] = value
            self.gap(rows)
        for passed in (0, True, 2):
            rows = _metadata()
            rows["restore"]["passed"] = passed
            self.gap(rows)

    def test_daily_gap_and_clock_order(self):
        self.gap(_metadata(), False, as_of=LATER)
        self.gap(_metadata(), day="1999-12-31")
        self.gap(_metadata(), as_of=AT)
        # A late seal cannot establish protection before the copy.
        rows = _metadata()
        rows["remote"]["sealed_at"] = DAY + "T17:00:00.000001Z"
        self.gap(rows, False, as_of=DAY + "T18:00:00Z")
        rows = _metadata()
        rows["restore"]["started_at"] = DAY + "T16:59:59Z"
        self.gap(rows)

    def test_retry_uses_original_budget(self):
        for name, day in (("external", DAY), ("restore", "2000-01-02")):
            rows = _metadata()
            restoring = name == "restore"
            row = rows[name]
            row["attempts"] = 2
            row["verified_at"] = day + "T17:30:00Z"
            self.assertIsNone(_probe(rows, restoring, day + "T18:00:00Z")["alarm"])
            row["verified_at"] = day + "T17:30:00.000001Z"
            self.gap(rows, restoring, as_of=day + "T18:00:00Z")
            for value in (0, True, 3):
                rows = _metadata()
                rows[name]["attempts"] = value
                self.gap(rows, restoring)

    def test_bad_input_fails_closed_without_echo(self):
        for bad in (None, [], {"x": "marker"}):
            result = audit_backup(records=bad, verified_digests={}, as_of=AT)
            self.assertEqual(result["alarm"], "BACKUP_FAILED")
            self.assertNotIn("marker", str(result))
        rows = _metadata()
        rows["remote"]["extra"] = "marker"
        self.gap(rows, False)
        self.assertNotIn("marker", str(_probe(rows, False)))
