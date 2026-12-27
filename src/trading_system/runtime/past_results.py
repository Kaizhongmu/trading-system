"""Recheck the existing anonymous M6 projection, for local viewing only.

No input transport, predictions, labels, credit or release write is possible here.
"""
from __future__ import annotations

from datetime import date
from math import isfinite, fsum, sqrt
from pathlib import Path
import plistlib
from threading import Lock

from ..core import ET, canonical, check, decode, instant
from ..shadow_exchange import private_dir, private_read

_LOCK = Lock()
_SERIES = ("minute", "midpoint", "depth")


def _number(value):
    check(type(value) in (int, float) and isfinite(value), "INVALID_METRIC")
    return value


def _aggregate(rows, phase):
    data = [v for v in rows if v["phase"] == phase]
    if not data:
        return None
    for r in data:
        check(
            all(type(r[k]) is int for k in ("scored", "issued", "hits", "votes"))
            and 0 <= r["hits"] <= r["votes"] <= r["scored"] <= r["issued"],
            "INVALID_COUNT",
        )
    scored = [v for v in data if v["scored"]]
    n = sum(v["scored"] for v in scored)
    result = dict(
        phase=phase,
        first=data[0]["day"],
        last=data[-1]["day"],
        days=len(data),
        scored_days=len(scored),
        scored=n,
        issued=sum(v["issued"] for v in data),
        votes=sum(v["votes"] for v in data),
        hits=sum(v["hits"] for v in data),
        gain=None,
        mae=None,
        rmse=None,
        zero_mae=None,
        zero_rmse=None,
        depth_gain=None,
        depth_days=0,
    )
    if n:
        # Match historical equal-day scoring. Pool direction votes only.
        result["gain"] = fsum(_number(v["gain"]) for v in scored) / len(scored)
        for key in ("mae", "zero_mae", "rmse", "zero_rmse"):
            power = 2 if "rmse" in key else 1
            check(all(_number(v[key]) >= 0 for v in scored), "INVALID_ERROR")
            avg = fsum(v[key] ** power for v in scored) / len(scored)
            result[key] = _number(sqrt(avg) if power == 2 else avg)
        depth = [_number(v["depth_gain"]) for v in scored if v.get("depth_gain") is not None]
        if depth:
            result.update(depth_gain=fsum(depth) / len(depth), depth_days=len(depth))
    return result


def _stock(rows, scope, cutoff):
    """Three original same-clock controls. No new backtest or simulated return."""
    days = [date.fromisoformat(r["day"]) for r in rows]
    check(
        days
        and sorted(set(days)) == days
        and days[-1] <= cutoff
        and all(
            x["day"] == d.isoformat()
            and date.fromisoformat(x["through"]) < d
            and type(x["all"]["n"]) is int
            and type(x["fixed6"]["n"]) is int
            and 0 <= x["fixed6"]["n"] <= x["all"]["n"]
            for d, x in zip(days, rows)
        ),
        "ARCHIVE_STOCK",
    )
    from ..stock_scale_metrics import aggregate

    result = aggregate([dict(day=row["day"], **row[scope]) if row[scope] else None for row in rows])
    check(result, "ARCHIVE_STOCK")
    keys = ("mae", "rmse", "coverage80", "coverage90", "log_score", "hits", "votes")
    controls = [
        dict(control=k, **{field: result["side"][k][field] for field in keys})
        for k in ("base", "base_zero", "base_beta")
    ]
    return dict(
        scope=scope,
        days=result["days"],
        n=result["n"],
        first=days[0].isoformat(),
        last=days[-1].isoformat(),
        controls=controls,
    )


