"""Point-in-time proof for a separately authorized local Apple News original.

No UI, network, free text return, body export, business approval or self-review.
The local rights owner and independent reviewer retain the original receipts;
as elsewhere in the local desk, role custody is external to this verifier.
"""
from __future__ import annotations

import csv
from calendar import timegm
from functools import wraps
from io import StringIO
import os
from pathlib import Path
import re
from uuid import UUID

from ..core import canonical, check, decode, digest, instant
from ..news_routes import APPLE, _MAGAZINES
from ..shadow_exchange import private_dir, private_read, store_new
from . import apple_intake as ax
from .integrity import require_environment
from .research_sources import _MAGAZINE_NAMES, _now

_PREFIX = "APPLE_MATERIAL_"
_FORMAT = "apple-local-original-1"
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z]{1,3})?")
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,79}")
_INCOMPLETE = re.compile(
    r"^(?:subscribe to (?:read|continue|unlock)|sign in to (?:read|continue)|continue reading|"
    r"this article (?:is for subscribers|requires a subscription)|read the full (?:story|article)|"
    r"start (?:your )?free trial|订阅以|登录以|阅读全文|继续阅读|正文未完)|"
    r"(?:\.\.\.|…|\[truncated\]|\(continued\)|未完待续)$",
    re.IGNORECASE,
)
_RIGHTS = ("source_and_edition", "local_full_text_allowed", "no_redistribution")
_REVIEW = (
    "title_publisher_original_url",
    "first_publication_clock",
    "edition_identity",
    "first_and_last_paragraphs",
    "no_omissions_or_paywall",
    "complete_original_hash",
    "entity_names_and_codes",
)
_CSV = (
    "article_id,original_title,chinese_title,summary,publisher,url,published_at,captured_at,"
    "evidence,category,event_id,is_test,observed_run_ids"
).split(",")


def _safe(function):
    """Never echo a bad CSV field, file path, protected paragraph or identity."""

    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (
            ValueError,
            OSError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            OverflowError,
            RecursionError,
            csv.Error,
        ) as error:
            code = str(error) if type(error) is ValueError else ""
            if not re.fullmatch(_PREFIX + "[A-Z_]+", code):
                code = _PREFIX + "INVALID_OR_MISSING"
        raise ValueError(code) from None

    return guarded


def _hash(value):
    return digest(canonical(value))


def _read(file, end, *, size=262_144):
    if not file.exists():
        code = {
            "body.txt": "BODY_REQUIRED",
            "material.json": "REQUEST_REQUIRED",
            "manifest.json": "READER_REQUIRED",
            "articles.csv": "READER_REQUIRED",
        }.get(file.name)
        if not code:
            code = "GRANT_REQUIRED" if file.parent.name == "authorizations" else "WITNESS_REQUIRED"
        raise ValueError(_PREFIX + code)
    before = file.lstat()
    check(0 < before.st_size <= size, _PREFIX + "SIZE")
    data = private_read(file)
    after = file.lstat()
    check(
        (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size)
        == (after.st_dev, after.st_ino, after.st_mtime_ns, len(data)),
        _PREFIX + "CHANGED",
    )
    check(
        after.st_mtime_ns <= timegm(end.utctimetuple()) * 1_000_000_000 + end.microsecond * 1000,
        _PREFIX + "FILE_CLOCK",
    )
    return data


def _original(file, end):
    raw = _read(file, end, size=8 * 1024 * 1024)
    text = raw.decode("utf-8-sig")
    check(
        "\x00" not in text and not text.lstrip().lower().startswith(("<html", "<!doctype", "{", "[")),
        _PREFIX + "BODY_FORMAT",
    )
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    check(
        2 <= len(lines) <= 30_000
        and lines[0] != lines[-1]
        and all(any(ch.isalnum() for ch in part) for part in (lines[0], lines[-1])),
        _PREFIX + "BOUNDARIES",
    )
    check(not any(_INCOMPLETE.search(line) for line in lines), _PREFIX + "TRUNCATED")
    return (
        dict(
            body_sha256=digest(raw),
            body_bytes=len(raw),
            paragraphs=len(lines),
            first_sha256=digest(lines[0].encode()),
            last_sha256=digest(lines[-1].encode()),
        ),
        lines,
    )


