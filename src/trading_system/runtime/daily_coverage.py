"""One point-in-time identity and eligibility rule for Part 1 T16 observations."""
from __future__ import annotations

from ..core import decode, instant
from .daily_data import pin

KEYS = ("on", "id", "close")
FIELDS = ("symbol", "selection_ref", "rv_basis", "iv_mode", "overlay_version", "overlay_ref")


def series(settings, overlay, basis, iv_mode):
    """Weekly fit and forecast dates can roll without changing the interval definition."""
    return dict(
        symbol=settings["symbol"],
        selection_ref=pin(settings),
        rv_basis=basis,
        iv_mode=iv_mode,
        overlay_version=overlay["version"],
        overlay_ref=pin(overlay),
    )


def identity(card):
    return {k: card.get(k) for k in FIELDS}


def valid(scope):
    return (
        isinstance(scope, dict)
        and all(type(scope.get(k)) is str and scope[k].strip() for k in FIELDS)
        and scope["rv_basis"] in ("RV_5MIN", "RANGE_PROXY")
        and scope["iv_mode"] in ("ON", "OFF")
    )


def issue_scope(day, row):
    card, settings = row.get("card"), row["settings"]
    if not card:
        return None
    scope = identity(card)
    if (
        valid(scope)
        and row.get("day") == day == card.get("target")
        and row.get("symbol") == scope["symbol"] == settings["symbol"]
        and scope["selection_ref"] == pin(settings)
    ):
        return scope
    return None


def latest(days, records, selection_ref):
    """Use the last closed day's definition, with no jump over a malformed card."""
    for day in reversed(days):
        row = records.get(day)
        if row and row.get("card") and pin(row["settings"]) == selection_ref:
            return issue_scope(day, row)
    return None


def history(book, begin, last, at):
    """Read scoring views of mature labels without altering sealed receipts."""
    from .inputs import Feed
    from .outcomes import scoring_label

    feed = Feed(book)
    cutoff = instant(at).isoformat(timespec="microseconds")
    plan = book.latest("plan", at) or {}
    floor = plan.get("first") or (plan.get("initialization") or {}).get("through_exclusive")
    sql = """
        SELECT m.id, m.body, m.at, y.body, y.at, t.body, y.rowid FROM messages m
        LEFT JOIN labels y ON y.topic=m.topic AND y.id=m.id AND y.at<=?
        LEFT JOIN messages t ON t.topic='task' AND t.id=m.job AND t.at<=?
        WHERE m.topic='daily' AND m.id BETWEEN ? AND ? AND m.at<=? ORDER BY m.id
    """
    records, labels, warm = {}, {}, set()
    for day, raw, sent, outcome, received, task, rowid in book.conn.execute(
        sql, (cutoff, cutoff, begin, last, cutoff)
    ):
        row = decode(raw)
        if (
            (floor and day < floor)
            or row.get("initialization")
            or (task and decode(task).get("initialization"))
        ):
            warm.add(day)
        records[day] = row
        if outcome and row["issued"]:
            y = book.outcome("daily", rowid, received, outcome)
            if y is None:
                continue
            card = row["card"]
            if (
                row.get("day") == day == card.get("target")
                and row.get("symbol") == card.get("symbol") == row["settings"]["symbol"]
                and instant(sent) == instant(row["at"])
                and instant(sent)
                <= instant(y["observed_at"])
                <= instant(y.get("input_cutoff", y["available_at"]))
                <= instant(y["available_at"])
                <= instant(received)
            ):
                labels[day] = scoring_label(feed, row, y)
    return records, labels, warm


def observation(session, row, label, selection_ref):
    """Missing receipts occupy calendar positions and never count as misses."""
    day = session["session_date"]
    hits = dict.fromkeys(KEYS)
    item = dict(day=day, hits=hits)
    if not row:
        return dict(item, gap="NO_ACTIVATION")
    if pin(row["settings"]) != selection_ref:
        return dict(item, gap="OTHER_SELECTION")
    if not row["issued"]:
        return dict(item, gap="NO_ISSUE")
    scope = issue_scope(day, row)
    if not scope:
        return dict(item, gap="UNVERIFIED_INTERVAL_SCOPE")
    card = row["card"]
    if not (instant(card["at"]) <= instant(row["at"]) < instant(session["open_at"])):
        return dict(item, gap="ISSUE_CLOCK")
    if not label:
        return dict(item, gap="NO_MATURE_LABEL")
    for key in KEYS:
        band = (card["bands"].get(key) or {}).get("90")
        due = session["open_at" if key == "on" else "close_at"]
        if band and label[key] is not None and instant(due) <= instant(label["observed_at"]):
            hits[key] = band[0] <= label[key] <= band[1]
    return dict(item, scope=scope, evidence=pin([row["at"], card["version"], label]))


def matched(session, row, label, selection_ref, expected):
    item = observation(session, row, label, selection_ref)
    observed = item.pop("scope", None)
    if observed:
        item["scope_ref"] = pin(observed)
        if observed != expected:
            item.update(gap="OTHER_INTERVAL_SCOPE", hits=dict.fromkeys(KEYS))
    return item
