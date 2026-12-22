"""Passive operator hints. Only the original work order can authorize its next action."""


def _hint(action, source, **fields):
    return dict(action=action, source=source, authorized=False, coverage_verified=False,
                delivered=False, **fields)


def _prompt(book):
    """Read under the publisher lock. Never advance time, reconcile or issue a ticket."""
    if book._fault:
        return _hint("finish", None, halted=True)
    source = len(book._blocks)
    packet, series = book._packet, book._series
    if packet is None:
        if source == len(book._sources):
            return _hint("finish", None)
        return _hint("begin", source, screens=book._sources[source])
    if book._status in ("SOURCE_TIMEOUT", "NO_VERIFIED_GROUP"):
        return _hint("finish_source", source)
    if series is None:
        # Use the same physical cursor as HeadlineReview.scan, before sealing drops it.
        index = len(packet._screens)
        if index == len(book._current):
            return _hint("sequence", source)
        screen = book._current[index]
        return _hint("scan", source, screen=screen, kind=book._actions[screen],
                     requests=book._groups[screen])

    if series._live is not None:
        # The caller still needs the original, unmodified handle and a fresh ready check.
        _, positions, stage, attempt = series._live
        return _hint("ticket", source, positions=positions, stage=stage, attempt=attempt)
    if not series._idle():
        # A retry, conflict or timeout can change what take actually returns.
        return _hint("take", source)
    index = len(series._inspections)
    if index < len(series._scopes):
        return _hint("inspect", source, positions=series._scopes[index])
    return _hint("finish_source", source)
