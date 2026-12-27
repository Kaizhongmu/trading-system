"""Nightly training on checked, complete M3 sessions. No activation authority."""
from __future__ import annotations

from ..core import check, instant
from ..slots import Window, MINUTE, HORIZON
from .. import slot_opening, slot_flow
from . import approved_source as src, approved_candidates as candidate_gate, signal_training as train
from .approved_feedback import REVIEW, PANEL
from .approved_settlement import check_day
from .approved_shadow import DAY
from .outcomes import bind
from . import flow_switch as switch
from .signal_checks import validate_trials
from .signal_factors import scope
from .signal_kernel import branch, drift
from .signal_plan import complete_day, comparison_plan
from .signal_review import factor_watch

TOPIC = "approved_training"


def _batch(day, panel, session, cutoff):
    """Use the normalization, prior, variance and contributions frozen at each issue."""
    p = day["prior"]
    regime = p["regime"]
    card = dict(
        mu_id=p["mu_id_bps"],
        sigma_day=p["sigma_day_bps"],
        q_sigma=p["q_sigma"],
        regime=dict(trend=regime["trend"], range=regime["range_bound"], event=regime["event"]),
        version=p["prior_card_id"],
    )
    opening, close = instant(session["open_at"]), instant(session["close_at"])
    duration = (close - opening) // MINUTE
    selection = scope(day["settings"])
    check(selection[3] == 2 and close <= instant(panel["at"]) <= cutoff, "SHADOW_TRAIN_CLOCK")
    first = day
    if day.get("flow_pair"):
        summary = switch.review_scope(day, panel["points"])
        check(
            summary == panel.get("flow_scope") and day["model_digest"] == panel["activation"],
            "R09_MODEL_SCOPE",
        )
        day = switch.fitting_branch(day, summary)
        check(day["model_digest"] == panel["model"], "R09_MODEL_SCOPE")
    plan = day.get("opening_plan")
    check(panel.get("opening_plan") == plan, "SHADOW_TRAIN_PLAN")
    if plan:
        slot_opening.validate(plan, panel["factors"], session)
    from .. import slot_reversal

    reversals = {k for k in panel["factors"] if slot_reversal.definition(k)}
    check(
        panel.get("reversal_profile")
        == day.get("reversal_profile")
        == (slot_reversal.profile(reversals) if reversals else None),
        "SHADOW_TRAIN_SCOPE",
    )
    profile = day.get("flow_profile")
    selected = slot_flow.route(profile) if profile else None
    check(
        slot_flow.matches_panel(day, panel)
        and set(panel["factors"]).intersection(slot_flow.FACTORS)
        == ({selected.factor} if selected else set()),
        "SHADOW_TRAIN_SCOPE",
    )
    points = []
    for i, row in enumerate(panel["points"]):
        refs = row.get("reversal_refs", {})
        check(
            sorted(refs) == slot_reversal.required(day, i)
            and all(
                slot_reversal._valid_pin(ref)
                and abs(row["z"][k]) <= abs(slot_reversal.definition(k).multiplier)
                for k, ref in refs.items()
            ),
            "SHADOW_TRAIN_REVERSAL",
        )
        if selected:
            check(
                row["ofi_mode"] == (selected.mode if i else "MISSING")
                and set(row["z"]).intersection((*slot_flow.FACTORS, "ofi"))
                == ({selected.factor} if i else set())
                and (slot_flow._hash(row["primary_flow_ref"]) if i else "primary_flow_ref" not in row),
                "SHADOW_TRAIN_FLOW",
            )
        end, issued, ready = (instant(row[k]) for k in ("end", "issued", "ready"))
        issued_model = day["model_digest"]
        current_plan = plan
        current_names = panel["factors"]
        if first.get("flow_pair"):
            actual = day if i else first
            issued_model = actual["model_digest"]
            current_plan = actual["opening_plan"]
            current_names = sorted(current_plan["starts"])
            check(
                row["model_used_digest"] == actual["model_digest"]
                and (slot_flow._hash(row["flow_choice_ref"]) if i else row["flow_choice_ref"] is None),
                "R09_MODEL_SCOPE",
            )
        state = slot_opening.application(current_plan, p, end) if plan else None
        waiting = state["waiting"] if state else []
        check(
            row.get("application") == state
            and i == row["slot"]
            and opening + (i + 1) * 2 * MINUTE == end
            and end <= issued < end + HORIZON <= close
            and end + HORIZON <= ready <= instant(panel["at"])
            and sorted([*row["z"], *waiting]) == current_names
            and (
                not row["terms"] and row["mean"] == row["drift"]
                if waiting
                else sorted(row["terms"]) == panel["factors"]
            ),
            "SHADOW_TRAIN_POINT",
        )
        win = Window(
            row["end"], (end + HORIZON).isoformat(), row["fraction"], row["sigma"], row["sigma"] * 0.5
        )
        check(drift(win, card["mu_id"], row["realized"]) == row["drift"], "SHADOW_TRAIN_DRIFT")
        cost = None if waiting else row["cost"]
        features = dict(
            scope=selection,
            duration=duration,
            available_at=row["issued"],
            ofi_mode=row["ofi_mode"],
            digest=row["feature_ref"],
            quality=dict(restart_minute=0, cost_receipt=cost),
        )
        pred = dict(
            day=day["day"],
            slot=i,
            issued_at=row["issued"],
            mean_bps=row["mean"],
            sigma_bps=row["sigma"],
            features_digest=row["feature_ref"],
            model_version=issued_model,
            contributions=row["terms"],
            **(dict(model_used=state["model_used"], plan_digest=state["plan_digest"]) if state else {}),
            forecast_id=row["forecast"],
        )
        pred["digest"] = bind(pred)
        points.append(
            dict(
                day=day["day"],
                slot=i,
                end=end,
                issued=issued,
                ready=ready,
                win=win,
                card=card,
                probs=regime,
                key=branch(card, regime, row["major"]),
                major=row["major"],
                realized=row["realized"],
                cost=cost["round_trip_bps"] if cost else None,
                y=row["y"],
                market=row["market"],
                z=row["z"],
                drift=row["drift"],
                row=dict(features=features, prediction=pred),
            )
        )
    check(complete_day(points), "SHADOW_TRAIN_PARTIAL")
    return points


