"""Source receipts for the local research queue. No article text in the journal."""
from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
import os
import re

from ..core import canonical, check, decode, digest, instant
from ..news_routes import APPLE, WEB
from .inputs import Feed
from .research_evidence import ref
from .research_sources import reference
from .workspace import REPO

LIMIT = 16 * 1024 * 1024


def sources(book, keys, at):
    """Resolve one packet from one cutoff. Preserve the first visible transport of each lead."""
    found = {}
    for key in keys:
        check(type(key) is str and re.fullmatch("[0-9a-f]{64}", key), "SOURCE_REF")
        found[key] = None
    if not found:
        return {}
    # Legacy receipt resolution can read multiple tables. Share the caller's snapshot
    # when present and never commit or roll back a surrounding review transaction.
    own = not book.conn.in_transaction
    if own:
        book.conn.execute("BEGIN")
    try:
        rows = Feed(book).envelopes("news", at)
    finally:
        if own:
            book.conn.rollback()
    remaining = len(found)
    for ready, row in rows:
        key = ref(row)
        if key in found and found[key] is None:
            found[key] = row, ready
            remaining -= 1
            if not remaining:
                break
    for match in found.values():
        check(match is not None, "SOURCE_NOT_VISIBLE")
        row, _ = match
        check(
            row.get("kind", "article") == "article"
            and row.get("channel") in (APPLE, WEB)
            and not row.get("is_backfill")
            and not row.get("archive_only"),
            "SOURCE_ORIGIN",
        )
    return found


