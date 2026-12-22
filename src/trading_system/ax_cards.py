"""One ordered screen of already observed AX fields. No GUI, URL resolution or storage."""
from __future__ import annotations

from typing import NamedTuple, Optional

from .ax_fields import AXNode, CardTable, Span, _text
from .core import check, digest


_CODES = frozenset(("AX_NODE", "AX_SIDEBAR", "AX_ACTIONS", "AX_LINK", "AX_LABELS",
                    "AX_SPAN", "AX_PUBLISHER", "AX_ORDER", "AX_EDITION", "AX_MAPPING"))


def _fault(error):
    if type(error) is ValueError and len(error.args) == 1:
        code = error.args[0]
        if type(code) is str and code in _CODES:
            return code
    return "AX_FIELDS"


class Element(NamedTuple):
    element_ref: str
    span: Optional[Span] = None
    edition: Optional[tuple[str, str, str, str]] = None

    def __repr__(self):
        return "<local element check>"


class ScreenPin(NamedTuple):
    """Independent context, card count and ordered element identities for this observation."""
    batch_ref: str
    state_ref: str
    capture_ref: str
    window_ref: str
    tab_ref: str
    publisher: str
    query: Optional[str]
    screen_ref: str
    total: int
    elements: tuple[Element, ...]

    def __repr__(self):
        return "<local screen check>"


def _same_scope(pin, table, view, batch, state):
    return (type(pin) is ScreenPin and len(pin) == len(ScreenPin._fields)
            and type(table) is CardTable
            and all(map(_text, (pin.batch_ref, pin.state_ref, pin.capture_ref, pin.window_ref,
                                pin.tab_ref, pin.publisher, pin.screen_ref)))
            and (pin.query is None or _text(pin.query))
            and pin.batch_ref == batch == table.batch_ref
            and pin.state_ref == state == table.state_ref
            and (pin.window_ref, pin.tab_ref, pin.publisher, pin.query, pin.screen_ref)
            == (view.window_ref, view.tab_ref, view.publisher, view.query, view.screen_ref)
            and type(pin.total) is int and pin.total > 0
            and type(pin.elements) is tuple and len(pin.elements) == pin.total)


def _convert(table, node, slot, seen, views):
    check(type(slot) is Element and len(slot) == len(Element._fields)
          and type(node) is AXNode and len(node) == len(AXNode._fields) and _text(slot.element_ref)
          and type(node.element_ref) is str and slot.element_ref == node.element_ref
          and slot.element_ref not in seen, "AX_ORDER")
    seen.add(slot.element_ref)
    label, card = table._resolve(node, slot.span)
    for field, original in (("publisher", label), ("target_ref", node.url)):
        key = (table.batch_ref, table.state_ref, field, digest(original.encode("utf-8")))
        views.bind_card_field(key, digest(card[field].encode("utf-8")))
    if slot.edition is not None:
        # A link alone never proves a version. No inferred revision or time.
        proof = slot.edition
        check(type(proof) is tuple and len(proof) == 4 and all(map(_text, proof))
              and proof[:3] == (card["publisher"], card["title"], card["target_ref"])
              and proof[3] not in (node.url, card["target_ref"]), "AX_EDITION")
        card["version_ref"] = proof[3]
    return card


def _invalid_source(rows):
    """Inspect only explicit built-ins. Never call a provider to decide whether it is empty."""
    kind = type(rows)
    if kind is list or kind is tuple:
        return not rows
    return rows is None or any(kind is t for t in (
        bool, int, float, complex, str, bytes, bytearray, memoryview, dict, set, frozenset, range))


class AXCards:
    """Optional one-use input to the existing foreground operator.

    Only the dispatcher's guarded iterator touches nodes. Do not expose a
    generic iteration interface that could bypass the view and clock checks.
    """

    __slots__ = ("_pending", "_status", "_reason", "_position", "_count", "_spans", "_editions")

    def __init__(self, view, nodes, *, approved: ScreenPin, table: CardTable):
        check(not hasattr(self, "_pending"), "AX_CAPTURE_USED")
        checked = table._snapshot() if type(table) is CardTable else None
        self._pending = view, nodes, approved, checked
        self._status, self._reason, self._position = "unused", None, None
        self._count = self._spans = self._editions = 0

    def __getstate__(self):
        raise TypeError("LOCAL_AX_CARDS")

    def summary(self):
        """Counts only. Consult the full work order for success, scope and timeout."""
        return dict(status=self._status, reason=self._reason, position=self._position,
                    checked=self._count, spans=self._spans, editions=self._editions,
                    coverage_verified=False, delivered=False)

    def _reject(self, reason, position=None):
        self._status, self._reason, self._position = "gap", reason, position
        raise ValueError(reason) from None

    def _items(self, view, views, batch, state, read):
        check(self._pending is not None, "AX_CAPTURE_USED")
        expected, nodes, pin, table = self._pending
        self._pending = None
        self._status = "interrupted"
        if expected is not view or not _same_scope(pin, table, view, batch, state):
            self._reject("AX_SCOPE")
        if not views.reserve_capture(pin.capture_ref):
            self._reject("AX_CAPTURE_USED")
        if _invalid_source(nodes):
            self._reject("AX_COUNT", 0)
        if (type(nodes) is list or type(nodes) is tuple) and len(nodes) != pin.total:
            # The supplied header already proves this cannot be a complete screen.
            self._reject("AX_COUNT", min(len(nodes), pin.total))
        # Check the header immediately. Waiting for the first iteration can
        # turn an invalid observation at expiry into an ordinary timeout.
        return self._rows(pin, table, nodes, views, read)

    def _rows(self, pin, table, nodes, views, read):
        seen = set()
        for i, node in enumerate(read(nodes, pin.total)):
            if i >= pin.total:
                self._reject("AX_COUNT", i)
            try:
                card = _convert(table, node, pin.elements[i], seen, views)
            except ValueError as error:
                self._reject(_fault(error), i)
            self._count += 1
            self._spans += int(pin.elements[i].span is not None)
            self._editions += int("version_ref" in card)
            yield card
        if self._count != pin.total:
            self._reject("AX_COUNT", self._count)
        self._status = "fields_checked"


def _items(cards, view, views, batch, state, read):
    if type(cards) is AXCards:
        return cards._items(view, views, batch, state, read)
    check(not _invalid_source(cards), "AX_CARDS")
    return read(cards, None)
