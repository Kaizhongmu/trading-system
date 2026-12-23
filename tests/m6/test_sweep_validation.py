"""Single-sweep validation. Contract fixtures only, no journal or market reads."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from datetime import date
from unittest import TestCase
from unittest.mock import patch

from test_shadow_journal import message
from trading_system import core
from trading_system.shadow_exchange import inspect_packet
from trading_system.trading_clock import calendar_rows

KIND = "communicate.envelope"


class ValidationWindow(TestCase):
    def setUp(self):
        self.item = message()[0]
        self.tested = []
        real_validator = core._validator
        seen = self.tested

        class Counting:
            def __init__(self,kind):
                self.kind, self.checker = kind,real_validator(kind)

            def iter_errors(self,value):
                seen.append(self.kind)
                return self.checker.iter_errors(value)

        self.loaded = {}
        def validator(kind):
            if kind not in self.loaded:
                self.loaded[kind] = Counting(kind)
            return self.loaded[kind]
        mock = patch.object(core,"_validator",side_effect=validator)
        mock.start()
        self.addCleanup(mock.stop)

    def test_limit_scope_encoder_and_validator(self):
        with core._desk_validation():
            core.validate(KIND,self.item)
            core.validate(KIND,deepcopy(self.item))
            self.assertEqual(len(self.tested),1)
            self.loaded.clear()
            core.validate(KIND,self.item)
            self.assertEqual(len(self.tested),2)
            with self.assertRaises(ValueError):
                core.validate("markets.session",self.item)
            self.item["reason_codes"].append("EXTRA")
            core.validate(KIND,self.item)
            self.assertEqual(len(self.tested),4)
            with self.assertRaises(ValueError):
                with core._desk_validation():
                    self.fail("nested")
        core.validate(KIND,self.item)
        core.validate(KIND,self.item)
        self.assertEqual(len(self.tested),6)

    def test_array_and_tuple_canonicalize_to_identical_bytes(self):
        other = dict(self.item,depends_on=())
        self.assertEqual(core.canonical(other),core.canonical(self.item))
        with core._desk_validation():
            core.validate(KIND,self.item)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    core.validate(KIND,other)
            for odd in ({1:"x"},{"a":(1,)},{"a":type("Sub",(str,),{})("x")}):
                self.assertFalse(core._json_tree(odd))
            self.assertEqual(len(self.tested),3)
            self.assertEqual(len(core._ACTIVE.get()[1]),1)

    def test_bound_and_uncached_larger_input(self):
        with core._desk_validation(),patch.object(core,"_ENTRY_LIMIT",1):
            core.validate(KIND,self.item)
            other = dict(self.item,message_id="other")
            core.validate(KIND,other)
            core.validate(KIND,other)
            with patch.object(core,"_BYTE_LIMIT",1):
                core.validate(KIND,self.item)
            self.assertEqual(len(self.tested),4)
            self.assertEqual(len(core._ACTIVE.get()[1]),1)

    def test_foreign_thread_and_escaped_context(self):
        with self.assertRaisesRegex(RuntimeError,"abort"):
            with core._desk_validation():
                ctx = copy_context()
                core.validate(KIND,self.item)
                bank = core._ACTIVE.get()[1]
                with ThreadPoolExecutor(1) as ex:
                    ex.submit(ctx.run,core.validate,KIND,self.item).result()
                self.assertEqual(len(self.tested),2)
                raise RuntimeError("abort")
        self.assertFalse(bank)
        self.assertIsNone(core._ACTIVE.get())
        ctx.run(core.validate,KIND,self.item)
        self.assertEqual(len(self.tested),3)
        self.assertFalse(bank)

    def test_news_and_stop_always_fully_checked(self):
        with core._desk_validation():
            for _ in range(2):
                core.validate("predictions.forecast",message()[1])
                with self.assertRaises(ValueError):
                    core.validate("news.article",{})
        self.assertEqual(len(self.tested),4)

    def test_packet_rechecks_identity_time_and_bytes(self):
        stamp = self.item["as_of"]
        d = date.fromisoformat(stamp[:10])
        bar, = calendar_rows(d,d,available_at=stamp)
        pin = core.digest(core.canonical(bar))
        env = dict(self.item,producer="calendar",consumer="part2",message_type="markets.session",
                   snapshot_hash=pin,payload_ref="local:"+pin,status="READY",reason_codes=[])
        def read(**kwargs):
            args = dict(role="part2",run_id=env["run_id"],now=stamp)
            return inspect_packet(env,bar,**dict(args,**kwargs))
        with core._desk_validation():
            self.assertEqual(read(),"markets.session")
            self.assertEqual(read(),"markets.session")
            for kwargs in (dict(role="data"),dict(run_id="other"),dict(now="2026-12-21T14:35:59Z")):
                with self.assertRaises(ValueError):
                    read(**kwargs)
            self.assertEqual(self.tested,[KIND,"markets.session"])
            bar["available_at"] = "2026-12-21T15:00:00Z"
            with self.assertRaisesRegex(ValueError,"PAYLOAD_PIN"):
                read()