@_safe
def inspect_original(file, *, authorized=False):
    """Local fingerprint for an independent comparison. Does not attest completeness."""
    check(authorized is True, _PREFIX + "RIGHTS_REQUIRED")
    return _original(Path(os.path.abspath(file)), instant(_now()))[0]


def _reader_identity(observation, folder, end, publication):
    # Reader's analysis package supplies identity, never the original body.
    manifest_raw = _read(folder / "manifest.json", end, size=4 * 1024 * 1024)
    manifest = decode(manifest_raw)
    require_environment(manifest, "local")
    check(
        manifest["includesTest"] is False
        and instant(observation["first_seen_at"]) <= instant(manifest["generatedAt"]) <= end,
        _PREFIX + "READER_CLOCK",
    )
    raw = _read(folder / "articles.csv", end, size=32 * 1024 * 1024)
    check(digest(raw) == manifest["files"]["articles.csv"], _PREFIX + "READER_PIN")
    rows = csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    check(rows.fieldnames == _CSV, _PREFIX + "READER_FORMAT")
    urls, count = [], 0
    for row in rows:
        count += 1
        check(
            row["is_test"] == "false" and None not in row and None not in row.values(),
            _PREFIX + "READER_FORMAT",
        )
        publisher = _MAGAZINE_NAMES.get(row["publisher"].strip().replace("’", "'").casefold())
        aid = "reader-" + _hash([row["article_id"], publisher])
        if aid != observation["article_id"]:
            continue
        title = observation["title"]
        # Reader CSV escapes a leading spreadsheet operator with an apostrophe.
        escaped = "'" + title if title.lstrip().startswith(("=", "+", "-", "@")) else title
        check(
            str(UUID(row["article_id"])).upper() == row["article_id"].upper()
            and publisher == observation["publisher"]
            and row["original_title"] == escaped
            and instant(row["captured_at"])
            == instant(observation["first_seen_at"]).replace(microsecond=0),
            _PREFIX + "READER_IDENTITY",
        )
        # The export truncates to seconds. Its own estimate cannot certify
        # publication, but a disagreement requires an independent resolution.
        check(
            not row["published_at"] or instant(row["published_at"]) == publication.replace(microsecond=0),
            _PREFIX + "READER_PUBLICATION",
        )
        urls.append(row["url"])
    check(
        type(manifest["articleCount"]) is int
        and count == manifest["articleCount"]
        and len(urls) == 1
        and ax._LINK.fullmatch(urls[0]),
        _PREFIX + "READER_IDENTITY",
    )
    return urls[0], _hash([digest(manifest_raw), digest(raw)])


def _fragment(observation, lines, offset):
    count = observation["seen_paragraphs"]
    chars = observation["seen_characters"]
    check(
        type(count) is type(chars) is type(offset) is int and 0 <= count <= 30_000 and offset >= 0,
        _PREFIX + "FRAGMENT",
    )
    if count == 0:
        check(
            offset == chars == 0
            and observation["observed_fragment_sha256"] is None
            and observation["evidence_level"] == "headline",
            _PREFIX + "FRAGMENT",
        )
        return
    # Match the exact ordered segment hash emitted by NewsCapture.swift.
    prose = [
        (i, line)
        for i, line in enumerate(lines)
        if len(line) >= 60 and sum(c.isalpha() for c in line) >= 30 and re.search(r"[.!?。！？]", line)
    ]
    observed = prose[offset : offset + count]
    known = {line for _, line in observed}
    check(
        len(observed) == count
        and observed[-1][0] < len(lines) - 1
        and len(known) == count
        and any(line not in known for line in lines[observed[-1][0] + 1 :])
        and sum(len(line) for _, line in observed) == chars,
        _PREFIX + "FRAGMENT",
    )
    data = b"".join(
        str(len(raw)).encode() + b":" + raw for _, line in observed for raw in [line.encode()]
    )
    check(
        observation["observed_fragment_sha256"] == digest(data)
        and observation["evidence_level"] == ("body" if count >= 3 and chars >= 360 else "lead"),
        _PREFIX + "FRAGMENT",
    )


