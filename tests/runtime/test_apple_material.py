"""Entirely synthetic, private, temporary fixtures. No application or live database."""
from copy import deepcopy
import csv
from datetime import timedelta
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from trading_system.core import canonical, decode, digest, instant
from trading_system.runtime import apple_material as material
from trading_system.runtime.research_sources import _reader_card
from trading_system.shadow_exchange import store_new

AT = "2026-03-10T13:00:00Z"


def _t(at, seconds):
    return (instant(at) + timedelta(seconds=seconds)).isoformat()


def _mark(path, when):
    epoch = instant(when).timestamp()
    os.utime(path, (epoch, epoch))


def _new(path, raw, when):
    store_new(path, raw)
    _mark(path, when)


def _setup(path, symbol, publisher, at, reader):
    path = Path(path).resolve()
    path.mkdir(mode=0o700, exist_ok=True)
    published, first = _t(at, -900), _t(at, -600)
    title = "Demonstration of a local release " + symbol
    url = "https://apple.news/A" + digest(canonical([symbol, publisher, at]))[:22]
    lines = [
        f"{symbol} Industries appears in anonymous paragraph {i} of a privately constructed example, "
        "used only to compare boundaries and distinguish metadata from original text."
        for i in range(4)
    ]
    _new(path / "body.txt", ("\n\n".join(lines) + "\n").encode(), _t(at, -340))
    if reader:
        uid = str(uuid4()).upper()
        source = dict(
            id=uid,
            originalTitle=title,
            publisher=publisher,
            capturedAt=first,
            importMethod="authorized_apple_news_desktop",
            appleNewsURL=url,
        )
        o = _reader_card(source)
        stream = StringIO()
        writer = csv.writer(stream)
        writer.writerow(material._CSV)
        writer.writerow(
            [
                uid,
                title,
                "",
                "",
                publisher,
                url,
                "",
                instant(first).replace(microsecond=0).isoformat(),
                "title_only",
                "unclassified",
                "",
                "false",
                "",
            ]
        )
        raw = stream.getvalue().encode()
        manifest = dict(
            articleCount=1,
            includesTest=False,
            generatedAt=_t(at, -500),
            files={"articles.csv": digest(raw)},
        )
        _new(path / "articles.csv", raw, _t(at, -490))
        _new(path / "manifest.json", canonical(manifest), _t(at, -490))
    else:
        fragment = digest(b"".join(str(len(s.encode())).encode() + b":" + s.encode() for s in lines[:3]))
        data = dict(
            title=title,
            publisher=publisher,
            url=url,
            publishedLabel="",
            articleRole="article",
            versionHash="d" * 64,
            fragmentHash=fragment,
            paragraphs=3,
            characters=sum(map(len, lines[:3])),
        )
        first_us = int(instant(first).timestamp() * 1_000_000)
        receipt = dict(
            app="com.apple.news",
            bundlePath="/System/Applications/News.app",
            pid=17,
            windowRef="20",
            documentRef="60",
            tabRef="untabbed",
            firstAt=first_us,
            secondAt=first_us + 200_000,
            first=data,
            second=deepcopy(data),
            nonce="f" * 32,
        )
        o = material.ax._project(
            receipt,
            receipt["nonce"],
            _t(at, -601),
            _t(at, -599),
            "a" * 64,
            "b" * 64,
            publisher=publisher,
            title=title,
            url=url,
        )
    kwargs = dict(
        path=path,
        published_at=published,
        edition="local-edition-1",
        entities={symbol: symbol + " Industries"},
        authorized=True,
    )
    return o, kwargs


def _prepare(obs, kwargs, at):
    with patch.object(material, "_now", return_value=_t(at, -300)):
        result = material.prepare(obs, **kwargs)
    folder = kwargs["path"]
    for name in ("material.json", "authorizations.request.json", "reviews.request.json"):
        _mark(folder / name, _t(at, -299))
    return result


