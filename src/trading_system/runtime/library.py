"""Local-only chapter index and citation checks. No book excerpts leave memory."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipFile

from ..core import canonical, check, digest, instant

# Hypotheses, not publisher thresholds. The study rules live in learn.TEMPLATES.
PASSAGES = (
    ("c2_spinning_top", 63, 68, ("纺锤线", "实体", "成交量"), "形态与成交量应结合位置考察。两分钟实体与影线界线为研究假设，需控制时段和成本。"),
    ("c2_doji_loose", 69, 78, ("十字星", "开盘", "收盘"), "检验较宽的近似十字星边界。日线观察不能直接证明两分钟上有效。"),
    ("c2_doji_strict", 69, 78, ("十字星", "开盘", "收盘"), "检验较窄的近似十字星边界。须单独处理最小价格刻度和零振幅。"),
    (
        "c2_doji_body_ratio_x_vwap_distance",
        69,
        78,
        ("十字星", "实体"),
        "将位置依赖写成十字星与日内 VWAP 距离的交互。此组合是研究假设，并非书中公式。",
    ),
)


class _Pages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.current = None
        self.pages = {}

    def handle_starttag(self, tag, attrs):
        anchor = dict(attrs).get("id", "")
        if tag == "a" and re.fullmatch(r"p[1-9][0-9]{0,3}", anchor or ""):
            self.current = int(anchor[1:])
            self.pages.setdefault(self.current, [])

    def handle_data(self, data):
        if self.current:
            self.pages[self.current].append(data)


def _read(z, name):
    info = z.getinfo(name)
    check(0 < info.file_size < 4_000_000, "CHAPTER_SIZE")
    data = z.read(name)
    check(b"<!ENTITY" not in data.upper(), "LIBRARY_ENTITY")
    return data


def inspect(path):
    path = Path(path)
    check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 100_000_000, "BOOK_PATH")
    with ZipFile(path) as z:
        meta = ElementTree.fromstring(_read(z, "content.opf")).find("{*}metadata")
        title = meta.findtext("{*}title")
        author = meta.findtext("{*}creator")
        year = int(meta.findtext("{*}date")[:4])
        check(title.startswith("日本蜡烛图技术新解") and "尼森" in author and year == 2018, "LIBRARY_EDITION")
        toc = ElementTree.fromstring(_read(z, "toc.ncx")).findall(".//{*}navPoint")
        sections = [(x.find("{*}navLabel/{*}text").text, x.find("{*}content").get("src")) for x in toc]
        chapters = [
            (name, int(link.rsplit("#p", 1)[1])) for name, link in sections if re.match(r"第[1-8]章", name)
        ]
        check(len(chapters) == 8 and chapters[1][1] == 18, "CHAPTERS")
        parser = _Pages()
        files = sorted({link.split("#")[0] for _, link in sections})
        for name in files:
            check(re.fullmatch(r"index_split_[0-9]{3}\.html", name), "LIBRARY_FORMAT")
            parser.feed(_read(z, name).decode("utf-8"))
        parser.close()
    plain = {n: re.sub(r"\s", "", "".join(text)) for n, text in parser.pages.items()}

    def segment(first, last):
        return "".join(plain.get(i, "") for i in range(first, last + 1))

    index = []
    for i, (name, first) in enumerate(chapters):
        last = chapters[i + 1][1] - 1 if i + 1 < len(chapters) else 361
        text = segment(first, last)
        check(text, "MISSING_CHAPTER")
        index.append(
            dict(
                chapter=i + 1,
                first_anchor=first,
                last_anchor=last,
                digest=digest(text.encode()),
                characters=len(text),
            )
        )
    book = digest(path.read_bytes())
    topics = []
    for key, lo, hi, keywords, rule in PASSAGES:
        text = segment(lo, hi)
        check(all(k in text for k in keywords), "EVIDENCE_MISSING")
        chapter = "第2章 · EPUB p" + str(lo) + "–p" + str(hi)
        topics.append(
            dict(
                work=title + " · " + author,
                year=year,
                chapter_or_page=chapter,
                verified_ref=digest(text.encode()),
                evidence_key=digest(canonical([book, chapter])),
                applicability=rule,
                qualitative=True,
                applicability_checked=True,
                factor=key,
            )
        )
    return dict(book=book, year=year, index=index, topics=topics)


def register(book, path, clock):
    from .inputs import Feed

    check(book.mode == "local", "LIBRARY_LOCAL_ONLY")
    source = inspect(path)
    key = source["book"]
    old = book.read("library", key)
    if old:
        return old
    at = clock()
    check(instant(at).year >= source["year"], "BOOK_DATE")
    feed = Feed(book)
    receipt = dict(
        book=key,
        at=at,
        index=source["index"],
        candidates=len(source["topics"]),
        method="local_epub_anchor_check",
        images_analyzed=False,
        production=False,
    )

    def work():
        for evidence in source["topics"]:
            row = dict(evidence, first_known_at=at, verified_at=at)
            feed.put(dict(kind="learning", record=row, available_at=at), received=at)
        book.send("library", key, receipt)

    book.once("library/" + key, at, work)
    return receipt
