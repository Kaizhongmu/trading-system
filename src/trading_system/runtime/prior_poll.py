"""A premarket worker. It can propose a card but never authorize an opening."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from ..core import ET, check, instant
from . import approved_source as source, connections, prior_producer
from .clock import et
from .outcomes import bind

TOPIC = "prior_draft"


def _state(p):
    try:
        r = p.lstat()
        return r.st_dev, r.st_ino, r.st_size, r.st_ctime_ns
    except OSError:
        return None


class PriorPoll:
    def __init__(self, home):
        self.home = home
        self.last = None
        self.seen = {}

    def tick(self, e, current, settings):
        now = current.astimezone(ET)
        day = now.date().isoformat()
        if not e.dates[day]["open_at"] or not et(day, "07:10") <= now < et(day, "09:00"):
            return []
        check(e.b.mode in ("local", "fixture") and (e.b.mode == "local") == bool(e.clock), "PRIOR_MODE")
        if self.last and now - self.last < timedelta(seconds=2):
            return []
        self.last = now
        path = self.home / prior_producer.CONFIG
        try:
            cfg = connections.private_config(self.home, prior_producer.CONFIG)
            if day in cfg:
                choices = cfg[day]
                check(
                    isinstance(choices, dict) and choices and set(choices) <= {"v1", "v2"}, "PRIOR_CONFIG"
                )
            else:
                choices = {}
            missing = "PRIOR_DATE_MISSING"
        except source.ERRORS:
            choices = {}
            missing = "PRIOR_CONFIG" if _state(path) else "PRIOR_PROFILE_MISSING"
        output = []
        for version in ("v1", "v2") if now >= et(day, "08:30") else ("v1",):
            if version == "v2" and version not in choices:
                continue
            seen_at = e.clock().astimezone(ET) if e.clock else now
            if seen_at >= et(day, "09:00"):
                break
            at = seen_at.isoformat()
            identity = (day, version, bind(settings))
            signature = [_state(path)]
            loc = choices.get(version)
            if isinstance(loc, dict):
                for name in ("source", "outbox"):
                    v = loc.get(name)
                    if type(v) is str and v.startswith("/") and "\x00" not in v:
                        signature.append(_state(Path(v)))
            if self.seen.get(identity) == signature:
                continue
            proposal = None
            if version in choices:
                proposal = prior_producer.produce(
                    self.home, settings, e.dates[day], at, e.b.mode, clock=e.clock, version=version
                )
            if not proposal:
                gap = "PRIOR_V1_MISSING" if choices else missing
                proposal = dict(
                    symbol=settings["symbol"],
                    day=day,
                    version=version,
                    at=at,
                    gaps=[gap],
                    status="BLOCKED",
                    issued=False,
                    orders=False,
                    production=False,
                    day_credit=0,
                )
            if "PRIOR_CLOCK" not in proposal["gaps"]:
                self.seen[identity] = signature
            finished = e.clock().astimezone(ET) if e.clock else now
            if finished >= et(day, "09:00"):
                break
            # Restoring an existing draft must not move its first local receipt
            # to the older packet timestamp, nor create duplicate commands.
            record = dict(
                proposal,
                selection=identity[2],
                observed_at=finished.isoformat(),
                orders=False,
                valid_until=et(day, "09:00").isoformat(),
            )
            previous = next(
                (
                    v
                    for _, v, _ in e.b.rows(
                        TOPIC, record["observed_at"], descending=True, after=et(day, "00:00").isoformat()
                    )
                    if (v["day"], v["version"], v["selection"]) == identity
                ),
                None,
            )
            if previous and all(
                previous.get(k) == record.get(k)
                for k in ("status", "gaps", "input_pin", "draft_pin", "prior_card_id")
            ):
                continue
            key = bind([identity, record])
            e.b.once(TOPIC + "/" + key, record["observed_at"], lambda: e.b.send(TOPIC, key, record))
            output.append(record)
        return output


def current(book, settings, day, at):
    if not settings or instant(at) >= et(day, "09:00"):
        return []
    choices = {}
    for _, v, _ in book.rows(TOPIC, at, after=et(day, "00:00").isoformat(), descending=True):
        if (
            v["day"] == day
            and v["symbol"] == settings["symbol"]
            and v["selection"] == bind(settings)
            and v["issued"] is False
            and v["production"] is False
            and instant(v["at"]) <= instant(v["observed_at"]) <= instant(at) < instant(v["valid_until"])
        ):
            choices.setdefault(v["version"], v)
    return [choices[k] for k in sorted(choices)]
