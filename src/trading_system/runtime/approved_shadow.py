"""Local, opt-in shadow dispatch. Never an order path or a production release."""
from __future__ import annotations

from copy import copy
from datetime import timedelta

from ..core import ET, check, instant, validate, _slot_validation
from ..desk import dispatch_slot, ReviewedSlot
from ..health import Guard, Signal, stopped
from ..slots import MINUTE
from .. import slot_volume, slot_opening, slot_residual, slot_flow, slot_reversal
from . import approved_source as source, guard, restrictions, flow_switch as switch
from .outcomes import bind

DAY = "approved_day"
SLOT = "approved_forecast"


def _unavailable(engine, settings, at):
    if restrictions.blocked(engine.feed, settings, at) or engine._inactive(
        engine._flag(settings, at), at
    ):
        return ["INACTIVE_TARGET"]
    return [
        "HOLD_" + part
        for part in ("PART1", "PART2")
        if guard.outstanding(engine.b, at, settings["symbol"], part)
    ]


def _envelope(row, issued, *, code):
    """Build a separate communicate envelope. Never mutate the M2 prior."""
    f = issued["forecast"]
    ready = f["kind"] == "PREDICTION"
    h = bind(f)
    moment = issued["at"]
    prior = row.get("prior_envelope") or {}
    proof = issued.get("proof") or {}
    inputs = [
        v
        for v in (
            row.get("opening_pin"),
            row.get("model_digest"),
            row.get("gate_links", {}).get(row.get("model_digest"), {}).get("submission"),
            prior.get("snapshot_hash"),
            proof.get("payload"),
            proof.get("receipt"),
            issued.get("minute_prefix"),
            bind(issued["cost_proof"]) if issued.get("cost_proof") else None,
            bind(issued["market_control"]) if issued.get("market_control") else None,
            bind(issued["volume"]) if "volume" in issued else None,
            bind(issued["residual"]) if "residual" in issued else None,
            bind(issued["reversals"]) if "reversals" in issued else None,
            bind(issued["primary_flow"]) if "primary_flow" in issued else None,
            bind(issued["flow_choice"]) if "flow_choice" in issued else None,
            bind(issued["application"]) if "application" in issued else None,
            bind(issued["flags"]) if "flags" in issued else None,
            bind(issued["validity"]) if "validity" in issued else None,
            issued.get("ofi_control", {}).get("issue_ref"),
        )
        if v
    ]
    versions = dict(
        prior.get("versions") or dict(prompt=None, parameter=source.VERSION, rules=source.VERSION)
    )
    versions.update(
        data=issued.get("minute_prefix") or source.VERSION,
        code=code,
        factor=row.get("rule_version"),
        model=row.get("model_version"),
    )
    envelope = dict(
        schema_version="0.1.0",
        message_id=h,
        run_id=issued["run"],
        parent_run_id=prior.get("run_id"),
        producer="part2",
        consumer="review",
        message_type="predictions.forecast",
        snapshot_hash=h,
        payload_ref="local:" + h,
        as_of=f["slot_end"],
        ingested_at=issued["input_cutoff"],
        generated_at=moment,
        available_at=moment,
        effective_from=moment,
        valid_until=issued.get("expires_at"),
        time_zone="America/New_York",
        calendar_version=row["calendar_version"],
        versions=versions,
        input_snapshot_refs=inputs,
        status="READY" if ready else "NO_PREDICTION",
        reason_codes=f.get("reason_codes", []),
        missing_fields=[],
        quality_ref=f["quality_ref"],
        review_ref=proof.get("review_ref"),
        is_shadow=True,
        is_backfill=False,
        approval_ref=row.get("opening_pin"),
        depends_on=[prior["message_id"]] if prior else [],
    )
    return envelope


def _message(row, issued, *, code):
    envelope = _envelope(row, issued, code=code)
    validate("communicate.envelope", envelope)
    return envelope


def _release(row, rec, signal, sent):
    """Stamp the already computed values with the final release clock, never an earlier fill origin."""
    from ..costs import cost_display

    end = instant(signal.slot_end)
    notice = instant(sent)
    f = rec["forecast"]
    proof = rec.get("cost_proof")
    if proof and notice >= instant(proof["valid_until"]):
        rec.pop("cost_proof")
        f["cost"] = cost_display(f["r_hat_bps"], None, None)
    f.update(
        issued_at=sent,
        latency_ms=(notice - end).total_seconds() * 1000,
        forecast_id=bind([row["model_digest"], vars(signal), rec["proof"]["receipt"], sent]),
    )
    rec.update(at=sent, market_control=source.bind_market(rec["market_control"], f))
    if "ofi_control" in rec:
        from .approved_flow import freeze

        rec["ofi_control"] = freeze(rec["ofi_control"], f)
    rec["envelope"] = _envelope(row, rec, code=rec["code"])


