"""Synthetic local release checks. No compiler or user data required."""
from pathlib import Path
import os
import struct
import plistlib
import tempfile
import unittest
from unittest.mock import patch

from desktop import refresh_release as release
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import private_read, store_new


NOW = "2025-03-10T14:00:00Z"
END = "2025-03-22T09:00:00-04:00"


def bundle(stage, pin, **kwargs):
    if kwargs:
        kwargs["seconds"]["render"] = 0.
    app = stage / release.APP
    app.mkdir(mode=0o700)
    contents = app / "Contents"
    release.build.resources(contents / "Resources/Web")
    (contents / "Resources/AppIcon.icns").write_bytes(b"icon")
    executable = contents / "MacOS/Research"
    executable.parent.mkdir()
    executable.write_bytes(b"unit")
    executable.chmod(0o700)
    info = dict(CFBundleIdentifier="local.research.desk", CFBundleExecutable="Research",
                CFBundlePackageType="APPL", CFBundleShortVersionString="3.0",
                CFBundleVersion="3", ReviewBatch=pin["batch"], ReviewSHA256=pin["sha256"])
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    return {p.relative_to(app).as_posix(): digest(p.read_bytes())
            for p in app.rglob("*") if p.is_file()}


class Release(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.source = root / "runs" / ("run-" + "a" * 32)
        self.source.mkdir(parents=True, mode=0o700)
        self.out = root / "out"
        self.out.mkdir(mode=0o700)
        self.target = self.out / self.source.name
        runtime = dict(run_id=self.source.name, mode="shadow", effective_sessions=0, as_of=NOW)
        self.review = dict(batch="unit", purpose="candidate_review", runtime=runtime,
                           as_of="2025-03-01T09:00:00-05:00", valid_until=END)
        self.audit = self.mock(release, "audit")
        self.original = release.build.build
        self.compile = self.mock(release.build, "build", side_effect=bundle)
        self.clock = self.mock(release, "timestamp", return_value=NOW)

    def mock(self, obj, key, **kwargs):
        p = patch.object(obj, key, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def seal(self):
        sha = store_new(self.source / "review.json", canonical(self.review))
        receipt = dict(run_id=self.source.name, projection=sha, started=NOW, sealed=NOW)
        return store_new(self.source / "receipt.json", canonical(receipt))

    def test_release_across_dst_and_refuse_replacement(self):
        pin = self.seal()
        folder, manifest = release.create_release(self.source, pin, self.out)
        self.audit.assert_called_once_with(self.source, pin)
        self.assertEqual(folder, self.target)
        self.assertEqual(decode(private_read(folder / "manifest.json")), manifest)
        self.assertEqual(private_read(folder / "review.json", manifest["review"]["sha256"]),
                         canonical(self.review))
        self.assertFalse((self.source / "review.json").samefile(folder / "review.json"))
        self.assertRaises(ValueError, release.create_release, self.source, pin, self.out)
        self.compile.assert_called_once()

    def test_wrong_pin_and_changed_input(self):
        pin = self.seal()
        self.assertRaises(ValueError, release.create_release, self.source, "b"*64, self.out)
        (self.source / "review.json").write_bytes(b"{}")
        self.assertRaises(ValueError, release.create_release, self.source, pin, self.out)
        self.compile.assert_not_called()

    def test_audit_failure(self):
        self.audit.side_effect = ValueError("BAD_RECEIPT")
        self.assertRaises(ValueError, release.create_release, self.source, self.seal(), self.out)
        self.compile.assert_not_called()

    def test_reject_borrowed_time(self):
        self.review["as_of"] = "2025-03-10T10:00:01-04:00"
        self.review["valid_until"] = "2025-03-31T10:00:01-04:00"
        self.assertRaises(ValueError, release.create_release, self.source, self.seal(), self.out)
        self.compile.assert_not_called()

    def test_non_shadow(self):
        self.review["runtime"]["mode"] = "live"
        self.assertRaises(ValueError, release.create_release, self.source, self.seal(), self.out)
        self.compile.assert_not_called()

    def test_must_not_publish_after_the_target_changes(self):
        self.clock.side_effect = ["2025-03-10T15:59:59.999999-04:00", "2025-03-10T16:00:00-04:00"]
        self.assertRaisesRegex(ValueError, "SESSION_CHANGED", release.create_release,
                               self.source, self.seal(), self.out, target_session="2025-03-07")
        self.compile.assert_called_once()
        self.assertFalse(list(self.out.iterdir()))

    def test_wrong_target_before_build(self):
        self.assertRaisesRegex(ValueError, "SESSION_CHANGED", release.create_release,
                               self.source, self.seal(), self.out, target_session="2025-03-10")
        self.compile.assert_not_called()

    def test_expiry_during_build(self):
        self.clock.side_effect = [NOW, END]
        self.assertRaisesRegex(ValueError, "RELEASE_EXPIRED", release.create_release,
                               self.source, self.seal(), self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_build_failures(self):
        pin = self.seal()
        def corrupt(stage, expected, **kwargs):
            files = bundle(stage, expected, **kwargs)
            (stage / release.APP / "Contents/MacOS/Research").write_bytes(b"changed")
            return files

        def replace(stage, expected, **kwargs):
            files = bundle(stage, expected, **kwargs)
            (stage / "review.json").write_bytes(b"changed")
            return files

        def wrong(stage, expected, **kwargs):
            expected["sha256"] = "0" * 64
            return bundle(stage, expected, **kwargs)

        for effect in (OSError(), corrupt, replace, wrong):
            self.compile.side_effect = effect
            self.assertRaises((ValueError, OSError), release.create_release, self.source, pin, self.out)
            self.assertFalse(list(self.out.iterdir()))

    def test_concurrent_empty_directory(self):
        def race(stage, expected, **kwargs):
            self.target.mkdir()
            return bundle(stage, expected, **kwargs)
        self.compile.side_effect = race
        self.assertRaises(FileExistsError, release.create_release, self.source, self.seal(), self.out)
        self.assertEqual(list(self.out.iterdir()), [self.target])
        self.assertFalse(list(self.target.iterdir()))

    def legacy(self, command=0x1b):
        folder = self.out / ("run-" + "b"*32)
        folder.mkdir(mode=0o700)
        pin = dict(batch="old", sha256=store_new(folder / "review.json", b"{}"))
        files = bundle(folder, pin)
        app = folder / release.APP
        cpu = {"arm64": 0x0100000c, "x86_64": 0x01000007}[os.uname().machine]
        binary = struct.pack("<10I", 0xfeedfacf, cpu, 0, 2, 1, 8, 0, 0, command, 8)
        for key, raw in ((release.BINARY, binary), (release.ICON, b"icns\0\0\0\x09x"),
                         ("Contents/Resources/Web/review.js", b"old page")):
            (app / key).write_bytes(raw)
            files[key] = digest(raw)
        old = dict(schema=1, run_id=folder.name, mode="shadow", effective_sessions=0,
                   review=pin, app=release.APP, files=files)
        manifest_pin = store_new(folder / "manifest.json", canonical(old))
        self.compile.side_effect = self.original
        return folder, manifest_pin, release.build.shell_pin()

    def test_legacy_shell_new_pages_and_new_pin(self):
        template = self.legacy()
        old = template[0] / release.APP
        with patch.object(release.build.subprocess, "run", side_effect=AssertionError):
            folder, result = release.create_release(self.source, self.seal(), self.out,
                                                    template=template)
        self.assertEqual(result["template_sha256"], template[1])
        self.assertEqual(result["build_pin"], template[2])
        self.assertEqual(set(result["seconds"]), {"audit", "render", "build"})
        self.assertTrue(all(t >= 0 for t in result["seconds"].values()))
        app = folder / release.APP
        for key in (release.BINARY, release.ICON):
            self.assertEqual((old / key).read_bytes(), (app / key).read_bytes())
            self.assertFalse((old / key).samefile(app / key))
        page = "Contents/Resources/Web/review.js"
        self.assertEqual((old / page).read_bytes(), b"old page")
        self.assertEqual((app / page).read_bytes(), release.WEB[page].read_bytes())
        self.assertEqual(plistlib.loads((app / release.PLIST).read_bytes())["ReviewBatch"], "unit")

    def test_no_fallback_on_invalid_template(self):
        old, manifest, build = self.legacy()
        pin = self.seal()

        def reject(m=manifest, b=build):
            self.assertRaises((ValueError, OSError), release.create_release, self.source, pin,
                              self.out, template=(old, m, b))
            self.compile.assert_not_called()
            self.assertEqual(list(self.out.iterdir()), [old])

        reject("0"*64)
        reject(b="0"*64)
        app = old / release.APP
        extra = app / "Contents/_CodeSignature"
        extra.mkdir()
        reject()
        extra.rmdir()
        key = app / release.ICON
        link = self.out.parent / "alias"
        os.link(key, link)
        reject()
        link.unlink()
        key.rename(link)
        key.symlink_to(link)
        reject()
        key.unlink()
        link.rename(key)
        (app / "Contents/Resources/Web/review.js").write_bytes(b"changed")
        reject()

    def test_signed_binary_even_with_manifest_pin(self):
        template = self.legacy(command=0x1d)
        self.assertRaisesRegex(ValueError, "SIGNED_OR_INVALID", release.create_release,
                               self.source, self.seal(), self.out, template=template)
        self.compile.assert_not_called()