def _current_inputs(feed, day, doc, points, cutoff, reference):
    """Apply revisions known at this fit, without mutating an issued panel or forecast."""
    from .approved_flow import changed, link

    symbol = day["symbol"]
    for point, row in zip(points, doc["points"]):
        if row.get("primary_flow_ref"):
            check(
                not feed.changed_supplement(
                    switch.PROXY_INPUT
                    if row.get("flow_branch") == switch.PROXY
                    else switch.PRIMARY_INPUT,
                    symbol,
                    day["day"],
                    row["end"],
                    row["issued"],
                    cutoff,
                ),
                "R02_FLOW_CHANGED",
            )
        obs = row.get("flow") or {}
        if reference and obs.get("raw") and not changed(feed, obs["raw"], cutoff):
            link(point, obs, reference)
        proof = row.get("cost")
        if proof and feed.changed_supplement(
            "cost_evidence",
            symbol,
            day["day"],
            row["end"],
            row["issued"],
            cutoff,
            minute=proof["minute_ref"],
        ):
            point["cost"] = None
            point["row"]["features"]["quality"]["cost_receipt"] = None


def _panels(b, settings, dates, through, cutoff, root):
    """Keep calendar holes, never trade incomplete days for older successful ones."""
    from .minute_resume import disputed_prefixes
    from .inputs import Feed
    from .approved_flow import series

    feed = Feed(b)
    reference = series(root, "best_quotes") if "best_quotes" in root.get("controls", {}) else None
    disputed = disputed_prefixes(b, cutoff.isoformat())
    panel, versions, excluded = {}, {}, {}
    latest = None
    for d, session in reversed(dates.items()):
        if d > through:
            continue
        r = b.read(REVIEW, d)
        if not r or instant(r["at"]) > cutoff or r.get("settings") != bind(settings):
            continue
        if d in disputed:
            excluded[d] = "DISPUTED_MINUTE"
            continue
        if not r.get("panel"):
            excluded[d] = "INCOMPLETE_DAY"
            continue
        try:
            row = b.read(DAY, d)
            check_day(row)
            doc = b.read(PANEL, r["panel"])
            check(
                doc.get("flow_scope") == r.get("flow_scope") and row["model_digest"] == r["model"],
                "R09_MODEL_SCOPE",
            )
            branch = switch.fitting_branch(row, doc.get("flow_scope"))
            if row.get("flow_pair"):
                switch.training_refs(b, row, doc)
            check(
                bind(doc) == r["panel"]
                and doc["day"] == row["day"] == r["day"] == d
                and doc["symbol"] == row["symbol"] == r["symbol"] == settings["symbol"]
                and doc["settings"] == r["settings"]
                and row["settings"] == settings
                and doc["prior"] == row["prior"]["prior_card_id"]
                and doc["at"] == r["at"]
                and doc["model"] == branch["model_digest"]
                and doc["feeds"] == bind(row["feeds"]) == bind(root["feeds"])
                and doc["rule"] == branch["rule_version"] == root["rule_version"]
                and doc.get("opening_plan") == root.get("opening_plan")
                and doc.get("reversal_profile") == root.get("reversal_profile")
                and slot_flow.matches_panel(root, doc)
                and doc["factors"]
                == sorted(x["factor_id"] for x in root["frozen_model"]["coefficients"]["trend"])
                and len(doc["points"]) == r["issued"] == r["planned"] == r["metrics"]["n"]
                and not r["missing"],
                "SHADOW_TRAIN_SCOPE",
            )
            points = _batch(row, doc, session, cutoff)
            _current_inputs(feed, row, doc, points, cutoff.isoformat(), reference)
            from .approved_execution import attach_training

            if root.get("controls", {}).get("execution") == row.get("controls", {}).get("execution"):
                attach_training(b, row, points, cutoff.isoformat())
            if latest is None:
                latest = doc
            check(doc["factors"] == latest["factors"], "SHADOW_TRAIN_SCOPE")
            panel[d] = points
            versions[d] = r["panel"]
        except src.ERRORS as exc:
            excluded[d] = src.reason(exc)
    return {d: panel.get(d, []) for d in dates}, versions, excluded


