"""A single user-requested historical run, outside the scheduler and the live book."""
from __future__ import annotations

from datetime import date, timedelta
import re
from threading import Lock, Thread
from uuid import uuid4

from ..core import canonical, check, decode, digest, instant
from ..trading_clock import calendar_rows
from .book import Book, selection
from .clock import fortnight, SCHEDULE_NOTICE
from . import workspace, price_universe, bar_replay


def _days(last, at):
    end = date.fromisoformat(last)
    start = end - timedelta(days=13)
    sessions = calendar_rows(start, end, available_at=SCHEDULE_NOTICE)
    close = sessions[-1]["close_at"]
    check(end.isoformat() == last and close and instant(close) <= instant(at), "NOT_CLOSED")
    return start.isoformat()


def _choice(saved, symbol):
    """A counterfactual within a user-selected group, never an eligibility grant."""
    check(saved and symbol in [saved["symbol"], *saved["peers"]], "REPLAY_GROUP")
    if symbol == saved["symbol"]:
        return selection(**saved)
    peers = [saved["symbol"] if x == symbol else x for x in saved["peers"]]
    return selection(**dict(saved, symbol=symbol, peers=peers))


class ReplayRequest:
    def __init__(self, home, archive, reader, clock, stopped):
        self.home, self.archive, self.reader = home, archive, reader
        self.clock, self.stopped = clock, stopped
        self.lock = Lock()
        self.task = None
        self.worker = None
        self.code = workspace.code_version()

    def _selection(self, at):
        book = Book(self.home / "local", "local", readonly=True)
        try:
            return book.latest("selection", at)
        finally:
            book.close()

    def options(self):
        at = self.clock().isoformat()
        saved = self._selection(at)
        extra = price_universe.available(self.archive, at, saved)
        with self.lock:
            return dict(
                settings=saved,
                price_list=extra,
                bar_groups=bar_replay.available(self.home),
                version=digest(canonical(saved)) if saved else None,
                latest=fortnight(at)[1],
                task=self.task,
            )

    def _update(self, **fields):
        with self.lock:
            self.task = dict(self.task, **fields)

    def _run(self, run, options):
        from .evaluation import export

        try:
            check(self.code == workspace.code_version(), "RESTART_REQUIRED")
            result = workspace.replay(
                self.home,
                run,
                **options,
                stop=self.stopped.is_set,
                publish=False,
                on_day=lambda day: self._update(day=day),
            )
            if result.get("stopped"):
                self._update(status="paused")
                return
            self._update(status="evaluating")
            export(self.home, run)
            # Preserve the home page's last matching result for the active
            # symbol when studying a peer or revisiting an older session.
            plan = decode((workspace.child(self.home / "replays", run) / "plan.json").read_bytes())
            check(digest(canonical(plan)) == result["plan"] and plan["code"] == self.code, "PLAN_CHANGED")
            at = self.clock().isoformat()
            index = self.home / "latest.json"
            if not any(plan["initialization"].get(k) for k in ("price_study", "bar_study")) and (
                not index.exists()
                or (self._selection(at) == plan["settings"] and fortnight(at)[1] == result["last"])
            ):
                workspace.save(
                    index, canonical(dict(run=run, sha=digest(canonical(result)))), replace=True
                )
            target = next(r for r in result["days"] if r["day"] == result["last"])
            self._update(
                status="done",
                daily_only=bool(plan["initialization"].get("price_study")),
                bar_study=(plan["initialization"].get("bar_study") or {}).get("ref"),
                total_issued=result["counts"]["issued"],
                total_labeled=result["counts"]["labeled"],
                daily=bool(target["daily"]),
                issued=target["issued"],
                observed=target.get("actual_id") is not None,
                interrupted="DAY_INTERRUPTED" in target["gaps"],
            )
        except Exception as exc:
            # A failed request must leave the real-time loop running. Expose
            # only the contract's error code, never a local path or input.
            reason = (
                str(exc)
                if isinstance(exc, ValueError) and re.fullmatch("[A-Z0-9_]{2,72}", str(exc))
                else "REPLAY_FAILED"
            )
            self._update(status="failed", reason=reason)

    def start(self, body):
        check(type(body) is dict, "REPLAY_REQUEST")
        at = self.clock().isoformat()
        if set(body) == {"resume"}:
            run = body["resume"]
            check(
                isinstance(run, str)
                and re.fullmatch(r"study-[0-9]{8}-(?:[A-Z][A-Z0-9.-]{0,9}-)?[a-f0-9]{16}", run),
                "REPLAY_REQUEST",
            )
            folder = workspace.child(self.home / "replays", run)
            path = folder / "plan.json"
            check(not path.is_symlink() and path.is_file(), "PLAN_MISSING")
            plan = decode(path.read_bytes())
            symbol = selection(**plan["settings"])["symbol"]
            check(
                plan.get("scope") == "isolated"
                and plan["production"] is False
                and plan["orders"] is False,
                "REPLAY_REQUEST",
            )
            first, last = plan["first"], plan["last"]
            workspace.check_study(run, plan["settings"], last)
            check(_days(last, at) == first and instant(plan["as_of"]) <= instant(at), "REPLAY_DATES")
            options = dict(resume=True)
        else:
            required = {"version", "symbol", "last"}
            check(
                set(body) in (required, required | {"price_list"}, required | {"bar_study"}),
                "REPLAY_REQUEST",
            )
            saved = self._selection(at)
            check((digest(canonical(saved)) if saved else None) == body["version"], "SELECTION_CHANGED")
            symbol, last = body["symbol"], body["last"]
            study = None
            if "bar_study" in body:
                settings = bar_replay.choose(self.home, symbol, body["bar_study"], saved)
            elif "price_list" in body:
                settings, study = price_universe.choose(
                    self.archive, at, saved, body["price_list"], symbol
                )
            else:
                settings = _choice(saved, symbol)
            first = _days(last, at)
            run = "study-" + last.replace("-", "") + "-" + symbol + "-" + uuid4().hex[:16]
            options = dict(
                settings=settings,
                archive=self.archive,
                price_study=study,
                bar_study=body.get("bar_study"),
                reader=self.reader and not study and not body.get("bar_study"),
                start=first,
                end=last,
                as_of=at,
            )
        with self.lock:
            check(not self.stopped.is_set(), "STOPPING")
            if self.worker and self.worker.is_alive():
                check(
                    self.task["run"] == run
                    or (
                        not options.get("resume")
                        and self.task.get("version") == body["version"]
                        and self.task["price_list"] == body.get("price_list")
                        and self.task.get("bar_study") == body.get("bar_study")
                        and self.task["symbol"] == symbol
                        and self.task["last"] == last
                    ),
                    "REPLAY_BUSY",
                )
                return self.task
            self.task = dict(
                run=run,
                symbol=symbol,
                first=first,
                last=last,
                version=body.get("version"),
                price_list=body.get("price_list"),
                bar_study=body.get("bar_study"),
                status="running",
                day=None,
            )
            self.worker = Thread(
                target=self._run, args=(run, options), name="historical-replay", daemon=True
            )
            self.worker.start()
            return self.task

    def close(self):
        with self.lock:
            thread = self.worker
        if thread:
            thread.join()
