"""Keep every environment outside the public repository. No scheduler installation."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime
import fcntl
from functools import lru_cache
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .. import market_feed
from ..core import ET, canonical, check, decode, digest, instant
from . import research_sources
from .research_evidence import direction_start
from .book import Book
from .clock import calendar, date_at, et, fortnight
from .engine import Engine
from .inputs import Feed, names
from .metrics import report

REPO = Path(__file__).resolve().parents[3]
ARCHIVE = REPO.parent / "本机上线"
HOME = ARCHIVE / "分析工作台"
DEFAULT_PORT = 8769


def configure_ca():
    """Some macOS Python builds have no default CA file. Keep verification on."""
    import ssl

    if not os.environ.get("SSL_CERT_FILE") and not ssl.get_default_verify_paths().cafile:
        import certifi

        os.environ["SSL_CERT_FILE"] = certifi.where()


def now():
    return datetime.now(ET)


def stamp():
    return now().isoformat()


def private(root):
    root = Path(root).absolute()
    check(REPO not in (root.resolve(), *root.resolve().parents), "REPOSITORY_IS_PUBLIC")
    root.mkdir(mode=0o700, exist_ok=True, parents=True)
    info = root.stat()
    check(
        not root.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o077,
        "OWNER_ONLY_DIRECTORY",
    )
    return root


def child(root, name):
    check(isinstance(name, str) and re.fullmatch("[a-zA-Z0-9][-a-zA-Z0-9._]{0,79}", name), "RUN_NAME")
    path = root / name
    check(not path.is_symlink(), "LINK")
    return path


def save(path, data, *, replace=False):
    temp = path.with_name("." + uuid4().hex)
    with temp.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    if replace:
        temp.replace(path)
    else:
        os.link(temp, path)
        temp.unlink()


@contextmanager
def lock(root, name):
    fd = os.open(root / (name + ".lock"), os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def code_version():
    """Hash the runtime, its transitive project imports and versioned contract inputs.

    An unrelated experiment beside the package must not prevent recovery from a
    clean checkout. No Git metadata or filenames from a user's workspace are required.
    """
    import ast

    src = REPO / "src/trading_system"
    pending = [src / "__init__.py", *(src / "runtime").glob("*.py")]
    paths = {}
    while pending:
        path = pending.pop()
        key = str(path.relative_to(REPO))
        if key in paths:
            continue
        content = path.read_bytes()
        paths[key] = digest(content)
        depth = len(path.parent.relative_to(src).parts) + 1
        for stmt in ast.walk(ast.parse(content)):
            roots = []
            if isinstance(stmt, ast.ImportFrom):
                if stmt.level == depth:
                    roots = [stmt.module] if stmt.module else [alias.name for alias in stmt.names]
                elif stmt.level == 0 and stmt.module == "trading_system":
                    roots = [alias.name for alias in stmt.names]
                elif stmt.level == 0 and (stmt.module or "").startswith("trading_system."):
                    roots = [stmt.module.split(".")[1]]
            elif isinstance(stmt, ast.Import):
                roots = [a.name.split(".")[1] for a in stmt.names if a.name.startswith("trading_system.")]
            for root in roots:
                module = src / (root.split(".")[0] + ".py")
                if module.is_file():
                    pending.append(module)
    for path in [
        REPO / "requirements-runtime.txt",
        *(REPO / "config").rglob("*.json"),
        *(REPO / "contracts").rglob("*.schema.json"),
    ]:
        paths[str(path.relative_to(REPO))] = digest(path.read_bytes())
    return digest(canonical(paths))


def runtime_versions():
    from importlib.metadata import PackageNotFoundError, version
    from platform import python_version

    result = dict(python=python_version(), sqlite=sqlite3.sqlite_version)
    for package in ("numpy", "mpmath", "jsonschema", "rfc3339-validator", "rfc3986-validator"):
        try:
            result[package] = version(package)
        except PackageNotFoundError:
            result[package] = None
    return result


def sources(feed, settings, at, *, market=None, news=None, reader=False, floor=None):
    result = dict(daily=[], news=[], gaps=[])
    if market and market.is_dir():
        result["daily"] = feed.archive(market, settings, as_of=at)
    else:
        result["gaps"].append("NO_DAILY_RECEIPTS")
    if news and news.is_dir():
        # Read the two original lanes. Never infer admission from a merged report.
        for path in sorted([*news.glob("*/articles.jsonl"), *news.glob("盘前双路-*/*/records.jsonl")]):
            if not path.parent.name.startswith(("Skill1-", "Web快广-", "Apple", "Web")):
                continue
            try:
                check(not path.is_symlink() and not path.parent.is_symlink(), "SYMLINK")
                rows = research_sources.read_records(path)
                observations = [r for r in rows if instant(r["available_at"]) <= instant(at)]
                raw_ref = digest(path.read_bytes())
                ref = digest(canonical(observations))
                count = feed.news(observations, ref=ref, received=at) if observations else 0
                result["news"].append(dict(route=path.parent.name, ref=ref, original=raw_ref, rows=count))
            except (ValueError, TypeError, OSError, KeyError, sqlite3.IntegrityError) as error:
                result["gaps"].append(path.parent.name + "/" + type(error).__name__)
    else:
        result["gaps"].append("NO_NEWS_ARCHIVES")
    if news and (news.parent / "上游时间取证-01").is_dir():
        from .research_archive import checked_archives

        try:
            entries = checked_archives(news.parent, at=at)
            ref = digest(canonical(entries))
            inserted = feed.news(entries, ref=ref, received=at) if entries else 0
            result["news"].append(dict(route="origin_archive", ref=ref, rows=inserted))
        except (KeyError, OSError, TypeError, ValueError) as exc:
            result["gaps"].append("ORIGIN_ARCHIVE/" + type(exc).__name__)
    if reader:
        rows = research_sources.reader_records(since=floor, until=at)
        cards = [r for r in rows if r.get("kind") != "gap" and instant(r["available_at"]) <= instant(at)]
        result["gaps"].extend(r["reason"] for r in rows if r.get("kind") == "gap")
        if cards:
            ref = digest(canonical(cards))
            result["news"].append(
                dict(route="reader_leads", ref=ref, rows=feed.news(cards, ref=ref, received=at))
            )
    return result


def inbox(feed, home):
    folder = private(home / "inbox")
    result = []
    from . import search_index

    for path in sorted([*folder.glob("*.jsonl"), *folder.glob("*" + search_index.SUFFIX)]):
        if not path.is_file() or path.is_symlink():
            continue
        key = digest(canonical([path.name, path.stat().st_size, path.stat().st_mtime_ns]))
        if feed.book.has("inbox/" + key):
            continue
        t = stamp()
        try:
            if path.name.endswith(search_index.SUFFIX):
                received = search_index.receive(feed, path, clock=stamp)
                t = stamp()
                item = dict(file=key, received=t, route="Web Search", **received)
            else:
                n = feed.load(path, received=t)
                item = dict(file=key, received=t, rows=n, status="received")
        except (
            KeyError,
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
            sqlite3.IntegrityError,
            OSError,
        ) as exc:
            item = dict(file=key, received=t, rows=0, status="rejected", reason=type(exc).__name__)
        feed.book.once("inbox/" + key, t, lambda: feed.book.send("inbox", key, item))
        result.append(item)
    return result


def intake(
    feed,
    settings,
    at,
    *,
    home,
    archive,
    fetch=False,
    reader=False,
    filings=False,
    local_daily=False,
    scheduled=False,
):
    """Collect only enabled sources. All failures retain an actual observation time."""
    if not settings:
        return
    market = archive / "行情探测" if settings.get("symbol") else None
    if not market:
        check(not (fetch or local_daily or filings), "SELECTION_REQUIRED")
    delivery = sources(feed, settings, at, market=market, news=archive / "本期新闻")
    if not market and "NO_DAILY_RECEIPTS" in delivery["gaps"]:
        delivery["gaps"].remove("NO_DAILY_RECEIPTS")
    if fetch:
        configure_ca()
        path = private(home / "received")
        for s in names(settings):
            item = market_feed.fetch(s, "1d", path)
            if item["status"] != "ok":
                delivery["gaps"].append(s + "/" + item["error"])
    if fetch or local_daily:
        delivery["daily"].extend(feed.archive(private(home / "received"), settings, as_of=stamp()))
    if reader:
        both = research_sources.collect_routes(since=direction_start(at, settings["weeks"]).isoformat())
        for channel, rows in both.items():
            ref = digest(canonical(rows))
            count = feed.news(rows, ref=ref, received=stamp())
            delivery["news"].append(dict(route=channel, rows=count, ref=ref))
            delivery["gaps"].extend(r["reason"] for r in rows if r.get("kind") == "gap")
    if filings:
        from .connections import receive_public

        official = receive_public(feed, home, at, scheduled=scheduled)
        delivery["news"].append(official)
        delivery["gaps"].extend(official["gaps"])
    delivery["inbox"] = inbox(feed, home)
    if feed.book.mode == "local":
        from .briefs import advance

        delivery["research_queue"] = advance(feed.book, stamp())["counts"]
    delivery["gaps"] = sorted(set(delivery["gaps"]))
    delivery.update(
        started=at, finished=stamp(), daily_enabled=fetch or local_daily, reader_enabled=reader
    )
    feed.book.once("intake/" + at, delivery["finished"], lambda: feed.book.send("intake", at, delivery))
    return delivery


def initialization(feed, settings, start, end):
    """Determine a historical prefix by genuine receipt clocks, never bar dates alone."""
    before = instant(et(start, "00:00").isoformat()).isoformat(timespec="microseconds")
    from .warmup import plan

    by = {
        kind: (first, n)
        for kind, first, n in feed.db.execute(
            "SELECT kind,min(ready),count(*) FROM inputs WHERE ready<? GROUP BY kind", (before,)
        )
    }
    observed = [date_at(t) for kind, (t, n) in by.items() if kind in ("daily", "minute", "pre", "news")]
    window = plan(
        settings,
        calendar(start, end),
        first=start,
        received_from=min(observed, default=None),
        minute_from=date_at(by["minute"][0]) if "minute" in by else None,
    )
    return dict(
        window,
        receipts={k: n for k, (_, n) in by.items()},
        missing=[k for k in ("daily", "minute", "pre", "news") if k not in by],
    )


STUDY_NAME = re.compile(r"study-([0-9]{8})-([A-Z][A-Z0-9.-]{0,9})-[a-f0-9]{16}")


def check_study(run, settings, last):
    """Reserved stock names must describe their frozen selection and end date."""
    check(isinstance(run, str), "RUN_NAME")
    match = STUDY_NAME.fullmatch(run)
    if match:
        check(
            isinstance(settings, dict)
            and isinstance(last, str)
            and match[2] == settings.get("symbol")
            and match[1] == last.replace("-", ""),
            "STUDY_IDENTITY",
        )


def replay(
    home,
    run,
    *,
    settings=None,
    archive=None,
    reader=False,
    files=(),
    resume=False,
    start=None,
    end=None,
    as_of=None,
    stop=None,
    on_day=None,
    publish=True,
    price_study=None,
    bar_study=None,
):
    if not resume:
        as_of = as_of or stamp()
        check(instant(as_of) <= now(), "FUTURE_REPLAY")
        first_ready, last_ready = fortnight(as_of)
        if start is None and end is None:
            start, end = first_ready, last_ready
        elif start is None or end is None:
            raise ValueError("FIRST_AND_LAST_REQUIRED")
        check(
            et(start, "00:00").date().isoformat() == start
            and et(end, "00:00").date().isoformat() == end
            and end <= last_ready
            and start <= end,
            "NOT_CLOSED",
        )
        check(settings, "SETTINGS_REQUIRED")
        check_study(run, settings, end)
        if bar_study is not None:
            check(not publish and not reader and not files and price_study is None, "BAR_MODE")
        if price_study is not None:
            check(
                not publish
                and not reader
                and not files
                and price_study["daily_only"] is True
                and price_study["trading_approved"] is False
                and instant(price_study["available_at"])
                <= instant(as_of)
                < instant(price_study["valid_until"]),
                "PRICE_STUDY_SCOPE",
            )
    directory = child(private(home / "replays"), run)
    if not resume:
        directory.mkdir(mode=0o700)
    check(directory.is_dir() and not directory.is_symlink(), "RUN_NOT_FOUND")
    from .archived_replay import marked

    check(not marked(directory), "ARCHIVE_READ_ONLY")
    with lock(private(directory), "run"):
        book = Book(directory, "replay")
        try:
            if resume:
                book.verify()
                manifest = book.read("plan", "plan")
                check(
                    manifest and (directory / "plan.json").read_bytes() == canonical(manifest),
                    "PLAN_CHANGED",
                )
                check_study(run, manifest["settings"], manifest["last"])
                check(manifest["code"] == code_version(), "CODE_CHANGED_NEW_RUN_REQUIRED")
                check(
                    manifest.get("environment") == runtime_versions(),
                    "ENVIRONMENT_CHANGED_NEW_RUN_REQUIRED",
                )
                feed = Feed(book)
                check(feed.fingerprint() == manifest["inputs"], "REPLAY_CHANGED")
                start, end, as_of = (manifest[k] for k in ("first", "last", "as_of"))
            else:
                anchor = et(start, "00:00").isoformat()
                book.select(anchor, **settings)
                feed = Feed(book)
                if bar_study is not None:
                    from .bar_replay import ingest

                    bundle = ingest(feed, home, settings, bar_study, as_of=as_of, last=end)
                    inputs = dict(daily=[], news=[], gaps=["RECEIPT_TIME_UNAVAILABLE"], bar_study=bundle)
                else:
                    inputs = sources(
                        feed,
                        settings,
                        as_of,
                        market=archive / "行情探测" if archive else None,
                        news=archive / "本期新闻" if archive else None,
                        reader=reader,
                        floor=direction_start(anchor, settings["weeks"]).isoformat(),
                    )
                    if (home / "received").is_dir():
                        inputs["daily"].extend(feed.archive(home / "received", settings, as_of=as_of))
                    if (home / "local" / "journal.sqlite3").is_file():
                        local = Book(home / "local", "local", readonly=True)
                        try:
                            inputs["observations"] = feed.copy_observed(
                                local, settings, as_of, daily_only=price_study is not None
                            )
                        finally:
                            local.close()
                    for f in files:
                        feed.load(f, received=as_of)
                warm = initialization(feed, settings, start, end)
                if bar_study is not None:
                    warm["bar_study"] = inputs["bar_study"]
                if price_study is not None:
                    warm["price_study"] = price_study
                if warm["first"]:
                    book.select(et(warm["first"], "00:00").isoformat(), **settings)
                manifest = dict(
                    first=start,
                    last=end,
                    as_of=as_of,
                    sources=inputs,
                    settings=settings,
                    initialization=warm,
                    environment=runtime_versions(),
                    inputs=feed.fingerprint(),
                    code=code_version(),
                    production=False,
                    orders=False,
                    scope="isolated",
                    shadow_credit=0,
                )
                book.once("plan", anchor, lambda: book.send("plan", "plan", manifest))
                save(directory / "plan.json", canonical(manifest))
            warm = manifest["initialization"]
            engine = Engine(book, start, end, initialization=warm)
            through = min(et(end, "23:59:59"), instant(as_of))
            engine.run(through=through.isoformat(), stop=stop, on_day=on_day)
            if stop and stop():
                return dict(run=run, stopped=True)
            if through >= et(end, "23:59:45"):
                engine.finish(as_of)
            result = report(book, start, end, as_of)
            from .daily import review

            result["part1_review"] = review(report=result)
            sealed = book.read("result", "final")
            verified = book.verify()
            result.update(
                run=run,
                verified=sealed["before"] if sealed else verified,
                plan=digest(canonical(manifest)),
                initialization=warm,
                code=manifest["code"],
            )
            raw = canonical(result)
            receipt = dict(run=run, before=result["verified"], plan=result["plan"], report=digest(raw))
            if sealed:
                check(sealed == receipt, "RESULT_CHANGED")
            else:
                book.once("seal/result", as_of, lambda: book.send("result", "final", receipt))
            path = directory / "report.json"
            if path.exists():
                check(path.read_bytes() == raw, "RESULT_CHANGED")
            else:
                save(path, raw)
            if publish and not (warm.get("price_study") or warm.get("bar_study")):
                save(home / "latest.json", canonical(dict(run=run, sha=digest(raw))), replace=True)
            return result
        finally:
            book.close()


@lru_cache(maxsize=12)
def _report_witness(folder, fingerprint):
    # Only cache a fully verified closed journal. Changes to either DB or WAL
    # invalidate this witness, even for a read by explicit run name.
    book = Book(folder, "replay", readonly=True)
    try:
        book.conn.execute("BEGIN")
        book.verify()
        sealed = book.read("result", "final")
        original = book.read("plan", "plan")
        check(sealed and sealed["plan"] == digest(canonical(original)), "REPORT_NOT_SEALED")
        check_study(folder.name, original["settings"], original["last"])
        return sealed
    finally:
        book.close()


def read_report(home, run=None, *, defer_archive=False):
    from . import archived_replay

    expected = None
    default = not run
    if default:
        index = home / "latest.json"
        check(not index.is_symlink(), "LINK")
        if not index.exists():
            return None
        current = decode(index.read_bytes())
        expected = current.get("sha")
        check(isinstance(expected, str) and re.fullmatch(r"[a-f0-9]{64}", expected), "REPORT_CHANGED")
        run = current["run"]
    folder = child(home / "replays", run)

    def identity(name):
        file = folder / name
        check(not file.is_symlink(), "LINK")
        if file.exists():
            meta = file.stat()
            return meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns

    db = identity("journal.sqlite3")
    if archived_replay.marked(folder):
        ref = archived_replay.reference(folder)
        check(not default or expected == ref[0], "REPORT_CHANGED")
        if default and defer_archive:
            raise ValueError("ARCHIVE_DEFERRED")
        witness = _report_witness(folder, (ref, archived_replay.token(folder, ref)))
        check(ref == archived_replay.reference(folder), "ARCHIVE_CHANGED")
    else:
        check(db, "MISSING_JOURNAL")
        witness = _report_witness(folder, (db, identity("journal.sqlite3-wal")))
    check(identity("report.json") and identity("plan.json"), "REPORT_MISSING")
    raw = (folder / "report.json").read_bytes()
    check(
        witness["run"] == run
        and digest(raw) == witness["report"]
        and (not default or witness["report"] == expected)
        and digest((folder / "plan.json").read_bytes()) == witness["plan"],
        "REPORT_CHANGED",
    )
    report = decode(raw)
    check(report["run"] == run, "REPORT_CHANGED")
    if default:
        check(not (report.get("initialization") or {}).get("bar_study"), "BAR_MODE")
    return report


def report_view(home, saved, *, opened=None):
    """Read a sealed report, correcting only scores based on a different prior close."""
    from . import daily_coverage
    from .daily import review

    if not saved:
        return saved
    if opened is None:
        folder = child(home / "replays", saved["run"])
        with closing(Book(folder, "replay", readonly=True)) as book:
            book.conn.execute("BEGIN")
            return report_view(home, saved, opened=book)

    seal = opened.read("result", "final")
    check(
        seal and seal["run"] == saved["run"] and seal["report"] == digest(canonical(saved)),
        "REPORT_CHANGED",
    )
    scored = {
        d["day"]
        for d in saved["days"]
        if d.get("actual_on") is not None or d.get("actual_close") is not None
    }
    if not scored:
        return saved
    first, last, at = saved["first"], saved["last"], saved["as_of"]
    _, labels, _ = daily_coverage.history(opened, first, last, at)
    excluded = sorted(
        day for day in scored if labels.get(day, {}).get("close_gap") == "CLOSE_ANCHOR_MISMATCH"
    )
    if not excluded:
        return saved

    # Recount recorded forecasts only. Keep the original run, inputs, execution
    # and minute results. Neither the old report nor its journal is replaced.
    recount = report(opened, first, last, at)
    days = [
        dict(d, actual_on=None, actual_close=None, gaps=[*d["gaps"], "CLOSE_ANCHOR_MISMATCH"])
        if d["day"] in excluded
        else d
        for d in saved["days"]
    ]
    view = dict(
        saved,
        days=days,
        anchor_exclusions=excluded,
        original_report=seal["report"],
        close=recount["close"],
        overnight=recount["overnight"],
        intraday=dict(saved["intraday"], T16=recount["intraday"]["T16"]),
        part1_coverage=recount["part1_coverage"],
    )
    if "accuracy" in saved:
        view["accuracy"] = dict(
            saved["accuracy"], **{k: recount["accuracy"][k] for k in ("daily", "close", "up")}
        )
    if "part1_review" in saved:
        view["part1_review"] = review(report=view)
    return view


def snapshot(book, location):
    """Consistent SQLite backup into a new private directory, followed by verification."""
    location = private(location)
    path = location / "journal.sqlite3"
    check(not path.exists() and not path.is_symlink(), "NO_OVERWRITE")
    book.verify()
    with sqlite3.connect(path) as copy:
        book.conn.backup(copy)
    copy.close()
    restored = Book(location, book.mode)
    try:
        Feed(restored)
        counts = restored.verify()
    finally:
        restored.close()
    receipt = dict(
        taken=stamp(),
        entries=counts,
        digest=digest(path.read_bytes()),
        mode=book.mode,
        independent_media_verified=False,
    )
    save(location / "receipt.json", canonical(receipt))
    return receipt
