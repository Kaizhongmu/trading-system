"""The application controller, also run unchanged against an isolated virtual clock."""
from __future__ import annotations

from datetime import timedelta
from time import monotonic

from ..core import ET, check, instant
from ..slots import HORIZON, MINUTE
from . import guard, lifecycle, outcomes, review_io, restrictions
from .clock import calendar, date_at, day_tasks, et
from .inputs import Feed, utc
from .outcomes import bind
from .signal_kernel import stopped, finish_issue


def base_checkpoint(book, day, at):
    available = [
        cp
        for cp in book.history("checkpoint", at, 12)
        if cp["target"] == day and cp["revision"] in ("v1", "initialization")
    ]
    return next((cp for cp in available if cp["revision"] == "v1"), available[0] if available else None)


def opening_choice(book, day, at):
    """Resolve only the scheduled version. Live holds are checked again at activation."""
    base = base_checkpoint(book, day, at)
    if not base or base["revision"] != "v1":
        return base, []
    amendments = book.history("memory/" + bind(base["settings"]), at, 12)
    revision = next((x for x in amendments if x["target"] == day and x["revision"] == "v2"), None)
    if not revision:
        return base, []
    if revision.get("parent") != base["card"] or revision["settings"] != base["settings"]:
        return base, ["REVISION_NEEDS_V1"]
    # A withdrawal overrides v1. Incomplete price data alone does not.
    if revision["holds"]:
        return revision, list(revision["holds"])
    if not base["eligible"]:
        return base, ["V1_NOT_ELIGIBLE"]
    if not revision["eligible"]:
        return base, ["V2_NOT_ELIGIBLE"]
    card = book.read("prior", revision["card"])
    missing = [gap for gap in card["gaps"] if gap.endswith("_PRE")]
    return (base, missing) if missing else (revision, [])