def _base(day, settings, session, at):
    return dict(
        schema=source.VERSION,
        day=day,
        at=at,
        symbol=settings["symbol"],
        settings=settings,
        issued=False,
        slot_ready=False,
        calendar_version=session["calendar_version"],
        gaps=[],
        production=False,
        orders=False,
        day_credit=0,
    )


class Session:
    """One approved selection per session. Reopen from the exact premarket originals."""

    def __init__(self, home, *, produce=False):
        from .workspace import code_version

        self.home = home
        self.code = code_version()
        self._alternate = None
        self._clear_pending()
        self.produce = produce
        self._history_attempt = None
        self._history_ready = None
        self.loaded = None

    def _clear_pending(self):
        self.prepared = None
        self.last_error = None
        self.attempted = None
        self.flow_gap = None
        self.primary_gap = None
        self._flow_warm = None
        self.last_execution_poll = None
        self._schemas = None
        self._bar_phase = None
        self.delivery = None

    def _activate(self, e, day, settings, at):
        session = e.dates[day]
        row = _base(day, settings, session, at)
        row["code"] = self.code
        self.loaded = None
        self._alternate = None
        self._clear_pending()
        try:
            status = _unavailable(e, settings, at)
            check(not status or status == ["HOLD_PART2"], status[0] if status else "HOLD")
            check(not restrictions.inactive_peers(e.feed, settings, at), "INACTIVE_MEMBER")
            ctx = source.opening(self.home, settings, session, at, e.b.mode)
            d = ctx.daily
            row.update(
                issued=True,
                opening_pin=ctx.pin,
                minute_pin=ctx.plan["minute_pin"],
                version=d["version"],
                reviewer=ctx.plan["reviewer"],
                review_ref=ctx.plan["review_ref"],
                valid_until=min((ctx.plan["valid_until"], d["valid_until"]), key=instant),
                **{
                    k: d[k]
                    for k in (
                        "prior",
                        "prior_envelope",
                        "prior_route",
                        "effective_from",
                        "received_at",
                        "weekly_receipt",
                        "reviewed_digest",
                        "archive_digest",
                        "sources",
                        "weekly",
                    )
                },
            )
            # A Part 2 incident blocks activation of the minute model only.
            check(not status, "HOLD_PART2")
            ctx.bind(self.home, settings, at, e.b.mode)
            prior_only = row.copy()
            if ctx.pair:
                check(self.produce, "R09_DUAL_APPROVAL")
                row["flow_pair"] = ctx.pair
            params = ctx.model
            model = params["model"]
            row.update(
                slot_ready=True,
                controls=source.control_sources(ctx.plan),
                frozen_model=switch.frozen_model(ctx),
                rule_version=model["rule_version"],
                model_version=model["candidate_model_version"],
                model_digest=params["verified_digest"],
                model_pin=ctx.plan["model_pin"],
                model_review=model["review_ref"],
                evaluation_id=model["evaluation_id"],
                training_end=params["factor_review"]["training_end"],
                disposition=model["disposition"],
                samples=model["training_observations"],
                decision=model["reason"],
                feeds=params["factor_review"]["feeds"],
            )
            if "reversal_profile" in params["factor_review"]:
                rev = params["factor_review"]
                row["reversal_profile"] = rev["reversal_profile"]
                row["reversal_panels"] = {
                    k: rev["history"][k] for k in row["reversal_profile"]["factors"]
                }
            if "flow_profile" in params["factor_review"]:
                row["flow_profile"] = params["factor_review"]["flow_profile"]
                row["flow_panels"] = params["factor_review"]["history"][row["flow_profile"]["factor_id"]]
            if "residual_profile" in params["factor_review"]:
                row["residual_basis"] = params["factor_review"]["residual_profile"]["basis"]
                row["residual_panels"] = params["factor_review"]["history"][slot_residual.NAME]
            if "opening_plan" in params["factor_review"]:
                row["opening_plan"] = params["factor_review"]["opening_plan"]
            from .gate_handoff import admit

            grants = admit(e, ctx, row, at)
            if grants:
                row["gate_links"] = grants
            if row["controls"]:
                from .approved_flow import load_model

                row["ofi_model"] = load_model(e.b, row, at)
            self.loaded = (day, ctx)
        except source.ERRORS as exc:
            if row.get("slot_ready"):
                row = prior_only
                self.loaded = None
            row["gaps"] = list(getattr(exc, "reason_codes", None) or [source.reason(exc)])
        actual = e.clock().astimezone(ET).isoformat() if e.clock else at
        check(instant(actual) >= instant(at), "SHADOW_CLOCK")
        if (
            instant(actual) >= instant(session["open_at"])
            or row["issued"]
            and instant(actual) >= instant(row["valid_until"])
        ):
            row = _base(day, settings, session, actual)
            row.update(gaps=["SHADOW_OPENING_LATE"], code=self.code)
            self.loaded = None
        e.b.advance(actual)
        row["at"] = actual
        e.b.send(DAY, day, row)
        return dict(issued=row["issued"], ready=row["slot_ready"], gaps=row["gaps"], at=actual)

    def _restore(self, e, row, at):
        check(row["code"] == self.code, "SHADOW_CODE_CHANGED")
        day, settings = row["day"], row["settings"]
        if self.loaded is None or self.loaded[0] != day:
            ctx = source.opening(self.home, settings, e.dates[day], row["at"], e.b.mode)
            ctx.bind(self.home, settings, row["at"], e.b.mode)
            check(
                row["prior"] == ctx.daily["prior"]
                and row["model_digest"] == ctx.model["verified_digest"]
                and row.get("flow_pair") == ctx.pair,
                "SHADOW_RESTART",
            )
            from .gate_handoff import admit

            check(admit(e, ctx, row, row["at"]) == row.get("gate_links", {}), "GATE_LINK")
            self.loaded = (day, ctx)
        ctx = self.loaded[1]
        check(ctx.pin == row["opening_pin"], "SHADOW_APPROVAL_CHANGED")
        ctx.current(self.home, settings, at, e.b.mode)
        if row.get("gate_links"):
            from .gate_handoff import current

            current(e.b, row, at)
        return ctx

    def prepare_recovery(self, e, task, now):
        """Reopen the day's already frozen prior and model between dispatches."""
        if self.loaded and self.loaded[0] == task.target:
            return
        row = e.b.read(DAY, task.target)
        if row and row["slot_ready"]:
            try:
                self._restore(e, row, now.isoformat())
            except source.ERRORS:
                # The scheduled path retries with its own clock and records any hold.
                self.loaded = None

    def prepare_history(self, e, task, now):
        """Precompute premarket fits and closed bars for arithmetic only. No issue or receipt."""
        local = now.astimezone(ET)
        if (
            not self.produce
            or task.name != "slot"
            or task.target != local.date().isoformat()
            or not 10 <= local.second < 40
            or not timedelta(seconds=28) <= task.when - now <= 2 * MINUTE
            or self._history_ready == task.key
            or self._history_attempt == (task.key, local.minute)
        ):
            return
        self._history_attempt = (task.key, local.minute)
        row = e.b.read(DAY, task.target)
        if not row or not row["slot_ready"]:
            return
        from .feature_producer import PRODUCER, panel, idle_bars

        try:
            ctx = self._restore(e, row, now.isoformat())
            if ctx.plan["producer"] != PRODUCER:
                return
            end = instant(task.when.isoformat()) - timedelta(seconds=8)
            with _slot_validation(task.key)(task.key, final=True):
                panel(ctx, 2 * int(task.part) % 30, end)
                if int(task.part) and ctx.alternate:
                    panel(ctx.alternate, 2 * int(task.part) % 30, end)
            self._history_ready = task.key
            key = task.target + "/" + task.part
            phase = e.restored_minutes.validation_phase(key)
            with phase(key):
                idle = idle_bars(e, ctx, row["settings"], end, now)
            self._bar_phase = (key, phase, idle)
        except source.ERRORS:
            # A missing or late delivery is retried and classified at the real
            # close. Preparation alone cannot qualify or disqualify a slot.
            return

    def prime(self, e, current):
        """Process the independently witnessed closed bars as soon as they arrive.

        No forecast is issued here. An authorized flow input has a separate receipt.
        The scheduled job later requires the original
        proof, raw payload, bars, scope and permissions to match again.
        """
        if self._schemas and not self._schemas[1] <= current < self._schemas[1] + timedelta(seconds=8):
            self._schemas = None
        day = current.astimezone(ET).date().isoformat()
        session = e.dates[day]
        if not session["open_at"]:
            return
        now = instant(current.isoformat())
        end = now.replace(second=0, microsecond=0)
        elapsed = end - instant(session["open_at"])
        if (
            elapsed <= timedelta()
            or elapsed % (2 * MINUTE)
            or end + 6 * MINUTE > instant(session["close_at"])
            or now - end >= timedelta(seconds=8)
        ):
            return
        index = elapsed // (2 * MINUTE) - 1
        key = day + "/" + str(index)
        row = e.b.read(DAY, day)
        if not row or not row["slot_ready"]:
            return
        if self.delivery and self.delivery[0] != key:
            self.delivery = None
        if self.produce and not e.restored_minutes.complete_close(
            row["settings"], day, end, now.isoformat()
        ):
            return
        if self.attempted == key and not row.get("controls") and not row.get("flow_pair"):
            return
        if e.restored_minutes.gap(
            row["settings"],
            now.isoformat(),
            day,
            end,
            preview=True,
            arithmetic=True,
        ):
            return
        try:
            if not self.loaded or self.loaded[0] != day:
                self._restore(e, row, now.isoformat())
            ctx = self.loaded[1]
            if row.get("controls"):
                from .approved_flow import capture

                self.flow_gap = (key, capture(e, ctx, row, index, end, now.isoformat()))
            if not row.get("flow_pair") or not index:
                self._prime_one(e, ctx, row, key, index, end, now)
                return
            # Each route owns its own proposal, witness, panels and prepared
            # calculation. An early proxy cannot occupy the book's slot file.
            if not self._alternate:
                self._alternate = copy(self)
                self._alternate._clear_pending()
            limit = end + switch.GATE
            reference = e.b.read(switch.CHOICE, key)
            if reference:
                return
            shared = {}
            for branch, primer, context in (
                (switch.QUOTE, self, ctx),
                (switch.PROXY, self._alternate, ctx.alternate),
            ):
                observed = e.clock() if e.clock else now
                if observed > limit:
                    break
                if e.b.read(switch.READY, key + "/" + branch):
                    continue
                primer._bar_phase = self._bar_phase
                primer._prime_one(
                    e, context, switch.model(row, branch), key, index, end, observed, shared=shared
                )
            latest = e.clock() if e.clock else now
            if latest >= limit:
                switch.lock(e.b, row, key, index, end, latest.isoformat(), self._causes(key))
        except source.ERRORS:
            # The single scheduled decision always reopens the source, including
            # after incomplete transport or a verifier that was not yet ready.
            self.prepared = None
        finally:
            if (
                index
                and "best_quotes" in row.get("controls", {})
                and (not self._flow_warm or self._flow_warm[0] != key)
            ):
                # Leave the main calculation and independent witness first in line.
                # A late quote is evaluated at the scheduled issue as before.
                latest = e.clock() if e.clock else now
                if now <= latest < end + timedelta(seconds=7):
                    from .approved_flow import warm

                    snapshot = warm(e, row, index, latest)
                    if snapshot:
                        self._flow_warm = (key, snapshot)

    def lock_due(self, e, task, at):
        """A poll may jump from t+6 to t+8. Preserve that actual lock across a restart."""
        index = int(task.part)
        if not index or not self.produce:
            return
        row = e.b.read(DAY, task.target)
        if not row or not row.get("flow_pair") or not row["slot_ready"] or row["code"] != self.code:
            return
        key = task.target + "/" + str(index)
        end = instant(task.when.isoformat()) - timedelta(seconds=8)
        try:
            switch.lock(e.b, row, key, index, end, at, self._causes(key))
        except source.ERRORS:
            # Keep the ordinary study available. The reviewed consumer
            # independently demands an intact lock and both readiness records.
            return

    def _causes(self, key):
        reasons = {}
        for branch, p in ((switch.QUOTE, self), (switch.PROXY, self._alternate)):
            if p is None:
                continue
            if p.primary_gap and p.primary_gap[0] == key:
                reasons[branch] = p.primary_gap[1]
            if p.delivery and p.delivery[0] == key and p.delivery[1].get("reason"):
                reasons[branch] = p.delivery[1]["reason"]
            if p.last_error and p.last_error[0] == key:
                reasons[branch] = p.last_error[1]
        return reasons

    def _prime_one(self, e, ctx, row, key, index, end, now, *, shared=None):
        try:
            if self.attempted == key:
                return
            if self.produce:
                from .feature_producer import produce, PRODUCER

                check(ctx.plan["producer"] == PRODUCER, "FEATURE_MODE")
                name = ctx.filename(index)
                if not (ctx.delivery / name).exists() and not (ctx.verifier / name).exists():
                    # Only use the actual current minute after its imported receipt.
                    if not self.delivery or self.delivery[0] != key:
                        try:
                            # The two callers re-read every byte and all permissions.
                            # Reuse only exact schema successes for this single slot.
                            phase = (
                                self._bar_phase[1]
                                if self._bar_phase and self._bar_phase[0] == key
                                else e.restored_minutes.validation_phase(key)
                            )
                            with phase(key):
                                try:
                                    result = produce(
                                        e,
                                        ctx,
                                        row["settings"],
                                        index,
                                        end,
                                        now.isoformat(),
                                        shared=shared,
                                        idle=self._bar_phase[2]
                                        if self._bar_phase and self._bar_phase[0] == key
                                        else None,
                                    )
                                except source.ERRORS as exc:
                                    # Missing supplemental ticks should not consume the idle
                                    # schema work of either estimator. Keep no failed result.
                                    fault = source.reason(exc)
                                    if fault in (
                                        "R02_FLOW_MISSING",
                                        "R02_FLOW_REVIEW",
                                        "R02_FLOW_PENDING",
                                    ):
                                        self.primary_gap = (key, fault)
                                        return
                                    raise
                            self._schemas = (key, end, phase)
                        except source.ERRORS as exc:
                            fault = source.reason(exc)
                            if fault in (
                                "SHADOW_MINUTE_GAP",
                                "MARKET_MINUTE_EVIDENCE",
                                "SYMBOL_MINUTE_GUARD",
                                "MARKET_MINUTE_GUARD",
                            ):
                                return
                            result = dict(status="WITHHELD", reason=fault, slot=index, day=row["day"])
                        self.primary_gap = None
                        self.delivery = (key, result)
                    return
            if not (ctx.verifier / ctx.filename(index)).is_file():
                return
            settings = row["settings"]
            at = now.isoformat()
            minute_limit = ctx.current(self.home, settings, at, e.b.mode)
            signal, inputs, proof, anchors, prefix, panel, expiries = ctx.slot(
                e.feed, settings, index, end, at
            )
            self.attempted = key
            circuit = Guard({})
            phase = (
                self._schemas[2] if self._schemas and self._schemas[0] == key else _slot_validation(key)
            )
            self._schemas = None
            with phase(key, final=not row.get("flow_pair")):
                ready = ReviewedSlot(signal, copy(ctx.calculation), inputs, circuit)
            self.prepared = (
                key,
                bind([row["opening_pin"], proof, anchors, prefix, expiries]),
                ready,
                circuit,
                panel,
            )
            if row.get("flow_pair") and index:
                if ready.stop:
                    self.last_error = (key, (ready.stop.get("reason_codes") or ["R09_MODEL_REJECTED"])[0])
                    return
                finished = e.clock() if e.clock else now
                check(finished >= now, "SHADOW_CLOCK")
                if finished > end + switch.GATE:
                    self.last_error = (key, "R09_LATE_REVIEW")
                    return
                validity = dict(schema="minute-validity/1", minute=minute_limit, anchors=expiries)
                switch.register(
                    e.b,
                    row,
                    key,
                    index,
                    end,
                    finished,
                    inputs,
                    proof,
                    self.prepared[1],
                    source.expires_at(end, row, proof, validity),
                    panel[1],
                )
        except source.ERRORS as exc:
            self.last_error = (key, source.reason(exc))
            self.prepared = None

    def _slot(self, e, task, settings, at):
        self._schemas = self._bar_phase = None
        if self._alternate:
            self._alternate._schemas = self._alternate._bar_phase = None
        day, index = task.target, int(task.part)
        end = instant(task.when.isoformat()) - timedelta(seconds=8)
        key = day + "/" + str(index)
        row = e.b.read(DAY, day) or dict(_base(day, settings, e.dates[day], at), code=self.code)
        symbol = row["symbol"]

        def now():
            return e.clock().astimezone(ET).isoformat() if e.clock else e.b.at

        rec = dict(
            schema=source.VERSION,
            day=day,
            slot=index,
            symbol=symbol,
            end=end.isoformat(),
            run=bind([source.VERSION, day, index, symbol, row.get("opening_pin")]),
            selection=bind(settings),
            code=self.code,
            input_cutoff=at,
            production=False,
            orders=False,
            day_credit=0,
        )
        fallback = rec.copy()
        from . import approved_flow as flow
        from .minute_resume import prefix_veto, stream_veto

        gap = self.flow_gap[1] if self.flow_gap and self.flow_gap[0] == key else None
        memo, self._flow_warm = self._flow_warm, None
        # The ordinary estimate may just have consumed this prefix. It is
        # safe to start arithmetic, never to release on the earlier read.
        restored_gap = e.restored_minutes.gap(settings, at, day, end, preview=True, arithmetic=True)
        observation = None if restored_gap else flow.inspect(e, row, index, end, at, gap)
        signal = Signal(symbol, day, settings["minutes"], end.isoformat(), rec["run"])
        circuit = Guard({})
        state = []
        try:
            if restored_gap:
                raise ValueError(restored_gap)
            check(row["code"] == self.code, "SHADOW_CODE_CHANGED")
            check(row["issued"] and row["slot_ready"], (row["gaps"] or ["NO_APPROVED_ACTIVATION"])[0])
            check(settings == row["settings"] and instant(row["at"]) <= instant(at), "SHADOW_SELECTION")
            check(instant(now()) - end <= timedelta(seconds=10), "LATE_COMPUTE")
            state = _unavailable(e, settings, at)
            if state:
                for part in ("PART1", "PART2"):
                    for _, incident in guard.outstanding(e.b, at, symbol, part):
                        state.extend(incident["reasons"])
                prices = e.feed.minutes(settings, at, day, end.isoformat())
                if any(not rows or instant(rows[-1]["end"]) != end for rows in prices.values()):
                    state.append("SHADOW_MINUTE_GAP")
                raise ValueError(state[0])
            opening = row
            chosen = self
            choice = None
            if row.get("flow_pair") and index:
                choice = switch.locked(e.b, key)
                check(instant(choice["at"]) <= instant(at), "R09_CHOICE_CHANGED")
                rec["flow_choice"] = choice
                fallback["flow_choice"] = choice
                switch.verify_record(e.b, key, rec)
                check(choice["branch"], "R09_NO_READY_FLOW")
                row = switch.model(row, choice["branch"])
            ctx = self._restore(e, opening, at)
            if choice:
                if choice["branch"] == switch.PROXY:
                    ctx = ctx.alternate
                    chosen = self._alternate
                check(ctx.model["verified_digest"] == choice["model"], "R09_MODEL_SCOPE")
            if self.produce and chosen:
                from .feature_producer import PRODUCER

                check(ctx.plan["producer"] == PRODUCER, "FEATURE_MODE")
                if (
                    chosen.primary_gap
                    and chosen.primary_gap[0] == key
                    and not (ctx.delivery / ctx.filename(index)).exists()
                ):
                    raise ValueError(chosen.primary_gap[1])
                if chosen.delivery and chosen.delivery[0] == key:
                    rec["feature_delivery"] = chosen.delivery[1]
                    check(
                        chosen.delivery[1]["status"] == "AWAITING_REVIEW",
                        chosen.delivery[1].get("reason", "FEATURE_NOT_READY"),
                    )
                    private_payload = source.private_read(ctx.delivery / ctx.filename(index))
                    check(
                        source.digest(private_payload) == chosen.delivery[1]["payload"], "FEATURE_CHANGED"
                    )
            warm = chosen.prepared if chosen and chosen.prepared and chosen.prepared[0] == key else None
            if chosen:
                chosen.prepared = None
            signal, inputs, proof, anchors, prefix, panel, expiries = ctx.slot(
                e.feed, settings, index, end, at, warmed_panel=warm[4] if warm else None
            )
            if warm:
                _, binding, prepared, circuit, _ = warm
                check(
                    binding == bind([row["opening_pin"], proof, anchors, prefix, expiries])
                    and prepared.model == row["model_digest"],
                    "SHADOW_SLOT_CHANGED",
                )
            else:
                prepared = ReviewedSlot(signal, copy(ctx.calculation), inputs, circuit)
            if choice:
                grant = choice["qualified"][choice["branch"]]
                check(
                    grant["binding"] == bind([row["opening_pin"], proof, anchors, prefix, expiries])
                    and not prepared.stop
                    and grant["witness"] == bind(proof),
                    "R09_CHOICE_CHANGED",
                )
            validity = dict(
                schema="minute-validity/1",
                minute=ctx.current(self.home, settings, now(), e.b.mode),
                anchors=expiries,
            )
            expires = source.expires_at(end, row, proof, validity)
            check(
                not restrictions.interruption_since(e.feed, settings, day, at, now()),
                "ISSUE_INTERRUPTION",
            )
            cost_proof = source.slot_cost(e.feed, settings, day, index, end, at, inputs)
            market = source.market_from_feed(e.feed, row, rec) if not prepared.stop else None
            residual = (
                source.residual_from_feed(e.feed, row, rec)
                if "residual_basis" in row and not prepared.stop
                else None
            )
            if residual:
                check(residual["reference"] in proof["approved_refs"], "R02_RESIDUAL_REFERENCE")
            reversals = None
            if not prepared.stop and slot_reversal.required(row, index):
                reversals = source.reversals_from_feed(e.feed, row, rec)
                check(
                    all(v["reference"] in proof["approved_refs"] for v in reversals.values()),
                    "R02_REVERSAL_REFERENCE",
                )
            trade = None
            if slot_flow.needed(row.get("flow_profile"), index) and not prepared.stop:
                rows = e.feed.minutes(settings, at, day, end.isoformat())[symbol]
                trade = source.trade_observation(
                    row, index, rows, end, inputs["features"]["received_at"], inputs["delivery"]["flow"]
                )
                check(
                    trade["reference"] == inputs["features"]["order_flow_quality_ref"]
                    and trade["reference"] in proof["approved_refs"],
                    "R02_FLOW_PROOF",
                )
            independent = (
                flow.estimate(e, row, observation, memo[1] if memo and memo[0] == key else None)
                if not prepared.stop
                else None
            )
            issue = dispatch_slot(signal, clock=now, prepared=prepared, cost_proof=cost_proof)
            if issue["kind"] == "PREDICTION":
                check(instant(issue["issued_at"]) < expires, "SHADOW_EXPIRED")
                comparison = source.bind_market(market, issue)
                if reversals:
                    rec["reversals"] = reversals
                if trade:
                    rec["primary_flow"] = trade
                if residual:
                    rec["residual"] = residual
                if "opening_plan" in row:
                    rec["application"] = slot_opening.application(row["opening_plan"], row["prior"], end)
                if "volume_profile" in ctx.model["factor_review"]:
                    rec["volume"] = slot_volume.observation(
                        ctx.model["factor_review"],
                        row["prior"],
                        end,
                        inputs["delivery"]["minutes"],
                        row["calendar_version"],
                    )
                if independent is not None:
                    rec["ofi_control"] = flow.freeze(independent, issue)
                if issue["cost"]["outcome"] != "UNKNOWN":
                    rec["cost_proof"] = cost_proof
                rec.update(
                    proof=proof,
                    anchors=anchors,
                    minute_prefix=prefix,
                    market_control=comparison,
                    validity=validity,
                    flags=inputs["flags"],
                    features=inputs["features"],
                    expires_at=expires.isoformat(),
                )
        except source.ERRORS as exc:
            issue = stopped(signal, now(), source.reason(exc), *state)
        state = circuit.snapshot()
        if state.get("global"):
            guard.trip(e.b, now(), "PART2", "ALL", state["global"])
        for who, causes in state.get("instruments", {}).items():
            guard.trip(e.b, now(), "PART2", who, causes)
        floor = max((e.b.at, at), key=instant)
        rec.update(at=issue.get("issued_at") or max((now(), floor), key=instant), forecast=issue)
        if issue["kind"] == "NO_PREDICTION":
            issue["observed_at"] = rec["at"]
        # A valid raw quote can warm future days even if the primary model
        # is unavailable. A withdrawn proof cannot enter either calculation.
        if observation and "raw" in observation:
            verified = flow.inspect(e, row, index, end, at)
            if verified != observation:
                observation = None
                if "ofi_control" in rec:
                    rec["ofi_control"] = flow.freeze(
                        dict(
                            mode="MISSING",
                            mean_bps=None,
                            reason=(verified or {}).get("reason", "FLOW_CHANGED"),
                        ),
                        issue,
                    )
        rec["envelope"] = _message(row, rec, code=self.code)
        if issue["kind"] == "PREDICTION":
            # Check against the time *after* validating the transport and comparison.
            # Do not admit later prices or announcements to the numerical prediction.
            try:
                sent = now()
                t = instant(sent)
                check(instant(floor) <= instant(rec["at"]) <= t, "SHADOW_CLOCK")
                check(t <= end + timedelta(seconds=10), "LATE_COMPUTE")
                check(t < expires, "SHADOW_EXPIRED")
                check(
                    not restrictions.interruption_since(e.feed, settings, day, at, sent),
                    "ISSUE_INTERRUPTION",
                )
                for part in ("PART1", "PART2"):
                    check(not guard.outstanding(e.b, sent, symbol, part), "HOLD_" + part)
                # A listing already known at the input cutoff can expire while
                # the final checks run. Keep those limits even with no later input.
                limits = tuple(
                    span
                    for leg in ("symbol", "market", "sector")
                    for span in restrictions.intervals(e.feed, settings[leg], sent, settings["peers"])
                )
                # Veto only. The original input cutoff remains frozen, and
                # time reading the final receipts counts against the deadline.
                check(
                    ctx.current(self.home, settings, sent, e.b.mode) == validity["minute"],
                    "SHADOW_VALIDITY",
                )
                source.confirm_slot(ctx, index, proof, panel)
                if opening.get("gate_links"):
                    from .gate_handoff import current

                    current(e.b, opening, sent)
                if veto := e.restored_minutes.gap(settings, at, day, end):
                    observation = None
                    guard.slot_holds(e.b, symbol, sent, [veto])
                    raise ValueError(veto)
                inspected = now()
                check(instant(inspected) >= t, "SHADOW_CLOCK")
                if veto := prefix_veto(e.b, e.dates[day], end, inspected):
                    observation = None
                    guard.slot_holds(e.b, symbol, inspected, [veto])
                    raise ValueError(veto)
                if observation and "raw" in observation:
                    reason = flow.withdrawal(e.b, row, observation["raw"])
                    if reason:
                        observation = None
                        rec["ofi_control"] = dict(mode="MISSING", mean_bps=None, reason=reason)
                release = now()
                actual = instant(release)
                check(actual >= instant(inspected), "SHADOW_CLOCK")
                check(actual <= end + timedelta(seconds=10), "LATE_COMPUTE")
                check(actual < expires, "SHADOW_EXPIRED")
                check(not restrictions.crosses(limits, t, actual), "ISSUE_INTERRUPTION")
                deadline = end + timedelta(seconds=10)
                # Each additional pass crosses at least one new journal
                # timestamp. Never spin on mere sub-millisecond clock movement.
                # The issue clock includes the time spent reopening the last
                # trade evidence. Recheck when another supplement can be seen
                # by that clock, even exactly at the receipt timestamp.
                supplements = bool(
                    "primary_flow" in rec
                    or rec.get("cost_proof")
                    or (observation and observation.get("raw"))
                )
                new_input = (
                    source.next_supplement(e.feed, row, rec, at, deadline) if supplements else None
                )
                while True:
                    if actual > t:
                        check(
                            not restrictions.interruption_since(e.feed, settings, day, sent, release),
                            "ISSUE_INTERRUPTION",
                        )
                        for part in ("PART1", "PART2"):
                            check(not guard.outstanding(e.b, release, symbol, part), "HOLD_" + part)
                        limits = tuple(
                            span
                            for leg in ("symbol", "market", "sector")
                            for span in restrictions.intervals(
                                e.feed, settings[leg], release, settings["peers"]
                            )
                        )
                        # The evidence supporting the selected gate can be
                        # retired between confirmation and the issue stamp.
                        if opening.get("gate_links"):
                            current(e.b, opening, release)
                    if new_input is not None and actual >= new_input:
                        if (
                            rec.get("cost_proof")
                            and source.slot_cost(e.feed, settings, day, index, end, release, inputs)
                            != rec["cost_proof"]
                        ):
                            from ..costs import cost_display

                            rec.pop("cost_proof")
                            rec["forecast"]["cost"] = cost_display(
                                rec["forecast"]["r_hat_bps"], None, None
                            )
                        if observation and "raw" in observation:
                            latest = flow.inspect(e, row, index, end, release)
                            if latest != observation:
                                observation = None
                                rec["ofi_control"] = dict(
                                    mode="MISSING",
                                    mean_bps=None,
                                    reason=(latest or {}).get("reason", "FLOW_CHANGED"),
                                )
                        new_input = source.next_supplement(e.feed, row, rec, release, deadline)
                    if "primary_flow" in rec:
                        source.checked_trade(e.feed, row, rec, at=release, verifier=ctx.verifier)
                    next_at = restrictions.next_veto_clock(e.feed, release, deadline)
                    if new_input is not None and (next_at is None or new_input < next_at):
                        next_at = new_input
                    stamped = now()
                    final = instant(stamped)
                    check(final >= actual, "SHADOW_CLOCK")
                    check(final <= deadline, "LATE_COMPUTE")
                    check(final < expires, "SHADOW_EXPIRED")
                    check(not restrictions.crosses(limits, actual, final), "ISSUE_INTERRUPTION")
                    if next_at is None or final < next_at:
                        break
                    sent, t, release, actual = release, actual, stamped, final
                _release(row, rec, signal, stamped)
            except source.ERRORS as exc:
                observed = max((now(), floor, rec["at"]), key=instant)
                issue = stopped(signal, observed, source.reason(exc))
                rec = dict(fallback, at=observed, forecast=issue)
                rec["envelope"] = _message(row, rec, code=self.code)
        if "LATE_COMPUTE" in issue.get("reason_codes", []):
            guard.slot_holds(e.b, symbol, rec["at"], ["LATE_COMPUTE"])
        e.b.advance(rec["at"])
        e.b.send(SLOT, key, rec)
        if observation and observation["mode"] == flow.TRUE:
            if issue["kind"] == "PREDICTION" or (
                # A vetoed primary forecast bypasses the ordinary release
                # loop. A separately retained quote must still be clean at
                # the actual refusal clock, including an equal-time packet.
                flow.inspect(e, row, index, end, rec["at"]) == observation
                and not e.restored_minutes.gap(settings, rec["at"], day, end)
                and not flow.withdrawal(e.b, row, observation["raw"])
                and not stream_veto(e.b, end, now())
            ):
                flow.retain(e.b, row, observation["raw"])
        return dict(
            issued=issue["kind"] == "PREDICTION", at=rec["at"], gaps=issue.get("reason_codes", [])
        )

    def execute(self, e, task, at):
        from .approved_settlement import settle

        check(e.b.mode in ("fixture", "local"), "SHADOW_MODE")
        if task.name == "prepare" and task.part in ("friday", "v1"):
            from .approved_training import prepare

            return prepare(e, task)
        day = task.target
        current = e.b.read("daily", day)
        if task.name not in ("activate", "slot", "settle", "review", "end", "intake"):
            return None
        if not current and task.name in ("slot", "activate"):
            return dict(issued=False, gaps=["NO_ACTIVATION"])
        if task.name == "activate":
            return self._activate(e, day, current["settings"], at)
        if task.name == "slot":
            result = self._slot(e, task, current["settings"], at)
        else:
            result = {}
        result.update(settle(e, e.b.at, day, task.name))
        if task.name in ("review", "intake"):
            from . import approved_execution as execution

            row = e.b.read(DAY, day)
            if (
                row
                and row.get("controls", {}).get("execution")
                and execution.active(e, day, instant(e.b.at))
            ):
                errors = execution.capture(e, row, e.b.at)
                if task.name == "review":
                    execution.summarize(e, row, e.b.at, "close", errors)
        return result
