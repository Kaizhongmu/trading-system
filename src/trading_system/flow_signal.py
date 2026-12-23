"""Six-minute signed trade flow over closed five-second buckets, not order-book OFI."""
from collections import Counter, deque
from math import fsum, isfinite

SLOTS = range(384, 4609, 24)
_WINDOW = 72


def _number(x):
    return type(x) in (int, float) and isfinite(x)


def _bucket(row, price):
    """Return dollars, unsigned midpoint dollars, and midpoint-valued net shares."""
    if not isinstance(row, dict):
        return None
    try:
        n, total = row["n_trades"], row["trading_volume"]
        midpoint, net = row["midpoint_volume"], row["signed_volume"]
        if (type(n) is not int or not 0 <= n < 2**31 or not _number(price) or price <= 0
                or not _number(total) or not _number(midpoint) or not 0 <= midpoint <= total):
            return None
        if n == 0 and net is None:
            net = 0
        if (not _number(net) or (n == 0) != (total == 0)
                or (midpoint == total and net != 0)):
            return None
        value = price * net
        if isfinite(value):
            return total, midpoint, value
    except (KeyError, OverflowError):
        return None
    return None


def signal(rows, mid):
    """Use aligned sequences, stopping at the last whole slot in the safe price prefix.

    Diagnostics count exactly one outcome per attempted slot. A zero from offsetting
    signed trades is valid; no trades or only unsigned trades yield no flag.
    """
    flags, counts = {}, Counter()
    window = deque(maxlen=_WINDOW)
    start = SLOTS.start - _WINDOW
    for t in SLOTS:
        if t > len(mid):
            break
        if t > len(rows):
            counts["TRUNCATED"] += 1
            continue
        for i in range(start, t):
            window.append(_bucket(rows[i], mid[i]))
        start = t
        if None in window:
            counts["INVALID"] += 1
            continue
        try:
            total, midpoint, net = map(fsum, zip(*window))
        except OverflowError:
            counts["OVERFLOW"] += 1
            continue
        if total == 0:
            counts["EMPTY"] += 1
        elif total == midpoint:
            counts["MIDPOINT_ONLY"] += 1
        else:
            flags[t] = net > 0
            counts["VALID_POSITIVE" if net > 0 else "VALID_NEGATIVE" if net < 0
                   else "VALID_ZERO"] += 1
    return flags, dict(counts)