def source(book, key, at):
    return sources(book, (key,), at)[key]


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
    """Static reader. Keep inline text adjacent and preserve empty financial table cells."""

    VOID = set("area base br col embed hr img input link meta param source track wbr".split())
    BLOCK = set(
        (
            "address article aside blockquote body br caption center dd div dl dt fieldset figcaption "
            "figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table "
            "thead tbody tfoot tr th td ul"
        ).split()
    )
    # Roles and numeric presentation that can change the meaning with identical text.
    SEMANTIC = set(
        "pre textarea table tr th td del s strike sup sub ruby img video source embed object iframe input".split()
    )
    HIDDEN = set("script style noscript template ix:hidden ix:header".split())

    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.in_body = False
        self.ended = False
        self.stack = []
        self.content = []
        self.styles = []
        self.style_depth = 0
        self.locations = set()
        self.dates = set()
        self.updates = set()
        self.og_urls = set()
        self.header_closed = False
        self.head_containers = []
        self.items = {}
        self.articles = []
        self.linked_data = False
        self.linked_dates = []
        self.complex = False
        self.layout = []

    @staticmethod
    def _concealed(tag, params):
        if (
            tag in TextProof.HIDDEN
            or "hidden" in params
            or tag == "input"
            and (params.get("type") or "").lower() == "hidden"
        ):
            return True
        style = re.sub(r"/\*.*?\*/", "", params.get("style") or "", flags=re.S).casefold()
        return bool(
            re.search(
                r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|"
                r"content-visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?)\s*(?:!\s*important)?\s*(?:;|$)",
                style,
            )
        )

    def _boundary(self, tag, params=None):
        if tag in self.BLOCK:
            pre = any(t in ("pre", "textarea") for t, _ in self.stack)
            if pre and tag != "pre":
                # A line break resets the cell position in a monospaced report.
                self.content.append(
                    "\n" if tag == "br" else ("break", tag, "open" if params is not None else "close")
                )
            else:
                self.content.append(" ")
        if tag in self.SEMANTIC:
            if params is None:
                self.content.append(("end", tag))
            else:
                attrs = tuple(
                    (name, params[name])
                    for name in (
                        "src",
                        "srcset",
                        "alt",
                        "title",
                        "headers",
                        "scope",
                        "rowspan",
                        "colspan",
                        "value",
                        "data",
                    )
                    if name in params
                )
                self.content.append(("start", tag, attrs))

    def _supplementary(self, tag):
        # Article footers can contain the genuine byline and publication.
        # A site footer outside that article cannot supply its time.
        excluded = {"aside", "nav", "iframe", "template", "noscript"}
        article = False
        for t, _ in self.stack:
            if t == "article":
                article = True
            if t in excluded or (t == "footer" and not article):
                return True
        return tag in excluded or (tag == "footer" and not article)

    def _publication(self, tag, attrs, params, invisible):
        # datePublished is a property of the enclosing item. A related story,
        # image, author, modification time or generic <time> is not the article clock.
        if self._supplementary(tag):
            return
        child = None
        if not self.hidden and not invisible and self.items:
            item = self.items[max(self.items)]
            if item is not None:
                props = set((params.get("itemprop") or "").split())
                if props & {"datePublished", "dateModified", "mainEntityOfPage", "url"}:
                    check(len(params) == len(attrs), "PUBLICATION_CONFLICT")
                if (
                    "dates" in item
                    and tag == "meta"
                    and props in ({"datePublished"}, {"dateModified"})
                    and "itemscope" not in params
                ):
                    item["dates" if "datePublished" in props else "updates"].add(params.get("content"))
                if props & {"mainEntityOfPage", "url"}:
                    targets = {params[k] for k in ("itemid", "content", "href") if k in params}
                    # A WebPage object can have its own nested URL. Keep checking
                    # it against the article, but never inherit its dates.
                    item["pages" if "mainEntityOfPage" in props else "urls"].update(targets or {None})
                    child = dict(pages=item["pages"], urls=item["urls"])
        if tag in self.VOID or ("itemscope" not in params and tag != "article"):
            return
        item = child
        if (
            tag == "article"
            and "itemscope" in params
            and not self.hidden
            and not invisible
            and len(params) == len(attrs)
            and not params.get("itemprop")
            and not any(t == "article" for t, _ in self.stack)
            and params.get("itemtype")
            in (
                "https://schema.org/Article",
                "https://schema.org/NewsArticle",
                "https://schema.org/BlogPosting",
            )
        ):
            item = dict(dates=set(), updates=set(), pages=set(), urls=set())
            if params.get("itemid"):
                item["pages"].add(params["itemid"])
            self.articles.append(item)
        self.items[len(self.stack)] = item

    def _json_publication(self, text):
        """Read a standalone article declaration only, never run script or traverse related items."""
        try:
            row = decode(text.encode())
        except ValueError:
            return
        if (
            row.get("@context") not in ("https://schema.org", "https://schema.org/")
            or row.get("@type") not in ("Article", "NewsArticle", "BlogPosting")
            or not row.get("datePublished")
        ):
            return
        link = row.get("mainEntityOfPage")
        if type(link) is dict:
            if "url" in link and link["url"] != link.get("@id"):
                return
            link = link.get("@id")
        url = row.get("url", link)
        if (
            type(url) is str
            and url
            and ("mainEntityOfPage" not in row or link == url)
            and row.get("@id", url) in (url, url + "#article")
        ):
            self.linked_dates.append((url, row["datePublished"], row.get("dateModified")))

    def publication_dates(self, url):
        # Require the document address AND the article's main-page link.
        values = self.dates.copy() if self.og_urls <= {url} else set()
        if self.locations == {url}:
            candidates = [t for link, t, _ in self.linked_dates if link == url]
            for item in self.articles:
                if item["pages"] == {url} and item["urls"] <= {url}:
                    candidates.extend(item["dates"])
            for stamp in candidates:
                if type(stamp) is str and re.fullmatch(r"\d{4}-\d\d-\d\d", stamp):
                    continue  # A date alone is not an exact publication time.
                check(type(stamp) is str, "PUBLICATION_CONFLICT")
                values.add(stamp)
        return values

    def modification_dates(self, url, published):
        """Only the same identified article may extend its observation window."""
        if not published or self.og_urls - {url}:
            return
        if self.locations == {url} or self.og_urls == {url}:
            if self.dates:
                yield from self.updates
        if self.locations != {url}:
            return
        for link, stamp, update in self.linked_dates:
            if link == url and update is not None and stamp in published:
                yield update
        for item in self.articles:
            if item["pages"] == {url} and item["urls"] <= {url} and item["dates"] & published:
                yield from item["updates"]

    def _head(self, tag, attrs, params):
        """Only direct page metadata, including a page with an implicit head."""
        if self.header_closed or self.in_body or self.ended:
            return False
        if tag == "body":
            self.header_closed = True
            return False
        if self.head_containers or tag in ("template", "noscript", "title", "style", "iframe", "script"):
            visible_script = not self.head_containers and tag == "script"
            if tag not in self.VOID:
                check(len(self.head_containers) < 512, "HTML_NESTING")
                self.head_containers.append(tag)
            return visible_script
        if tag not in ("html", "head", "base", "link", "meta"):
            self.header_closed = True
            return False
        if tag == "meta" and not self._concealed(tag, params):
            keys = {v for k, v in attrs if k in ("property", "name")}
            if keys & {"article:published_time", "article:modified_time", "og:url"}:
                check(len(params) == len(attrs) and len(keys) == 1, "PUBLICATION_CONFLICT")
                targets = (
                    self.og_urls
                    if "og:url" in keys
                    else (self.updates if "article:modified_time" in keys else self.dates)
                )
                targets.add(params.get("content"))
        return True

    def handle_starttag(self, tag, attrs):
        params = dict(attrs)
        head = self._head(tag, attrs, params)
        if tag == "script":
            self.linked_data = (
                (head or (self.in_body and not self._supplementary(tag)))
                and not self.hidden
                and not self.ended
                and len(params) == len(attrs)
                and "src" not in params
                and (params.get("type") or "").lower() == "application/ld+json"
            )
        if tag == "style":
            self.style_depth += 1
        if tag == "link":
            rel = (params.get("rel") or "").casefold().split()
            if head and "canonical" in rel:
                check(len(params) == len(attrs) and params.get("href"), "CANONICAL_URL")
                self.locations.add(params["href"])
            if "stylesheet" in rel:
                self.styles.append(params.get("href") or "")
        if tag == "body":
            check(not self.in_body and not self.ended, "HTML_INCOMPLETE")
            self.in_body = True
        if not self.in_body:
            return
        invisible = self._concealed(tag, params)
        self._publication(tag, attrs, params, invisible)
        check(len(self.stack) < 512, "HTML_NESTING")
        if tag not in self.HIDDEN:
            self.layout.append(("open", tag, attrs))
        # Static markup with conflicting style declarations or a visible child of
        # a hidden parent cannot be interpreted safely by dropping the subtree.
        style = re.sub(r"/\*.*?\*/", "", params.get("style") or "", flags=re.S).casefold()
        properties = re.findall(r"(?:^|;)\s*([\w-]+)\s*:", style)
        if (
            len(properties) != len(set(properties))
            or self.hidden
            and style
            or "hidden" in params
            and "display" in properties
            or set(properties) & {"white-space", "white-space-collapse", "all", "text-wrap"}
            or len(params) != len(attrs)
        ):
            self.complex = True
        if tag not in self.VOID:
            self.stack.append((tag, invisible))
            self.hidden += int(invisible)
        if self.hidden or invisible:
            return
        self._boundary(tag, params)
        if tag == "img" and params.get("alt"):
            self.content.append(params["alt"])
        if any(
            name in params
            for name in ("scale", "sign", "unitref", "decimals", "format", "data-value", "aria-label")
        ):
            self.content.append(
                (
                    "attribute",
                    tag,
                    tuple(
                        (k, params[k])
                        for k in sorted(params)
                        if k
                        in ("scale", "sign", "unitref", "decimals", "format", "data-value", "aria-label")
                    ),
                )
            )
        style = params.get("style") or ""
        if re.search(
            r"(?:visibility|display|opacity|content|text-decoration|transform|clip|font-size)\s*:",
            style,
            re.I,
        ):
            self.content.append(("presentation", style))
        if tag in ("svg", "canvas", "math", "picture"):
            self.complex = True

    def handle_endtag(self, tag):
        if not self.header_closed:
            if self.head_containers:
                if self.head_containers[-1] == tag:
                    self.head_containers.pop()
            elif tag in ("head", "html"):
                self.header_closed = True
        if tag == "script":
            self.linked_data = False
        if tag == "style":
            self.style_depth = max(self.style_depth - 1, 0)
        if not self.in_body or tag in self.VOID:
            return
        if tag not in self.HIDDEN:
            self.layout.append(("end", tag))
        if tag == "body":
            check(not self.hidden, "HTML_INCOMPLETE")
            self.ended = True
            self.in_body = False
        if not self.hidden:
            self._boundary(tag)
        # Optional HTML closers can close a subtree in one step.
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                self.hidden -= sum(hidden for _, hidden in self.stack[i:])
                while self.items and next(reversed(self.items)) >= i:
                    self.items.popitem()
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.linked_data:
            self._json_publication(data)
        if self.style_depth:
            self.styles.append(data)
        if self.in_body:
            if not self.hidden:
                self.content.append(data)
            # When CSS can override visibility, include the static text and
            # position in the private witness. Never execute or hash script code.
            if not any(tag in self.HIDDEN for tag, _ in self.stack):
                self.layout.append(("text", data))

    def fingerprint(self):
        check(self.ended and not self.hidden and not self.style_depth, "HTML_INCOMPLETE")
        # Whitespace collapses only after joining all adjacent inline fragments.
        parts = []
        text = []
        visible = False
        preserve = 0
        for part in [*self.content, None]:
            if type(part) is str:
                text.append(part)
                continue
            joined = "".join(text)
            normalized = (
                joined.replace("\r\n", "\n").replace("\r", "\n") if preserve else " ".join(joined.split())
            )
            if normalized:
                parts.append(normalized)
                visible |= bool(normalized.strip())
            if part:
                if part[1] in ("pre", "textarea"):
                    preserve = max(
                        0, preserve + (1 if part[0] == "start" else -1 if part[0] == "end" else 0)
                    )
                parts.append(part)
            text = []
        check(visible, "HTML_INCOMPLETE")
        if self.complex or self.styles:
            # No browser or external stylesheet is executed when ingesting. Require
            # fresh review if a potentially meaningful visual change cannot be resolved.
            parts.append(("complex_document", ref([self.styles, self.layout])))
        return digest(canonical(parts)) if len(parts) != 1 else digest(parts[0].encode())