def _paired_scope(rows, scope):
    """Keep price and factor inputs. Only the declared venue and feed can price a trade."""

    def matching(p):
        row = p["row"]
        tape = row.get("execution")
        if not tape:
            return p
        origin = [tape.get("venue_scope"), tape.get("source_ref")]
        if origin == scope or (
            origin == [None, None]
            and scope is None
            and not row["features"]["quality"].get("approved_execution")
        ):
            return p
        return dict(p, row={k: v for k, v in row.items() if k != "execution"})

    return {d: [matching(p) for p in batch] for d, batch in rows.items()}


def _learn(rows, days, names, settings, at, weekly, *, registered=False, forward=None):
    if forward:
        rows = _paired_scope(rows, forward.get("execution_scope"))
    dates = list(days)
    params = train.parameters(settings)
    fitted = None
    train_dates = dates[-train.TRAIN - train.EMBARGO : -train.EMBARGO]
    eligible = train.eligible(rows, train_dates, names, as_of=at)
    count = len({p["day"] for p in eligible})
    if weekly and count >= 2 and names:
        fitted = train.fit_model(eligible, names, params, gated=True)
    # Only compare models on the same rows. The live path cannot promote
    # its own refit. Missing execution and order flow stay absent.
    watch = factor_watch(rows, names, dates, at)
    specs = {
        "without/"
        + x: dict(before=[k for k in names if k != x], after=names, gate=False, base_gate=False)
        for x in names
    }
    if forward or not registered:
        specs["gate_lookup"] = dict(
            before=names,
            after=names,
            gate=True,
            base_gate=False,
            after_day=forward["after_day"] if forward else None,
        )
    # The anchor precedes a two-minute quote interval. The first slot is still
    # required in each primary ledger, but never has a same-session anchor.
    common_plan = comparison_plan(names, 2, policy="reviewed-ofi/1")
    for spec in specs.values():
        spec["comparison_plan"] = common_plan
    family, reports = None, {}
    used = {} if forward else None
    if weekly and names and len(dates) >= train.TRAIN + train.EMBARGO + train.TEST:
        family, reports = validate_trials(specs, days, rows, params, at, used=used)
    return dict(
        train_days=count,
        train_observations=len(eligible),
        # Input coverage before the embargo. Simulated trading counts only
        # non-overlapping positions, while alternative models need all tapes.
        coverage=dict(
            cost=sum(p.get("cost") is not None for batch in rows.values() for p in batch),
            execution=sum(
                bool(p["row"]["features"]["quality"].get("approved_execution"))
                for batch in rows.values()
                for p in batch
            ),
            flow=sum(train.verified_flow(p) for batch in rows.values() for p in batch),
        ),
        training_window=train.TRAIN,
        embargo=train.EMBARGO,
        required_oos=train.OOS,
        comparison_plan=common_plan,
        parameters=params,
        study=fitted,
        study_id=bind(fitted) if fitted else None,
        watch=watch,
        trials=reports,
        **(dict(family=family, used_windows=used) if forward else {}),
    )


