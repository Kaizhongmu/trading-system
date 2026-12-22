"""Exercise the stdin boundary with anonymous static fields. No captures, URLs opened or files."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from trading_system import __main__ as cli
from trading_system.ax_inventory import AuditTable
from trading_system.core import decode
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .ax_gap_probe import _LABELS, _LINKS, _NODES, _PIN, _review
    from .test_ax_cards import OPTIONS
    from .test_headlines import FIRST, VIEW
else:
    from ax_gap_probe import _LABELS, _LINKS, _NODES, _PIN, _review
    from test_ax_cards import OPTIONS
    from test_headlines import FIRST, VIEW


COMMAND = "mapping-gaps"
INVALID = (1, b"", b"Invalid intake plan. No work dispatched.\n")
ARGUMENTS = (2, b"", b"Invalid arguments. See --help.\n")
INTERRUPTED = (130, b"", b"Intake interrupted. No work dispatched.\n")


def packet(options=OPTIONS, pin=_PIN):
    slots = []
    for element in pin.elements:
        slot = dict(element_ref=element.element_ref)
        if element.span is not None:
            slot["span"] = element.span._asdict()
        if element.edition is not None:
            slot["edition"] = element.edition
        slots.append(slot)
    return dict(request=asdict(ScreenRequest(FIRST, "batch", "search")),
                approved=asdict(ScreenRequest(replace(FIRST), "batch", "search")),
                view=asdict(VIEW), capture_ref="capture", pin=dict(pin._asdict(), elements=slots),
                nodes=[n._asdict() for n in _NODES], table=options)


def wire(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")


def child(raw, command=COMMAND):
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-B", "-S", "-m", "trading_system", command],
                            cwd=root, env={"PYTHONPATH": str(root / "src")}, input=raw,
                            capture_output=True, check=False)
    return result.returncode, result.stdout, result.stderr


class MappingCommand(TestCase):
    def invoke(self, raw, args=(COMMAND,)):
        with patch.object(sys, "argv", ["cli", *args]), patch.object(sys, "stdin") as stream, \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            if isinstance(raw, BaseException):
                stream.buffer.read.side_effect = raw
            else:
                stream.buffer.read.return_value = raw
            try:
                cli.main()
                code = 0
            except SystemExit as exit_status:
                code = exit_status.code
            if code == 2:
                stream.buffer.read.assert_not_called()
        return code, out.getvalue().encode(), err.getvalue().encode()

    def matches(self, result, options=OPTIONS, pin=_PIN):
        code, output, error = result
        self.assertEqual((code, error), (0, b""))
        # Reject duplicate output keys and preserve the distinction between false and zero.
        self.assertEqual(wire(decode(output)), wire(_review(AuditTable(**options), pin)))

    def test_clean_process_accepts_one_complete_utf8_screen_and_rejects_without_echo(self):
        data = packet()
        self.matches(child(wire(data)))
        data["nodes"][-1]["body"] = "private-marker"
        self.assertEqual(child(wire(data)), INVALID)
        self.assertEqual(child(wire(data), "private-command-marker"), ARGUMENTS)

    def test_blank_and_populated_tables_preserve_the_native_positions_and_tail_conflict(self):
        empty = dict(OPTIONS, links=(), publishers=())
        self.matches(self.invoke(wire(packet(empty))), empty)
        known = dict(OPTIONS, links=_LINKS, publishers=OPTIONS["publishers"] + _LABELS)
        slots = list(_PIN.elements)
        for i, version in ((0, "v"), (7, "w")):
            slots[i] = slots[i]._replace(edition=("p0", "hb", "tb", version))
        pin = _PIN._replace(elements=tuple(slots))
        self.matches(self.invoke(wire(packet(known, pin))), known, pin)

    def test_malformed_or_incomplete_input_withholds_the_entire_output(self):
        raw = wire(packet())
        implicit = packet()
        del implicit["view"]["query_focused"]
        late = packet()
        late["pin"]["elements"][-1]["element_ref"] = "private-marker"
        key = b'"query_focused": false'
        duplicate = raw.replace(key, key + b", " + key)
        for i, bad in enumerate((wire(implicit), wire(late), duplicate, raw + raw, b"\xffprivate-marker",
                                 OSError("private-marker"))):
            with self.subTest(case=i):
                self.assertEqual(self.invoke(bad), INVALID)

    def test_interrupt_and_invalid_options_do_not_expose_context(self):
        self.assertEqual(self.invoke(KeyboardInterrupt("private-marker")), INTERRUPTED)
        raw = wire(packet())
        with patch.object(cli.json, "dumps", side_effect=KeyboardInterrupt("private-marker")):
            self.assertEqual(self.invoke(raw), INTERRUPTED)
        for args in ((COMMAND, "--help"), ("private-command-marker", "--help"),
                     (COMMAND, "private-command-marker")):
            with self.subTest(args=args):
                self.assertEqual(self.invoke(raw, args), ARGUMENTS)
