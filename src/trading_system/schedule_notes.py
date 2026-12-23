"""Separate post-run archive reconciliation. Never supplies training or signals."""
from __future__ import annotations

from datetime import timedelta

from . import replay_clock, replay_news, system_replay
from .core import ET, canonical, check, decode, digest, instant


class _Review(replay_news.Index):
    def __init__(self, rows, observed):
        super().__init__((),(),())
        self.items = []
        for row in rows:
            stamp = instant(row["publication"]).astimezone(ET)
            check(row["version_available_at"] is None and stamp.second==stamp.microsecond==0
                  and stamp + timedelta(minutes=1) <= instant(row["observed"]) <= instant(observed)
                  and len(row["ref"])==64 and row["release_url"].startswith("https://"),
                  "SCHEDULE_COPY_CLOCK")
            lo,hi = row["rate_bp"]
            check(all(type(n) is int for n in (lo,hi,row["change_bp"])) and lo<hi,
                  "SCHEDULE_COPY_RANGE")
            self.items.append((stamp,row))
        check(len({r["ref"] for _,r in self.items})==len({t.date() for t,_ in self.items})==len(rows),
              "SCHEDULE_COPY_DUPLICATE")

    def window(self,start,cutoff):
        # Publication-label windows are an audit of what the current copy says.
        # No version available at the historical checkpoint has been demonstrated.
        lower,upper = instant(start),instant(cutoff)
        check(lower<=upper,"SCHEDULE_WINDOW")
        refs = [r["ref"] for stamp,r in self.items
                if lower<=stamp and stamp+timedelta(minutes=1)<=upper]
        return dict(start=start,cutoff=cutoff,publication_labels=refs,
                    verified_then=[],approved_events=[],issued=False)

    def cycle(self,cutoff):
        start = instant(cutoff).astimezone(ET).date()-timedelta(days=20)
        intake = self.window(replay_clock.et(start.isoformat(),"00:00"),cutoff)
        return dict(intake=intake,agent1="NO_CONTEMPORANEOUS_VERSION",
                    agent2="NO_COMPANY_EVIDENCE",membership=None,scores=0,released=False)


def reconcile(payload, *, pin, registration, items, timeline, as_of):
    """Caller authenticates web evidence, printed release times and the clock independently."""
    check(digest(payload)==pin and digest(canonical(items))==timeline,"SCHEDULE_COPY_PINS")
    doc = decode(payload)
    check(doc["registration"]==registration and not doc["approved_events"] and doc["market_input"] is False
          and instant(doc["observed_by"])<=instant(as_of), "SCHEDULE_COPY_SCOPE")
    index = _Review(doc["rows"],doc["observed_by"])
    prior = (instant(items[0]["checkpoints"][0]["cutoff_at"])-timedelta(days=30)).isoformat()
    seen,days = set(),[]
    for x in items:
        session = x["session"]
        check(x["mode"]=="simulated" and x["day_credit"]==0
              and instant(session["close_at"])<=instant(doc["observed_by"])
              and (not days or days[-1]["day"]==session["previous_session"]), "SCHEDULE_COPY_ORDER")
        actions = system_replay._timeline(x,index,None,None,prior)
        for a in actions:
            if a["type"]=="intake":
                data = a["data"]["agent3"]
                refs = data["publication_labels"]
                data["new"] = [ref for ref in refs if ref not in seen]
                seen.update(refs)
        days.append(dict(day=session["session_date"],actions=actions))
        prior = actions[-1]["at"]
    return dict(mode="POST_RUN_CURRENT_COPIES",days=days,clock=timeline,packet=pin,
                day_credit=0,unique=len(seen),eligible=False,price_inputs=0,formal_events=0)