def prepare(e, task):
    """Use only the exact cutoff and target of the shared Friday or night job."""
    cutoff = task.when.isoformat()
    settings = e.b.latest("selection", cutoff)
    previous = e.dates[task.target]["previous_session"]
    last = e.b.read(DAY, previous)
    if (
        not last
        or last["settings"] != settings
        or not last["slot_ready"]
        or instant(last["at"]) > task.when
    ):
        return None
    check_day(last)
    days, target = train.schedule(e.calendar, cutoff)
    check(target == task.target and previous == next(reversed(days)), "SHADOW_TRAIN_CALENDAR")
    weekly = task.part == "friday"
    from . import approved_execution as execution

    sealed = None
    if "execution" in last.get("controls", {}) and execution.active(e, previous, task.when):
        errors = execution.capture(e, last, cutoff)
        sealed = execution.summarize(e, last, cutoff, "night", errors)
    findings = e.b.read("learning", task.key)
    proposals = [x["candidate_id"] for x in findings["cards"]] if findings else []
    note = dict(
        source_day=previous,
        execution_review=sealed and sealed["version"],
        symbol=last["symbol"],
        settings=bind(settings),
        at=e.b.at,
        cutoff=cutoff,
        model=last["model_digest"],
        target=task.target,
        revision=task.part,
        weekly=weekly,
        decision="RETAIN",
        orders=False,
        production=False,
        day_credit=0,
    )
    try:
        first = next(
            (r["day"] for _, r, _ in e.b.rows(REVIEW, cutoff) if r.get("settings") == bind(settings)),
            previous,
        )
        days = {d: s for d, s in days.items() if d >= first}
        check(last.get("frozen_model"), "NO_FROZEN_COMPARISON")
        if last.get("flow_pair"):
            observed = e.b.read(REVIEW, previous)
            if observed and instant(observed["at"]) <= task.when:
                status = observed.get("flow_scope")
                note["flow_scope"] = status
                if status and status["fit_branch"] and observed.get("panel"):
                    last = switch.fitting_branch(last, status)
                    note["fit_model"] = last["model_digest"]
        names = sorted(x["factor_id"] for x in last["frozen_model"]["coefficients"]["trend"])
        panel, versions, excluded = _panels(e.b, settings, days, previous, task.when, last)
        state = None
        unavailable = None
        try:
            state = candidate_gate.register(e, last, names, cutoff, days)
        except src.ERRORS as exc:
            unavailable = src.reason(exc)
        forward = candidate_gate.scope_trial(state, days, versions, weekly and previous in versions)
        stats = _learn(
            panel,
            days,
            names,
            settings,
            task.when,
            weekly,
            registered=bool(state or unavailable),
            forward=forward,
        )
        if weekly and "best_quotes" in last.get("controls", {}):
            from .approved_flow import refit

            stats["ofi_fit"] = refit(
                e.b, last, days, panel, stats["parameters"], fit_at=cutoff, target=task.target
            )
        note["factors"] = names
        candidate_gate.finish(e.b, state, note, stats, days, panel, versions, forward)
        reasons = []
        if previous not in versions:
            reasons.append(
                "R09_MIXED_FLOW_DAY"
                if excluded.get(previous) == "R09_MIXED_FLOW_DAY"
                else "NO_COMPLETE_SESSION"
            )
        if len(versions) < train.TRAIN + train.EMBARGO + train.OOS:
            reasons.append("S31_S34_WARMUP")
        if not proposals and not state:
            reasons.append("NO_ELIGIBLE_NEW_EVIDENCE")
        if unavailable:
            reasons.append(unavailable)
        decisions = []
        for candidate in proposals:
            why = "ALREADY_ACTIVE" if candidate in names else "NO_SIGNED_FACTOR_HISTORY"
            if candidate != candidate_gate.NAME:
                decisions.append(dict(candidate=candidate, status="RETAIN", reasons=[why]))
        if state:
            decisions.append(
                dict(candidate=candidate_gate.NAME, status=state["status"], reasons=state["reasons"])
            )
        elif candidate_gate.NAME in proposals:
            decisions.append(
                dict(
                    candidate=candidate_gate.NAME, status="RETAIN", reasons=[unavailable or "GATE_ORIGIN"]
                )
            )
        if not reasons:
            reasons.append("NO_APPROVED_CHANGE")
        note.update(
            stats,
            factors=names,
            panels=versions,
            excluded=excluded,
            closed=len(days),
            complete=len(versions),
            points=sum(len(v) for v in panel.values()),
            **(
                dict(
                    applicable_points=sum(
                        p["row"]["prediction"].get("model_used") == slot_opening.ACTIVE
                        for ps in panel.values()
                        for p in ps
                    )
                )
                if "opening_plan" in last
                else {}
            ),
            reasons=reasons,
            decisions=decisions,
        )
    except src.ERRORS as exc:
        note.update(reasons=[src.reason(exc)], decision="UNAVAILABLE")
    note["version"] = bind(note)
    e.b.send(TOPIC, task.key, note)
    return dict(decision=note["decision"], review=note["version"], gaps=note["reasons"])