def _identity(observation, folder, end, lines, offset, publication):
    require_environment(observation, "local")
    o = observation
    check(
        o["channel"] == APPLE
        and o["publisher"] in _MAGAZINES
        and o.get("kind", "article") == "article"
        and o["coverage"] == "partial"
        and type(o["revision"]) is int
        and o["revision"] >= 1
        and o["admission"] in ("lead", "pending")
        and type(o["title"]) is str
        and o["title"].strip()
        and o["title"] not in lines
        and len(o["title"].encode()) <= 768
        and all(c.isprintable() for c in o["title"])
        and o["time_precision"] == ("unknown" if o["published_at"] is None else "exact")
        and not any(
            o.get(k)
            for k in (
                "is_shadow",
                "is_backfill",
                "archive_only",
                "pending_relation",
                "duplicate_of",
                "missing_original_clock",
                "event_eligible",
                "approved_for_prediction",
            )
        )
        and instant(o["first_seen_at"]) <= instant(o["available_at"]) <= end,
        _PREFIX + "SOURCE",
    )
    if o["method"] == "reader_archive":
        check(
            o["article_id"] == o["locator"]
            and o["evidence_level"] in ("headline", "lead")
            and o.get("body_seen_at") is None
            and offset == 0,
            _PREFIX + "READER_IDENTITY",
        )
        url, ref = _reader_identity(o, folder, end, publication)
        check(o.get("source_url") in (url, None), _PREFIX + "READER_IDENTITY")
        return url, ref
    check(
        o["method"] == "apple_news_front_document"
        and o["application"] == "com.apple.news"
        and o["document_role"] in ("article", "document")
        and o["observation_only"] is True
        and o["full_text_stored"] is False
        and o["source_url"] == o["locator"]
        and ax._LINK.fullmatch(o["source_url"])
        and all(
            ax._SHA.fullmatch(o[k])
            for k in (
                "surface_ref",
                "version_ref",
                "receipt_sha256",
                "reader_source_sha256",
                "helper_sha256",
            )
        )
        and o["article_id"] == "ax-" + _hash([o["surface_ref"], o["version_ref"]])
        and o.get("version_requested") in (None, o["version_ref"]),
        _PREFIX + "AX_IDENTITY",
    )
    check(
        instant(o["started_at"])
        <= instant(o["first_seen_at"])
        < instant(o["confirmed_at"])
        == instant(o["first_knowable_at"])
        <= instant(o["available_at"])
        and o.get("body_seen_at") == (o["confirmed_at"] if o["evidence_level"] == "body" else None),
        _PREFIX + "AX_CLOCK",
    )
    _fragment(o, lines, offset)
    return o["source_url"], o["receipt_sha256"]


def _occurrences(lines, entities):
    check(type(entities) is dict and 0 < len(entities) <= 100, _PREFIX + "ENTITY")
    mentions = []
    for symbol, alias in sorted(entities.items()):
        check(
            _SYMBOL.fullmatch(symbol)
            and type(alias) is str
            and alias.strip() == alias
            and 2 <= len(alias) <= 160
            and all(c.isprintable() for c in alias)
            and any(c.isalpha() for c in alias),
            _PREFIX + "ENTITY",
        )
        word = re.compile(r"(?<!\w)" + re.escape(alias) + r"(?!\w)")
        hit = next(((i, m) for i, line in enumerate(lines) if (m := word.search(line))), None)
        check(hit is not None, _PREFIX + "ENTITY")
        i, match = hit
        check(
            not any(
                x["paragraph"] == i and x["first"] < match.end() and match.start() < x["end"]
                for x in mentions
            ),
            _PREFIX + "ENTITY_CONFLICT",
        )
        mentions.append(
            dict(
                symbol=symbol,
                paragraph=i,
                first=match.start(),
                end=match.end(),
                mention_sha256=digest(alias.encode()),
                paragraph_sha256=digest(lines[i].encode()),
            )
        )
    return mentions


