"""Anonymised LIVE-01 projection from separately witnessed, frozen local evidence.

There is no enrolment, anchor creation, journal initialisation or publication here.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
import re
import sqlite3

from .. import live_streak, shadow_journal
from ..core import ET, canonical, check, decode, digest, instant
from ..shadow_exchange import private_dir, private_read
from .inputs import validate_bar

_PIN = re.compile(r"[a-f0-9]{64}")
_RECOVER = {
    "NON_LIVE": "仅在本机实钟界面读取前瞻账本。回放和演练不计天。",
    "CLOCK": "核对本机时钟和查询时区，不能使用未来截止。",
    "NO_ANCHOR": "由独立复核方在工作台外保管见证，并另行提供冻结摘要。不能用本地数据自签。",
    "UNVERIFIED_WITNESS": "核对独立见证的来源、权限、有效期和批准范围。",
    "NO_PACKET": "接入按同一截止冻结的前瞻登记、实收回执和原始影子记录。",
    "UNVERIFIED_PACKET": "核对前瞻包的原始字节、格式、运行模式和独立见证。",
    "NO_COLLECTION": "补接有独立实收凭证的当日行情。历史导入不计采集日。",
    "INVALID_COLLECTION": "核对实收原件、采集时钟、交易状态和逐笔外锚。",
    "UNVERIFIED_REGISTRY": "首日开盘前锁定全部对象、版本、目标和对照，由独立方核验完整登记。",
    "INCOMPLETE_REGISTRY": "登记须覆盖隔夜、收盘至收盘和盘中六分钟目标，变更后重新起算。",
    "UNVERIFIED_JOURNAL": "核对同期原始影子日记、完整链锚、实发及复核回执。",
    "INVALID_SCOPE": "复查官方交易日历、全量对象、版本、重复或越界日期。",
    "NO_REVIEWED_RECORD": "待收盘后核验当日逐笔影子实发、成熟结果和复核回执。缺日不能补记。",
    "INVALID_DAY_EVIDENCE": "核查实发时限、完整样本、复权口径、成熟时点和独立复核。",
    "LATE_REVIEW": "当日美东 23:59 后生效的复核不得回填。保留缺日，继续前瞻核验。",
    "TRUE_OFI_UNAVAILABLE": "接入可核的真实订单流，代理量不能作为真实 OFI 对照。",
    "MISSING_LEG": "逐项核对候选、三项基准及安全模式凭证。保留已经核实的单项。",
    "PENDING": "等待首个已登记交易日收盘及核验。",
    "SHORT_STREAK": "从下一交易日继续前瞻核验，连续十日仅满足时长要求。",
}
_INVALID = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    ArithmeticError,
    AttributeError,
    IndexError,
    RecursionError,
    RuntimeError,
    sqlite3.Error,
)


def _blank():
    return dict(
        status="UNVERIFIED",
        as_of=None,
        verified=False,
        collection_verified=False,
        collection_days=0,
        benchmark_days=0,
        baseline_days=0,
        paired_days=0,
        common_days=0,
        live_streak=0,
        longest=0,
        minimum=10,
        objects=[],
        days=[],
        pending=[],
        first_day=None,
        gaps=[],
        recovery=[],
        production=False,
        orders=False,
        released=False,
    )


def _finish(result, status, *gaps):
    result["status"] = status
    result["gaps"] = list(dict.fromkeys([*result["gaps"], *gaps]))
    result["recovery"] = list(
        dict.fromkeys(_RECOVER.get(k, _RECOVER["MISSING_LEG"]) for k in result["gaps"])
    )
    return result


def _pin(value):
    return isinstance(value, str) and _PIN.fullmatch(value) is not None


def _witness(home, path, anchor, now):
    # Compare actual directories as well as spellings on case-insensitive volumes.
    check(
        path.is_absolute()
        and home not in path.parents
        and _pin(anchor)
        and not any(home.samefile(p) for p in path.parents),
        "DETACHED",
    )
    w = decode(private_read(path, expected=anchor))
    check(
        set(w)
        == {
            "schema",
            "mode",
            "decision",
            "reviewer",
            "reviewed_at",
            "valid_until",
            "packet_digest",
            "registry_digest",
            "verified_pins",
            "journal_anchors",
            "journal_digest",
        }
        and w["schema"] == "LIVE-01/witness/1"
        and w["mode"] == "prospective"
        and w["decision"] == "approved"
        and type(w["reviewer"]) is str
        and w["reviewer"].strip()
        and w["reviewer"].strip().casefold() != "coordinator"
        and instant(w["reviewed_at"]) <= now < instant(w["valid_until"])
        and _pin(w["packet_digest"]),
        "WITNESS",
    )
    pins = w["verified_pins"]
    check(
        type(pins) is list and all(_pin(h) for h in pins) and len(set(pins)) == len(pins),
        "INDEPENDENT_PINS",
    )
    return w, frozenset(pins)


class _Snapshot(shadow_journal.Journal):
    """Reuse the original full audit without invoking the writable Journal constructor."""

    def __init__(self, root, db):
        self.root, self._db = root, db

    @contextmanager
    def _open(self, initial=False):
        check(not initial, "READ_ONLY")
        yield self._db


def _journal(root, witness, records):
    anchors, expected = witness["journal_anchors"], witness["journal_digest"]
    check(_pin(expected) and type(anchors) is dict and all(_pin(h) for h in anchors), "ANCHORS")
    private_dir(root)
    check(
        {p.name for p in root.iterdir()} == {"initialized", "journal.sqlite3"}
        and private_read(root / "initialized") == b"",
        "SNAPSHOT",
    )
    raw = private_read(root / "journal.sqlite3", expected=expected)
    # No WAL, locks, repair, or writable filesystem handle on the source.
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        schema = tuple(
            sql
            for sql, in db.execute(
                "SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY rowid"
            )
        )
        check(schema == shadow_journal._SCHEMA, "JOURNAL_SCHEMA")
        _Snapshot(root, db).verify(anchors=anchors)
        exported, late = {}, {}
        for days in records.values():
            check(type(days) is list, "RECORDS")
            for row in days:
                proof = row["journal"]
                seq = proof["sequence"]
                check(type(seq) is int and seq > 0 and seq not in exported, "DUPLICATE")
                exported[seq] = (row["session_date"], proof)
        previous = shadow_journal._GENESIS
        cutoff = instant(witness["reviewed_at"])
        for seq, body, head in db.execute("SELECT seq,body,hash FROM receipts ORDER BY seq"):
            msg = decode(body)
            env = msg["envelope"]
            check(instant(env["effective_from"]) <= cutoff, "WITNESS_CLOCK")
            if (
                env["message_type"] == "communicate.review"
                and msg["payload"]["subject"] == "research"
                and env["versions"]["rules"] == "LIVE-01"
            ):
                day, proof = exported.pop(seq)
                check(
                    proof["previous"] == previous
                    and canonical(dict(envelope=proof["envelope"], payload=proof["payload"])) == body,
                    "ORIGINAL_REVIEW",
                )
                # An eventual acceptance must not restore a day that already closed with a gap.
                deadline = datetime.combine(date.fromisoformat(day), time(23, 59), ET)
                if instant(env["effective_from"]) > deadline:
                    late[head] = day
            previous = head
        check(not exported, "UNBOUND_REVIEW")
        return late


def _collections(receipts, pins, cutoff):
    """A real receipt can count once even if models did not run that day."""
    seen, invalid = set(), False
    for item in receipts:
        try:
            check(
                set(item) == {"mode", "received_at", "row"}
                and item["mode"] == "prospective"
                and digest(canonical(["LIVE-01/collection", item])) in pins,
                "COLLECTION_PIN",
            )
            row = item["row"]
            check(
                row.get("mode", "prospective") == "prospective"
                and row.get("status", "READY") == "READY"
                and all(
                    row.get(k, False) is False
                    for k in (
                        "fixture",
                        "is_backfill",
                        "backfill",
                        "replay",
                        "is_replay",
                        "historical",
                        "synthetic",
                        "halted",
                        "withheld",
                    )
                )
                and row.get("halt_status", "trading") in ("trading", "not_applicable"),
                "REAL_RECEIPT",
            )
            validate_bar(row)
            received = instant(item["received_at"])
            check(
                instant(row.get("received_at", item["received_at"])) == received
                and received <= instant(row["available_at"]) <= cutoff
                and received.astimezone(ET).date().isoformat()
                == row["day"]
                == instant(row["available_at"]).astimezone(ET).date().isoformat(),
                "REAL_CLOCK",
            )
            if row["kind"] == "minute":
                end = instant(row["end"])
                check(
                    end <= received and instant(row["available_at"]) <= end + timedelta(seconds=10),
                    "LATE",
                )
            elif row["kind"] == "pre":
                check(instant(row["observed_at"]) <= received, "PRE_CLOCK")
            else:
                # A daily bar may not be received before the official close.
                validate_bar(dict(row, available_at=item["received_at"]))
            seen.add(row["day"])
        except _INVALID:
            invalid = True
    return seen, invalid


def _project(result, report, collected, late_days):
    system = report["system"]
    complete = system["status"] == "COMPLETE"
    joint = set(system["dates"])
    closed = set(report["closed"])
    days = {
        d: dict(day=d, collected=d in collected, benchmarks=0, paired=0, common=d in joint, gaps=[])
        for d in sorted(closed | collected)
    }
    for index, obj in enumerate(report["objects"].values(), 1):
        controls = {}
        for name, scores in obj["benchmarks"].items():
            controls[name] = {k: scores[k]["total"] for k in ("matured", "paired")}
            for kind, field in (("matured", "benchmarks"), ("paired", "paired")):
                for day in scores[kind]["dates"]:
                    days[day][field] += 1
        result["objects"].append(
            dict(
                index=index,
                part=obj["part"],
                target=obj["target"],
                benchmarks=controls,
                common_days=obj["common"]["total"],
                live_streak=obj["common"]["current"],
            )
        )
        for day, reasons in obj["reasons"].items():
            days[day]["gaps"].extend(reasons)
    gaps = []
    if not complete:
        gaps.append("INCOMPLETE_REGISTRY")
    for day, item in days.items():
        if day in closed and not complete:
            item["gaps"].append("INCOMPLETE_REGISTRY")
        if day in late_days:
            item["gaps"].append("LATE_REVIEW")
        if not item["collected"]:
            item["gaps"].append("NO_COLLECTION")
        item["gaps"] = sorted(set(item["gaps"]))
        gaps.extend(item["gaps"])
    matured = sum(bool(d["benchmarks"]) for d in days.values())
    result.update(
        verified=complete,
        first_day=report["first_day"],
        pending=report["pending"],
        days=list(days.values()),
        benchmark_days=matured,
        baseline_days=matured,
        paired_days=sum(bool(d["paired"]) for d in days.values()),
        common_days=system["total"],
        live_streak=system["current"],
        longest=system["longest"],
    )
    if not report["closed"]:
        gaps.append("PENDING")
    if system["current"] < result["minimum"]:
        gaps.append("SHORT_STREAK")
    status = (
        "INCOMPLETE_REGISTRY"
        if not complete
        else "PENDING"
        if not report["closed"]
        else "GAPS"
        if system["missing"]
        else "VERIFIED"
    )
    return _finish(result, status, *gaps)


def summarize(home, *, at, mode="local"):
    """Return a JSON-safe, fail-closed projection. Never echo an input reference or error."""
    result = _blank()
    stage = "CLOCK"
    try:
        now = instant(at)
        check(now <= datetime.now(timezone.utc), "CLOCK")
        result["as_of"] = at
        if mode != "local":
            return _finish(result, "NON_LIVE", "NON_LIVE")
        path, anchor = (os.getenv(k) for k in ("TRADING_LIVE01_WITNESS", "TRADING_LIVE01_ANCHOR"))
        if not path or not anchor:
            return _finish(
                result,
                "NO_ANCHOR",
                "NO_ANCHOR",
                "UNVERIFIED_REGISTRY",
                "NO_COLLECTION",
                "UNVERIFIED_JOURNAL",
            )
        stage = "UNVERIFIED_WITNESS"
        home = Path(home).absolute()
        private_dir(home)
        w, pins = _witness(home, Path(path), anchor, now)
        reviewed = instant(w["reviewed_at"])
        root = home / "live-01"
        stage = "NO_PACKET"
        if not (root / "packet.json").is_file():
            return _finish(result, stage, stage)
        stage = "UNVERIFIED_PACKET"
        packet = decode(private_read(root / "packet.json", expected=w["packet_digest"]))
        check(
            set(packet)
            == {"schema", "mode", "first_day", "calendar_available_at", "plans", "records", "collections"}
            and packet["schema"] == "LIVE-01/packet/1"
            and packet["mode"] == "prospective"
            and type(packet["collections"]) is list,
            "PACKET",
        )
        collected, invalid = _collections(packet["collections"], pins, reviewed)
        result.update(
            collection_days=len(collected),
            collection_verified=bool(collected),
            days=[
                dict(day=d, collected=True, benchmarks=0, paired=0, common=False, gaps=[])
                for d in sorted(collected)
            ],
        )
        if not collected:
            result["gaps"].append("NO_COLLECTION")
        if invalid:
            result["gaps"].append("INVALID_COLLECTION")
        stage = "UNVERIFIED_REGISTRY"
        plans, records = packet["plans"], packet["records"]
        check(
            type(plans) is dict
            and plans
            and w["registry_digest"] in pins
            and w["registry_digest"] == live_streak.registry_pin(plans)
            and all(
                instant(p["locked_at"]) <= reviewed
                and p["producer"].strip().casefold() != w["reviewer"].strip().casefold()
                for p in plans.values()
            ),
            "REGISTRY",
        )
        stage = "UNVERIFIED_JOURNAL"
        late = _journal(root / "journal", w, records)
        stage = "INVALID_SCOPE"
        report = live_streak.summarize(
            plans=plans,
            records=records,
            first_day=packet["first_day"],
            through=now.astimezone(ET).date().isoformat(),
            as_of=at,
            calendar_available_at=packet["calendar_available_at"],
            verified_pins=pins.difference(late),
        )
        return _project(result, report, collected, set(late.values()))
    except _INVALID:
        return _finish(result, stage, stage)
