"""Exact, local card metadata from a single AX element. No UI, links opened or I/O."""
from __future__ import annotations

import re
from types import MappingProxyType
from typing import NamedTuple, Optional

from .core import check, digest


class AXNode(NamedTuple):
    element_ref: str
    in_sidebar: bool
    actions: tuple[str, ...]
    url: Optional[str]
    publisher: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None

    def __repr__(self):
        return "<local AX node>"


class Span(NamedTuple):
    """Approved half-open Python code point offsets into one exact description."""

    text_sha256: str
    publisher: tuple[int, int]
    title: tuple[int, int]

    def __repr__(self):
        return "<local AX spans>"


# Validate the literal authority, a nonempty path and optional query/fragment
# without normalizing, decoding, following or caching any observed URL.
_CHAR = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
_TAIL = rf"(?:{_CHAR}|[/?])*"
_LINK = re.compile(rf"https://(?:apple\.news|news\.apple\.com)/{_CHAR}(?:{_CHAR}|/)*"
                   rf"(?:\?{_TAIL})?(?:#{_TAIL})?")


def _text(value):
    if type(value) is not str or not value.strip():
        return False
    if value.isascii():
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _mapping(pairs):
    check(type(pairs) is tuple and pairs, "AX_FIELD_TABLE")
    result = {}
    for pair in pairs:
        check(type(pair) is tuple and len(pair) == 2 and all(map(_text, pair))
              and pair[0] not in result, "AX_FIELD_TABLE")
        result[pair[0]] = pair[1]
    return MappingProxyType(result)


def _actions(labels):
    check(type(labels) is tuple and labels and all(map(_text, labels)), "AX_FIELD_TABLE")
    names = frozenset(labels)
    check(len(names) == len(labels), "AX_FIELD_TABLE")
    return names


def _labels(node, span):
    if node.publisher is not None or node.title is not None:
        check(span is None and _text(node.publisher) and _text(node.title)
              and (node.description is None or _text(node.description)), "AX_LABELS")
        return node.publisher, node.title

    text = node.description
    check(type(span) is Span and len(span) == len(Span._fields)
          and type(text) is str and type(span.text_sha256) is str, "AX_SPAN")
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("AX_SPAN") from None
    check(span.text_sha256 == digest(raw), "AX_SPAN")
    for bounds in (span.publisher, span.title):
        check(type(bounds) is tuple and len(bounds) == 2 and all(type(i) is int for i in bounds)
              and 0 <= bounds[0] < bounds[1] <= len(text), "AX_SPAN")
    left, right = span.publisher
    start, end = span.title
    check(right <= start or end <= left, "AX_SPAN")
    publisher, title = text[left:right], text[start:end]
    check(publisher.strip() and title.strip(), "AX_SPAN")
    return publisher, title


class CardTable:
    """Independent spellings and resource bindings, confined to one batch and purpose."""

    __slots__ = ("_batch", "_state", "_publishers", "_share", "_save", "_links")

    def __init__(self, *, batch_ref: str, state_ref: str, publishers: tuple[tuple[str, str], ...],
                 share_actions: tuple[str, ...], save_actions: tuple[str, ...],
                 links: tuple[tuple[str, str], ...]):
        check(not hasattr(self, "_batch") and _text(batch_ref) and _text(state_ref), "AX_FIELD_TABLE")
        names, resources = _mapping(publishers), _mapping(links)
        share, save = _actions(share_actions), _actions(save_actions)
        check(share.isdisjoint(save) and all(_LINK.fullmatch(url) for url in resources),
              "AX_FIELD_TABLE")
        # Commit the whole checked table only after every entry has passed.
        object.__setattr__(self, "_batch", batch_ref)
        object.__setattr__(self, "_state", state_ref)
        object.__setattr__(self, "_publishers", names)
        object.__setattr__(self, "_share", share)
        object.__setattr__(self, "_save", save)
        object.__setattr__(self, "_links", resources)

    def __setattr__(self, name, value):
        raise AttributeError("AX_FIELD_TABLE")

    def __delattr__(self, name):
        raise AttributeError("AX_FIELD_TABLE")

    def _snapshot(self):
        """Keep the screen's own handle to the already checked immutable maps."""
        table = object.__new__(CardTable)
        for name in CardTable.__slots__:
            object.__setattr__(table, name, getattr(self, name))
        return table

    @property
    def batch_ref(self):
        return self._batch

    @property
    def state_ref(self):
        return self._state

    def fields(self, node: AXNode, span: Optional[Span] = None) -> dict:
        """Preserve the full title. The caller verifies the screen and any version."""
        return self._resolve(node, span)[1]

    def _resolve(self, node: AXNode, span: Optional[Span] = None):
        """Return the original publisher label alongside the mapped fields in one pass."""
        check(type(node) is AXNode and len(node) == len(AXNode._fields)
              and _text(node.element_ref) and type(node.in_sidebar) is bool,
              "AX_NODE")
        check(not node.in_sidebar, "AX_SIDEBAR")
        check(type(node.actions) is tuple and all(map(_text, node.actions))
              and not self._share.isdisjoint(node.actions)
              and not self._save.isdisjoint(node.actions), "AX_ACTIONS")
        check(type(node.url) is str and node.url in self._links, "AX_LINK")
        publisher, title = _labels(node, span)
        check(publisher in self._publishers, "AX_PUBLISHER")
        card = dict(publisher=self._publishers[publisher], title=title, target_ref=self._links[node.url])
        return publisher, card
