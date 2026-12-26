"""Private, single-use, explicitly approved foreground batches of Reader cards.

Preparing a plan never opens a News document. A card, a user-supplied location
and a later AX observation have separate identities and clocks.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import timedelta
import os
from pathlib import Path
import secrets
import select
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time

from ..core import canonical, check, decode, digest, instant
from ..news_routes import APPLE, _MAGAZINES
from ..shadow_exchange import private_dir, private_read, store_new
from . import apple_intake as ax
from .research_sources import _now, _reader_card, gap

_BATCH_SOURCE = ax._SOURCE.with_name("NewsBatch.swift")
_METHOD = "authorized_apple_news_desktop"
_FORMAT = "news-foreground-plan-1"
_MAX_AGE = timedelta(days=1)
_EXTRA = {"publisher", "title", "url", "first_seen_at"}
_RECOVERY = {
    "AX_PLAN_USED": "本计划已使用。保留已完成的回执，另行为缺项制单。",
    "AX_PLAN_EXPIRED": "本次授权时窗不足或已过期，请重新制单。",
    "AX_APPROVAL": "仅接受用户确认的计划摘要和逐件编号，不允许通配或重复授权。",
    "AX_AUTOMATION": "没有向当前 News 进程发送原始链接的既有权限，可改用人工展示的批次。",
    "AX_OPEN_FAILED": "当前 News 进程未接受原始链接。停止本批，由用户手动展示后重新授权。",
    "AX_BATCH_DISABLED": "仅由用户显式选择计划并逐件批准后启动。",
    "AX_BATCH_INTERRUPTED": "用户已中断本次核验。保留已完成的回执，不自动重启。",
    "AX_SESSION_CHANGED": "本次进程或窗口身份变化。重新核对计划与原件。",
    "AX_BATCH_LIMIT": "批次超时。只对未完成的原件重新制单。",
    "AX_BATCH_STOPPED": "前台已停。复核首项失败原因，再按余项生成新计划。",
    "AX_PLAN_CHANGED": "计划或一次性许可已变。对照原件重新制单并逐件批准。",
    "AX_VERSION": "实见内容与批准时的版本不同。保留旧版并另行核对新稿。",
    "AX_READER_UNAVAILABLE": "只读检查本机已保存的读报库或提供独立私有题卡。",
    "AX_NO_CARD": "当前刊物在指定观察窗内缺少可核题卡。",
    "AX_CARD_INVALID": "核对题卡的刊名、标题、实见时间和原始文章链接。",
    "AX_CARD_CONFLICT": "同一原稿存在不一致的标题、出版方、链接或版次，须先复核。",
    "AX_NOT_APPROVED": "该刊未选中任何批准项，本次不检查。",
    **ax._RECOVERY,
}


def _ref(value):
    return digest(canonical(value))


def _file(path):
    return Path(os.path.abspath(path))


def _reader(path):
    file = (
        _file(path)
        if path is not None
        else (Path.home() / "Library" / "Application Support" / "AppleNewsAIReaderData" / "Reader.sqlite")
    )
    check(file.is_file() and not file.is_symlink(), "AX_READER_UNAVAILABLE")
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        for (raw,) in db.execute("SELECT ZPAYLOAD FROM ZARTICLE WHERE ZISTEST=0"):
            try:
                data = decode(raw)
                if data.get("importMethod") != _METHOD:
                    continue
                card = _reader_card(data)
                if card:
                    yield dict(
                        publisher=card["publisher"],
                        title=card["title"],
                        first_seen_at=card["first_seen_at"],
                        url=data.get("appleNewsURL"),
                        reader_ref=card["article_id"],
                    )
            except (ValueError, KeyError, TypeError, AttributeError):
                yield {}


def _valid_target(row):
    check(
        row["publisher"] in _MAGAZINES
        and type(row["title"]) is str
        and 0 < len(row["title"].encode()) <= 768
        and row["title"].strip() == row["title"]
        and all(c.isprintable() for c in row["title"])
        and ax._LINK.fullmatch(row["url"])
        and (row.get("version_ref") is None or ax._SHA.fullmatch(row["version_ref"])),
        "AX_CARD_INVALID",
    )


def _candidates(reader_path, extra, left, right, failures):
    pool = defaultdict(list)

    def add(card, origin):
        publisher = APPLE
        try:
            if not left <= instant(card["first_seen_at"]) <= right:
                return
            publisher = ax._publisher(card["publisher"])
            allowed = _EXTRA | ({"reader_ref"} if origin == "reader" else {"version_ref"})
            check(_EXTRA <= card.keys() <= allowed, "AX_CARD_INVALID")
            item = dict(card, publisher=publisher)
            _valid_target(item)
            item.update(origin=origin, card_ref=_ref([origin, card]))
            pool[item["url"].rsplit("/", 1)[1]].append(item)
        except (ValueError, TypeError, KeyError, AttributeError):
            failures[publisher, "AX_CARD_INVALID"] += 1

    try:
        for row in _reader(reader_path):
            add(row, "reader")
    except (ValueError, OSError, sqlite3.Error):
        failures[APPLE, "AX_READER_UNAVAILABLE"] += 1
    if extra is not None:
        for line in private_read(_file(extra)).splitlines():
            if line.strip():
                try:
                    add(decode(line), "user_apple_locator")
                except ValueError:
                    failures[APPLE, "AX_CARD_INVALID"] += 1
    choices = defaultdict(list)
    for group in pool.values():
        versions = {r["version_ref"] for r in group if r.get("version_ref")}
        identity = {(r["publisher"], r["title"], r["url"]) for r in group}
        if len(identity) != 1 or len(versions) > 1:
            for name in {r["publisher"] for r in group}:
                failures[name, "AX_CARD_CONFLICT"] += 1
            continue
        ordered = sorted(group, key=lambda r: (instant(r["first_seen_at"]), r["card_ref"]))
        last = ordered[-1]
        choices[last["publisher"]].append(
            dict(
                publisher=last["publisher"],
                title=last["title"],
                url=last["url"],
                first_seen_at=ordered[0]["first_seen_at"],
                last_seen_at=last["first_seen_at"],
                version_ref=next(iter(versions), None),
                sources=[
                    {k: r[k] for k in ("origin", "card_ref", "first_seen_at", "reader_ref") if k in r}
                    for r in ordered
                ],
            )
        )
    for name in _MAGAZINES:
        choices[name].sort(key=lambda r: (instant(r["last_seen_at"]), r["url"]), reverse=True)
        if not choices[name]:
            failures[name, "AX_NO_CARD"] += 1
    return choices


def prepare(path, *, since, until=None, per_publisher=1, reader_path=None, extra=None):
    """Store private review material exclusively. Return only non-content selectors."""
    path = _file(path)
    private_dir(path.parent)
    check(not path.exists() and not path.is_symlink(), "AX_PLAN_EXISTS")
    now = _now()
    left, right = instant(since), instant(until or now)
    check(
        left <= right <= instant(now) and type(per_publisher) is int and 1 <= per_publisher <= 10,
        "AX_PLAN_SCOPE",
    )
    failures = Counter()
    choices = _candidates(reader_path, extra, left, right, failures)
    nonce = secrets.token_hex(16)
    targets = [
        choices[name][i] for i in range(per_publisher) for name in _MAGAZINES if i < len(choices[name])
    ]
    items = [dict(item, item_id=_ref([nonce, i, item])[:24]) for i, item in enumerate(targets)]
    gaps = [
        dict(publisher=name, reason=code, count=count) for (name, code), count in sorted(failures.items())
    ]
    created = _now()
    check(instant(created) >= instant(now), "AX_CLOCK")
    scope = dict(
        format=_FORMAT,
        destination=_ref(str(path)),
        nonce=nonce,
        since=since,
        until=until or now,
        created_at=created,
        valid_until=(instant(created) + _MAX_AGE).isoformat(),
        per_publisher=per_publisher,
        items=items,
        gaps=gaps,
    )
    plan_id = _ref(scope)
    store_new(path, canonical(dict(scope, plan_id=plan_id)))
    return dict(
        plan_id=plan_id,
        count=len(items),
        created_at=created,
        valid_until=scope["valid_until"],
        by_publisher={k: min(per_publisher, len(choices[k])) for k in _MAGAZINES},
        gaps=gaps,
        items=[{k: r[k] for k in ("item_id", "publisher", "last_seen_at")} for r in items],
    )


def _read_plan(path, plan_id, approved, now):
    raw = private_read(path)
    data = decode(raw)
    check(
        raw == canonical(data)
        and data.pop("plan_id") == plan_id == _ref(data)
        and data["format"] == _FORMAT
        and data["destination"] == _ref(str(path)),
        "AX_PLAN_CHANGED",
    )
    created = instant(data["created_at"])
    check(
        instant(data["since"])
        <= instant(data["until"])
        <= created
        <= instant(now)
        < instant(data["valid_until"])
        == created + _MAX_AGE,
        "AX_PLAN_EXPIRED",
    )
    check(
        type(approved) in (list, tuple)
        and approved
        and all(type(k) is str for k in approved)
        and len(approved) == len(set(approved)),
        "AX_APPROVAL",
    )
    check(
        type(data["per_publisher"]) is int
        and 1 <= data["per_publisher"] <= 10
        and type(data["items"]) is list
        and len(data["items"]) <= 70
        and type(data["gaps"]) is list
        and all(
            g.keys() == {"reason", "publisher", "count"}
            and g["publisher"] in (*_MAGAZINES, APPLE)
            and g["reason"]
            in ("AX_NO_CARD", "AX_READER_UNAVAILABLE", "AX_CARD_INVALID", "AX_CARD_CONFLICT")
            and type(g["count"]) is int
            and g["count"] > 0
            for g in data["gaps"]
        ),
        "AX_PLAN_CHANGED",
    )
    selected, seen = [], set()
    for i, item in enumerate(data["items"]):
        target = dict(item)
        key = target.pop("item_id")
        _valid_target(target)
        check(
            target.keys() == _EXTRA | {"last_seen_at", "version_ref", "sources"}
            and target["sources"]
            and all(
                source["origin"] in ("reader", "user_apple_locator")
                and source.keys()
                == (
                    {"card_ref", "origin", "first_seen_at"}
                    | ({"reader_ref"} if source["origin"] == "reader" else set())
                )
                and ax._SHA.fullmatch(source["card_ref"])
                and (
                    source["origin"] != "reader"
                    or source["reader_ref"].startswith("reader-")
                    and ax._SHA.fullmatch(source["reader_ref"][7:])
                )
                and instant(target["first_seen_at"])
                <= instant(source["first_seen_at"])
                <= instant(target["last_seen_at"])
                for source in target["sources"]
            ),
            "AX_PLAN_CHANGED",
        )
        doc = target["url"].rsplit("/", 1)[1]
        check(
            key == _ref([data["nonce"], i, target])[:24]
            and doc not in seen
            and instant(data["since"])
            <= instant(target["first_seen_at"])
            <= instant(target["last_seen_at"])
            <= instant(data["until"]),
            "AX_PLAN_CHANGED",
        )
        seen.add(doc)
        if key in approved:
            selected.append(item)
    check(len(selected) == len(approved) <= 70, "AX_APPROVAL")
    return data, selected, digest(raw)


def _combined_source():
    check(all(p.is_file() and not p.is_symlink() for p in (ax._SOURCE, _BATCH_SOURCE)), "AX_BUILD")
    data = ax._SOURCE.read_bytes() + b"\n" + _BATCH_SOURCE.read_bytes()
    check(0 < len(data) < 512_000, "AX_BUILD")
    return data


def _request(plan_id, item):
    return dict(
        nonce=secrets.token_hex(16),
        plan=plan_id,
        item=item["item_id"],
        publisher=item["publisher"],
        title=item["title"],
        url=item["url"],
        version=item["version_ref"] or "",
    )


def _ticket(mode, request):
    """Match the Swift length-delimited byte representation, independent of JSON quoting."""
    parts = [
        mode,
        *(request[k] for k in ("plan", "item", "nonce", "publisher", "title", "url", "version")),
    ]
    return digest(b"".join(str(len(b)).encode() + b":" + b for b in (p.encode() for p in parts)))


def _receive(stream, deadline):
    data = bytearray()
    while b"\n" not in data:
        left = deadline - time.monotonic()
        check(left > 0 and select.select([stream], [], [], left)[0], "AX_BATCH_LIMIT")
        part = os.read(stream.fileno(), 8192)
        check(part and len(data) + len(part) <= 8192, "AX_STRUCTURE")
        data.extend(part)
    check(data.count(b"\n") == 1 and data.endswith(b"\n"), "AX_STRUCTURE")
    return decode(bytes(data))


@contextmanager
def _session(requests, mode, delay, timeout, expires):
    """A single Swift process, strict request/receipt handshake, no UI retries."""
    with ax._foreground_lock(), TemporaryDirectory(prefix="news-batch-") as temp:
        root = Path(temp).resolve()
        src, binary = root / "main.swift", root / "NewsBatch"
        source = _combined_source()
        src.write_bytes(source)
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(Path.home()), "TMPDIR": str(root)}
        try:
            build = subprocess.run(
                [
                    "/usr/bin/swiftc",
                    "-D",
                    "CAPTURE_BATCH",
                    "-module-cache-path",
                    str(ax._module_cache()),
                    str(src),
                    "-o",
                    str(binary),
                ],
                env=env,
                cwd=root,
                timeout=150,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("AX_BUILD") from None
        check(build.returncode == 0 and binary.is_file() and not binary.is_symlink(), "AX_BUILD")
        helper = digest(binary.read_bytes())
        if delay:
            time.sleep(delay)
        check(instant(_now()) + timedelta(seconds=timeout) < expires, "AX_PLAN_EXPIRED")
        cmd = [
            str(binary),
            mode,
            str(timeout),
            requests[0]["plan"],
            *(_ticket(mode, r) for r in requests),
        ]
        deadline = time.monotonic() + timeout
        with subprocess.Popen(
            cmd,
            env=env,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        ) as process:

            def send(request):
                sent, tick = _now(), time.monotonic()
                check(tick < deadline and instant(sent) < expires, "AX_BATCH_LIMIT")
                raw = canonical(request) + b"\n"
                try:
                    check(len(raw) <= 4096 and process.stdin.write(raw) == len(raw), "AX_STRUCTURE")
                except BrokenPipeError:
                    # A denied foreground session may return an error before the first request.
                    pass
                result = _receive(process.stdout, deadline)
                received = _now()
                check(time.monotonic() <= deadline and instant(received) < expires, "AX_BATCH_LIMIT")
                check(
                    abs((instant(received) - instant(sent)).total_seconds() - (time.monotonic() - tick))
                    < 1,
                    "AX_CLOCK",
                )
                return result, sent, received, digest(source), helper

            try:
                yield send
            finally:
                if process.poll() is None:
                    process.terminate()


def _inspect(request, item, response, mode, after, previous):
    result, sent, finish, source, helper = response
    if "error" in result:
        code = result["error"]
        raise ValueError(code if type(code) is str and code in _RECOVERY else "AX_STRUCTURE")
    check(
        result.keys() == {"item", "opened", "start", "receipt"}
        and result["item"] == request["item"]
        and type(result["start"]) is int
        and type(result["opened"]) is bool
        and (not result["opened"] or mode == "--open-approved"),
        "AX_APPROVAL",
    )
    started = ax._EPOCH + timedelta(microseconds=result["start"])
    check(after <= instant(sent) <= started <= instant(finish), "AX_CLOCK")
    raw = result["receipt"]
    observed = ax._project(
        raw,
        request["nonce"],
        started.isoformat(),
        finish,
        source,
        helper,
        publisher=item["publisher"],
        title=item["title"],
        url=item["url"],
    )
    surface = _ref([raw["app"], raw["pid"], raw["windowRef"], source, helper])
    check(previous is None or previous == surface, "AX_SESSION_CHANGED")
    check(not item["version_ref"] or item["version_ref"] == observed["version_ref"], "AX_VERSION")
    if not item["version_ref"]:
        observed["missing_fields"].append("card_version_unbound")
    return (
        dict(
            observed,
            requested_at=sent,
            plan_id=request["plan"],
            item_id=request["item"],
            route="apple_batch",
            dispatch="direct_to_foreground" if result["opened"] else "already_open",
            source_cards=item["sources"],
            card_first_seen_at=item["first_seen_at"],
            card_last_seen_at=item["last_seen_at"],
            version_requested=item["version_ref"],
            batch_surface_ref=surface,
        ),
        surface,
    )


class _CheckpointFailed(ValueError):
    pass


def collect(
    path,
    *,
    plan_id,
    approved,
    enabled=False,
    open_approved=False,
    delay_seconds=0,
    timeout_seconds=180,
    on_record=None,
):
    """Consume one reviewed plan once. Only explicitly selected item IDs may reach News."""
    check(on_record is None or callable(on_record), "AX_CALLBACK")
    records = []
    started = _now()

    def save(row):
        if on_record is not None:
            try:
                # Do not grant the callback a reference to the remaining plan or receipt objects.
                on_record(decode(canonical(row)))
            except Exception:
                raise _CheckpointFailed("AX_CHECKPOINT_FAILED") from None
        records.append(row)

    def missing(code, *, publisher=APPLE, item=None, attempted=False, count=1, stage="batch"):
        row = gap(APPLE, publisher, code, started_at=started, observed_at=_now())
        row.update(recovery=_RECOVERY[code], stage=stage, attempted=attempted, count=count)
        if type(plan_id) is str and ax._SHA.fullmatch(plan_id):
            row["plan_id"] = plan_id
        if item:
            row["item_id"] = item["item_id"]
        save(row)

    current = None
    left = []
    claimed = False
    try:
        check(enabled is True, "AX_BATCH_DISABLED")
        check(
            type(open_approved) is bool
            and type(delay_seconds) is int
            and 0 <= delay_seconds <= 30
            and type(timeout_seconds) is int
            and 15 <= timeout_seconds <= 900,
            "AX_OPTIONS",
        )
        file = _file(path)
        plan, selected, pin = _read_plan(file, plan_id, approved, started)
        mode = "--open-approved" if open_approved else "--manual"
        marker = file.parent / ("apple-" + plan_id + ".started.json")
        closed = file.parent / ("apple-" + plan_id + ".closed.json")
        check(not closed.exists() and not closed.is_symlink(), "AX_PLAN_USED")
        try:
            use = store_new(
                marker,
                canonical(
                    dict(
                        plan_id=plan_id,
                        started_at=started,
                        mode=mode,
                        approved=[r["item_id"] for r in selected],
                        timeout_seconds=timeout_seconds,
                    )
                ),
            )
        except FileExistsError:
            raise ValueError("AX_PLAN_USED") from None
        claimed = True
        left = selected.copy()
        for issue in plan["gaps"]:
            missing(issue["reason"], publisher=issue["publisher"], count=issue["count"], stage="planning")
        omitted = Counter(i["publisher"] for i in plan["items"] if i["item_id"] not in approved)
        for publisher, count in sorted(omitted.items()):
            missing("AX_NOT_APPROVED", publisher=publisher, count=count, stage="approval")

        requests = [_request(plan_id, item) for item in selected]
        previous, after = None, instant(started)
        with _session(
            requests, mode, delay_seconds, timeout_seconds, instant(plan["valid_until"])
        ) as send:
            for request in requests:
                # A replaced plan or a lost grant stops dispatch before the next URL is sent.
                check(private_read(file, pin) and private_read(marker, use), "AX_PLAN_CHANGED")
                current = left.pop(0)
                row, previous = _inspect(request, current, send(request), mode, after, previous)
                after = instant(row["available_at"])
                save(row)
                current = None
    except _CheckpointFailed:
        raise ValueError("AX_CHECKPOINT_FAILED") from None
    except (
        KeyboardInterrupt,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
    ) as exc:
        code = (
            "AX_BATCH_INTERRUPTED"
            if isinstance(exc, KeyboardInterrupt)
            else (str(exc) if type(exc) is ValueError else "")
        )
        fallback = "AX_STRUCTURE" if current else "AX_PLAN_CHANGED"
        reason = code if code in _RECOVERY else fallback
        missing(
            reason,
            publisher=current["publisher"] if current else APPLE,
            item=current,
            attempted=current is not None,
        )
        for pending in left:
            missing("AX_BATCH_STOPPED", publisher=pending["publisher"], item=pending)
    if claimed:
        store_new(
            closed,
            canonical(
                dict(
                    plan_id=plan_id,
                    grant=use,
                    finished_at=_now(),
                    receipts=[_ref(r) for r in records],
                    counts=dict(Counter(r.get("reason", r.get("evidence_level")) for r in records)),
                )
            ),
        )
    return records
