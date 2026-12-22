"""Offline planning entry point. Input via stdin. Only row positions leave the process."""
from __future__ import annotations

from .core import SafeParser
import json
import sys

from .collection import ReadRequest, plan
from .core import check, decode


def prepare(raw: bytes) -> dict:
    """Assign one read per verified group with one-to-many provenance."""
    body = decode(raw)
    check(set(body) == {"requests"} and type(body["requests"]) is list, "INPUT")
    items = body["requests"]
    check(items and all(type(item) is dict for item in items), "EMPTY_OR_BAD_PLAN")
    requests = [ReadRequest(**item) for item in items]
    positions = {item.origin: i for i, item in enumerate(requests)}
    # Same grouping and foreground lane order as ReadQueue.
    foreground, other = {}, []
    for group in plan(requests):
        rows = [positions[o] for o in group.origins]
        if group.request.ax:
            foreground.setdefault(group.request.publisher, []).append(rows)
        else:
            other.append(rows)
    front = [rows for groups in foreground.values() for rows in groups]
    return {"requested": len(items), "planned_reads": len(front) + len(other),
            "foreground_serial": front, "other": other, "delivered": False}


def match(raw: bytes) -> dict:
    """Resolve an already observed screen. A zero count never asserts empty coverage."""
    from .targets import locate

    data = decode(raw)
    check(type(data.get("cards")) is list and type(data.get("targets")) is list
          and data["targets"], "SCREEN_INPUT")
    result = locate(**data)
    by_origin = {item["origin"]: i for i, item in enumerate(data["targets"])}
    matches = [[by_origin[o] for o in group.origins] for group in result.groups]
    missing = [by_origin[o] for o in result.missing]
    ambiguous = [by_origin[o] for o in result.ambiguous]
    check(sorted([i for group in matches for i in group] + missing + ambiguous)
          == list(range(len(data["targets"]))), "REQUEST_PARTITION")
    return {"observed_cards": len(data["cards"]), "planned_reads": len(matches),
            "matches": matches, "missing": missing, "ambiguous": ambiguous,
            "coverage_verified": False, "delivered": False}


def main():
    parser = SafeParser(description=__doc__)
    commands = {"plan": prepare, "match": match}
    parser.add_argument("command", choices=commands)
    args = parser.parse_args()
    try:
        print(json.dumps(commands[args.command](sys.stdin.buffer.read())))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        parser.exit(1, "Invalid intake plan. No work dispatched.\n")


if __name__ == "__main__":
    main()
