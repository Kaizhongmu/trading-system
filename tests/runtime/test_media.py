"""Temporary copies only. No real volume discovery or media writes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical
from trading_system.runtime import media, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et

DAY = "2026-11-27"


class RecoveryPoints(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.source = self.home / "backups" / DAY
        self.b = Book(self.home / "local", "local")
        self.addCleanup(self.b.close)
        self.b.select(et(DAY, "09:00").isoformat(), **selection("TEST", "MKT", "SEC"))
        self.backup = workspace.snapshot(self.b, self.source)

    def test_no_external_profile_and_corrupted_single_copy(self):
        with patch.object(media, "_info") as info:
            self.assertFalse(media.replicate(self.home, DAY)["independent_media_verified"])
            info.assert_not_called()
        self.assertEqual(media.check_copy(self.source), self.backup)
        db = self.source / "journal.sqlite3"
        raw = db.read_bytes()
        db.write_bytes(raw + b"changed")
        with self.assertRaisesRegex(ValueError, "BACKUP_CHANGED"):
            media.check_copy(self.source)

    def test_encrypted_disks_only_and_never_virtual_drive(self):
        def volumes(path):
            return {
                Path("/Volumes/unit"): dict(
                    Internal=False,
                    Encryption=True,
                    EncryptionThisVolumeProper=True,
                    APFSPhysicalStores=[dict(APFSPhysicalStore="disk2s2")],
                ),
                "disk2s2": dict(ParentWholeDisk="disk2"),
                "disk2": dict(Internal=False, WholeDisk=True, VirtualOrPhysical="Physical"),
            }[path]

        path = Path("/Volumes/unit")
        with patch.object(Path, "is_mount", return_value=True):
            with patch.object(media, "_info", side_effect=volumes):
                self.assertEqual(media._physical(path), {"disk2"})
            for invalid in (
                dict(Internal=True),
                dict(Encryption=False),
                dict(EncryptionThisVolumeProper=False),
            ):
                with patch.object(
                    media, "_info", side_effect=lambda key: dict(volumes(key), **invalid)
                ), self.assertRaisesRegex(ValueError, "ENCRYPTED_MEDIA_REQUIRED"):
                    media._physical(path)
            with patch.object(
                media, "_info", side_effect=lambda key: dict(volumes(key), VirtualOrPhysical="Virtual")
            ), self.assertRaisesRegex(ValueError, "PHYSICAL_MEDIA_REQUIRED"):
                media._physical(path)

    def test_two_partitions_on_one_disk_fail_before_any_copy(self):
        data = dict(directories=["/Volumes/unitA/artifacts", "/Volumes/unitB/artifacts"])
        with patch.object(media, "private_config", return_value=data), patch.object(
            media, "_physical", side_effect=[{"disk1"}, {"disk2"}, {"disk2"}]
        ), patch.object(Path, "resolve", lambda self, **kwargs: self), patch.object(
            Path, "is_dir", return_value=True
        ), patch.object(
            Path, "stat", return_value=self.home.stat()
        ), self.assertRaisesRegex(
            ValueError, "INDEPENDENT_MEDIA_REQUIRED"
        ):
            media._devices(self.home)

    def test_verified_readback_and_in_place_corruption_is_not_overwritten(self):
        (self.home / "backups.json").write_bytes(canonical({}))
        targets = []
        for name in ("alpha", "beta"):
            directory = workspace.private(self.home / name)
            targets.append((directory, directory.stat().st_dev, {name}))
        with patch.object(media, "_devices", return_value=targets), patch.object(
            media, "_physical", side_effect=lambda path: {path.name}
        ):
            first = media.replicate(self.home, DAY)
            self.assertTrue(first["independent_media_verified"])
            self.assertEqual(first["copies_verified"], 2)
            self.assertEqual(first, media.replicate(self.home, DAY))
            for path, _, _ in targets:
                self.assertEqual(media.check_copy(path / DAY), self.backup)
            artifact = targets[1][0] / DAY / "receipt.json"
            artifact.write_bytes(b"{}")
            failed = media.replicate(self.home, DAY)
            self.assertEqual(failed["copies_verified"], 1)
            self.assertFalse(failed["independent_media_verified"])
            self.assertEqual(artifact.read_bytes(), b"{}")
            self.assertEqual(media.check_copy(self.source), self.backup)
