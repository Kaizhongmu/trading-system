"""Detached, local-only reviewer decisions and blind assessment receipts.

The owner's private review ledger is a trust boundary. Validate binding, clocks and
declared independence. No claim to authenticate a person's real-world identity.
"""
from __future__ import annotations

import re

from ..core import canonical, check, decode, digest, instant
from .brief_material import read_private
from .integrity import require_environment
from .research_evidence import ref, text, number
from .workspace import private, save


def _dir(book, role):
    root = private(book.root.parent) if book.mode == "local" else private(book.root)
    return private(root / ("research-" + role))


def _save(path, data):
    raw = canonical(data)
    if not path.exists():
        try:
            save(path, raw)
            path.chmod(0o600)
        except FileExistsError:
            pass
    check(read_private(path) == raw, "PACKET_CHANGED")


def _read(book, path, at):
    if not path.exists() and not path.is_symlink():
        return None, None
    raw = read_private(path, limit=65536, cutoff=at)
    item = decode(raw)
    check(item.get("mode") == book.mode, "REVIEW_MODE")
    require_environment(dict(record=item, fixture=book.mode == "fixture"), book.mode)
    return item, digest(raw)


def _actor(value):
    check(
        type(value) is str
        and re.fullmatch("[a-zA-Z0-9_.-]{2,64}", value)
        and value.casefold()
        not in {
            "agent1",
            "agent2",
            "agent3",
            "learning",
            "model",
            "subscription",
            "unknown",
            "system",
            "reviewer",
            "self",
        },
        "INDEPENDENT_REVIEW",
    )
    return value.casefold()


def decision(book, packet, at):
    ident = ref(packet)
    _save(_dir(book, "packets") / (ident + ".json"), packet)
    directory = _dir(book, "reviews")
    blank = dict(
        mode=book.mode,
        packet=ident,
        reviewer="",
        reviewed_at="",
        decision="pending",
        complete_originals=False,
        evidence_matches=False,
        note="",
    )
    _save(directory / (ident + ".template"), blank)
    data, sha = _read(book, directory / (ident + ".json"), at)
    if data is None:
        return
    check(
        data.keys() == blank.keys()
        and data["packet"] == ident
        and data["decision"] in ("approved", "rejected")
        and text(data["note"]),
        "REVIEW_BINDING",
    )
    reviewer = _actor(data["reviewer"])
    check(
        reviewer != packet["by"].casefold()
        and reviewer not in {x["judge"].casefold() for x in packet["job"].get("ballots", [])},
        "INDEPENDENT_REVIEW",
    )
    check(instant(packet["at"]) <= instant(data["reviewed_at"]) <= instant(at), "REVIEW_CLOCK")
    check(
        all(type(data[k]) is bool for k in ("complete_originals", "evidence_matches"))
        and (data["decision"] == "rejected" or data["complete_originals"] and data["evidence_matches"]),
        "UNVERIFIED",
    )
    return dict(
        reviewer=reviewer,
        reviewed_at=data["reviewed_at"],
        decision=data["decision"],
        receipt=sha,
        packet=ident,
        at=at,
        mode=book.mode,
    )


def ballots(book, poll, at):
    """Emit blank forms only. Publish no individual observation until all three exist."""
    directory = _dir(book, "ballots")
    ident = ref(poll)
    _save(_dir(book, "polls") / (ident + ".json"), poll)
    people = {poll["reviewer"].casefold(), poll["by"].casefold()}
    spaces = set()
    result = []
    for seat in range(1, 4):
        blank = dict(
            mode=book.mode,
            poll=ident,
            seat=seat,
            judge="",
            kind="human",
            at="",
            isolation="",
            direction=None,
            intensity=None,
            independent=False,
        )
        stem = ident + "-" + str(seat)
        _save(directory / (stem + ".template"), blank)
        data, sha = _read(book, directory / (stem + ".json"), at)
        if data is None:
            continue
        check(
            data.keys() == blank.keys()
            and data["poll"] == ident
            and type(data["seat"]) is int
            and data["seat"] == seat
            and data["kind"] == "human"
            and data["independent"] is True,
            "BALLOT_BINDING",
        )
        who = _actor(data["judge"])
        check(
            who not in people
            and text(data["isolation"])
            and data["isolation"].strip().casefold() not in spaces,
            "BLIND",
        )
        check(instant(poll["at"]) <= instant(data["at"]) <= instant(at), "VOTE_CLOCK")
        number(data["direction"], -1, 1)
        number(data["intensity"], 0, 1)
        people.add(who)
        spaces.add(data["isolation"].strip().casefold())
        result.append(dict(data, judge=who, receipt=sha))
    if len(result) == 3:
        return result
