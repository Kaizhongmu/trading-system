"""Local review of one JSON object on stdin. No collection, registration or dispatch."""
from __future__ import annotations

import json
import sys
from time import monotonic

from .collection import AXView, ReadRequest, _number, plan
from .core import SafeParser, check, decode


# Earlier macOS interpreters subtract a process-local epoch from monotonic().
_SHARED_MONOTONIC = sys.platform != "darwin" or sys.version_info >= (3, 10)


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


def _record(cls, data):
    check(type(data) is dict, "SHORTLIST_RECORD")
    try:
        return cls(**data)
    except TypeError:
        raise ValueError("SHORTLIST_FIELDS") from None


def _view(data):
    view = _record(AXView, data)
    check(type(view.frontmost) is bool and type(view.query_focused) is bool
          and all(type(v) is str and v.strip() for v in
                  (view.window_ref, view.tab_ref, view.publisher, view.surface))
          and all(v is None or (type(v) is str and v.strip()) for v in
                  (view.query, view.title, view.target_ref, view.screen_ref,
                   view.opened_from, view.version_ref)), "SHORTLIST_VIEW")
    return view


def _screen(data):
    from .targets import _fields

    check(type(data) is dict and data.keys() == {"search_view", "view", "cards"}
          and type(data["cards"]) is list, "SHORTLIST_SCREEN")
    # Validate the entire offline input, even if review will stop on an earlier screen.
    for row in data["cards"]:
        _fields(row, {"publisher", "title", "target_ref"})
    return _view(data["search_view"]), _view(data["view"]), data["cards"]


def _shortlist(raw, entered, *, as_json=False):
    from .headlines import HeadlineReview, ScreenPlan

    data = decode(raw)
    required = {"plans", "approved", "source_started", "batch_started", "source_seconds",
                "batch_seconds", "retries", "screens"}
    check(required <= data.keys() <= required | {"verified"}
          and all(type(data[k]) is list for k in ("plans", "approved", "screens"))
          and len(data["plans"]) == len(data["screens"]), "SHORTLIST_INPUT")
    starts = data["source_started"]
    check(_number(entered) and type(starts) is dict and _number(data["batch_started"])
          and data["batch_started"] <= entered
          and all(_number(v) and v <= entered for v in starts.values()), "SHORTLIST_START")
    proofs = data.pop("verified", [])
    check(type(proofs) is list and all(
        type(item) is list and len(item) == 4 and all(type(v) is str and v.strip() for v in item)
        for item in proofs), "SHORTLIST_PROOFS")
    verified = frozenset(map(tuple, proofs))
    for key in ("plans", "approved"):
        data[key] = [_record(ScreenPlan, p) for p in data[key]]
    screens = [_screen(item) for item in data.pop("screens")]

    last = entered

    def clock():
        nonlocal last
        now = monotonic()
        check(_number(now) and now >= last, "SHORTLIST_CLOCK")
        last = now
        return now

    review = HeadlineReview(**data, clock=clock)
    for position, (before, view, cards) in enumerate(screens):
        status = review.scan(position, search_view=before, observe=lambda: (view, cards))
        if status != "scanned":
            break
    report = review.finish(verified=verified)
    check(report["status"] != "INVALID_CLOCK", "SHORTLIST_CLOCK")
    report["offline_only"] = True
    if not as_json:
        return report
    # Large packets may expire during encoding. Check before the only write.
    encoded = json.dumps(report)
    if report["status"] == "review":
        check(clock() < min(data["batch_started"] + data["batch_seconds"],
                            min(starts.values()) + data["source_seconds"]), "SHORTLIST_TIMEOUT")
    return encoded


def shortlist(raw: bytes) -> dict:
    """Check a local metadata packet. Its fields do not confer permission."""
    return _shortlist(raw, monotonic())


def _local_command(parser, command):
    # Only a complete static review may leave the process. Never pass an
    # input path, pasted value or library traceback to the terminal.
    try:
        from .ax_input import plan_input, review_input
        from .screen_summary import ScreenPermissionError

        raw = sys.stdin.buffer.read()
        if command == "screen-plan":
            try:
                report = plan_input(raw)
            except ScreenPermissionError as error:
                parser.exit(1, f"SCREEN_PERMISSION at request {error.position}. No work dispatched.\n")
        else:
            report = review_input(raw)
        print(json.dumps(report, allow_nan=False))
    except KeyboardInterrupt:
        parser.exit(130, "Intake interrupted. No work dispatched.\n")
    except Exception:
        parser.exit(1, "Invalid intake plan. No work dispatched.\n")


def main():
    parser = SafeParser(
        prog="python -m trading_system", description=__doc__, allow_abbrev=False,
        epilog="Use screen-plan before a search, plan for known targets, "
               "match for one observed screen, shortlist for "
               "a timed metadata review and mapping-gaps for a complete static AX screen. "
               "Supply no file path or source material on the command line.")
    commands = {"plan": prepare, "match": match, "shortlist": shortlist}
    static = ("screen-plan", "mapping-gaps")
    parser.add_argument("command", choices=(*commands, *static))
    # An extra --help must not turn an invalid local review into a successful run.
    if len(sys.argv) > 2 and (any(arg in static for arg in sys.argv[1:])
                              or sys.argv[1] not in commands and sys.argv[1] != "--"):
        parser.error("ARGUMENTS")
    args = parser.parse_args()
    if args.command in static:
        return _local_command(parser, args.command)
    try:
        if args.command == "shortlist":
            if not _SHARED_MONOTONIC:
                parser.exit(1, "shortlist requires macOS Python 3.10+ across processes. "
                               "Use HeadlineReview in the original process.\n")
            # Parsing and stdin delays may consume time, never extend it.
            entered = monotonic()
            encoded = _shortlist(sys.stdin.buffer.read(), entered, as_json=True)
        else:
            encoded = json.dumps(commands[args.command](sys.stdin.buffer.read()))
        print(encoded)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        parser.exit(1, "Invalid intake plan. No work dispatched.\n")


if __name__ == "__main__":
    main()
