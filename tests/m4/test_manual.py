"""The inspection path must never acquire data or open an application."""
import contextlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import manual
from trading_system.core import canonical
from trading_system.shadow_exchange import store_new


class Manual(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "config"
        self.config = dict(version="mac-v3", base=["plan", "b" * 64], release="release",
                           template=["first", "c" * 64, "d" * 64])

    def test_default_inspection_cannot_start_collection(self):
        pin = store_new(self.path, canonical(self.config))
        with patch.object(manual.refresh_release, "_template"), \
                patch.object(manual, "check_once", return_value=dict(target_session="test", issues=[])), \
                patch.object(manual, "update_once") as collect, contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(manual.prepare(self.path, pin))
            collect.assert_not_called()

    def test_unverified_config_cannot_start_collection(self):
        store_new(self.path, canonical(self.config))
        with patch.object(manual, "update_once") as collect:
            for pin in (None, "", "x" * 64):
                with self.assertRaises(ValueError):
                    manual.prepare(self.path, pin, once=True)
            collect.assert_not_called()

    def test_no_parent_escape(self):
        self.config["template"][0] = "../elsewhere"
        pin = store_new(self.path, canonical(self.config))
        with self.assertRaises(ValueError):
            manual.read_setup(self.path, pin)
