"""Anonymous local packet controls. No browser, data provider or native app."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from desktop.review_packet import assemble, seal


START = "2000-03-20T12:00:00-05:00"
SEEN = "2000-03-20T10:00:00-05:00"
CHECKED = "2000-03-20T11:00:00-05:00"
ACCEPTED = "2000-03-17T16:00:00-05:00"
INDEX = "https://example.invalid/index"
PRIVATE = "private-control"


def _bytes(record):
    return json.dumps(record).encode()


def _inputs(i):
    symbol = f"case_{i}"
    doc = dict(id="key", title="label", publisher="p", date="2000-03-17",
               url="https://example.invalid/source", locator="slot", seen_at=SEEN)
    if i < 2:
        log = dict(doc, symbol=symbol, publication_at=None, checked_at=CHECKED,
                   registered_at=START)
        if i == 0:
            log.update(accepted="2000-03-17 16:00:00", index_url=INDEX, index_seen_at=SEEN)
    else:
        doc.update(version="r", published_at=None, time_precision="day", verified_at=CHECKED,
                   accepted_at=ACCEPTED if i == 2 else None,
                   acceptance_url=INDEX if i == 2 else None)
        log = dict(doc, timezone="America/New_York")
    log.update(excerpt=PRIVATE, excerpt_sha256=sha256(PRIVATE.encode()).hexdigest())
    card = dict(symbol=symbol, name="case", category="group", observation_at=CHECKED,
                facts=["[key] A"], management=[], assessment=["[key] B"], risks=[],
                watch=[], gaps=[], sources=[doc],
                scores=[dict(value=n, reason="[key] C") for n in (1, None, None, 4, 5, 2)])
    if i >= 2:
        card.update(scope=PRIVATE, evidence=PRIVATE)
    return card, log


class ReviewPacket(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / "out"
        (self.root / "in").mkdir(mode=0o700)
        self.pins = [self.write(i, *_inputs(i)) for i in range(4)]
        self.opts = dict(approved=self.pins, batch="trial", topic="example", as_of=START)

    def write(self, i, card, log):
        name = f"in/case_{i}.json"
        path = self.root / name
        ledger = path.with_suffix(".skill1.jsonl")
        path.write_bytes(card if type(card) is bytes else _bytes(card))
        ledger.write_bytes(log if type(log) is bytes else _bytes(log) + b"\n")
        for file in (path, ledger):
            file.chmod(0o600)
        return [name, sha256(path.read_bytes()).hexdigest(), sha256(ledger.read_bytes()).hexdigest()]

    def reject(self, **changes):
        with self.assertRaises((ValueError, OSError)):
            seal(self.root, self.out, **(self.opts | changes))
        self.assertFalse(self.out.exists())

    def test_projection_preserves_both_source_clocks_and_drops_non_display_fields(self):
        self.pins.reverse()
        report = seal(self.root, self.out, **self.opts)
        display, sidecar = self.out / "review.json", self.out / "review.audit.json"
        self.assertEqual(set(self.out.iterdir()), {display, sidecar})
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        for file in (display, sidecar):
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(PRIVATE, file.read_text())
            self.assertNotIn(str(self.root), file.read_text())
        raw = display.read_bytes()
        self.assertEqual((raw, report), assemble(self.root, **self.opts))
        self.assertEqual(report, json.loads(sidecar.read_bytes()))
        self.assertEqual(report["sha256"], sha256(raw).hexdigest())
        self.assertEqual([r["register_sha256"] for r in report["inputs"]],
                         [r[2] for r in self.pins])
        data = json.loads(raw)
        self.assertEqual(set(data), {"schema", "purpose", "batch", "topic",
                                     "as_of", "valid_until", "companies"})
        self.assertEqual((data["schema"], data["purpose"]), (1, "candidate_review"))
        self.assertEqual(data["valid_until"], "2000-04-10T12:00:00-04:00")
        for i, row in enumerate(reversed(data["companies"])):
            card, _ = _inputs(i)
            self.assertEqual(row["symbol"], card["symbol"])
            self.assertEqual(row["scores"], card["scores"])
            doc, = row["sources"]
            self.assertEqual(set(doc), {"id", "title", "publisher", "date", "url", "seen_at",
                                        "locator", "checked_at", "accepted_at", "index_url"})
            self.assertEqual(doc["accepted_at"], ACCEPTED if i in (0, 2) else None)
            self.assertEqual(doc["index_url"], INDEX if i in (0, 2) else None)
            self.assertEqual((doc["seen_at"], doc["checked_at"]), (SEEN, CHECKED))
        with self.assertRaises(ValueError):
            seal(self.root, self.out, **self.opts)
        self.assertEqual(raw, display.read_bytes())

    def test_approval_list_alone_defines_scope_in_its_own_order(self):
        extra = self.write(4, *_inputs(4))
        for rows in (self.pins[:1], self.pins[::-2], [extra, *self.pins]):
            raw, audit = assemble(self.root, **dict(self.opts, approved=rows))
            self.assertEqual([r["symbol"] for r in json.loads(raw)["companies"]],
                             [Path(name).stem for name, _, _ in rows])
            self.assertEqual(len(audit["inputs"]), len(rows))

    def test_approval_covers_every_byte_and_no_partial_packet(self):
        self.reject(approved=[])
        self.reject(approved=self.pins[:3] + [self.pins[0]])
        for slot in (1, 2):
            copy = [list(pair) for pair in self.pins]
            copy[-1][slot] = "0" * 64
            self.reject(approved=copy)
        path = self.root / self.pins[-1][0]
        path.write_bytes(path.read_bytes() + b" ")
        self.reject()

    def test_no_alias_or_traversal_can_supply_a_different_file(self):
        name, *checks = self.pins[-1]
        self.reject(approved=self.pins[:3] + [["../outside.json", *checks]])
        path = self.root / name
        path.chmod(0o644)
        self.reject()
        path.chmod(0o600)
        alternate = path.rename(self.root / "alias")
        path.symlink_to(alternate)
        self.reject()

    def test_bad_source_binding_or_time_rejected_even_with_matching_file_pins(self):
        for i, edits in ((0, dict(excerpt="other")), (0, dict(id="different")),
                         (0, dict(symbol="other")), (0, dict(accepted="2000-03-21 00:00:00")),
                         (1, dict(index_url=INDEX)), (1, dict(checked_at=ACCEPTED)),
                         (2, dict(verified_at=SEEN)), (3, dict(checked_at=CHECKED))):
            card, log = _inputs(i)
            self.pins[i] = self.write(i, card, dict(log, **edits))
            self.reject()
            self.pins[i] = self.write(i, card, log)
        for stamp in ("2000-03-20T12:00:00", "2000-03-20T12:00:00-04:00",
                      "2000-03-20T12:00:00.1-05:00", SEEN):
            self.reject(as_of=stamp)

    def test_unexpected_projection_and_duplicate_field_are_not_copied(self):
        card, log = _inputs(3)
        for change in (dict(extra=PRIVATE), dict(facts=[]), dict(sources=[]),
                       dict(scores=card["scores"][:-1]), dict(name="file:private")):
            self.pins[3] = self.write(3, dict(card, **change), log)
            self.reject()
        self.pins[3] = self.write(3, _bytes(card)[:-1] + b',"facts":[]}', log)
        self.reject()
        card["scores"][1]["value"] = True
        self.pins[3] = self.write(3, card, log)
        self.reject()