def _witness(path, role, at):
    folder = path.parent / role
    folder.mkdir(mode=0o700, exist_ok=True)
    data = decode((path / (role + ".request.json")).read_bytes())
    pin = data["material_ref"]
    owner = role == "authorizations"
    data.update(
        actor="authorized_owner" if owner else "independent_qa",
        receipt_ref="LOCAL-RIGHTS-1" if owner else "LOCAL-QA-2",
        checked_at=_t(at, -120 if owner else -60),
        valid_until=_t(at, 86400),
        decision="approved",
        witnessed_sha256=digest((path / "body.txt").read_bytes()),
        checks=dict.fromkeys(data["checks"], True),
    )
    _new(folder / (pin + ".json"), canonical(data), _t(at, -119 if owner else -59))


def make_material(path, *, symbol="UNIT", publisher="Forbes", at=AT, reader=False):
    """Build test-only independent receipts for a synthetic observation. Return its original row."""
    obs, kwargs = _setup(path, symbol, publisher, at, reader)
    _prepare(obs, kwargs, at)
    for role in ("authorizations", "reviews"):
        _witness(kwargs["path"], role, at)
    return obs


class MaterialProof(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.path = self.root / "private"

    def prove(self, observation, at=AT):
        return material.prove(observation, path=self.path, at=at)

    def edit(self, path, **changes):
        value = decode(path.read_bytes())
        path.write_bytes(canonical(dict(value, **changes)))
        _mark(path, _t(AT, -30))

    def test_reader_and_ax_separate_evidence_never_mutate_original_or_return_prose(self):
        for reader in (False, True):
            self.path = self.root / str(reader)
            obs = make_material(self.path, symbol="A", publisher="Barron's", reader=reader)
            prior = canonical(obs)
            before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
            proof = self.prove(obs)
            self.assertEqual(proof["coverage"], "complete")
            self.assertEqual(proof["entities"], ["A"])
            self.assertEqual(proof["observation_ref"], digest(prior))
            self.assertEqual(proof["body_sha256"], digest(before[self.path / "body.txt"]))
            self.assertNotEqual(proof["body_sha256"], obs.get("observed_fragment_sha256"))
            self.assertEqual(proof["available_at"], AT)
            self.assertTrue(instant(obs["available_at"]) < instant(proof["body_seen_at"]) < instant(AT))
            self.assertTrue(proof["analysis_review_required"])
            self.assertFalse(proof["production"])
            self.assertEqual(obs["coverage"], "partial")
            self.assertEqual(canonical(obs), prior)
            self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
            for raw in [canonical(proof), *(v for p, v in before.items() if p.name != "body.txt")]:
                self.assertNotIn(b"anonymous paragraph", raw)
                self.assertNotIn(b"Industries", raw)

    def test_draft_is_not_an_approval_and_never_overwrites(self):
        o, kwargs = _setup(self.path, "UNIT", "Forbes", AT, False)
        with self.assertRaisesRegex(ValueError, "RIGHTS_REQUIRED"):
            material.prepare(o, **dict(kwargs, authorized=False))
        result = _prepare(o, kwargs, AT)
        self.assertFalse(result["approved"])
        for role in ("authorizations", "reviews"):
            request = decode((self.path / (role + ".request.json")).read_bytes())
            self.assertEqual(request["decision"], "pending")
            self.assertIsNone(request["actor"])
            self.assertIsNone(request["witnessed_sha256"])
            self.assertFalse(any(request["checks"].values()))
        with self.assertRaisesRegex(ValueError, "GRANT_REQUIRED"):
            self.prove(o)
        _witness(self.path, "authorizations", AT)
        with self.assertRaisesRegex(ValueError, "WITNESS_REQUIRED"):
            self.prove(o)
        with self.assertRaisesRegex(ValueError, "EXISTS"):
            _prepare(o, kwargs, AT)
        data = material.inspect_original(self.path / "body.txt", authorized=True)
        self.assertEqual(data["paragraphs"], 4)
        self.assertNotIn("original text", str(data))

    def test_pending_fake_self_review_omissions_wrong_pin_and_duplicate_attestation(self):
        obs = make_material(self.path)
        (receipt,) = (self.root / "reviews").glob("*.json")
        original = decode(receipt.read_bytes())
        for changes in (
            dict(actor="skill1"),
            dict(actor="authorized_owner"),
            dict(decision="pending"),
            dict(witnessed_sha256="e" * 64),
            dict(material_ref="c" * 64),
            dict(observation_ref="b" * 64),
            dict(version_ref="3" * 64),
            dict(checks=dict(original["checks"], first_and_last_paragraphs=False)),
            dict(checks=dict.fromkeys(original["checks"], 1)),
            dict(receipt_ref="local-rights-1"),
            dict(checked_at=_t(AT, -121)),
            dict(checked_at=_t(AT, 1)),
            dict(scope="redistribution"),
        ):
            with self.subTest(keys=tuple(changes)):
                self.edit(receipt, **dict(original, **changes))
                with self.assertRaisesRegex(ValueError, "APPLE_MATERIAL_"):
                    self.prove(obs)

    def test_receiver_and_files_clock_expiry_and_private_mode(self):
        obs = make_material(self.path)
        for when in (_t(AT, -500), _t(AT, -60), _t(AT, 86400)):
            with self.assertRaises(ValueError):
                self.prove(obs, at=when)
        (receipt,) = (self.root / "reviews").glob("*.json")
        _mark(receipt, _t(AT, 1))
        with self.assertRaisesRegex(ValueError, "FILE_CLOCK"):
            self.prove(obs)
        _mark(receipt, _t(AT, -1))
        receipt.chmod(0o644)
        with self.assertRaises(ValueError):
            self.prove(obs)
        receipt.chmod(0o600)
        path = self.path / "body.txt"
        alias = self.path / "alias"
        path.rename(alias)
        path.symlink_to(alias)
        with self.assertRaises(ValueError):
            self.prove(obs)

    def test_cannot_substitute_anchor_revision_publication_receipt_or_first_seen(self):
        obs = make_material(self.path)
        for change in (
            dict(source_url="https://apple.news/AChanged"),
            dict(title="different"),
            dict(publisher="Reuters"),
            dict(version_ref="e" * 64),
            dict(receipt_sha256="1" * 64),
            dict(first_seen_at=_t(AT, 1)),
            dict(published_at=_t(AT, -30)),
            dict(revision=2),
            dict(method="reader_archive"),
            dict(archive_only=True),
            dict(is_backfill=True),
        ):
            with self.assertRaisesRegex(ValueError, "OBSERVATION"):
                self.prove(dict(obs, **change))

    def test_fragment_is_never_a_full_original_or_a_substitute_with_changed_boundaries(self):
        obs, kwargs = _setup(self.path, "UNIT", "Forbes", AT, False)
        file = self.path / "body.txt"
        text = file.read_text()
        for changed in (
            text.split("\n\n")[0],
            "\n\n".join(text.split("\n\n")[:-1]),
            text.replace("paragraph 3", "paragraph 1"),
            text.replace("paragraph 0", "paragraph 5"),
            text + "Subscribe to read more",
            text + "Unfinished…",
            text + "[truncated]",
        ):
            file.write_text(changed)
            _mark(file, _t(AT, -350))
            with self.assertRaisesRegex(ValueError, "BOUNDARIES|FRAGMENT|TRUNCATED"):
                _prepare(obs, kwargs, AT)
            self.assertFalse((self.path / "material.json").exists())

    def test_invalid_entity_modified_end_or_body_and_wrong_edition_refused(self):
        obs, kwargs = _setup(self.path, "UNIT", "Forbes", AT, False)
        for entities in (
            {"OTHER": "Other Firm"},
            {"UNIT": "NIT"},
            {"UNIT": "UNIT", "OTHER": "UNIT Industries"},
        ):
            with self.assertRaisesRegex(ValueError, "ENTITY"):
                _prepare(obs, dict(kwargs, entities=entities), AT)
        _prepare(obs, kwargs, AT)
        _witness(self.path, "authorizations", AT)
        _witness(self.path, "reviews", AT)
        original = self.path / "body.txt"
        previous = original.read_bytes()
        original.write_bytes(previous.replace(b"paragraph 3", b"paragraph 4"))
        _mark(original, _t(AT, -360))
        with self.assertRaisesRegex(ValueError, "ORIGINAL_CHANGED"):
            self.prove(obs)
        original.write_bytes(previous)
        _mark(original, _t(AT, -360))
        self.edit(self.path / "material.json", edition="new")
        with self.assertRaises(ValueError):
            self.prove(obs)

    def test_reader_manifest_and_title_conflicts_block_later_link_substitution(self):
        obs = make_material(self.path, reader=True)
        table = self.path / "articles.csv"
        raw = table.read_bytes()
        table.write_bytes(raw.replace(b"Demonstration", b"Replacement"))
        _mark(table, _t(AT, -400))
        with self.assertRaisesRegex(ValueError, "READER_PIN"):
            self.prove(obs)
        metadata = self.path / "manifest.json"
        self.edit(metadata, files={"articles.csv": digest(table.read_bytes())})
        _mark(metadata, _t(AT, -400))
        with self.assertRaisesRegex(ValueError, "READER_IDENTITY"):
            self.prove(obs)
        table.write_bytes(raw.replace(b"apple.news/", b"example.invalid/"))
        _mark(table, _t(AT, -400))
        self.edit(metadata, files={"articles.csv": digest(table.read_bytes())})
        _mark(metadata, _t(AT, -400))
        with self.assertRaisesRegex(ValueError, "READER_IDENTITY"):
            self.prove(obs)

    def test_reader_export_cannot_supply_an_estimate_conflict_or_include_test_rows(self):
        obs, kwargs = _setup(self.path, "UNIT", "Forbes", AT, True)
        table = self.path / "articles.csv"
        raw = table.read_bytes()
        meta = self.path / "manifest.json"
        for change in (dict(fixture=True), dict(includesTest=True), dict(articleCount=2)):
            saved = meta.read_bytes()
            self.edit(meta, **change)
            _mark(meta, _t(AT, -480))
            with self.assertRaisesRegex(ValueError, "APPLE_MATERIAL_"):
                _prepare(obs, kwargs, AT)
            meta.write_bytes(saved)
            _mark(meta, _t(AT, -480))
        received = raw.replace(
            b",," + obs["first_seen_at"].encode(),
            b"," + _t(AT, -750).encode() + b"," + obs["first_seen_at"].encode(),
        )
        self.assertNotEqual(raw, received)
        table.write_bytes(received)
        _mark(table, _t(AT, -490))
        self.edit(meta, files={"articles.csv": digest(received)})
        _mark(meta, _t(AT, -480))
        with self.assertRaisesRegex(ValueError, "READER_PUBLICATION"):
            _prepare(obs, kwargs, AT)
        self.assertFalse((self.path / "material.json").exists())

    def test_no_private_fragments_in_failure_diagnostics(self):
        with self.assertRaisesRegex(ValueError, "RIGHTS_REQUIRED"):
            material.inspect_original(self.path / "unrelated")
        o, kwargs = _setup(self.path, "UNIT", "Forbes", AT, False)
        (self.path / "body.txt").write_bytes(b"private example\xff")
        _mark(self.path / "body.txt", _t(AT, -490))
        with self.assertRaises(ValueError) as raised:
            _prepare(o, kwargs, AT)
        self.assertEqual(str(raised.exception), "APPLE_MATERIAL_INVALID_OR_MISSING")
        self.assertIsNone(raised.exception.__context__)

    def test_unsupported_input_and_unverified_clocks_remain_partial(self):
        o, kwargs = _setup(self.path, "UNIT", "Forbes", AT, False)
        for change in (
            dict(channel="Web Search"),
            dict(fixture=True),
            dict(is_shadow=True),
            dict(document_role="heading"),
            dict(time_precision="exact"),
            dict(published_at=_t(AT, -900), time_precision="unknown"),
            dict(archive_only=True),
            dict(source_url=None),
            dict(method="search"),
            dict(application="another"),
            dict(version_requested="a" * 64),
            dict(revision=0),
            dict(confirmed_at=AT),
            dict(published_at=_t(AT, -2)),
        ):
            with self.assertRaises(ValueError):
                _prepare(dict(o, **change), kwargs, AT)
        with self.assertRaisesRegex(ValueError, "PUBLICATION"):
            _prepare(o, dict(kwargs, published_at=_t(AT, -30)), AT)
        self.assertEqual(o["coverage"], "partial")
        self.assertFalse((self.path / "material.json").exists())
