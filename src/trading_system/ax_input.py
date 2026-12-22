"""Decode a local draft plan or an authorized static mapping review. No file, time or provider access."""
from __future__ import annotations

from .ax_cards import Element, ScreenPin
from .ax_fields import AXNode, Span
from .ax_gaps import mapping_gaps
from .ax_inventory import AuditTable
from .collection import AXView
from .core import check, decode
from .headlines import ScreenPlan
from .screen_plan import ScreenRequest


def _unicode(item):
    """Strict UTF-8 decoding of raw bytes alone cannot check JSON escapes."""
    if type(item) is str:
        item.encode("utf-8")
    elif type(item) is list:
        for value in item:
            _unicode(value)
    elif type(item) is dict:
        for key, value in item.items():
            _unicode(key)
            _unicode(value)


def _array(value, make=None):
    check(type(value) is list, "AX_INPUT")
    if make is None:
        return tuple(value)
    return tuple(make(row) for row in value)


def _record(cls, obj, **conversions):
    """Use the original constructors for mandatory fields and allowed defaults."""
    check(type(obj) is dict, "AX_INPUT")
    for key, make in conversions.items():
        if key in obj and obj[key] is not None:
            obj[key] = make(obj[key])
    return cls(**obj)


def _request(data):
    return _record(ScreenRequest, data, plan=lambda p: _record(ScreenPlan, p))


def _element(data):
    def span(obj):
        return _record(Span, obj, publisher=_array, title=_array)

    return _record(Element, data, span=span, edition=_array)


def _table(data):
    def pairs(rows):
        return _array(rows, _array)

    return _record(AuditTable, data, publishers=pairs, links=pairs,
                   share_actions=_array, save_actions=_array)


def plan_input(raw: bytes) -> dict:
    """Compile requests only. Never pass actual observations into a draft plan."""
    from .screen_summary import ScreenPermissionError, screen_summary

    try:
        check(type(raw) is bytes, "SCREEN_INPUT")
        data = decode(raw)
        required = {"requests", "approved", "batch_ref", "draft", "untouched", "no_retries"}
        check(required <= data.keys() <= required | {"independent", "unstarted"}, "SCREEN_INPUT")
        _unicode(data)
        for key in ("requests", "approved"):
            data[key] = _array(data[key], _request)
        return screen_summary(**data)
    except ScreenPermissionError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("SCREEN_INPUT") from None


def review_input(raw: bytes) -> dict:
    """No forwarding of input identifiers, exception details or partial results."""
    try:
        check(type(raw) is bytes, "AX_INPUT")
        data = decode(raw)
        check(data.keys() == {"request", "approved", "view", "capture_ref", "pin", "nodes", "table"},
              "AX_INPUT")
        _unicode(data)
        check(type(data["view"]) is dict and data["view"].get("query_focused") is False,
              "AX_INPUT")
        return mapping_gaps(
            _request(data["request"]), approved=_request(data["approved"]),
            view=_record(AXView, data["view"]), capture_ref=data["capture_ref"],
            pin=_record(ScreenPin, data["pin"], elements=lambda rows: _array(rows, _element)),
            nodes=_array(data["nodes"], lambda n: _record(AXNode, n, actions=_array)),
            table=_table(data["table"]))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("AX_INPUT") from None
