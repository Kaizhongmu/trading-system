"""Local mapping review for an already authorized, complete static AX capture only.

No actions, provider callbacks, saved tables, changes, approved mappings, or dispatch.
The only outputs are positions inside this one screen and fixed diagnostic codes.
"""
from __future__ import annotations

from .ax_fields import _LINK, _labels, _text
from .ax_inventory import _inventory


def _disputes(records):
    """Compare observed fields and independent claims only within one resource."""
    conflicts = []
    for entries in records.values():
        if len(entries) < 2:
            continue
        # Unknown spellings are not evidence that two publishers differ.
        # A claim may contradict other evidence, never supply a mapping.
        names, titles, targets, versions = set(), set(), set(), set()
        for i, name, title, target, proof in entries:
            for values, observed in ((names, name), (titles, title), (targets, target)):
                if observed is not None:
                    values.add(observed)
            if proof is not None:
                names.add(proof[0])
                titles.add(proof[1])
                targets.add(proof[2])
            versions.add(proof[3] if proof is not None else None)
        if any(len(values) > 1 for values in (names, titles, targets, versions)):
            conflicts.extend(e[0] for e in entries)
    return tuple(sorted(conflicts))


def mapping_gaps(request, *, approved, view, capture_ref, pin, nodes, table):
    """Only the independent reviewer may compare these positions with the original."""
    source = _inventory(request, approved=approved, view=view, capture_ref=capture_ref,
                        pin=pin, nodes=nodes, table=table)
    links, labels, issues, records = {}, {}, {}, {}

    def issue(code):
        issues.setdefault(code, []).append(i)

    for i, (node, slot) in enumerate(source.rows):
        if node.in_sidebar:
            issue("AX_SIDEBAR")
            continue
        if (not all(map(_text, node.actions)) or source.share.isdisjoint(node.actions)
                or source.save.isdisjoint(node.actions)):
            issue("AX_ACTIONS")
            continue

        # Check both lookups on the same row. One unknown link cannot mask
        # the missing publisher for this row, or failures on later rows.
        target = name = title = identity = None
        if node.url is None or not node.url.strip():
            issue("AX_LINK_MISSING")
        elif not _LINK.fullmatch(node.url):
            issue("AX_LINK_UNSUPPORTED")
        else:
            target = source.links.get(node.url)
            if target is None:
                links.setdefault(node.url, []).append(i)
                issue("AX_LINK_UNMAPPED")
                identity = "url", node.url
            else:
                identity = "target", target
        try:
            label, title = _labels(node, slot.span)
        except ValueError as exc:
            issue("AX_SPAN" if exc.args == ("AX_SPAN",) else "AX_LABELS")
        else:
            name = source.publishers.get(label)
            if name is None:
                labels.setdefault(label, []).append(i)
                issue("AX_PUBLISHER_UNMAPPED")

        edition = slot.edition
        if edition is None:
            issue("AX_EDITION_UNKNOWN")
        else:
            p, h, ref, version = edition
            if (not all(map(_text, edition)) or version in (node.url, ref, target)
                    or any(actual is not None and actual != expected
                           for actual, expected in ((name, p), (title, h), (target, ref)))):
                issue("AX_EDITION")
        if identity is not None:
            records.setdefault(identity, []).append(
                (i, name, title, target, edition))
    conflicts = _disputes(records)
    if conflicts:
        issues["AX_CONFLICT"] = conflicts
    return dict(status="review_only", checked=len(source.rows),
                links=tuple(map(tuple, links.values())), publishers=tuple(map(tuple, labels.values())),
                issues={code: tuple(pos) for code, pos in issues.items()},
                coverage_verified=False, delivered=False, authorized=False)