def published_time(value):
    """Translate explicit source offsets at the Web boundary, never internal job clocks."""
    try:
        instant(value)
        return value
    except ValueError:
        check(
            isinstance(value, str)
            and re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                r"(?:\.[0-9]{1,6})?[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00)",
                value,
            )
            and not value.endswith("-00:00"),
            "SOURCE_TIMESTAMP",
        )
        try:
            return datetime.fromisoformat(value).astimezone(timezone.utc).isoformat()
        except (OverflowError, ValueError) as exc:
            raise ValueError("SOURCE_TIMESTAMP") from exc


def _public(raw, url, published, *, originals=None, updates=None, parser=None):
    check(type(raw) is bytes and 0 < len(raw) <= LIMIT, "SOURCE_SIZE")

    def normalize(stamp):
        value = published_time(stamp)
        if originals is not None and value != stamp:
            originals.add(stamp)
        return value

    if published is not None:
        published = normalize(published)
    if raw.startswith(b"%PDF-"):
        check(raw.rstrip().endswith(b"%%EOF") and b"startxref" in raw, "PDF_INCOMPLETE")
        return "pdf", digest(raw), published
    parser = parser or TextProof()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    body_hash = parser.fingerprint()
    check(not parser.locations or parser.locations == {url}, "CANONICAL_URL")
    page_dates = parser.publication_dates(url)
    dates = {normalize(t) for t in page_dates}
    check(len({instant(v) for v in dates}) <= 1, "PUBLICATION_CONFLICT")
    if dates:
        value = min(dates)
        check(value and (not published or instant(value) == instant(published)), "PUBLICATION_CONFLICT")
        published = value
        if updates is not None:
            for stamp in parser.modification_dates(url, page_dates):
                if type(stamp) is str and re.fullmatch(r"\d{4}-\d\d-\d\d", stamp):
                    continue
                updates.add(normalize(stamp))
            check(
                len({instant(t) for t in updates}) <= 1
                and all(instant(t) >= instant(value) for t in updates),
                "MODIFICATION_CONFLICT",
            )
    return "html", body_hash, published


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
    if proof.get("sec_exhibits"):
        # A changed link can revoke support even when all visible words are unchanged.
        content.append(proof["sec_exhibits"])
    if proof.get("updated_at"):
        content.append(instant(proof["updated_at"]).isoformat())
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
        original_times = set()
        updates = set()
        filing = None
        if original.get("method") == "sec_submissions" and original.get("item_202") in (
            "original",
            "amendment",
        ):
            from .sec_disclosures import FilingProof

            filing = FilingProof()
        kind, body, when = _public(
            raw, url, published_at, originals=original_times, updates=updates, parser=filing
        )
        data = dict(
            source_url=url,
            body_sha256=body,
            version_ref=digest(raw),
            published_at=when,
            format=kind,
            material_ref=digest(canonical([url, digest(raw)])),
            body_seen_at=clock(),
        )
        if kind == "html" and filing:
            data["sec_exhibits"] = filing.exhibits(original)
        if updates and instant(min(updates)) > instant(when):
            check(instant(min(updates)) <= instant(data["body_seen_at"]), "SOURCE_MODIFICATION")
            data["updated_at"] = min(updates)
        if original_times:
            data["source_timestamps"] = sorted(original_times)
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
            _retract(book, material, at, prior)

    book.once("material/" + ident, at, store)
    return material


