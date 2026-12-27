"""Explicit, one-document foreground News adapter. Never called by scheduled reads.

The native program checks the document twice and sends metadata plus digests
only. It has no navigation, input, clipboard, credential, model or network API.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
from tempfile import TemporaryDirectory, gettempdir
import time

from ..core import canonical, check, decode, digest, instant
from ..news_routes import APPLE, WEB, _MAGAZINES
from ..shadow_exchange import private_dir
from .research_sources import _now, gap, search_records

_SOURCE = Path(__file__).resolve().parents[3] / "desktop" / "NewsCapture.swift"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SHA = re.compile("[0-9a-f]{64}")
_LINK = re.compile(r"https://(?:apple\.news|news\.apple\.com)/A[A-Za-z0-9_-]{5,127}")
_DATE_LABEL = re.compile(
    r"(?:Published(?: on)?|首次发布|刊发时间)[ :：]+(?:\d{4}-\d\d-\d\d|"
    r"[A-Za-z]{3,9} \d{1,2}, \d{4})[0-9AMPTEDZ .,+:\-]*",
    re.IGNORECASE,
)
_PUBLISHED = re.compile(
    r"^(?:Published(?: on)?|首次发布|刊发时间)[ :：]+"
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d))$"
)
_FIELDS = {
    "title",
    "publisher",
    "url",
    "publishedLabel",
    "versionHash",
    "fragmentHash",
    "paragraphs",
    "characters",
    "articleRole",
}
_RECOVERY = {
    "AX_BUSY": "已有前台核验在运行。等待完成，再单独启动下一次核验。",
    "AX_DISABLED": "仅在用户明确启用后检查一次当前文档。",
    "AX_OPTIONS": "核对七刊名称、标题、原始链接和延时范围。",
    "AX_BUILD": "检查本机 Swift 编译工具和桌面辅助程序源码。",
    "AX_PERMISSION": "确认启动命令所在的进程已获辅助功能读取权限。",
    "AX_LOCKED": "由用户本人解锁并确认当前登录会话，再发起新检查。",
    "AX_FOCUS": "由用户将系统 Apple News 保持在前台，再发起新检查。",
    "AX_WINDOW": "保持同一普通阅读窗口为主窗口，移除遮挡后重试。",
    "AX_TAB": "只保留一个可明确识别的已选阅读标签页。",
    "AX_OVERLAY": "由用户处理弹窗或退出输入框，再检查原文。",
    "AX_RESTRICTED": "仅可读取已有权限的正文，不尝试开通订阅或通过付费墙。",
    "AX_ARTICLE": "打开七刊原文，确认刊名、标题和文章容器同时可见。",
    "AX_ORIGINAL": "核实原文路径和文档身份，不能用个人提供的地址代替实见地址。",
    "AX_CHANGED": "页面、文章版本或焦点变化，等待页面稳定后重新核验。",
    "AX_LIMIT": "读取超时或页面过大，请保留单篇原文并重新检查。",
    "AX_STRUCTURE": "核实页面结构及原始回执，禁止放宽条件重试。",
    "AX_CLOCK": "核对本机时间、首发时间和本次实见时钟。",
    "AX_EXPECTED": "实际刊名、标题或链接与指定目标不一致，请核实原件。",
}


def _publisher(label):
    check(type(label) is str, "AX_OPTIONS")
    name = label.strip().replace("’", "'")
    check(name in _MAGAZINES, "AX_OPTIONS")
    return name


def _module_cache():
    """Compiler modules only. Helpers, receipts and AX text never live here."""
    cache = Path(gettempdir()).resolve() / f"trade-news-modules-{os.getuid()}"
    cache.mkdir(mode=0o700, exist_ok=True)
    return private_dir(cache)


@contextmanager
def _foreground_lock():
    """Share one foreground seat with the batch driver, including the switch delay."""
    file = Path(gettempdir()).resolve() / f"trade-news-front-{os.getuid()}.lock"
    fd = os.open(file, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        check(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "AX_BUSY",
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("AX_BUSY") from None
        yield
    finally:
        os.close(fd)


def _native(nonce, delay):
    """Build a fixed local source, never accept a user-supplied executable or shell."""
    check(not _SOURCE.is_symlink() and _SOURCE.is_file(), "AX_BUILD")
    raw = _SOURCE.read_bytes()
    check(0 < len(raw) <= 256_000, "AX_BUILD")
    with _foreground_lock(), TemporaryDirectory(prefix="news-inspect-") as path:
        root = Path(path).resolve()
        src, binary = root / "NewsCapture.swift", root / "NewsCapture"
        src.write_bytes(raw)
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(Path.home()), "TMPDIR": str(root)}
        kwargs = dict(cwd=root, env=env, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        try:
            build = subprocess.run(
                [
                    "/usr/bin/swiftc",
                    "-module-cache-path",
                    str(_module_cache()),
                    str(src),
                    "-o",
                    str(binary),
                ],
                timeout=150,
                stdout=subprocess.DEVNULL,
                **kwargs,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("AX_BUILD") from None
        check(build.returncode == 0 and binary.is_file() and not binary.is_symlink(), "AX_BUILD")
        helper = digest(binary.read_bytes())
        if delay:
            time.sleep(delay)
        start, tick = _now(), time.monotonic()
        run = subprocess.run(
            [str(binary), "--front-document-only", nonce], timeout=22, stdout=subprocess.PIPE, **kwargs
        )
        finish = _now()
        check(
            abs((instant(finish) - instant(start)).total_seconds() - (time.monotonic() - tick)) < 1,
            "AX_CLOCK",
        )
        check(run.returncode == 0 and 0 < len(run.stdout) <= 8192, "AX_STRUCTURE")
        return decode(run.stdout), start, finish, digest(raw), helper


def _project(reply, nonce, start, finish, source, helper, *, publisher, title, url):
    check(reply["nonce"] == nonce and _SHA.fullmatch(source) and _SHA.fullmatch(helper), "AX_STRUCTURE")
    if "error" in reply:
        reason = reply["error"]
        raise ValueError(reason if type(reason) is str and reason in _RECOVERY else "AX_STRUCTURE")
    check(
        reply.keys()
        == {
            "app",
            "bundlePath",
            "pid",
            "windowRef",
            "documentRef",
            "tabRef",
            "firstAt",
            "secondAt",
            "first",
            "second",
            "nonce",
        },
        "AX_STRUCTURE",
    )
    check(
        reply["app"] == "com.apple.news"
        and reply["bundlePath"] == "/System/Applications/News.app"
        and type(reply["pid"]) is int
        and reply["pid"] > 0,
        "AX_FOCUS",
    )
    check(
        all(re.fullmatch("[0-9]{1,20}", reply[k]) for k in ("windowRef", "documentRef"))
        and re.fullmatch("untabbed|[0-9]{1,20}", reply["tabRef"]),
        "AX_WINDOW",
    )
    check(type(reply["firstAt"]) is int and type(reply["secondAt"]) is int, "AX_CLOCK")
    first = _EPOCH + timedelta(microseconds=reply["firstAt"])
    second = _EPOCH + timedelta(microseconds=reply["secondAt"])
    check(
        instant(start) <= first < second <= instant(finish) <= instant(start) + timedelta(seconds=22),
        "AX_CLOCK",
    )
    p = reply["first"]
    check(p.keys() == _FIELDS and canonical(p) == canonical(reply["second"]), "AX_CHANGED")
    check(
        all(type(p[k]) is str for k in _FIELDS - {"characters", "paragraphs"})
        and p["publisher"] in _MAGAZINES
        and p["articleRole"] in ("article", "document")
        and p["title"].strip()
        and len(p["title"].encode()) <= 768
        and all(c.isprintable() for c in p["title"])
        and _SHA.fullmatch(p["versionHash"]),
        "AX_ARTICLE",
    )
    check(_LINK.fullmatch(p["url"]) or (not p["url"] and p["articleRole"] == "article"), "AX_ORIGINAL")
    check(
        (not publisher or p["publisher"] == publisher)
        and (not title or p["title"] == title)
        and (not url or p["url"] == url),
        "AX_EXPECTED",
    )
    count, chars, fragment = p["paragraphs"], p["characters"], p["fragmentHash"]
    check(
        type(count) is int
        and type(chars) is int
        and 0 <= count <= 30_000
        and 60 * count <= chars <= 2_000_000
        and ((_SHA.fullmatch(fragment) and count > 0) or (not fragment and count == chars == 0)),
        "AX_STRUCTURE",
    )
    # A visible block is never proof that the publisher's final paragraph was reached.
    body = count >= 3 and chars >= 360
    label = p["publishedLabel"]
    check(not label or len(label) <= 96 and _DATE_LABEL.fullmatch(label), "AX_STRUCTURE")
    match = _PUBLISHED.fullmatch(label)
    published = match.group(1) if match else None
    if published:
        check(instant(published) <= first, "AX_CLOCK")
    gaps = ["article_end_unverified", "independent_review"]
    if not body:
        gaps.append("body_unverified")
    if not published:
        gaps.append("publication_clock")
    if not p["url"]:
        gaps.append("source_url")
    surface = digest(
        canonical(
            [nonce, reply["app"], reply["pid"], reply["windowRef"], reply["tabRef"], reply["documentRef"]]
        )
    )
    # ID denotes a single receipt, not an inferred revision number. Comparisons use
    # the stable original URL and the independently recorded content fingerprint.
    key = digest(canonical([p["publisher"], p["url"]])) if p["url"] else None
    return dict(
        article_id="ax-" + digest(canonical([surface, p["versionHash"]])),
        revision=1,
        channel=APPLE,
        publisher=p["publisher"],
        title=p["title"],
        locator=p["url"] or "local-ax:" + surface,
        source_url=p["url"] or None,
        dedup_key=key,
        method="apple_news_front_document",
        credibility="media",
        first_seen_at=first.isoformat(),
        started_at=start,
        body_seen_at=second.isoformat() if body else None,
        confirmed_at=second.isoformat(),
        first_knowable_at=second.isoformat(),
        available_at=finish,
        published_at=published,
        published_text=label or None,
        time_precision="exact" if published else "unknown",
        coverage="partial",
        evidence_level="body" if body else "lead" if count else "headline",
        admission="pending" if body else "lead",
        observation_only=True,
        missing_fields=gaps,
        domains=[],
        symbols=[],
        claim_type="unverified",
        seen_paragraphs=count,
        seen_characters=chars,
        observed_fragment_sha256=fragment or None,
        version_ref=p["versionHash"],
        surface_ref=surface,
        application=reply["app"],
        document_role=p["articleRole"],
        reader_source_sha256=source,
        helper_sha256=helper,
        receipt_sha256=digest(canonical(reply)),
        approved_for_prediction=False,
        event_eligible=False,
        full_text_stored=False,
    )


def collect(*, enabled=False, publisher=None, expected_title=None, expected_url=None, delay_seconds=0):
    """Exactly one explicit capture. No application activation or retry on any failure."""
    started = _now()
    name = "Apple News"
    try:
        check(enabled is True, "AX_DISABLED")
        if publisher is not None:
            name = _publisher(publisher)
        check(
            type(delay_seconds) is int
            and 0 <= delay_seconds <= 30
            and (
                expected_title is None
                or type(expected_title) is str
                and expected_title.strip()
                and len(expected_title.encode()) <= 768
            )
            and (expected_url is None or type(expected_url) is str and _LINK.fullmatch(expected_url)),
            "AX_OPTIONS",
        )
        nonce = secrets.token_hex(16)
        reply, opened, finish, source, helper = _native(nonce, delay_seconds)
        check(instant(started) <= instant(opened), "AX_CLOCK")
        record = _project(
            reply,
            nonce,
            opened,
            finish,
            source,
            helper,
            publisher=name if publisher is not None else None,
            title=expected_title,
            url=expected_url,
        )
        return [dict(record, requested_at=started)]
    except subprocess.TimeoutExpired:
        reason = "AX_LIMIT"
    except (ValueError, KeyError, AttributeError, OSError, TypeError, OverflowError) as exc:
        reason = str(exc) if type(exc) is ValueError and str(exc) in _RECOVERY else "AX_STRUCTURE"
    return [dict(gap(APPLE, name, reason, started_at=started), recovery=_RECOVERY[reason])]


def collect_routes(*, search=None, **options):
    """Run the isolated subscription callback in parallel without passing it News data."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        apple = pool.submit(collect, **options)
        web = pool.submit(search_records, search)
        return {APPLE: apple.result(), WEB: web.result()}