def project(archive, clock):
    from desktop import refresh_release as rr, replay_projection

    base = private_dir(Path(archive))
    config = base / "网页版" / "配置.json"
    raw = private_read(config)
    cfg = decode(raw)
    folder = Path(cfg["release"])
    check(
        base in folder.parents and folder == folder.resolve() and folder.is_absolute(), "ARCHIVE_LOCATION"
    )
    private_dir(folder)
    pin = cfg["manifest"]
    check(type(pin) is str and len(pin) == 64, "MISSING_ARCHIVE_PIN")
    manifest = decode(private_read(folder / "manifest.json", pin))
    replay = manifest["replay"]
    check(
        type(manifest["schema"]) is int
        and manifest["schema"] == 1
        and manifest["run_id"] == folder.name
        and manifest["mode"] == "shadow"
        and manifest["app"] == rr.APP
        and all(
            type(v) is int and v == 0 for v in (manifest["effective_sessions"], replay["day_credit"])
        ),
        "ARCHIVE_SCOPE",
    )

    def valid():
        at = clock()
        check(
            max(instant(manifest[k]) for k in ("as_of", "runtime_as_of"))
            <= instant(at)
            < instant(manifest["valid_until"]),
            "ARCHIVE_EXPIRED",
        )
        return at

    began = valid()
    review = rr.build.read_pin(canonical(manifest["review"]))
    private_read(folder / "review.json", review["sha256"])
    data = rr._verify_app(folder / rr.APP, review, manifest["files"])
    source = replay_projection._snapshot(
        data["Contents/Resources/Web/review.html"], replay["projection_sha256"], has_risk=True
    )
    check(type(source["day_credit"]) is int and source["day_credit"] == 0, "ARCHIVE_SCOPE")
    result = []
    cutoff = instant(manifest["as_of"]).astimezone(ET).date()
    for k in _SERIES:
        series = source[k]
        days = [date.fromisoformat(x["day"]) for x in series]
        check(
            days
            and sorted(set(days)) == days
            and days[-1] <= cutoff
            and all(
                d.isoformat() == x["day"] and x["phase"] in ("warmup", "development", "embargo", "frozen")
                for x, d in zip(series, days)
            ),
            "ARCHIVE_DATES",
        )
        order = {"warmup": 0, "development": 1, "frozen": 2}
        phases = [order[x["phase"]] for x in series if x["phase"] != "embargo"]
        check(phases == sorted(phases), "ARCHIVE_PHASE")
        for i, r in enumerate(series):
            if r["issued"]:
                through = date.fromisoformat(r["through"])
                check(
                    i >= 2 and through.isoformat() == r["through"] and through <= days[i - 2],
                    "ARCHIVE_LOOKAHEAD",
                )
        for phase in ("development", "frozen"):
            summary = _aggregate(series, phase)
            if summary is not None:
                result.append(dict(study=k, **summary))
    check(source["midpoint_quality"] == "S57", "ARCHIVE_SUPERSEDED")
    dev = [(r["day"], r["through"]) for r in source["minute"] if r["phase"] == "development"]
    check(dev == [(r["day"], r["through"]) for r in source["stock"]], "ARCHIVE_STOCK_SCOPE")
    stock = [_stock(source["stock"], scope, cutoff) for scope in ("all", "fixed6")]
    scored = [r["scored"] for r in source["minute"] if r["phase"] == "development"]
    check(all(s["all"]["n"] <= n for s, n in zip(source["stock"], scored)), "ARCHIVE_STOCK_COUNT")
    check(private_read(config) == raw, "ARCHIVE_CHANGED")
    checked_at = valid()
    check(instant(checked_at) >= instant(began), "ARCHIVE_CLOCK")
    return dict(
        status="verified",
        as_of=manifest["as_of"],
        valid_until=manifest["valid_until"],
        checked_at=checked_at,
        history_only=True,
        groups=result,
        stock=stock,
        day_credit=0,
        orders=False,
        production=False,
    )


def historical(archive, clock):
    try:
        if not _LOCK.acquire(blocking=False):
            return dict(status="checking")
        try:
            return project(archive, clock)
        finally:
            _LOCK.release()
    except FileNotFoundError:
        return dict(status="missing")
    except (
        ImportError,
        ValueError,
        OSError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RuntimeError,
        plistlib.InvalidFileException,
    ) as exc:
        return dict(status="expired" if str(exc) == "ARCHIVE_EXPIRED" else "unverified")
