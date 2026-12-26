"""Use just the dated research list and its benchmarks for isolated daily studies."""
from __future__ import annotations

from ..core import canonical, check, decode, digest, instant
from ..desk_inputs import inside, load_plan
from ..shadow_exchange import private_dir, private_read
from .book import selection
from .clock import date_at
from .research_visible_archive import pinned_release


def catalogue(root, at):
    """Replay the pinned intake check at its own time, never reuse a directory screen.

    No company score, preview, source decision, eligibility or model is returned.
    The watch list is only a selector for raw daily prices. Current and expired
    releases cannot be spliced together to assemble a new list.
    """
    root = private_dir(root)
    released = pinned_release(root, lambda p: p, instant(at))
    check(released, "LIST_EXPIRED_OR_FUTURE")
    _, folder, manifest, _, receipt = released
    index = decode(private_read(root / ("verified-" + folder.name + ".json")))
    filename, pin = index["plan"]
    known = index["verified_at"]
    check(
        index["receipt"] == manifest["receipt_sha256"]
        and index["projection"] == receipt["projection"]
        and index["run_id"] == receipt["run_id"]
        and pin == receipt["versions"]["data"]
        and instant(receipt["sealed"]) <= instant(known) <= instant(at),
        "LIST_NOT_VERIFIED",
    )
    if "published" in index:
        name, expected = index["published"]
        release = inside(root, name)
        check(
            release.parent == root and type(expected) is str and len(expected) == 64, "LIST_PUBLICATION"
        )
        old = decode(private_read(private_dir(release) / folder.name / "manifest.json", expected))
        check(
            old["run_id"] == folder.name
            and old["receipt_sha256"] == index["receipt"]
            and old["review"]["sha256"] == index["projection"],
            "LIST_PUBLICATION",
        )
    bundle = load_plan(inside(root, filename), pin, known)
    plan = bundle["plan"]
    review = bundle["review"]
    check(
        review["purpose"] == "candidate_review"
        and review["valid_until"] == manifest["valid_until"]
        and review["as_of"] == manifest["as_of"]
        and review["batch"] == manifest["review"]["batch"]
        and plan["effective_session"] <= date_at(known),
        "LIST_SCOPE",
    )
    groups = bundle["groups"]
    roster = {
        code: dict(
            peers=sorted(x for x, group in groups.items() if group == category and x != code),
            market=plan["market"],
            sector=plan["sector"][category],
            category=category,
        )
        for code, category in sorted(groups.items())
    }
    for code, group in roster.items():
        selection(code, **group)
    scope = dict(
        version=plan["list_version"],
        effective_session=plan["effective_session"],
        available_at=known,
        valid_until=manifest["valid_until"],
        intake=pin,
        receipt=index["receipt"],
        daily_only=True,
        trading_approved=False,
    )
    return dict(scope=scope, choices=roster, pin=digest(canonical([scope, roster])))


def available(root, at, saved):
    if not root:
        return {}
    try:
        approved = catalogue(root, at)
        current = {saved["symbol"], *saved["peers"]} if saved else set()
        choices = {s: c for s, c in approved["choices"].items() if s not in current}
        return dict(approved, choices=choices) if choices else {}
    except (ValueError, TypeError, KeyError, OSError, IndexError, OverflowError):
        return dict(gap="LIST_UNAVAILABLE")


def choose(root, at, saved, tag, symbol):
    option = available(root, at, saved)
    check(type(tag) is str and option.get("pin") == tag, "PRICE_LIST_CHANGED")
    check(type(symbol) is str and symbol in option["choices"], "REPLAY_GROUP")
    return selection(symbol, **option["choices"][symbol]), option["scope"]
