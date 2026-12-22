"""Validate one static, independently approved screen before diagnosing local mapping gaps."""
from __future__ import annotations

from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Mapping

from .ax_cards import Element, ScreenPin
from .ax_fields import AXNode, CardTable, Span, _LINK, _actions, _mapping, _text
from .collection import AXView
from .core import check
from .headlines import ScreenPlan
from .screen_plan import ScreenRequest
from .targets import _results_surface


@dataclass(frozen=True, repr=False)
class AuditTable:
    """An empty mapping here means nothing has yet been verified for that column."""

    batch_ref: str
    state_ref: str
    publishers: tuple[tuple[str, str], ...]
    share_actions: tuple[str, ...]
    save_actions: tuple[str, ...]
    links: tuple[tuple[str, str], ...]


@dataclass(frozen=True, repr=False)
class _Inventory:
    publishers: Mapping[str, str]
    links: Mapping[str, str]
    share: frozenset[str]
    save: frozenset[str]
    rows: tuple[tuple[AXNode, Element], ...]

    def __getstate__(self):
        raise TypeError("LOCAL_AX_INVENTORY")


def _fields(value, cls):
    # Copying a sparse dict can compare colliding keys. Snapshot pairs first.
    check(type(value) is cls and type(vars(value)) is dict, "AX_SHAPE")
    items = tuple(vars(value).items())
    check(all(type(key) is str for key, _ in items), "AX_SHAPE")
    data = dict(items)
    check(data.keys() == {f.name for f in fields(cls)}, "AX_SHAPE")
    return data


def _request(value):
    request = _fields(value, ScreenRequest)
    plan = _fields(request["plan"], ScreenPlan)
    check(all(map(_text, plan.values())) and _text(request["batch_ref"])
          and _text(request["action"]) and request["action"] in ("search", "rescan")
          and request["after"] is None
          and (request["shared_ref"] is None or _text(request["shared_ref"])), "AX_PERMISSION")
    request["plan"] = ScreenPlan(**plan)
    return ScreenRequest(**request)


def _named(value, cls):
    return type(value) is cls and len(value) == len(cls._fields)


def _scope(request, view, capture_ref, pin):
    plan = request.plan
    check(_named(pin, ScreenPin) and _text(capture_ref) and all(map(_text, pin[:8]))
          and pin[:7] == (request.batch_ref, plan.state_ref, capture_ref, plan.window_ref,
                          plan.tab_ref, plan.publisher, plan.query)
          and pin.screen_ref != request.shared_ref, "AX_SCOPE")
    surface = AXView(**_fields(view, AXView))
    check(all(map(_text, (surface.window_ref, surface.tab_ref, surface.publisher, surface.surface,
                          surface.screen_ref, surface.query)))
          and _results_surface(surface, window=plan.window_ref, tab=plan.tab_ref,
                               publisher=plan.publisher, query=plan.query, screen=pin.screen_ref),
          "AX_SURFACE")


def _optional_mapping(pairs):
    return MappingProxyType({}) if type(pairs) is tuple and not pairs else _mapping(pairs)


def _maps(table, batch, state):
    if type(table) is CardTable:
        try:
            snapshot = table._snapshot()
        except AttributeError:
            raise ValueError("AX_FIELD_TABLE") from None
        check(_text(snapshot.batch_ref) and _text(snapshot.state_ref)
              and (snapshot.batch_ref, snapshot.state_ref) == (batch, state), "AX_SCOPE")
        return snapshot._publishers, snapshot._links, snapshot._share, snapshot._save

    data = _fields(table, AuditTable)
    check(_text(data["batch_ref"]) and _text(data["state_ref"])
          and (data["batch_ref"], data["state_ref"]) == (batch, state), "AX_SCOPE")
    names = _optional_mapping(data["publishers"])
    links = _optional_mapping(data["links"])
    share, save = _actions(data["share_actions"]), _actions(data["save_actions"])
    check(share.isdisjoint(save) and all(_LINK.fullmatch(url) for url in links), "AX_FIELD_TABLE")
    return names, links, share, save


def _row(node, slot, seen):
    check(_named(node, AXNode) and _named(slot, Element) and _text(node.element_ref)
          and _text(slot.element_ref) and node.element_ref == slot.element_ref
          and slot.element_ref not in seen, "AX_ORDER")
    seen.add(slot.element_ref)
    # Missing values and contradictory evidence belong to the position-level
    # diagnostic. Ill-typed containers or scalars invalidate the whole screen.
    check(type(node.in_sidebar) is bool and type(node.actions) is tuple
          and all(type(action) is str for action in node.actions)
          and all(v is None or type(v) is str for v in node[3:]), "AX_NODE")
    span, edition = slot.span, slot.edition
    if span is not None:
        check(_named(span, Span) and type(span.text_sha256) is str, "AX_SPAN")
        for bounds in (span.publisher, span.title):
            check(type(bounds) is tuple and len(bounds) == 2
                  and all(type(i) is int for i in bounds), "AX_SPAN")
    if edition is not None:
        check(type(edition) is tuple and len(edition) == 4
              and all(type(v) is str for v in edition), "AX_EDITION")


def _inventory(request, *, approved, view, capture_ref, pin, nodes, table):
    """No application callbacks, iterator consumption, searches or approval inference."""
    check(request is not approved, "AX_PERMISSION")
    request = _request(request)
    check(request == _request(approved), "AX_PERMISSION")
    _scope(request, view, capture_ref, pin)
    check(type(nodes) is tuple and type(pin.elements) is tuple and type(pin.total) is int
          and len(nodes) == len(pin.elements) == pin.total > 0, "AX_COUNT")
    maps = _maps(table, request.batch_ref, request.plan.state_ref)
    seen, rows = set(), []
    for node, slot in zip(nodes, pin.elements):
        _row(node, slot, seen)
        rows.append((node, slot))
    return _Inventory(*maps, tuple(rows))
