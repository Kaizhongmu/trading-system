"""Local M2 custody format and the coordinator's weekly replay.

Only the coordinator opens the estimator inputs. The daily worker receives
its regular handoff and the previously reviewed aggregate, never label rows.
"""

from __future__ import annotations

from ..baseline import VarianceDay
from ..cohort import Observation, Panel
from ..core import canonical, check, decode, digest
from ..coverage import Result
from ..delivery import Batch, Snapshot
from ..intake import EvidenceIndex
from ..part1 import Packet


VERSION = "RUN-01.6/approved-daily-1"
_RECORDS = {c.__name__: c for c in (Batch, Snapshot, Packet, Panel, Observation, VarianceDay, Result)}


def _pack(value):
    """Keep literal JSON bytes, tuple-indexed approval maps and typed records intact."""
    kind = type(value)
    if kind is list:
        return [_pack(item) for item in value]
    if kind is dict:
        if "$m2" not in value and all(type(k) is str for k in value):
            return {k: _pack(v) for k, v in value.items()}
        entries = [[_pack(k), _pack(v)] for k, v in value.items()]
        return {"$m2": "map", "items": sorted(entries, key=canonical)}
    if kind is bytes:
        return {"$m2": "bytes", "items": value.decode("utf-8")}
    if kind in (tuple, set, frozenset):
        items = [_pack(item) for item in value]
        return {
            "$m2": kind.__name__,
            "items": items if kind is tuple else sorted(items, key=canonical),
        }
    if kind in _RECORDS.values():
        return {"$m2": kind.__name__, "items": _pack(vars(value))}
    check(value is None or kind in (str, bool, float, int), "DAILY_ARCHIVE_VALUE")
    return value


def _unpack(value):
    if type(value) is list:
        return [_unpack(item) for item in value]
    if type(value) is not dict:
        return value
    if "$m2" not in value:
        return {k: _unpack(v) for k, v in value.items()}
    check(value.keys() == {"$m2", "items"}, "DAILY_ARCHIVE_VALUE")
    kind, items = value["$m2"], _unpack(value["items"])
    if kind == "bytes":
        return items.encode("utf-8")
    if kind in _RECORDS:
        return _RECORDS[kind](**items)
    containers = {"map": dict, "tuple": tuple, "set": set, "frozenset": frozenset}
    check(kind in containers and type(items) is list, "DAILY_ARCHIVE_VALUE")
    return containers[kind](items)


def _weekly_inputs(handoff):
    return dict(
        panel=handoff["panel"],
        group=decode(handoff["cohort"].raw),
        baseline=decode(handoff["baseline"].raw),
        responses=[decode(packet.raw) for packet in handoff["responses"]],
        cohort_audit=handoff["cohort_audit"],
        input_digest=handoff["weekly_review"]["input_digest"],
    )


def dump(*, weekly, daily, prior, prior_route, gate_evidence, received_at, article_sources=None):
    """Serialize existing reviewed originals. No pins, packets or reviews are issued here."""
    handoff = daily["handoff"]
    args = handoff["daily_args"]
    delivery = dict(args["delivery_inputs"])
    index = delivery.pop("articles", None)
    if index is not None or article_sources is not None:
        check(
            type(index) is EvidenceIndex and type(article_sources) is dict,
            "DAILY_ARTICLES_REQUIRED",
        )
        source = EvidenceIndex(**article_sources)
        cutoff = delivery["batch"].as_of
        check(source.fingerprint(cutoff) == index.fingerprint(cutoff), "DAILY_ARTICLES_CHANGED")
    # Store the shared objects just once. Never project a conflicting weekly
    # object onto the identically named field of a later handoff.
    extras = dict(weekly)
    for key, expected in _weekly_inputs(handoff).items():
        check(
            key in extras and canonical(_pack(extras.pop(key))) == canonical(_pack(expected)),
            "DAILY_WEEKLY_MISMATCH",
        )
    trimmed = dict(handoff, daily_args=dict(args, delivery_inputs=delivery))
    return canonical(
        _pack(
            dict(
                schema=VERSION,
                weekly=extras,
                daily=dict(daily, handoff=trimmed),
                prior=prior,
                prior_route=prior_route,
                gate_evidence=gate_evidence,
                received_at=received_at,
                article_sources=article_sources,
            )
        )
    )


def open_archive(raw, expected_digest):
    check(type(raw) is bytes and digest(raw) == expected_digest, "DAILY_ARCHIVE_PIN")
    archive = _unpack(decode(raw))
    check(
        archive.keys()
        == {
            "schema",
            "weekly",
            "daily",
            "prior",
            "prior_route",
            "gate_evidence",
            "received_at",
            "article_sources",
        }
        and archive["schema"] == VERSION
        and canonical(_pack(archive)) == raw,
        "DAILY_ARCHIVE",
    )
    return archive


def review_inputs(archive):
    """Reverify stages 1 and 2 here, before dispatching stage 3."""
    from ..reviewed_fit import verify_weekly

    daily = archive["daily"]
    handoff = daily["handoff"]
    weekly = archive["weekly"]
    check(
        weekly.keys() == {"baseline_review", "sessions", "days", "har_args", "event_reviews"},
        "DAILY_WEEKLY_REQUIRED",
    )
    receipt = verify_weekly(**_weekly_inputs(handoff), **weekly)
    check(receipt == handoff["weekly_review"]["reviewed_digest"], "WEEKLY_BINDING")
    delivery = handoff["daily_args"]["delivery_inputs"]
    check("articles" not in delivery, "DAILY_ARTICLES_CHANGED")
    coverage = delivery["coverage"]
    if archive["article_sources"] is not None:
        index = EvidenceIndex(**archive["article_sources"])
        check(
            index.fingerprint(delivery["batch"].as_of) == coverage.evidence_hash,
            "DAILY_ARTICLES_CHANGED",
        )
        delivery["articles"] = index
    elif coverage.article_refs or decode(delivery["events"].raw)["rows"]:
        raise ValueError("DAILY_ARTICLES_REQUIRED")
    return daily, receipt