def _retract(book, material, at, prior):
    """Retire previous support at the receipt clock. Do not edit the old registration."""
    feed = Feed(book)
    identity = "original-" + ref([material["channel"], material["source_url"]])
    rows = feed.envelopes("news", at)
    affected = [
        ref(r)
        for _, r in rows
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
    support = dict(article_id=identity, edition=prior.get("edition", prior["id"]))
    withdrawn = any(
        support in (r.get("disclosure") or {}).get("support", [])
        for _, r in rows
        if r.get("kind") == "event" and type(r.get("disclosure")) is dict
    )
    if affected or retired_papers or withdrawn:
        item = dict(
            kind="edition_notice",
            retired_papers=sorted(set(retired_papers)),
            article_id=identity,
            channel=material["channel"],
            available_at=at,
            retired=sorted(set(affected)),
            **({"retired_sec": support["edition"]} if withdrawn else {}),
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

    def _requests(self, book, settings, start, local):
        """All explicit references take precedence over supplementary filing links."""
        from ..core import ET

        pending = []
        material = {r["lead"]: r for _, r, _ in book.rows("research_material", start)}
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
                if article["channel"] == WEB:
                    yield key, draft, lead, False
            proposal = draft.get("proposal", {})
            if (
                draft["kind"] == "event"
                and draft["role"] == "agent3"
                and proposal.get("type") in ("earnings", "guidance")
                and proposal.get("symbol") == settings["symbol"]
                and any(item["lead"] in material for item in draft["references"])
            ):
                pending.append((key, draft))
        if not pending:
            return

        from .connections import private_config, _check_filings
        from .sec_disclosures import _directory, _document
        from .sec_events import candidate
        from .sec_facts import _cik

        symbol = settings["symbol"]
        if (book.latest("selection", start) or {}).get("symbol") != symbol:
            return
        try:
            config = private_config(book.root.parent, "sources.json")
            _, issuers, _ = _check_filings(config)
            cik = _cik(config["financials"][symbol])
        except (ValueError, OSError, KeyError, TypeError, OverflowError):
            return
        hosts = {"www.sec.gov", *(item["approved_host"] for item in issuers)}
        filings = {
            ref(r): r
            for _, r in Feed(book).envelopes("news", start)
            if r.get("method") == "sec_submissions"
            and r.get("form") == "8-K"
            and r.get("item_202") == "original"
            and r.get("cik") == cik
            and type(r.get("source_url")) is str
        }
        for key, draft in pending:
            urls = {
                proof["source_url"]
                for item in draft["references"]
                if (proof := material.get(item["lead"]))
                and proof["channel"] == WEB
                and (reference(proof["source_url"]) or {}).get("host") in hosts
            }
            if not urls:
                continue
            matches = [
                lead
                for lead, row in filings.items()
                if candidate(row, urls, draft["proposal"]["document_id"])
            ]
            if len(matches) != 1:
                continue
            lead = matches[0]
            row = filings[lead]
            if (
                lead in material
                or book.has("material/try/" + lead)
                or row.get("publisher") != "SEC"
                or row.get("channel") != WEB
                or row.get("kind", "article") != "article"
                or row.get("locator") != row["source_url"]
                or type(row.get("request_sha256")) is not str
                or not re.fullmatch("[0-9a-f]{64}", row["request_sha256"])
                or row.get("admission") != "lead"
                or row.get("archive_only")
                or row.get("is_backfill")
                or row.get("missing_original_clock")
                or row.get("observation_only")
                or type(row.get("items")) is not list
                or "2.02" not in row["items"]
                or type(row.get("sec_tickers")) is not list
                or symbol.replace(".", "-")
                not in {t.replace(".", "-") for t in row["sec_tickers"] if type(t) is str}
            ):
                continue
            try:
                folder = _directory(row)
            except ValueError:
                continue
            if _document(row.get("source_url"), folder) and row["source_url"] not in urls:
                yield key, draft, lead, True

    def tick(self, book, settings, *, clock):
        from http.client import HTTPException
        from ..core import ET

        check(book.mode == "local", "OFFLINE_ONLY")
        start = clock()
        local = instant(start).astimezone(ET)
        if not 20 <= local.hour < 23 or local.timestamp() < self.next_check:
            return
        self.next_check = local.timestamp() + 10
        for key, draft, lead, primary in self._requests(book, settings, start, local):
            reserved = book.once(
                "material/try/" + lead,
                start,
                lambda: book.send("material_request", lead, dict(lead=lead, at=start, draft=key)),
            )
            if not reserved:
                continue
            result = dict(lead=lead, requested=start, review_required=True, approved=False)
            if primary:
                result["purpose"] = "filing_link"
            try:
                # The model-declared publication text never substitutes for the original.
                evidence = acquire(book, lead, clock=clock, download=True)
                result.update(
                    status="pending_review"
                    if primary or evidence["published_at"] or draft["kind"] == "paper"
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
