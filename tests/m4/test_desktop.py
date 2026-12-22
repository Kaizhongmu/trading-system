"""Public bundle boundaries. No real inputs or shell commands."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("desktop_build", ROOT / "desktop/build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class Desktop(unittest.TestCase):
    def test_only_static_web_files_are_included(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Web"
            build.resources(folder)
            self.assertEqual({p.name for p in folder.iterdir()}, set(build.TRIAL + build.ASSETS))
            for file in folder.iterdir():
                self.assertIn(file.suffix, (".js", ".css", ".html"))
                self.assertFalse(file.is_symlink())
            self.assertNotIn("review.json", build.TRIAL + build.ASSETS)
            for name in ("live.html", "index.html", "daily.html"):
                self.assertNotIn("review.js", (folder / name).read_text(encoding="utf-8"))
            text = (folder / "review.html").read_text(encoding="utf-8")
            self.assertIn("connect-src 'none'", text)
            script = "\n".join((folder / n).read_text(encoding="utf-8")
                               for n in ("review.js", "overview.js"))
            for forbidden in ("fetch(", "XMLHttpRequest", ".innerHTML", "eval(", "localStorage",
                              "sessionStorage", "navigator.sendBeacon", ".postMessage("):
                self.assertNotIn(forbidden, script)

    def test_pin_must_be_given_separately_without_extra_fields(self):
        data = '{"batch":"b","sha256":"' + "d" * 64 + '"}'
        self.assertEqual(build.read_pin(data)["batch"], "b")
        for bad in ("[]", "{}", data[:-1] + ',"extra":0}', data[:-1] + ',"batch":"b"}',
                    data.replace('"b"', '"../x"'), data.replace("ddd", "@"), data + "[]"):
            with self.assertRaises(ValueError):
                build.read_pin(bad)

    def test_existing_app_and_readable_directory_refused_before_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            folder.chmod(0o750)
            with self.assertRaises(ValueError):
                build.build(folder, None)
            folder.chmod(0o700)
            app = folder / "交易研究.app"
            app.mkdir()
            with self.assertRaises(ValueError):
                build.build(folder, None)
            self.assertEqual(list(app.iterdir()), [])
