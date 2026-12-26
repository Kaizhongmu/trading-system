"""A premarket worker. It can propose a card but never authorize an opening."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from ..core import ET, check, instant
from . import approved_source as source, connections, prior_producer
from .clock import et
from .outcomes import bind

TOPIC = "prior_draft"


def _draft(loc, day, symbol, version):
    return Path(loc["outbox"]) / (day + "." + symbol + "." + version + ".json")


def _visible(home, v):
    if v["status"] != "REVIEW_REQUIRED":
        return v
    try:
        day, version = v["day"], v["version"]
        config = connections.private_config(home, prior_producer.CONFIG)
        check(version in config.get(day, {}), "PRIOR_INPUT_REVOKED")
        loc = config[day][version]
        check(bind(loc) == v["config_ref"] and loc["input_pin"] == v["input_pin"], "PRIOR_INPUT_REVOKED")
        source.private_read(Path(loc["source"]), v["input_pin"])
        packet = source._read(
            _draft(loc, day, v["symbol"], version), v["draft_pin"], missing="PRIOR_DRAFT_MISSING"
        )
        check(
            packet["prior"] == v["prior"]
            and packet["sources"] == v["sources"]
            and packet["input_pin"] == v["input_pin"]
            and packet["version"] == version
            and packet["envelope"]["generated_at"] == v["at"],
            "PRIOR_DRAFT_CONFLICT",
        )
        return v
    except source.ERRORS as exc:
        reason = source.reason(exc)
        return dict(
            v,
            status="BLOCKED",
            prior=None,
            prior_card_id=None,
            sources=None,
            gaps=[
                reason
                if reason in ("PRIOR_INPUT_REVOKED", "PRIOR_DRAFT_MISSING")
                else "PRIOR_DRAFT_CONFLICT"
            ],
        )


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
            removed = version == "v2" and version not in choices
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
                        if name == "outbox":
                            signature.append(_state(_draft(loc, day, settings["symbol"], version)))
            if self.seen.get(identity) == signature:
                continue
            previous = next(
                (
                    v
                    for _, v, _ in e.b.rows(
                        TOPIC, at, descending=True, after=et(day, "00:00").isoformat()
                    )
                    if (v["day"], v["version"], v["selection"]) == identity
                ),
                None,
            )
            if removed and not previous:
                self.seen[identity] = signature
                continue
            proposal = None
            if version in choices:
                proposal = prior_producer.produce(
                    self.home, settings, e.dates[day], at, e.b.mode, clock=e.clock, version=version
                )
            if not proposal:
                gap = "PRIOR_INPUT_REVOKED" if removed else "PRIOR_V1_MISSING" if choices else missing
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
                config_ref=bind(loc) if isinstance(loc, dict) else None,
                observed_at=finished.isoformat(),
                orders=False,
                valid_until=et(day, "09:00").isoformat(),
            )
            if previous and all(
                previous.get(k) == record.get(k)
                for k in ("status", "gaps", "input_pin", "draft_pin", "prior_card_id", "config_ref")
            ):
                continue
            key = bind([identity, record])
            e.b.once(TOPIC + "/" + key, record["observed_at"], lambda: e.b.send(TOPIC, key, record))
            output.append(record)
        return output


def released_draft(book, row):
    """Link an archived READY message to a locally observed proposal, never authorize one."""
    env = row["prior_envelope"]
    day, version = row["day"], row["version"]
    identity = (day, version, bind(row["settings"]))
    cutoff = instant(env["generated_at"])
    if cutoff > instant(row["received_at"]) or cutoff > instant(row["at"]):
        return None
    start = et(day, "00:00").isoformat()
    for key, rec, _ in book.rows(TOPIC, env["generated_at"], after=start, descending=True):
        if (rec.get("day"), rec.get("version"), rec.get("selection")) != identity:
            continue
        # Only the last state known when the reviewer issued READY can match.
        # Never fall through a withdrawal to an old, superficially identical card.
        if (
            rec["status"] != "REVIEW_REQUIRED"
            or rec.get("draft_pin") not in env["input_snapshot_refs"]
            or not source._pin(rec.get("draft_pin"))
            or not source._pin(rec.get("input_pin"))
            or key != bind([identity, rec])
            or rec["issued"] is not False
            or rec["production"] is not False
            or rec["symbol"] != row["symbol"]
            or rec["prior_card_id"] != row["prior"]["prior_card_id"]
            or rec["prior"] != row["prior"]
            or not instant(rec["at"])
            <= instant(rec["observed_at"])
            <= cutoff
            < instant(rec["valid_until"])
        ):
            return None
        t = instant(rec["observed_at"]).isoformat(timespec="microseconds")
        if not book.conn.execute(
            "SELECT 1 FROM messages WHERE topic=? AND id=? AND at=? AND version=?",
            (TOPIC, key, t, bind([TOPIC, key, t, rec])),
        ).fetchone():
            return None
        s = row["sources"]
        if rec["sources"] != dict(
            weekly_receipt=row["weekly_receipt"],
            baseline_id=row["prior"]["baseline_id"],
            cutoff_at=s["batch"]["as_of"],
            page2_digest=s["delivery"]["page2"]["snapshot_hash"],
            events_digest=s["delivery"]["events"]["snapshot_hash"],
            coverage_digest=s["coverage_digest"],
            event_count=len(s["records"]),
            previous_close_digest=s["previous_close_digest"],
            band_pin=s["band_pin"],
            reviewed_digest=row["reviewed_digest"],
            agent3_digest=s["review"]["snapshot_hash"],
        ):
            return None
        return dict(
            draft_pin=rec["draft_pin"],
            input_pin=rec["input_pin"],
            prior_card_id=rec["prior_card_id"],
            version=version,
            created_at=rec["at"],
            observed_at=rec["observed_at"],
            released_at=env["generated_at"],
            message_id=env["message_id"],
            received_at=row["received_at"],
        )
    return None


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
    return [_visible(book.root.parent, choices[k]) for k in sorted(choices)]