class Engine:
    def __init__(self, book, first, last, *, intake=None, clock=None, initialization=None, shadow=None):
        self.b = book
        self.feed = Feed(book)
        from .minute_resume import RestoredMinutes

        self.restored_minutes = RestoredMinutes(
            self.feed, observed_at=lambda at: clock().isoformat() if clock else at
        )
        self.first, self.last = first, last
        self.initialization = initialization or {}
        self.price_study = self.initialization.get("price_study")
        check(not self.price_study or book.mode != "local", "PRICE_STUDY_SCOPE")
        self.begin = self.initialization.get("first") or first
        self.calendar = calendar(self.begin, last)
        self.dates = {s["session_date"]: s for s in self.calendar}
        self.intake, self.clock = intake, clock
        check(shadow is None or book.mode in ("fixture", "local"), "SHADOW_MODE")
        self.shadow = shadow
        check(first in self.dates and last in self.dates and first <= last, "RUN_RANGE")
        check((book.mode == "local") == (clock is not None), "CLOCK_MODE")
        self._frozen = {}

    def minute_scheduled(self, day):
        """A news or daily-only warm-up prefix has no minute observation plan."""
        if self.price_study:
            return False
        return (
            self.b.mode == "local"
            or day >= self.first
            or day >= (self.initialization.get("minute_from") or self.first)
        )

    def tasks(self, day, settings):
        if not settings and self.b.mode in ("local", "fixture") and not self.price_study:
            return day_tasks(day, self.dates, None, research_night=True, discovery_only=True)
        state = self.b.read("daily", day)
        prepared = self._base(day, et(day, "09:00").isoformat())
        width = (state["settings"] if state else prepared["settings"] if prepared else settings)[
            "minutes"
        ]
        deploy = self.b.mode != "local" and (
            day == self.begin or (day == self.first and not self._base(day, et(day, "00:00").isoformat()))
        )
        scheduled = day_tasks(
            day, self.dates, width, deploy=deploy,
            research_night=self.b.mode in ("local", "fixture") and not self.price_study
            and day >= self.first,
        )
        if not self.minute_scheduled(day):
            scheduled = [t for t in scheduled if t.name not in ("slot", "settle")]
        return scheduled

    def _base(self, day, at):
        return base_checkpoint(self.b, day, at)

    def run(self, *, through=None, stop=None, on_day=None):
        check(self.b.mode in ("fixture", "replay"), "NOT_REPLAY")
        end = through or et(self.last, "23:59:59").isoformat()
        check(self.first <= date_at(end) <= self.last, "END")
        for day in self.dates:
            if day < self.begin or day > date_at(end):
                continue
            if on_day:
                on_day(day)
            self.b.initializing = day < self.first
            settings = self.b.latest("selection", et(day, "00:00").isoformat())
            check(settings, "NO_SELECTION")
            arriving = iter(self._arrivals(day, end))
            ready = next(arriving, None)
            for task in self.tasks(day, settings):
                while ready is not None and ready <= task.when:
                    if stop and stop():
                        return
                    self.settle_received(ready.isoformat())
                    ready = next(arriving, None)
                if task.when > instant(end) or (stop and stop()):
                    return
                self.execute(task)
            while ready is not None:
                if stop and stop():
                    return
                self.settle_received(ready.isoformat())
                ready = next(arriving, None)

    def settle_received(self, at):
        """Close only existing daily and event targets. Never issue, refit or backdate."""
        cutoff = instant(at)
        for topic in ("daily", "event_window"):
            if any(
                row.get("issued", True)
                and row["day"] in self.dates
                and instant(self.dates[row["day"]]["close_at"]) <= cutoff
                for _, row, _ in self.b.rows(topic, at, labeled=False)
            ):
                break
        else:
            return False
        marker = self.b.conn.execute(
            "SELECT count(*),max(ready) FROM inputs WHERE kind IN ('daily','event_trade') AND ready<=?",
            (utc(at),),
        ).fetchone()
        if not marker[0]:
            return False
        job = "received-close/" + bind(list(marker))
        if self.b.has(job):
            return False

        def settle():
            daily = outcomes.settle_daily(self.b, self.feed, self.dates, at)
            events = outcomes.settle_events(self.b, self.feed, self.dates, at)
            self.b.send("settlement", job, dict(at=at, daily=daily, events=events))

        return self.b.once(job, at, settle)

    def _arrivals(self, day, through):
        """Advance the replay clock at real source times as well as scheduled ticks."""
        start = et(day, "00:00")
        until = min(start + timedelta(days=1), instant(through) + timedelta(microseconds=1))
        return [
            instant(t).astimezone(ET)
            for t, in self.b.conn.execute(
                "SELECT DISTINCT ready FROM inputs WHERE kind IN ('daily','event_trade') "
                "AND ready>=? AND ready<? ORDER BY ready",
                (utc(start.isoformat()), utc(until.isoformat())),
            )
        ]

    def receive_clearances(self, at, settings):
        """An independently delivered receipt may arrive after preparation or during a hold."""
        if not settings or self.b.mode == "replay":
            return []
        if not self.b.conn.execute(
            "SELECT 1 FROM inputs WHERE kind='review_receipt' AND ready<=? LIMIT 1", (utc(at),)
        ).fetchone():
            return []
        day = date_at(at)
        locked = self.b.read("daily", day)
        if locked and instant(locked["at"]) <= instant(at):
            settings = locked["settings"]
        elif base := self._base(day, at):
            settings = base["settings"]
        return guard.recover(self.b, self.feed, at, settings["symbol"])

    def execute(self, task, *, financial_scope=None):
        if self.b.has(task.key):
            return False
        actual = self.clock() if self.clock else task.when
        check(actual >= task.when, "TASK_NOT_DUE")
        at = actual.astimezone(ET).isoformat()
        limits = {"prepare": 60, "agent3": 60, "activate": 1800, "slot": 2, "intake": 540}
        elapsed = (actual - task.when).total_seconds()
        late = (
            elapsed > limits["slot"] if task.name == "slot" else elapsed >= limits.get(task.name, 86400)
        )
        with lifecycle.task_run(self, task, at, late) as activity:
            return self._execute_due(task, at, late, financial_scope, activity)

    def _execute_due(self, task, at, late, financial_scope, activity):
        intake = None
        if not late and self.shadow and task.name == "slot":
            # Freeze only the two prequalified branches, before the research
            # estimator and settlements advance the transaction clock.
            self.shadow.lock_due(self, task, at)
        if not late and task.name == "intake" and self.intake:
            intake = self.intake(self.feed, self.b.latest("selection", at), at)
            at = self.clock().astimezone(ET).isoformat()

        def job():
            settings = self.b.latest("selection", at)
            discovery = (not settings and self.b.mode in ("local", "fixture") and not self.price_study
                         and task.name in ("intake", "agent3"))
            check(settings or discovery, "NO_SELECTION")
            t0 = monotonic()
            if not late and task.name in ("prepare", "activate", "slot"):
                self.receive_clearances(at, settings)
            if late:
                result = dict(status="MISSED", reason="DEADLINE", planned=task.when.isoformat())
                if task.name == "intake" and financial_scope is not None:
                    result["financial_scope"] = financial_scope
                if task.name == "slot":
                    scoped = self.b.read("daily", task.target)
                    guard.slot_holds(
                        self.b, (scoped or {}).get("symbol", settings["symbol"]), at, ["SLOT_DEADLINE"]
                    )
            elif task.name == "agent3":
                from .roster_night import run

                result = run(self, task, at)
            elif discovery:
                from .owner_flow import advance, discovery_settings

                advance(self.b, discovery_settings(), at)
                result = dict(status="DISCOVERY_INTAKE", scope="public_news")
            elif task.name == "prepare":
                cutoff = task.when.isoformat()
                result = self.prepare(task, self.b.latest("selection", cutoff), cutoff)
            elif task.name == "activate":
                result = self.activate(task, settings, at)
            elif task.name == "slot":
                result = self.slot(task, settings, at)
            elif task.name == "settle":
                result = dict(matured=outcomes.settle_minutes(self.b, self.feed, at, day=task.target))
            elif task.name == "calendar":
                result = dict(session=self.dates[task.target]["session_type"])
                if task.target >= self.first or self.b.mode == "local":
                    self.b.send("calendar", task.target, dict(target=task.target, **result))
            else:
                result = self.settle(at)
                if task.name == "intake" and not self.price_study:
                    from .owner_flow import advance

                    advance(self.b, settings, at)
                if task.name == "review":
                    with lifecycle.activity("evaluation") as evaluation:
                        result["review"] = self.review(task.target, at)
                        if not result["review"]["slots"] and not result["review"]["daily"]:
                            evaluation("waiting", "samples")
            if self.shadow and not late and not discovery:
                reviewed = self.shadow.execute(self, task, at)
                if reviewed is not None:
                    result["approved_shadow"] = reviewed
            result.update(
                task=task.name,
                at=result.get("completed_at", at),
                part=task.part,
                target=task.target,
                mode=self.b.mode,
                production=False,
                orders=False,
                day_credit=0,
                initialization=getattr(self.b, "initializing", False),
            )
            self.b.send("task", task.key, result)
            self.b.send("timing", task.key, dict(task=task.name, seconds=monotonic() - t0))
            if activity:
                activity.commit(result, intake)

        if self.shadow and task.name == "slot":
            with self.feed.slot_reads():
                return self.b.once(task.key, at, job)
        return self.b.once(task.key, at, job)

    def settle(self, at):
        return dict(
            minutes=outcomes.settle_minutes(self.b, self.feed, at),
            daily=outcomes.settle_daily(self.b, self.feed, self.dates, at),
            events=outcomes.settle_events(self.b, self.feed, self.dates, at),
        )

    def _errors(self, settings, at):
        from . import daily_coverage

        errors = dict(on=[], id=[], close=[], sigma=[])
        selection_ref = bind(settings)
        rows, labels, warm = daily_coverage.history(self.b, "", date_at(at), at)
        for day, label in labels.items():
            row = rows[day]
            if bind(row["settings"]) != selection_ref:
                continue
            card = row["card"]
            current = (
                day in self.dates
                and day not in warm
                and not getattr(self.b, "initializing", False)
                and (not self.initialization or day >= self.first)
            )
            observed = (
                daily_coverage.observation(self.dates[day], row, label, selection_ref) if current else {}
            )
            for k, forecast in (
                ("on", card["mu_on"]),
                ("id", card["mu_id"]),
                ("close", card["mu_id"] + card["mu_on"]),
            ):
                if label[k] is not None:
                    bands = card["bands"].get(k)
                    hits = (
                        {key: lo <= label[k] <= hi for key, (lo, hi) in bands.items()} if bands else None
                    )
                    errors[k].append(
                        dict(
                            day=row["day"],
                            available_at=label["available_at"],
                            error=label[k] - forecast,
                            hits=hits,
                            rv_basis=card.get("rv_basis"),
                            coverage_scope=observed.get("scope"),
                            coverage_ready=observed.get("hits", {}).get(k) is not None,
                        )
                    )
            errors["sigma"].append(
                dict(
                    day=row["day"],
                    sigma_day=card["sigma_day"],
                    rv_basis=card.get("rv_basis"),
                    available_at=row["at"],
                )
            )
        return errors

    def _observed(self, settings, at):
        """Raw factor history has no target join and cannot supply test or shadow credit."""
        from .minute_resume import disputed_prefixes

        removed = disputed_prefixes(self.b, at)
        selection = bind(settings)
        for _, rec, _ in self.b.rows("slot", at):
            f = rec["features"]
            if (
                rec["selection"] == selection
                and (rec["day"] not in removed or instant(rec["end"]) < removed[rec["day"]])
                and f.get("digest")
                and not f["gaps"]
                and not set(rec["prediction"]["gaps"]).intersection(
                    {"LATE_COMPUTE", "INACTIVE_TARGET", "ISSUE_INTERRUPTION"}
                )
                and 0 <= (instant(rec["at"]) - instant(rec["end"])).total_seconds() <= 10
            ):
                yield f

    def _samples(self, settings, at):
        samples, cards, transforms = [], {}, {}
        from .restrictions import trade_spans
        from .minute_resume import disputed_prefixes

        removed = disputed_prefixes(self.b, at)
        fills = review_io.executions(self.feed, settings["symbol"], at)
        spans = {}
        anchors = {}
        for _, item, label in self.b.rows("slot", at, labeled=True):
            if item["selection"] != bind(settings):
                continue
            day = item["day"]
            if day not in cards:
                locked = self.b.read("daily", day)
                cards[day] = locked["card"]
                ref = (locked.get("checkpoint") or {}).get("model")
                if ref and item["prediction"].get("comparison_plan"):
                    frozen = self.b.read("model", ref)
                    if frozen and bind(frozen) == ref:
                        transforms[day] = {
                            k: frozen.get(k)
                            for k in (
                                "scope",
                                "fit_at",
                                "seasonal_version",
                                "version",
                                "digest",
                                "seasonal",
                                "factor_pool",
                            )
                        }
                spans[day] = trade_spans(self.feed, settings["symbol"], day, at, settings["peers"])
                anchors[day] = (
                    *spans[day],
                    *trade_spans(self.feed, settings["market"], day, at, settings["peers"]),
                    *trade_spans(self.feed, settings["sector"], day, at, settings["peers"]),
                )
            # A correction can arrive after a label was recorded. Keep the
            # original as-of score, but exclude any now-disputed training pair.
            end = instant(item["end"])
            if day in removed and removed[day] <= end + HORIZON:
                continue
            if any(a < end and (b is None or b > end - MINUTE) for a, b in anchors[day]):
                continue
            if any(a < end + HORIZON and (b is None or b > end) for a, b in spans[day]):
                continue
            samples.append(
                dict(
                    day=day,
                    slot=item["slot"],
                    features=item["features"],
                    card=cards[day],
                    **(
                        {"transform": transforms[day], "input_cutoff": item["input_cutoff"]}
                        if day in transforms
                        else {}
                    ),
                    actual_bps=label["actual_bps"],
                    cost_bps=item["features"]["cost_bps"],
                    matured_at=label["available_at"],
                    prediction=item["prediction"],
                    execution=review_io.continuous_execution(
                        fills.get((day, item["slot"])),
                        instant(item["prediction"].get("issued_at") or item["at"]),
                        instant(self.dates[day]["close_at"]),
                        spans[day],
                    ),
                )
            )
        return samples

    def _remember(self, topic, record):
        key = bind(record)
        if not self.b.read(topic, key):
            self.b.send(topic, key, record)
        return key

    @staticmethod
    def research_scope(settings):
        # Reweighting changes ranks, not the date on which evidence was scored.
        return bind({k: settings[k] for k in ("symbol", "category", "peers", "weeks")})

    def previous_research(self, settings, at, *, preview=False):
        key = self.research_scope(settings)
        last = self.b.latest("assessment/" + key, at)
        prior = self.b.read("research", last["ref"]) if last else None
        if preview:
            snapshot = self.b.latest("tentative/" + key, at)
            if snapshot and (not prior or instant(snapshot["at"]) > instant(prior["at"])):
                return self.b.read("preview", snapshot["at"])
        return prior

    def _list_gap(self, at):
        if self.price_study:
            if instant(at) < instant(self.price_study["available_at"]):
                return "LIST_NOT_AVAILABLE_YET"
            if instant(at) >= instant(self.price_study["valid_until"]):
                return "LIST_EXPIRED"
        return None

    def prepare(self, task, settings, at):
        from . import daily, research, signal

        if gap := self._list_gap(at):
            return dict(status="NO_PRIOR", fit=False, gaps=[gap])
        b, target = self.b, task.target
        revision = task.part == "v2"
        base = self._base(target, at) if revision else None
        if revision and (not base or base["revision"] != "v1"):
            return dict(status="NO_V1", fit=False, gaps=["REVISION_NEEDS_V1"])
        if revision:
            settings = base["settings"]
        handed = None
        if b.mode in ("local", "fixture") and not self.price_study:
            from .roster_night import received

            handed, gap = received(b, task, settings, base)
            if gap:
                return dict(status="NO_PRIOR", fit=False, gaps=[gap])
        scope = bind(settings)
        state = base if revision else b.latest("memory/" + scope, at) or {}
        status = self.settle(at)
        if self.price_study:
            # The price list carries no positive evidence, but an independent
            # withdrawal still vetoes the full original cohort before any fit.
            holds = []
            if restrictions.blocked(self.feed, settings, at):
                holds.append("INACTIVE_TARGET")
            peers = restrictions.inactive_peers(self.feed, settings, at)
            if peers:
                holds.append("INACTIVE_MEMBER")
            if holds:
                return dict(
                    status="NO_PRIOR", fit=False, gaps=holds, inactive_peers=peers, settled=status
                )
        with lifecycle.activity("day_inputs") as loaded:
            panel = self.feed.panel(settings, at, target)
            if not panel:
                loaded("waiting", "prices")
        common = dict(settings=settings, calendar=self.calendar, at=at, target=target, panel=panel)
        roster_holds = []
        if handed:
            findings = handed
            if revision:
                from .roster_night import recheck

                findings, roster_holds = recheck(self, task, settings, handed)
            record_count = findings["quality"]["news"]
        else:
            from .after_hours import for_research

            # Historic list access only covers daily prices. News can veto, never contribute.
            records = [] if self.price_study else self.feed.records("news", at)
            record_count = len(records)
            monitored = panel if self.price_study else for_research(self.feed, panel, at)
            findings = research.analyze(
                **dict(common, panel=monitored),
                records=records,
                previous=self.previous_research(settings, at),
                monitor=lambda symbols: for_research(
                    self.feed, self.feed.panel(settings, at, target, only=symbols), at
                ),
            )
        from .daily_diagnostics import supplement

        findings = supplement(
            book=b,
            feed=self.feed,
            settings=settings,
            research=findings,
            at=at,
            target=target,
            calendar=self.calendar,
        )
        check(findings["review"]["status"] in ("ready", "degraded", "blocked"), "RESEARCH_STATUS")
        article_ref = self._remember("research", findings)
        b.send("assessment/" + self.research_scope(settings), task.key, dict(at=at, ref=article_ref))
        b.send(
            "agent3_review",
            task.key,
            dict(
                research=article_ref,
                review=findings["review"],
                quality=findings["quality"],
                at=at,
                records=record_count,
                target=target,
            ),
        )
        if findings["review"]["allow_prior"] and not roster_holds:
            outcomes.register_events(b, self.feed, settings, self.dates, findings["events"], at)
        common["research"] = findings
        previous = b.read("baseline", state["baseline"]) if state.get("baseline") else None
        weekly = task.part == "friday"
        fitted = not revision and (weekly or not previous)
        attempt = None
        with lifecycle.activity("part1") as daily_result:
            if fitted:
                labels = [
                    label
                    for _, _, label in b.rows("event_window", at, labeled=True)
                    if label["symbol"] in (settings["symbol"], *settings["peers"])
                ]
                attempt = daily.fit(**common, labels=labels, previous=previous)
                baseline_ref = self._remember("baseline", attempt)
                b.send(
                    "fit_review",
                    task.key,
                    dict(
                        baseline=baseline_ref,
                        review=attempt.get("review"),
                        status=attempt["status"],
                        gaps=attempt["gaps"],
                        n_labels=len(labels),
                    ),
                )
            accepted = fitted and attempt["status"] != "blocked"
            baseline = attempt if accepted else previous
            source = baseline or attempt
            if source is None:
                daily_result("paused", "prior")
                return dict(
                    status="NO_V1_BASELINE",
                    fit=False,
                    gaps=["REVISION_NEEDS_BASELINE"],
                    research=article_ref,
                    settled=status,
                )
            errors = self._errors(settings, at)
            with lifecycle.activity("card") as card_result:
                card = daily.prior(**common, baseline=source, errors=errors)
                if card.get("sigma_day") is None:
                    card_result("paused", "prior")
            old_model = b.read("model", state["model"]) if state.get("model") else None
            receipts = review_io.admitted(b, self.feed, at, settings, old_model)
            if status["daily"] or weekly:
                last_closed = self.dates[target]["previous_session"]
                monitor = guard.assess(b, settings, self.dates, at, last_closed)
                b.send("safety", task.key, dict(day=last_closed, at=at, parts=monitor))
            holds = [gap for gap in card["gaps"] if gap.startswith("T16_")]
            guard.trip(b, at, "PART1", settings["symbol"], holds)
            holds.extend(
                sorted(
                    set(card["gaps"])
                    & {
                        "INACTIVE_MEMBER",
                        "START_IN_COHORT",
                        "INACTIVE_TARGET",
                        "FUTURE_COMPANY",
                        "DUPLICATE_MEMBER",
                    }
                )
            )
            if guard.outstanding(b, at, settings["symbol"], "PART1"):
                holds.append("HOLD_PART1")
            if not findings["review"]["allow_prior"]:
                holds.append("AGENT3_BLOCKED")
            holds.extend(reason for reason in roster_holds if reason not in holds)
            if handed and revision and (
                card.get("sigma_day") is None or any(g.endswith("_PRE") for g in card["gaps"])
            ):
                # No fallback to a parent whose reviewed evidence is no longer current.
                current = {event["version"] for event in findings["events"]}
                if any(event["version"] not in current for event in handed["events"]):
                    holds.append("EVENT_SUPPORT_WITHDRAWN")
            if restrictions.blocked(self.feed, settings, at):
                holds.append("INACTIVE_TARGET")
            if "INACTIVE_MEMBER" not in holds and restrictions.inactive_peers(self.feed, settings, at):
                holds.append("INACTIVE_MEMBER")
            usable = card.get("sigma_day") is not None and not holds
            if not usable:
                daily_result("paused", "held" if holds else "prior")
        model = old_model
        if not revision and (
            task.part in ("v1", "friday", "initialization", "initial") or old_model is None
        ):
            with lifecycle.activity("learning") as learned:
                sources = self.feed.records("learning", at)
                candidates = signal.propose(
                    settings=settings, at=at, calendar=self.calendar, previous=old_model, sources=sources
                )
                b.send(
                    "learning",
                    task.key,
                    dict(
                        target=target,
                        at=at,
                        prior=card["version"],
                        cards=candidates,
                        evidence=len(sources),
                        reason=None if candidates else "NO_ELIGIBLE_NEW_EVIDENCE",
                    ),
                )
                if not candidates:
                    learned("completed", "empty")
            with lifecycle.activity("train") as trained, lifecycle.activity("training") as training:
                samples = self._samples(settings, at)
                model = signal.train(
                    settings=settings,
                    at=at,
                    samples=samples,
                    previous=old_model,
                    weekly=weekly,
                    candidates=candidates,
                    calendar=self.calendar,
                    mode=b.mode,
                    receipts=receipts,
                    observed=self._observed(settings, at),
                )
                b.send(
                    "training",
                    task.key,
                    dict(
                        target=target,
                        at=at,
                        weekly=weekly,
                        model_version=model["version"],
                        samples=len(samples),
                        gaps=model["gaps"],
                        receipts=len(receipts),
                        executions=sum(bool(x["execution"]) for x in samples),
                        decisions=model.get("candidate_decisions", []),
                        review=model.get("training", {}),
                        active=bool(model.get("active")),
                        shadow=bool(model.get("shadow")),
                    ),
                )
                if not samples or "NO_COMPLETE_OUT_OF_SAMPLE" in model["gaps"]:
                    training("waiting", "samples")
                    trained("waiting", "samples")
                elif old_model and old_model["version"] == model["version"]:
                    training("completed", "retained")
                    trained("completed", "retained")
        model_ref = self._remember("model", model)
        ref = self._remember("prior", card)
        fixed = state.get("initial")
        current = self._remember("baseline", baseline) if baseline else None
        if usable and not fixed and target >= self.first and task.part in ("initialization", "v1"):
            fixed = dict(baseline=current, model=model_ref, errors=errors, at=at)
        frozen_ref = None
        if fixed:
            frozen = daily.prior(
                **common, baseline=b.read("baseline", fixed["baseline"]), errors=fixed["errors"]
            )
            frozen_ref = self._remember("prior", frozen)
        memory = dict(
            target=target,
            revision=task.part,
            at=at,
            settings=settings,
            research=article_ref,
            baseline=current,
            card=ref,
            model=model_ref,
            initial=fixed,
            frozen_card=frozen_ref,
            eligible=usable,
            holds=holds,
            prior_gaps=card["gaps"],
            matured_errors=len(errors["id"]),
            parent=base["card"] if base else None,
            fit_gaps=source["gaps"],
        )
        if handed:
            memory.update(roster=handed["roster"], roster_cutoff=handed["at"])
            b.send("roster_consumed", task.key, dict(
                at=at, target=target, roster=handed["roster"], cutoff=handed["at"],
                symbol=settings["symbol"], research=bind(handed), card=ref,
                revision=task.part, eligible=usable,
                **(dict(rechecked_research=article_ref, rechecked_at=at,
                        review_holds=roster_holds) if revision else {}),
            ))
        b.send("memory/" + scope, task.key, memory)
        b.send("checkpoint", task.key, memory)
        from . import daily_shadow

        study = daily_shadow.prepare(
            book=b,
            common=common,
            checkpoint=memory,
            labels=labels if fitted else None,
            errors=errors,
            feed=self.feed,
        )
        return dict(
            daily_study=study,
            status="ESTIMATED" if usable else "NO_PRIOR",
            card=ref,
            model=model_ref,
            research=article_ref,
            fit=fitted,
            gaps=card["gaps"],
            settled=status,
        )

    def _flag(self, settings, as_of):
        """Recompute only on a changed news frontier. Never run a model on the clock."""
        from .research import intraday_flag

        topic = "event_flag/" + settings["symbol"]
        marker = [bind(settings), *self.feed.marker(as_of)]
        old = self.b.latest(topic, self.b.at)
        if old and old.get("marker") == marker and instant(old["cutoff"]) <= instant(as_of):
            return old
        if not marker[1]:
            return None
        flag = intraday_flag(
            settings=settings, at=as_of, calendar=self.calendar, records=self.feed.records("news", as_of)
        )
        flag.update(marker=marker, cutoff=as_of)
        self.b.send(topic, self.b.job + "/" + utc(as_of), flag)
        return flag

    @staticmethod
    def _inactive(flag, at):
        return bool(
            flag
            and (
                flag["blocked"] or flag.get("valid_until") and instant(flag["valid_until"]) <= instant(at)
            )
        )

    def activate(self, task, settings, at):
        day = task.target
        choice, _ = opening_choice(self.b, day, at)
        if choice:
            settings = choice["settings"]
        withdrawn = self._inactive(self._flag(settings, at), at) or restrictions.blocked(
            self.feed, settings, at
        )
        list_gap = self._list_gap(at)
        peers = restrictions.inactive_peers(self.feed, settings, at) if not list_gap else []
        held = bool(guard.outstanding(self.b, at, settings["symbol"], "PART1"))
        issued = bool(
            choice and choice["eligible"] and not withdrawn and not list_gap and not peers and not held
        )
        card = self.b.read("prior", choice["card"]) if choice else None
        frozen = self.b.read("prior", choice["frozen_card"]) if choice and choice["frozen_card"] else None
        row = dict(
            day=day,
            settings=settings,
            at=at,
            symbol=settings["symbol"],
            issued=issued,
            minute_scheduled=self.minute_scheduled(day),
            revision=choice["revision"] if choice else None,
            checkpoint=choice,
            card=card,
            frozen=frozen,
            gaps=sorted(set(card["gaps"] + choice["holds"] + choice["fit_gaps"]))
            if card
            else ["NO_CHECKPOINT"],
        )
        if held and "HOLD_PART1" not in row["gaps"]:
            row["gaps"].append("HOLD_PART1")
        if issued and card.get("window_end"):
            from .integrity import price_scope

            panel = self.feed.panel(settings, card["at"], day)
            observed = panel.get(card["window_end"], {}).get(settings["symbol"])
            if observed:
                row["price_scope"] = price_scope(observed)
            if self.b.mode in ("replay", "fixture"):
                from .day_residual import comparison

                if row["minute_scheduled"] and card.get("day_slot") and not self.price_study:
                    from .minute_residual import freeze_parameters

                    row["minute_residual_parameters"] = freeze_parameters()
                    from . import minute_shrink

                    state = minute_shrink.freeze(self.b, row)
                    if state is not None:
                        row["minute_shrink_fit"] = state
                trial = comparison(self, row, panel)
                if trial is not None:
                    row["residual_comparison"] = trial
                    from . import day_segments

                    segments = day_segments.comparison(self, row, panel)
                    if segments is not None:
                        row["segment_comparison"] = segments
        if self.price_study and not choice and not list_gap:
            # The list may have become usable after the last scheduled cutoff.
            # Preserve the actual reason without manufacturing a late v1 or v2.
            denied = next(
                (
                    v
                    for _, v, _ in self.b.rows("task", at, descending=True)
                    if v["target"] == day
                    and v["task"] == "prepare"
                    and any(
                        x in v.get("gaps", ())
                        for x in (
                            "LIST_NOT_AVAILABLE_YET",
                            "LIST_EXPIRED",
                            "INACTIVE_MEMBER",
                            "INACTIVE_TARGET",
                        )
                    )
                ),
                None,
            )
            if denied:
                row["gaps"] = list(denied["gaps"])
                if denied.get("inactive_peers"):
                    row["inactive_peers"] = denied["inactive_peers"]
        if list_gap:
            row["gaps"] = [list_gap]
        if withdrawn and "INACTIVE_TARGET" not in row["gaps"]:
            row["gaps"].append("INACTIVE_TARGET")
        if peers:
            row["inactive_peers"] = peers
            if "INACTIVE_MEMBER" not in row["gaps"]:
                row["gaps"].append("INACTIVE_MEMBER")
        self.b.send("daily", day, row)
        from . import daily_shadow

        study = daily_shadow.activate(book=self.b, row=row)
        return dict(
            daily_study=study,
            status="RESEARCH" if issued else "NO_PRIOR",
            gaps=row["gaps"],
            revision=row["revision"],
        )

    def _load(self, day):
        if day not in self._frozen:
            row = self.b.read("daily", day)
            self._frozen = {day: (row, None, None)}
            if row and row["issued"]:
                cp = row["checkpoint"]
                frozen = self.b.read("model", cp["initial"]["model"]) if cp["initial"] else None
                self._frozen[day] = (row, self.b.read("model", cp["model"]), frozen)
        return self._frozen[day]

    def slot(self, task, settings, at):
        from . import signal

        day, slot = task.target, int(task.part)
        session = self.dates[day]
        end = task.when - timedelta(seconds=8)
        row, model, fixed = self._load(day)
        if row:
            settings = row["settings"]
        lifecycle.leg("intraday")
        lifecycle.leg("evaluation")
        matured = outcomes.settle_minutes(self.b, self.feed, at, day=day)
        lifecycle.leg("market")
        recovered_gap = self.restored_minutes.gap(settings, at, day, end)
        minutes = {} if recovered_gap else self.feed.minutes(settings, at, day, end.isoformat())
        before = (end - timedelta(microseconds=1)).isoformat()
        event = self._flag(settings, before)
        inactive = self._inactive(event, at) or restrictions.blocked(self.feed, settings, at)
        if self.feed.marker(before) != self.feed.marker(at):
            inactive |= self._inactive(self._flag(settings, at), at)

        def predict(card, model):
            context = dict(settings=settings, at=at, session=session, card=card, model=model)
            if recovered_gap:
                features = dict(
                    slot=slot,
                    slot_end=end.isoformat(),
                    available_at=at,
                    day=day,
                    cost_bps=None,
                    raw={},
                    gaps=[recovered_gap],
                    quality={},
                )
            else:
                lifecycle.leg("transform")
                features = signal.features(**context, minutes=minutes)
            gaps = list(features["gaps"])
            gaps.extend(guard.slot_holds(self.b, settings["symbol"], at, gaps))
            if guard.outstanding(self.b, at, settings["symbol"], "PART1"):
                gaps.append("HOLD_PART1")
            if inactive:
                gaps.append("INACTIVE_TARGET")
            if not card or not card.get("sigma_day"):
                gaps.append("NO_USABLE_PRIOR")
            if gaps:
                return features, stopped(*gaps)
            return features, signal.predict(**context, slot=slot, features=features, event=event)

        lifecycle.leg("part2")
        features, prediction = predict(row["card"] if row and row["issued"] else None, model)
        frozen, frozen_features = None, None
        if fixed and row["frozen"] and row["frozen"].get("sigma_day"):
            if row["frozen"] == row["card"] and fixed == model:
                frozen_features, frozen = features, prediction
            else:
                frozen_features, frozen = predict(row["frozen"], fixed)
        from .minute_resume import prefix_veto

        if not recovered_gap and (veto := prefix_veto(self.b, session, end, at)):
            holds = guard.slot_holds(self.b, settings["symbol"], at, [veto])
            prediction, frozen = stopped(veto, *holds), None
        completed = self.clock().astimezone(ET).isoformat() if self.clock else at
        self.b.advance(completed)
        if (instant(completed) - end).total_seconds() > 10:
            guard.slot_holds(self.b, settings["symbol"], completed, ["LATE_COMPUTE"])
            prediction, frozen = stopped("LATE_COMPUTE"), None
        elif interruptions := restrictions.interruption_since(self.feed, settings, day, at, completed):
            # No intervening halt or expired eligibility can be bridged by
            # either revision. End-of-slot features stay frozen at input time.
            holds = guard.slot_holds(self.b, settings["symbol"], completed, interruptions)
            prediction = stopped(
                *prediction.get("gaps", []), *interruptions, *holds, "ISSUE_INTERRUPTION"
            )
            frozen = None
        else:
            features, prediction = finish_issue(features, prediction, completed)
            if frozen:
                _, frozen = finish_issue(frozen_features, frozen, completed)
        key = day + "/" + str(slot)
        rec = dict(
            day=day,
            at=completed,
            input_cutoff=at,
            symbol=settings["symbol"],
            selection=bind(settings),
            slot=slot,
            end=end.isoformat(),
            features=features,
            prediction=prediction,
            frozen=frozen,
        )
        if self.b.mode in ("replay", "fixture") and row and row["issued"]:
            from .signal_kernel import drift_comparison

            trial = drift_comparison(self.b.mode, prediction, row["card"], at=completed)
            if trial is not None:
                rec["drift_comparison"] = trial
            from .minute_residual import MissingSpecification, residual_comparison

            previous = []
            try:
                residual = residual_comparison(
                    self.b.mode,
                    prediction,
                    row["card"],
                    features,
                    at=completed,
                    parameters=row.get("minute_residual_parameters"),
                )
            except MissingSpecification:
                rec["residual_gap"] = "RESIDUAL_SPEC_UNAVAILABLE"
            else:
                if residual is not None:
                    rec["residual_comparison"] = residual
                    from . import minute_window

                    previous = minute_window.history(self.b, rec, row)
                    window = minute_window.comparison(self.b.mode, rec, row, previous)
                    if window is not None:
                        rec["window_comparison"] = window
            if row.get("minute_shrink_fit"):
                from . import minute_shrink

                check_point = minute_shrink.comparison(self.b.mode, rec, row, previous)
                if check_point is not None:
                    rec["shrink_comparison"] = check_point
        self.b.send("slot", key, rec)
        lifecycle.slot_result(features, prediction)
        if prediction.get("mean_bps") is not None and not features["gaps"] and features.get("close"):
            due = utc((end + HORIZON).isoformat())
            self.b.conn.execute(
                "INSERT INTO pending VALUES (?,?,?,?,?,?)",
                (key, day, settings["symbol"], end.isoformat(), features["close"], due),
            )
        return dict(
            status=prediction["status"], matured=matured, gaps=prediction["gaps"], completed_at=completed
        )

    def review(self, day, at):
        from .metrics import report
        from .daily import review

        result = report(self.b, day, day, at)
        with lifecycle.activity("day_review") as evaluated:
            result["part1_review"] = review(report=result)
            if not any(r.get("n") for r in result["part1_review"]["targets"].values()):
                evaluated("waiting", "samples")
        self.b.send("review", day, result)
        locked = self.b.read("daily", day)
        study = None
        if locked:
            from . import daily_shadow

            study = daily_shadow.register(book=self.b, settings=locked["settings"], at=at, review=result)
            monitor = guard.assess(self.b, locked["settings"], self.dates, at, day)
            self.b.send("safety", day, dict(day=day, at=at, parts=monitor))
        return dict(
            day=day,
            daily_study=study,
            slots=result["six_minutes"]["model"]["n"],
            daily=result["intraday"]["model"]["n"],
        )

    def finish(self, as_of):
        """Only label existing issues after the evaluation window. No fitting or inference."""
        check(self.b.mode != "local" and instant(as_of) >= et(self.last, "23:59:45"), "EARLY_FINAL")
        job = "outcome/" + utc(as_of)
        if self.b.has(job):
            return
        # A receipt after the simulated deployment can mature a target, but it
        # must never schedule another preparation, training or issue.
        tail = self.b.conn.execute(
            "SELECT DISTINCT ready FROM inputs WHERE kind IN ('daily','event_trade') "
            "AND ready>? AND ready<=? ORDER BY ready",
            (utc(et(self.last, "23:59:59").isoformat()), utc(as_of)),
        ).fetchall()
        for (ready,) in tail:
            self.settle_received(instant(ready).astimezone(ET).isoformat())
        self.b.once(job, as_of, lambda: self.b.send("settlement", job, self.settle(as_of)))