def _entities(lines, mentions):
    aliases = {}
    for item in mentions:
        i, a, b = item["paragraph"], item["first"], item["end"]
        check(
            type(i) is type(a) is type(b) is int and 0 <= i < len(lines) and 0 <= a < b <= len(lines[i]),
            _PREFIX + "ENTITY",
        )
        aliases[item["symbol"]] = lines[i][a:b]
    check(_occurrences(lines, aliases) == mentions, _PREFIX + "ENTITY")
    return sorted(aliases)


def _material(
    observation, folder, seen_at, published_at, edition, by, offset, *, entities=None, mentions=None
):
    seen = instant(seen_at)
    check(
        type(offset) is int
        and offset >= 0
        and by in ("skill1", "authorized_reader", "local_intake")
        and _CODE.fullmatch(edition),
        _PREFIX + "EDITION",
    )
    check(
        instant(published_at) <= instant(observation["first_seen_at"]) <= seen
        and (
            observation.get("published_at") is None
            or instant(observation["published_at"]) == instant(published_at)
        ),
        _PREFIX + "PUBLICATION",
    )
    body, lines = _original(folder / "body.txt", seen)
    url, source_ref = _identity(observation, folder, seen, lines, offset, instant(published_at))
    if mentions is None:
        mentions = _occurrences(lines, entities)
    else:
        _entities(lines, mentions)
    identity = dict(
        publisher=observation["publisher"],
        title_sha256=digest(observation["title"].encode()),
        source_url=url,
        published_at=published_at,
        edition=edition,
    )
    return dict(
        format=_FORMAT,
        by=by,
        observation_ref=_hash(observation),
        article_id=observation["article_id"],
        revision=observation["revision"],
        source_ref=source_ref,
        method=observation["method"],
        observed_version=observation.get("version_ref"),
        body_seen_at=seen_at,
        fragment_offset=offset,
        mentions=mentions,
        version_ref=_hash([identity, body["body_sha256"]]),
        **identity,
        **body,
    )


def _blank(material, role):
    # The rights holder and independent reviewer supply the decision and a
    # separately checked witness hash. They cannot be selected by the importer.
    checks = _RIGHTS if role == "authorizations" else _REVIEW
    return dict(
        format=_FORMAT,
        role=role,
        scope="local_research_only",
        material_ref=_hash(material),
        version_ref=material["version_ref"],
        observation_ref=material["observation_ref"],
        decision="pending",
        actor=None,
        receipt_ref=None,
        checked_at=None,
        valid_until=None,
        checks=dict.fromkeys(checks, False),
        witnessed_sha256=None,
    )


def _receipt(folder, material, role, end):
    template = _blank(material, role)
    raw = _read(folder.parent / role / (template["material_ref"] + ".json"), end)
    data = decode(raw)
    require_environment(data, "local")
    actors = (
        ("rights_holder", "authorized_owner")
        if role == "authorizations"
        else ("independent_qa", "professional_supervisor")
    )
    check(
        data.keys() == template.keys()
        and all(
            data[k] == template[k]
            for k in ("format", "role", "scope", "material_ref", "version_ref", "observation_ref")
        )
        and data["actor"] in actors
        and data["actor"] != material["by"]
        and data["decision"] == "approved"
        and _CODE.fullmatch(data["receipt_ref"])
        and data["witnessed_sha256"] == material["body_sha256"]
        and data["checks"].keys() == template["checks"].keys()
        and all(v is True for v in data["checks"].values()),
        _PREFIX + "UNREVIEWED",
    )
    check(
        instant(material["body_seen_at"])
        <= instant(data["checked_at"])
        <= end
        < instant(data["valid_until"]),
        _PREFIX + "REVIEW_CLOCK",
    )
    return data, digest(raw)


