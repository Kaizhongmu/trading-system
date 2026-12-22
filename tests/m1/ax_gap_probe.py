"""Offline first-error replay on a static tuple. No capture, retry or elapsed-time claim."""
from dataclasses import replace
import json

from trading_system.ax_cards import Element, ScreenPin, _convert
from trading_system.ax_fields import AXNode, CardTable, Span
from trading_system.ax_gaps import mapping_gaps
from trading_system.collection import _ObservedViews
from trading_system.core import check, digest
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_ax_cards import OPTIONS
    from .test_headlines import FIRST, VIEW
else:
    from test_ax_cards import OPTIONS
    from test_headlines import FIRST, VIEW


# The final occurrence of the first label uses an independently pinned span.
_DIRECT = (("b", "L0"), ("c", "L1"), ("d", "P"), ("e", "L0"),
           ("c", "L1"), ("d", "P"), ("e", "L0"))
_LAST = AXNode("7", False, ("post", "keep"), "https://apple.news/b", description="L0·hb")
_NODES = tuple(AXNode(str(i), False, ("post", "keep"), "https://apple.news/" + k, name, "h" + k)
               for i, (k, name) in enumerate(_DIRECT)) + (_LAST,)
_PIN = ScreenPin("batch", "s", "capture", "w", "tab", "p", "q", "frame", 8,
                 tuple(Element(str(k)) for k in range(7))
                 + (Element("7", Span(digest("L0·hb".encode()), (0, 2), (3, 5))),))

# Independent manual key. Never derive a mapping from diagnostic positions.
_LINKS = tuple(("https://apple.news/" + k, "t" + k) for k in "bcde")
_LABELS = (("L0", "p0"), ("L1", "p1"))
_EXPECTED = (("p0", "hb", "tb"), ("p1", "hc", "tc"), ("p", "hd", "td"), ("p0", "he", "te"),
             ("p1", "hc", "tc"), ("p", "hd", "td"), ("p0", "he", "te"), ("p0", "hb", "tb"))
_STEPS = ((0, 0), (1, 0), (1, 1), (2, 1), (2, 2), (3, 2), (4, 2))
_FIRST_ERRORS = ((1, "AX_LINK"), (1, "AX_PUBLISHER"), (2, "AX_LINK"),
                 (2, "AX_PUBLISHER"), (3, "AX_LINK"), (4, "AX_LINK"), (8, None))


def _sheet(nlinks, nlabels):
    return CardTable(**dict(OPTIONS, links=OPTIONS["links"] + _LINKS[:nlinks],
                            publishers=OPTIONS["publishers"] + _LABELS[:nlabels]))


def _fields(table, pin=_PIN):
    seen, views, rows = set(), _ObservedViews(), []
    for i, node in enumerate(_NODES):
        try:
            row = _convert(table, node, pin.elements[i], seen, views)
        except ValueError as error:
            return i + 1, str(error)
        proof = pin.elements[i].edition
        check(row.get("version_ref") == (proof[3] if proof else None), "VERSION")
        rows.append((row["publisher"], row["title"], row["target_ref"]))
    check(tuple(rows) == _EXPECTED, "FIELD_IDENTITY")
    return len(rows), None


def _review(table, pin=_PIN):
    request = ScreenRequest(FIRST, "batch", "search")
    approved = ScreenRequest(replace(FIRST), "batch", "search")
    report = mapping_gaps(request, approved=approved, view=replace(VIEW), capture_ref="capture",
                          pin=pin, nodes=_NODES, table=table)
    check(report["status"] == "review_only" and report["checked"] == 8
          and all(report[k] is False for k in ("coverage_verified", "delivered", "authorized")),
          "LOCAL_ONLY")
    return report


def compare(missing=6):
    """Count diagnostic positions separately from conversion attempts.

    The inventory's structural checks and cross-row comparisons are additional work.
    """
    check(type(missing) is int and missing in (0, 1, 6), "CASE")
    # Each new static sheet addresses only the preceding first error.
    start = len(_STEPS) - missing - 1
    replay = tuple(_fields(_sheet(*step)) for step in _STEPS[start:])
    check(replay == _FIRST_ERRORS[start:], "FIRST_ERRORS")
    report = _review(_sheet(*_STEPS[start]))
    links = {0: (), 1: ((3, 6),), 6: ((0, 7), (1, 4), (2, 5), (3, 6))}[missing]
    labels = ((0, 3, 6, 7), (1, 4)) if missing == 6 else ()
    issues = {"AX_EDITION_UNKNOWN": tuple(range(8))}
    if missing:
        issues["AX_LINK_UNMAPPED"] = tuple(range(8)) if missing == 6 else (3, 6)
    if missing == 6:
        issues["AX_PUBLISHER_UNMAPPED"] = (0, 1, 3, 4, 6, 7)
    check((report["links"], report["publishers"], report["issues"]) == (links, labels, issues),
          "HAND_REVIEW")
    # The review cannot supply the completed table or waive the final full conversion.
    final, error = _fields(_sheet(4, 2))
    check(error is None and final == 8, "INDEPENDENT_CHECK")
    return dict(first_error_passes=len(replay), first_error_rows=sum(n for n, _ in replay),
                diagnostic_rows=report["checked"], full_field_rows=final,
                link_reviews=len(links), label_reviews=len(labels),
                unknown_versions=len(report["issues"]["AX_EDITION_UNKNOWN"]))


if __name__ == "__main__":
    print(json.dumps({n: compare(n) for n in (0, 1, 6)}, sort_keys=True))
