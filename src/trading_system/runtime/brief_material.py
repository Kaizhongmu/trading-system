"""Source receipts for the local research queue. No article text in the journal."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import os
import re

from ..core import canonical, check, digest, instant
from ..news_routes import APPLE, WEB
from .inputs import Feed
from .research_evidence import ref
from .research_sources import reference
from .workspace import REPO

LIMIT = 16 * 1024 * 1024


def source(book, key, at):
    check(re.fullmatch("[0-9a-f]{64}", key or ""), "SOURCE_REF")
    for ready, row in Feed(book).envelopes("news", at):
        if ref(row) == key:
            check(
                row.get("kind", "article") == "article"
                and row.get("channel") in (APPLE, WEB)
                and not row.get("is_backfill")
                and not row.get("archive_only"),
                "SOURCE_ORIGIN",
            )
            return row, ready
    raise ValueError("SOURCE_NOT_VISIBLE")


def read_private(path, *, limit=LIMIT, cutoff=None):
    p = Path(path).absolute()
    check(REPO not in p.resolve().parents and not p.is_symlink() and p.is_file(), "PRIVATE_SOURCE")
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        st = os.fstat(f.fileno())
        check(
            st.st_nlink == 1
            and st.st_uid == os.getuid()
            and not st.st_mode & 0o077
            and 0 < st.st_size <= limit,
            "PRIVATE_SOURCE",
        )
        check(not cutoff or st.st_mtime <= instant(cutoff).timestamp(), "SOURCE_FUTURE")
        raw = f.read(limit + 1)
        stop = os.fstat(f.fileno())
        check(len(raw) == st.st_size and st.st_mtime_ns == stop.st_mtime_ns, "SOURCE_CHANGED")
        return raw


class TextProof(HTMLParser):
    """Gather only local fingerprints. Physical completeness requires independent inspection."""

    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.in_body = False
        self.ended = False
        self.content = []
        self.locations = set()
        self.dates = set()

    def handle_starttag(self, tag, attrs):
        params = dict(attrs)
        if tag in ("script", "style", "noscript", "template"):
            self.hidden += 1
        if tag == "link" and params.get("rel") == "canonical" and params.get("href"):
            self.locations.add(params["href"])
        if tag == "meta" and (params.get("property") or params.get("name")) == "article:published_time":
            self.dates.add(params.get("content"))
        if tag == "body":
            self.in_body = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden = max(0, self.hidden - 1)
        if tag == "body":
            self.ended = True
            self.in_body = False

    def handle_data(self, data):
        if self.in_body and not self.hidden:
            self.content.append(data)


def _public(raw, url, published):
    check(type(raw) is bytes and 0 < len(raw) <= LIMIT, "SOURCE_SIZE")
    if raw.startswith(b"%PDF-"):
        check(raw.rstrip().endswith(b"%%EOF") and b"startxref" in raw, "PDF_INCOMPLETE")
        return "pdf", digest(raw), published
    parser = TextProof()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    content = " ".join(" ".join(parser.content).split())
    check(parser.ended and content and not parser.hidden, "HTML_INCOMPLETE")
    check(not parser.locations or parser.locations == {url}, "CANONICAL_URL")
    check(len(parser.dates) <= 1, "PUBLICATION_CONFLICT")
    if parser.dates:
        value = next(iter(parser.dates))
        check(value and (not published or instant(value) == instant(published)), "PUBLICATION_CONFLICT")
        published = value
    return "html", digest(content.encode()), published


def _edition_fingerprint(channel, proof):
    """Preserve all byte receipts while comparing the visible HTML and publication clock."""
    when = proof.get("published_at")
    content = [
        channel,
        proof["source_url"],
        proof["format"],
        proof["body_sha256"],
        instant(when).isoformat() if when else None,
    ]
    if proof["format"] != "html":
        content.extend(proof.get(k) for k in ("version_ref", "authorization_ref", "completeness_ref"))
    return ref(content)


def acquire(book, key, *, clock, path=None, published_at=None, download=False):
    """Bind an authorized artifact to a prior lead. Never approve the content."""
    check(book.mode in ("local", "fixture"), "MATERIAL_MODE")
    started = clock()
    original, ready = source(book, key, started)
    if original["channel"] == APPLE:
        from .apple_material import prove

        check(path and not download and not published_at, "LOCAL_APPLE_ONLY")
        proof = prove(original, path=path, at=started)
        check(
            proof["coverage"] == "complete"
            and proof["observation_ref"] == key
            and proof["publisher"] == original["publisher"]
            and proof["title"] == original["title"],
            "APPLE_EVIDENCE",
        )
        data = {
            k: proof[k]
            for k in (
                "body_sha256",
                "published_at",
                "version_ref",
                "source_url",
                "material_ref",
                "authorization_ref",
                "completeness_ref",
                "entities",
                "valid_until",
                "authorization_checked_at",
                "completeness_checked_at",
                "first_knowable_at",
            )
        }
        check(instant(proof["available_at"]) <= instant(started), "SOURCE_CLOCK")
        data.update(format="apple", body_seen_at=proof["body_seen_at"])
    else:
        check(bool(path) != bool(download), "ONE_MATERIAL")
        link = reference(original.get("source_url"))
        check(link, "SOURCE_URL")
        url = link["url"]
        if download:
            check(book.mode == "local", "OFFLINE_ONLY")
            from .connections import private_config, _check_filings
            from .workspace import configure_ca
            from .research_sources import _get

            ids, feeds, agent = _check_filings(private_config(book.root.parent, "sources.json"))
            sec = link["host"] == "www.sec.gov"
            if sec:
                check(
                    any(
                        re.fullmatch(
                            rf"https://www\.sec\.gov/Archives/edgar/data/{int(i)}/[0-9]{{18}}/[A-Za-z0-9_.-]+",
                            url,
                        )
                        for i in ids
                    ),
                    "CIK_SCOPE",
                )
                check(re.search(r"[^\s@]+@[^\s@]+\.[a-zA-Z]{2,}", agent), "SEC_CONTACT_REQUIRED")
            else:
                check(
                    not link["host"].endswith(".sec.gov")
                    and any(x["approved_host"] == link["host"] for x in feeds),
                    "SOURCE_HOST_NOT_APPROVED",
                )
            configure_ca()
            raw = _get(url, agent if sec else "LocalResearch/1")
        else:
            raw = read_private(path, cutoff=started)
        kind, body, when = _public(raw, url, published_at)
        data = dict(
            source_url=url,
            body_sha256=body,
            version_ref=digest(raw),
            published_at=when,
            format=kind,
            material_ref=digest(canonical([url, digest(raw)])),
            body_seen_at=clock(),
        )
    at = clock()
    check(
        instant(ready) <= instant(started) <= instant(at)
        and instant(data["body_seen_at"]) <= instant(at),
        "MATERIAL_CLOCK",
    )
    if data.get("published_at"):
        check(instant(data["published_at"]) <= instant(data["body_seen_at"]), "SOURCE_PUBLICATION")

    def last_observation():
        return next(
            (
                r
                for _, r, _ in book.rows("research_material", at, descending=True)
                if r["mode"] == book.mode
                and r["channel"] == original["channel"]
                and r["source_url"] == data["source_url"]
            ),
            None,
        )

    prior = last_observation()
    fingerprint = _edition_fingerprint(original["channel"], data)
    previous_id = prior["id"] if prior else None
    same = prior and _edition_fingerprint(prior["channel"], prior) == fingerprint
    if (
        same
        and prior["lead"] == key
        and prior["material_ref"] == data["material_ref"]
        and all(
            prior.get(field) == data.get(field) for field in ("authorization_ref", "completeness_ref")
        )
    ):
        return prior
    # Bind transitions, not the set of distinct bytes. Reversion to a former edition is new evidence.
    ident = ref(
        [
            key,
            previous_id,
            data["material_ref"],
            fingerprint,
            data.get("authorization_ref"),
            data.get("completeness_ref"),
        ]
    )
    edition = prior.get("edition", prior["id"]) if same else ident
    material = dict(
        data,
        id=ident,
        prior=previous_id,
        edition=edition,
        fingerprint=fingerprint,
        lead=key,
        channel=original["channel"],
        at=at,
        mode=book.mode,
        production=False,
        approved=False,
    )

    def store():
        check(last_observation() == prior, "MATERIAL_EDITION_CHANGED")
        book.send("research_material", ident, material)
        if prior and not same:
            _retract(book, material, at)

    book.once("material/" + ident, at, store)
    return material


def _retract(book, material, at):
    """Retire previous support at the receipt clock. Do not edit the old registration."""
    feed = Feed(book)
    identity = "original-" + ref([material["channel"], material["source_url"]])
    affected = [
        ref(r)
        for _, r in feed.envelopes("news", at)
        if r.get("kind") == "article"
        and r.get("method") == "reviewed_original"
        and r["article_id"] == identity
        and r.get("source_edition", r.get("material_ref")) != material["edition"]
    ]
    retired_papers = [
        ref(r)
        for _, r in feed.envelopes("learning", at)
        if r.get("source_url") == material["source_url"]
        and r.get("packet_ref")
        and r.get("source_edition") != material["edition"]
    ]
    if affected or retired_papers:
        item = dict(
            kind="edition_notice",
            retired_papers=sorted(set(retired_papers)),
            article_id=identity,
            channel=material["channel"],
            available_at=at,
            retired=sorted(set(affected)),
            edition=material["edition"],
            material=material["id"],
        )
        feed.put(
            dict(kind="news", record=item, available_at=at, fixture=book.mode == "fixture"), received=at
        )


class NightIntake:
    """At most one pass per visible web lead on its research date. No hidden host fallback."""

    def __init__(self):
        self.next_check = 0

    def tick(self, book, settings, *, clock):
        from http.client import HTTPException
        from ..core import ET

        check(book.mode == "local", "OFFLINE_ONLY")
        start = clock()
        local = instant(start).astimezone(ET)
        if not 20 <= local.hour < 23 or local.timestamp() < self.next_check:
            return
        self.next_check = local.timestamp() + 10
        material = {row["lead"] for _, row, _ in book.rows("research_material", start)}
        for key, draft, _ in book.rows("research_draft", start, descending=True):
            if (
                draft["symbol"] != settings["symbol"]
                or book.read("research_delivery", key)
                or instant(draft["at"]).astimezone(ET).date() != local.date()
            ):
                continue
            for item in draft["references"]:
                lead = item["lead"]
                if lead in material or book.has("material/try/" + lead):
                    continue
                article, _ = source(book, lead, start)
                if article["channel"] != WEB:
                    continue
                reserved = book.once(
                    "material/try/" + lead,
                    start,
                    lambda: book.send("material_request", lead, dict(lead=lead, at=start, draft=key)),
                )
                if not reserved:
                    continue
                result = dict(lead=lead, requested=start, review_required=True, approved=False)
                try:
                    # The model-declared publication text never substitutes for the original.
                    evidence = acquire(book, lead, clock=clock, download=True)
                    result.update(
                        status="pending_review"
                        if evidence["published_at"] or draft["kind"] == "paper"
                        else "publication_required",
                        material=evidence["id"],
                    )
                except (ValueError, OSError, HTTPException, TypeError, KeyError, OverflowError) as exc:
                    reason = str(exc)
                    result.update(
                        status="unavailable",
                        reason=reason if re.fullmatch("[A-Z_]{1,72}", reason) else "ORIGINAL_UNAVAILABLE",
                    )
                result["at"] = clock()
                book.once(
                    "material/result/" + lead,
                    result["at"],
                    lambda: book.send("material_attempt", lead, result),
                )
                return result