@_safe
def prepare(
    observation,
    *,
    path,
    published_at,
    edition,
    entities,
    authorized=False,
    by="skill1",
    fragment_offset=0,
):
    """Pre-fill two pending requests from an already licensed, local UTF-8 original.

    No body is written, copied, returned or sent to another process. Only
    manually held, separate receipts outside this folder can complete a request.
    """
    check(authorized is True, _PREFIX + "RIGHTS_REQUIRED")
    folder = private_dir(Path(os.path.abspath(path)))
    names = ("material.json", "authorizations.request.json", "reviews.request.json")
    check(
        all(not (folder / n).exists() and not (folder / n).is_symlink() for n in names),
        _PREFIX + "EXISTS",
    )
    start = _now()
    material = _material(
        observation, folder, start, published_at, edition, by, fragment_offset, entities=entities
    )
    completed = _now()
    check(instant(start) <= instant(completed), _PREFIX + "CLOCK")
    material["body_seen_at"] = completed
    pin = store_new(folder / names[0], canonical(material))
    for role in ("authorizations", "reviews"):
        store_new(folder / (role + ".request.json"), canonical(_blank(material, role)))
    return dict(
        status="awaiting_independent_review",
        material_ref=pin,
        observation_ref=material["observation_ref"],
        body_seen_at=completed,
        version_ref=material["version_ref"],
        approved=False,
        production=False,
    )


@_safe
def prove(observation, *, path, at):
    """Return metadata only, as of at. A failure never changes the partial observation."""
    end = instant(at)
    folder = private_dir(Path(os.path.abspath(path)))
    raw = _read(folder / "material.json", end)
    data = decode(raw)
    require_environment(data, "local")
    check(
        data["observation_ref"] == _hash(observation) and instant(data["body_seen_at"]) <= end,
        _PREFIX + "OBSERVATION",
    )
    grant, authorization_ref = _receipt(folder, data, "authorizations", end)
    witness, completeness_ref = _receipt(folder, data, "reviews", end)
    check(
        instant(grant["checked_at"]) <= instant(witness["checked_at"])
        and grant["receipt_ref"].casefold() != witness["receipt_ref"].casefold()
        and grant["actor"] != witness["actor"]
        and all(
            str(observation.get(k, "")).strip().casefold() != witness["actor"]
            for k in ("by", "captured_by", "prepared_by")
        ),
        _PREFIX + "INDEPENDENCE",
    )
    actual = _material(
        observation,
        folder,
        data["body_seen_at"],
        data["published_at"],
        data["edition"],
        data["by"],
        data["fragment_offset"],
        mentions=data["mentions"],
    )
    check(canonical(actual) == raw, _PREFIX + "ORIGINAL_CHANGED")
    # Neither the old card nor the earlier partial scan is the new intake time.
    return dict(
        coverage="complete",
        evidence_level="body",
        time_precision="exact",
        channel=APPLE,
        title=observation["title"],
        publisher=actual["publisher"],
        source_url=actual["source_url"],
        first_seen_at=observation["first_seen_at"],
        published_at=actual["published_at"],
        body_seen_at=actual["body_seen_at"],
        first_knowable_at=at,
        available_at=at,
        version_ref=actual["version_ref"],
        observed_version=actual["observed_version"],
        observation_ref=actual["observation_ref"],
        material_ref=digest(raw),
        authorization_ref=authorization_ref,
        completeness_ref=completeness_ref,
        authorization_checked_at=grant["checked_at"],
        completeness_checked_at=witness["checked_at"],
        valid_until=min(grant["valid_until"], witness["valid_until"], key=instant),
        body_sha256=actual["body_sha256"],
        first_sha256=actual["first_sha256"],
        last_sha256=actual["last_sha256"],
        paragraphs=actual["paragraphs"],
        entities=sorted(m["symbol"] for m in actual["mentions"]),
        source_method=actual["method"],
        full_text_stored=False,
        production=False,
        analysis_review_required=True,
    )
