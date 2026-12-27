"""One forward-only Part 1 trial. No write access to active cards, orders or selection.

Hooks run inside a Book.once job. Only new, isolated journal topics are written.
The candidate changes the negative-return risk loading, never the fitted mean.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta

from .. import change_review, fills, shadow, training
from ..calibration import log_score
from ..core import canonical, check, decode, instant
from ..observations import log_bps
from ..run_policy import overlay
from ..trading_clock import calendar_rows, check_batch_clock
from . import daily, outcomes, review_io
from .clock import SCHEDULE_NOTICE, et
from .daily_data import analysis, parameters, pin, verify
from .inputs import Feed, utc

PARAMETER = "negative_loading"
RULE = "daily-negative-risk-1"
CONTROLS = (*shadow._FIRST["PART1"], "stable")
OOS, STREAK = 60, 10
BUCKET = "OPEN_CLOSE"
ERRORS = (KeyError, ValueError, TypeError, ArithmeticError, IndexError, AttributeError)
END = ("REJECTED", "ROLLBACK_ALERT")


def _session(day):
    day = date.fromisoformat(day)
    (row,) = calendar_rows(day, day, available_at=SCHEDULE_NOTICE)
    check(row["open_at"], "CLOSED_SESSION")
    return row


def _topic(settings):
    return "part1_trial/" + pin(settings)


def _start(settings):
    return dict(
        status="WAITING_REVIEW",
        candidate=None,
        parameter=PARAMETER,
        old_value=parameters(settings)["defaults"][PARAMETER],
        new_value=None,
        registered_at=None,
        training_days=0,
        oos_days=0,
        shadow_days=0,
        live_streak=0,
        reasons=["NO_ELIGIBLE_TASK"],
        ready=False,
        effective_from=None,
        card_ref=None,
        production=False,
        orders=False,
        paired_days=0,
        issued_days=0,
        scope=pin(settings),
    )


def _public(state):
    return {k: v for k, v in state.items() if not k.startswith("_")}


def _state(book, settings, at):
    topic = _topic(settings)
    latest = book.conn.execute(
        """SELECT id FROM messages WHERE topic=? AND at<=?
                               ORDER BY at DESC,seq DESC LIMIT 1""",
        (topic, utc(at)),
    ).fetchone()
    if latest is None:
        return _start(settings)
    state = _record(book, topic, latest[0], at)
    check(
        state.pop("_digest") == pin(state)
        and state["scope"] == pin(settings)
        and state["production"] is False
        and state["orders"] is False,
        "TRIAL_STATE",
    )
    if state["candidate"]:
        reg = _record(book, "part1_registration", state["candidate"], at)
        check(
            reg
            and pin(reg) == state["candidate"]
            and reg["scope"] == pin(settings)
            and reg["mode"] == book.mode
            and reg["rule"] == RULE
            and reg["new"] == state["new_value"]
            and reg["old"] == state["old_value"]
            and reg["registered_at"] == state["registered_at"]
            and reg["t22"] == overlay()["T22"]["one_sided"]
            and reg["controls"] == list(CONTROLS)
            and reg["minimum_oos"] == OOS
            and reg["minimum_shadow"] == STREAK
            and (
                book.mode == "local" or not (state["ready"] or state["oos_days"] or state["shadow_days"])
            ),
            "TRIAL_REGISTRATION",
        )
        if state["ready"]:
            check(
                state["status"] == "VALIDATED_RESEARCH"
                and state["oos_days"] == OOS
                and state["live_streak"] >= STREAK
                and state["effective_from"]
                and not state["oos"]["blockers"]
                and not state["shadow"]["blockers"]
                and state["shadow"]["first"] > state["oos"]["last"],
                "TRIAL_GATE",
            )
        if state.get("last_evaluated"):
            key = state["candidate"] + "/" + state["last_evaluated"]
            check(
                pin(_record(book, "part1_candidate_evaluation", key, at)) == state["_chain"], "TRIAL_SEAL"
            )
    return state


def _save(book, state):
    state["updated_at"] = book.at
    book.send("part1_trial/" + state["scope"], book.job, dict(state, _digest=pin(state)))
    return _public(state)


def _error(exc):
    return str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else "TRIAL_INPUT_ERROR"


def _failed(settings, exc):
    try:
        result = _start(settings)
    except ERRORS:
        result = dict(candidate=None, ready=False, production=False, orders=False)
    return dict(result, status="ISOLATED_ERROR", reasons=[_error(exc)])


def _isolated(book, settings, fn, **kw):
    """A rejected or invalid trial cannot roll back or modify the incumbent issue."""
    check(book.job and book.conn.in_transaction, "TRIAL_JOB")
    book.conn.execute("SAVEPOINT part1_trial")
    try:
        result = fn(book, settings, **kw)
    except Exception as exc:
        book.conn.execute("ROLLBACK TO part1_trial")
        result = _failed(settings, exc)
        if not book.read("part1_trial_error", book.job):
            book.send("part1_trial_error", book.job, result)
    finally:
        book.conn.execute("RELEASE part1_trial")
    return result


def summary(book, settings, at):
    """Return just the last visible state for this exact selection."""
    try:
        return _public(_state(book, settings, at))
    except ERRORS as exc:
        return _failed(settings, exc)


def _record(book, topic, key, at):
    """Fetch a single time-visible object and check its recorded content identity."""
    r = book.conn.execute(
        "SELECT at,body,version FROM messages WHERE topic=? AND id=? AND at<=?", (topic, key, utc(at))
    ).fetchone()
    if r is None:
        return None
    stamp, raw, version = r
    body = decode(raw)
    check(pin([topic, key, stamp, body]) == version, "TRIAL_MESSAGE_VERSION")
    if topic in ("part1_candidate_issue", "daily"):
        check(instant(body["at"]) == instant(stamp), "TRIAL_ISSUE_CLOCK")
    if topic == "part1_candidate_prepared":
        check(body["frozen_at"] == stamp, "TRIAL_FREEZE_CLOCK")
    return body


def _issued(book, settings, day, at):
    row = _record(book, "daily", day, at)
    check(
        row
        and row["day"] == day
        and row["issued"] is True
        and row["settings"] == settings
        and row["symbol"] == settings["symbol"],
        "NO_CURRENT_ISSUE",
    )
    card = row["card"]
    check(
        card["target"] == day
        and card["symbol"] == settings["symbol"]
        and instant(card["at"]) <= instant(row["at"]) < instant(_session(day)["open_at"])
        and pin({k: v for k, v in card.items() if k != "version"}) == card["version"]
        and pin(card) == row["checkpoint"]["card"],
        "CURRENT_ISSUE_CHANGED",
    )
    return row


def _label(book, day, at):
    result = book.recorded("daily", day, at)
    if not result:
        return None
    check(
        instant(_session(day)["close_at"])
        <= instant(result["observed_at"])
        <= instant(result.get("input_cutoff", result["available_at"]))
        <= instant(result["available_at"])
        <= instant(at)
        and result["source"],
        "TRIAL_OUTCOME_CLOCK",
    )
    return result


def _scores(card, baseline, y):
    sigma = card["sigma_day"]
    return dict(
        trial=log_score(y, card["mu_id"], sigma),
        stable=log_score(y, baseline["mu_id"], baseline["sigma_day"]),
        zero_return=log_score(y, 0.0, sigma),
        market_beta=log_score(y, baseline["market_id"], sigma),
        previous_volatility=(
            log_score(y, 0.0, baseline["sigma_yesterday"]) if baseline["sigma_yesterday"] else None
        ),
    )


def _register(book, settings, at, review, *, defer=False):
    state = _state(book, settings, at)
    if state["candidate"] or getattr(book, "initializing", False):
        return _public(state)
    day = review["days"][0]["day"]
    check(
        len(review["days"]) == 1
        and review["mode"] == book.mode
        and instant(_session(day)["close_at"]) <= instant(review["as_of"]) <= instant(at)
        and review == _record(book, "review", day, book.at)
        and review["part1_review"] == daily.review(report=review),
        "TRIAL_REVIEW",
    )
    issued = _record(book, "daily", day, at)
    if not issued or not issued["issued"] or issued["settings"] != settings:
        return _public(state)
    row = _issued(book, settings, day, at)
    outcome = _label(book, day, at)
    pending = "part1_pending/" + state["scope"]
    if not outcome:
        if not defer and not book.read(pending, day):
            book.send(pending, day, dict(review=pin(review), day=day))
        state["reasons"] = ["WAITING_DAILY_OUTCOME"]
        return _save(book, state)
    scores = _scores(row["card"], row["card"], outcome["id"])
    failed = [k for k in CONTROLS[:-1] if scores[k] is not None and scores["stable"] <= scores[k]]
    match = {
        "intraday/zero": "zero_return",
        "intraday/yesterday": "previous_volatility",
        "intraday/market": "market_beta",
    }
    task = next(
        (
            r
            for r in review["part1_review"]["tasks"]
            if (match.get(r["scope"]) in failed and r["reason"] == "NO_LOG_SCORE_ADVANTAGE")
            or (defer and r["scope"] == "intraday" and r["reason"] == "NO_MATCHED_OUTCOME")
        ),
        None,
    )
    if not failed or not task:
        return _public(state)
    old = state["old_value"]
    value = 0.10 if old != 0.10 else 0.05
    plan = dict(
        rule=RULE,
        scope=state["scope"],
        registered_at=book.at,
        mode=book.mode,
        source_review=pin(review),
        trigger_day=day,
        source_task=task["id"],
        outcome=pin(outcome),
        failed=failed,
        old=old,
        new=value,
        parameter=PARAMETER,
        target="open_to_close",
        score="gaussian_log_bps",
        controls=list(CONTROLS),
        costs=BUCKET,
        position="sign(mu_id) if abs(mu_id) > median_cost else 0",
        paired_position="identical",
        stress="stress_p75",
        p75_method="linear",
        t22=overlay()["T22"]["one_sided"],
        minimum_oos=OOS,
        minimum_shadow=STREAK,
        production=False,
        orders=False,
    )
    key = pin(plan)
    book.send("part1_registration", key, plan)
    state.update(
        status="REGISTERED",
        candidate=key,
        registered_at=book.at,
        new_value=value,
        reasons=["WAIT_NEXT_V1"],
        trigger_day=day,
        _last=None,
        _oos=[],
        _run=[],
        _chain=key,
        gap_counts={},
    )
    return _save(book, state)


def register(*, book, settings, at, review):
    return _isolated(book, settings, _register, at=at, review=review)


def _late(book, settings, at):
    pending = "part1_pending/" + pin(settings)
    # Only an awaiting issue with a newly available actual needs a second look.
    q = """SELECT m.id,m.body FROM messages m JOIN labels y ON
          y.topic='daily' AND y.id=m.id AND y.at<=?
          LEFT JOIN labels done ON done.topic=m.topic AND done.id=m.id
          WHERE m.topic=? AND m.at<=? AND done.id IS NULL ORDER BY m.at LIMIT 5"""
    rows = list(book.conn.execute(q, (utc(at), pending, utc(at))))
    for day, raw in rows:
        review = _record(book, "review", day, at)
        check(review and pin(review) == decode(raw)["review"], "TRIAL_PENDING_REVIEW")
        status = _register(book, settings, at, review, defer=True)
        book.label(pending, day, dict(assessed_at=at, candidate=status["candidate"]))
        if status["candidate"]:
            return status
    return _save(book, _start(settings)) if rows else None


def _feed_record(book, kind, symbol, session, at, *, purpose=None):
    """Bounded receipt frontier. Day/symbol are checked inside the hashed envelope."""
    day = session["session_date"]
    begin = (
        _session(session["previous_session"])["close_at"] if kind == "daily_cost" else session["close_at"]
    )
    q = """SELECT sha,ready,data FROM inputs WHERE kind=? AND ready>=? AND ready<=?
           ORDER BY ready,sha"""
    relevant = []
    for sha, ready, raw in book.conn.execute(q, (kind, utc(begin), utc(at))):
        envelope = decode(raw)
        row = envelope["record"]
        if row.get("symbol") != symbol or row.get("day") != day:
            continue
        if purpose and row.get("purpose") != purpose:
            continue
        check(
            pin(envelope) == sha
            and envelope["kind"] == kind
            and instant(row["available_at"]) <= instant(ready) == instant(envelope["available_at"]),
            "TRIAL_TRANSPORT_CLOCK",
        )
        relevant.append((row, sha, ready))
    check(len(relevant) <= 1, "CONFLICTING_TRIAL_EVIDENCE")
    return relevant[0] if relevant else (None, None, None)


def _cost(book, symbol, session, at):
    try:
        row, ref, ready = _feed_record(book, "daily_cost", symbol, session, at)
        if not row:
            return None, "MISSING_DAILY_COST"
        check(
            row["verified_ref"] and row["instrument_id"] == symbol and row["time_bucket"] == BUCKET,
            "DAILY_COST_SCOPE",
        )
        pair = fills._cost_pair(
            row["costs"], symbol, BUCKET, row["available_at"], row["samples"], "linear"
        )
        check(pair and 0 <= pair[0] <= pair[1], "DAILY_COST_VALUES")
        return (
            dict(cost=pair[0], stress=pair[1], digest=ref, ref=row["verified_ref"], received=ready),
            None,
        )
    except (*ERRORS, ImportError):
        return None, "INVALID_DAILY_COST"


def _trade(book, issue, session, at, price):
    symbol, cost = issue["symbol"], issue["cost"]
    from .restrictions import trade_spans, crosses

    check(
        not crosses(
            trade_spans(Feed(book), symbol, session["session_date"], at),
            instant(session["open_at"]),
            instant(session["close_at"]),
        ),
        "DAILY_TRADE_INTERRUPTED",
    )
    row, ref, ready = _feed_record(book, "daily_execution", symbol, session, at)
    check(row, "MISSING_DAILY_EXECUTION")
    check(
        cost
        and row["verified_ref"]
        and row["verified_ref"] != cost["ref"]
        and row["instrument_id"] == symbol
        and row["adjustment"] == "adjusted"
        and row["adjustment_version"]
        and row["adjustment_version"] == price["adjustment_version"]
        and row["source_ref"]
        and row["interruptions"] == []
        and row["time_bucket"] == BUCKET
        and row["cost_ref"] == cost["ref"],
        "DAILY_EXECUTION_SCOPE",
    )
    entry, exit_ = row["entry"], row["exit"]
    check(
        instant(issue["at"])
        < instant(entry["at"])
        == instant(session["open_at"])
        < instant(exit_["at"])
        == instant(session["close_at"])
        <= instant(row["available_at"])
        and entry["executable"] is True
        and exit_["executable"] is True,
        "DAILY_EXECUTION_CLOCK",
    )
    gross = log_bps(entry["adjusted_price"], exit_["adjusted_price"])
    # The trade rule and the median cost threshold are locked before opening.
    # Use identical positions for the main and stress estimates.
    direction = issue["direction"]
    net = direction * gross - cost["cost"] if direction else 0.0
    stress = direction * gross - cost["stress"] if direction else 0.0
    return dict(
        digest=ref,
        ref=row["verified_ref"],
        available_at=ready,
        direction=direction,
        net=net,
        stress=stress,
    )


def _trial_key(candidate, cp):
    return pin([candidate, cp["target"], cp["revision"], cp["card"]])


def _candidate_fit(book, settings, current, state):
    """Share the exact weekly daily.fit result. The one loading affects only daily.prior."""
    check(current["config"] == parameters(settings), "TRIAL_PARAMETER_SCOPE")
    alt_settings = dict(settings, daily=dict(settings["daily"], negative_loading=state["new_value"]))
    changed = parameters(alt_settings)
    check(
        changed["defaults"][PARAMETER] != current["config"]["defaults"][PARAMETER], "NO_PARAMETER_CHANGE"
    )
    clone = deepcopy(current)
    clone["config"] = changed
    del clone["version"]
    clone["version"] = pin(clone)
    key = pin([state["candidate"], current["version"]])
    frozen = dict(parent=pin(current), baseline=clone, trial=state["candidate"])
    old = _record(book, "part1_candidate_fit", key, book.at)
    if old is None:
        book.send("part1_candidate_fit", key, frozen)
    else:
        check(old == frozen, "TRIAL_WEEKLY_CHANGED")
    return key, clone


def _matching(current, candidate):
    fields = (
        "symbol",
        "target",
        "at",
        "checkpoint",
        "panel_version",
        "research_version",
        "window_end",
        "rv_basis",
        "market_id",
        "sigma_yesterday",
        "beta_market",
        "beta_sector",
        "mu_id",
        "mu_on",
        "shares",
        "pre",
        "events",
    )
    check(
        current["sigma_day"] > 0
        and candidate["sigma_day"] > 0
        and all(canonical(current[k]) == canonical(candidate[k]) for k in fields),
        "TRIAL_PAIR_MISMATCH",
    )
    check(not any(x.startswith("T16_") for x in candidate["gaps"]), "TRIAL_COVERAGE_HOLD")


def _forecast(book, settings, common, cp, errors, state):
    at, day = common["at"], common["target"]
    clock = check_batch_clock(at, _session(day)["previous_session"], day, book.at)
    check(
        cp["settings"] == settings
        and cp["target"] == day
        and cp["at"] == at
        and cp["revision"] == clock.version
        and cp == _record(book, "checkpoint", book.job, book.at),
        "TRIAL_CHECKPOINT",
    )
    original = _record(book, "baseline", cp["baseline"], book.at)
    current = _record(book, "prior", cp["card"], book.at)
    check(
        current
        and pin(current) == cp["card"]
        and original
        and pin(original) == cp["baseline"]
        and cp["research"]
        == pin(common["research"])
        == pin(_record(book, "research", cp["research"], book.at)),
        "TRIAL_PARENT_CHANGED",
    )
    verify(original, settings, day, instant(at))
    analysis(common["research"], settings, day, instant(at))
    check(current == daily.prior(**common, baseline=original, errors=errors), "TRIAL_INPUT_MISMATCH")
    key, clone = _candidate_fit(book, settings, original, state)
    candidate = daily.prior(**common, baseline=clone, errors=errors)
    _matching(current, candidate)
    check(
        current["checkpoint"] == cp["revision"] and candidate["baseline_version"] == clone["version"],
        "TRIAL_REVISION",
    )
    ref = pin(candidate)
    if not book.read("part1_candidate_card", ref):
        book.send("part1_candidate_card", ref, candidate)
    record = dict(
        at=at,
        frozen_at=book.at,
        target=day,
        revision=cp["revision"],
        candidate=state["candidate"],
        phase=state["status"],
        baseline=key,
        trial_ref=ref,
        stable_ref=cp["card"],
        checkpoint=pin(cp),
        research=cp["research"],
        errors=pin(errors),
        ready=state["ready"] and day >= state["effective_from"],
        selection=pin(settings),
    )
    book.send("part1_candidate_prepared", _trial_key(state["candidate"], cp), record)
    state.update(
        card_ref=ref,
        training_days=original["cohort"]["effective_sessions"],
        weekly_version=clone["version"],
        parent_baseline=original["version"],
        target=day,
    )


def _activate(book, settings, row):
    day, at = row["day"], row["at"]
    state = _state(book, settings, at)
    if not state["candidate"] or state["status"] in END or getattr(book, "initializing", False):
        return _public(state)
    if row["issued"] is not True or row.get("revision") not in ("v1", "v2"):
        return dict(_public(state), reasons=["INCUMBENT_NOT_ISSUED"])
    check(row == _issued(book, settings, day, at), "TRIAL_CURRENT_SELECTION")
    cp = row["checkpoint"]
    key = _trial_key(state["candidate"], cp)
    frozen = _record(book, "part1_candidate_prepared", key, at)
    if frozen is None:
        return dict(_public(state), reasons=["TRIAL_NOT_PREPARED"])
    check(
        frozen["checkpoint"] == pin(cp)
        and frozen["candidate"] == state["candidate"]
        and frozen["selection"] == state["scope"]
        and frozen["target"] == day
        and frozen["stable_ref"] == pin(row["card"])
        and frozen["revision"] == row["revision"]
        and instant(state["registered_at"]) < instant(frozen["at"]) <= instant(at),
        "TRIAL_ACTIVATION",
    )
    card = _record(book, "part1_candidate_card", frozen["trial_ref"], at)
    check(pin(card) == frozen["trial_ref"], "TRIAL_CARD_CHANGED")
    _matching(row["card"], card)
    session = _session(day)
    cost, gap = _cost(book, row["symbol"], session, at)
    direction = None
    if cost:
        mu = card["mu_id"]
        direction = (1 if mu > 0 else -1) if abs(mu) > cost["cost"] else 0
    issue = dict(
        frozen,
        at=at,
        day=day,
        symbol=row["symbol"],
        prepared=key,
        current=pin(row),
        cost=cost,
        direction=direction,
        cost_gap=gap,
        mode=book.mode,
        production=False,
        orders=False,
    )
    book.send("part1_candidate_issue", day, issue)
    state.update(
        issued_days=state["issued_days"] + 1,
        last_issued=day,
        card_ref=frozen["trial_ref"],
        last_issue=pin(issue),
    )
    if gap:
        state["reasons"] = sorted(set(state["reasons"] + [gap]))
    return _save(book, state)


def activate(*, book, row):
    return _isolated(book, row["settings"], _activate, row=row)


def research_card(book, settings, day, at):
    """Only the separate research desk can request this. Never feeds Part 2."""
    try:
        state = _state(book, settings, at)
        issue = _record(book, "part1_candidate_issue", day, at)
        if (
            book.mode != "local"
            or not state["ready"]
            or not issue
            or not issue["ready"]
            or issue["phase"] != "VALIDATED_RESEARCH"
            or issue["mode"] != "local"
            or issue["cost_gap"]
            or not issue["cost"]
            or day < state["effective_from"]
            or issue["candidate"] != state["candidate"]
        ):
            return None
        card = _record(book, "part1_candidate_card", issue["trial_ref"], at)
        check(
            pin(card) == issue["trial_ref"]
            and card["target"] == day
            and issue["current"] == pin(_issued(book, settings, day, at)),
            "TRIAL_CARD_CHANGED",
        )
        return None if _diagnostic(card, _session(day)) else card
    except ERRORS:
        return None


def _diagnostic(card, session):
    excluded = {
        "RAW_PRICES",
        "NO_PEERS_FIXED_PRIOR",
        "SINGLE_PEER",
        "NO_COLD_AMPLITUDE",
        "AGENT3_INCOMPLETE",
        "UNVERIFIED_LISTING",
        "OFF_CHECKPOINT",
    }
    return (
        card["lag"]
        or card["window_end"] != session["previous_session"]
        or card["rv_basis"] != "RV_5MIN"
        or bool(excluded.intersection(card["gaps"]))
        or any(k.endswith(("_PRE", "_PRE_VOLUME")) for k in card["gaps"])
    )


def _proof(book, settings, day, at, state):
    """Reconstruct scores from the actual same-day issue and the first known daily bar."""
    session = _session(day)
    issue = _record(book, "part1_candidate_issue", day, at)
    check(
        issue
        and issue["day"] == day
        and issue["candidate"] == state["candidate"]
        and issue["selection"] == state["scope"]
        and issue["mode"] == book.mode,
        "MISSING_PAIRED_ISSUE",
    )
    stable = _issued(book, settings, day, at)
    cp = stable["checkpoint"]
    prepared = _record(book, "part1_candidate_prepared", issue["prepared"], at)
    card = _record(book, "part1_candidate_card", issue["trial_ref"], at)
    check(
        prepared
        and issue["prepared"] == _trial_key(state["candidate"], cp)
        and all(issue[k] == v for k, v in prepared.items() if k != "at")
        and issue["current"] == pin(stable)
        and issue["at"] == stable["at"]
        and issue["checkpoint"] == pin(cp)
        and issue["stable_ref"] == pin(stable["card"])
        and pin(card) == issue["trial_ref"]
        and prepared["at"] == card["at"],
        "TRIAL_ISSUE_CHANGED",
    )
    _matching(stable["card"], card)
    base = _record(book, "baseline", cp["baseline"], at)
    fit = _record(book, "part1_candidate_fit", issue["baseline"], at)
    check(
        base
        and fit
        and fit["parent"] == pin(base) == cp["baseline"]
        and fit["trial"] == state["candidate"]
        and base["version"] == stable["card"]["baseline_version"]
        and fit["baseline"]["version"] == card["baseline_version"],
        "TRIAL_WEEKLY_CHANGED",
    )
    expected = deepcopy(base)
    expected["config"]["defaults"][PARAMETER] = state["new_value"]
    del expected["version"]
    check(dict(expected, version=pin(expected)) == fit["baseline"], "TRIAL_NOT_SINGLE_CHANGE")
    outcome = _label(book, day, at)
    check(outcome, "MISSING_DAILY_OUTCOME")
    symbol = settings["symbol"]
    feed = Feed(book)
    cutoff = outcome.get("input_cutoff", outcome["available_at"])
    prev, price = feed.daily_pair(stable, session["previous_session"], cutoff, label=outcome)
    check(
        outcomes._observable(price, symbol, day)
        and outcome["source"] == pin([prev, price])
        and price["available_at"] == outcome["observed_at"]
        and log_bps(price["open"], price["close"]) == outcome["id"],
        "OUTCOME_NOT_REPRODUCIBLE",
    )
    shadow._timeline(
        instant(state["registered_at"]),
        instant(prepared["frozen_at"]),
        instant(issue["at"]),
        instant(session["open_at"]),
        instant(session["close_at"]),
        instant(session["close_at"]),
        instant(outcome["observed_at"]),
        instant(outcome["available_at"]),
        instant(at),
        "PART1",
    )
    scores = _scores(card, stable["card"], outcome["id"])
    reasons = []
    if scores["previous_volatility"] is None:
        reasons.append("MISSING_PREVIOUS_VOLATILITY")
    if (
        not prev
        or not outcomes._adjusted(prev, price)
        or outcome["on"] is None
        or outcomes.close_anchor_mismatch(stable, prev)
        or _diagnostic(card, session)
        or base["status"] != "estimated"
    ):
        reasons.append("DIAGNOSTIC_INPUTS")
    cost, cost_reason = _cost(book, symbol, session, issue["at"])
    check(issue["cost"] == cost and issue["cost_gap"] == cost_reason, "TRIAL_COST_CHANGED")
    trade = None
    if cost_reason:
        reasons.append(cost_reason)
    else:
        expected_dir = (1 if card["mu_id"] > 0 else -1) if abs(card["mu_id"]) > cost["cost"] else 0
        check(type(issue["direction"]) is int and issue["direction"] == expected_dir, "TRIAL_POSITION")
        try:
            trade = _trade(book, issue, session, at, price)
        except ERRORS as exc:
            reasons.append(_error(exc))
    samples = pin([state["candidate"], issue, outcome, scores, trade])
    ready = instant(outcome["available_at"])
    if trade:
        ready = max(ready, instant(trade["available_at"]))
    return dict(
        candidate=state["candidate"],
        day=day,
        symbol=symbol,
        samples=samples,
        phase=issue["phase"],
        scores=scores,
        reasons=reasons,
        cost_ref=cost["ref"] if cost else None,
        execution_ref=trade["ref"] if trade else None,
        net=trade["net"] if trade else None,
        stress=trade["stress"] if trade else None,
        issue_ref=pin(issue),
        outcome_ref=pin(outcome),
        available_at=ready.isoformat(),
    )


def evidence(book, settings, day, at):
    """Read-only proof for independent verification. A digest alone grants nothing."""
    try:
        state = _state(book, settings, at)
        cutoff = min(instant(at), et(day, "23:59")).isoformat()
        return _proof(book, settings, day, cutoff, state)
    except ERRORS as exc:
        return dict(candidate=None, day=day, samples=None, reasons=[_error(exc)])


def _attest(book, settings, state, proof, cutoff, *, recheck=False):
    """Only a separate reviewer file pinned by review_io can admit a local sample."""
    check(book.mode == "local", "NON_LIVE_NO_CREDIT")
    row, _, received = _feed_record(
        book, "review_receipt", settings["symbol"], _session(proof["day"]), cutoff, purpose="daily_shadow"
    )
    check(row and row.get("mode") == "local", "MISSING_DAILY_REVIEW")
    check(
        all(
            row[k] == proof[k]
            for k in ("candidate", "day", "symbol", "samples", "cost_ref", "execution_ref")
        )
        and row["review_ref"]
        and row["t22_approval_ref"]
        and row["t22"] == overlay()["T22"]["one_sided"]
        and instant(proof["available_at"]) <= instant(row["available_at"]) <= instant(cutoff),
        "DAILY_REVIEW_MISMATCH",
    )
    refs = [row[k] for k in ("review_ref", "execution_ref", "cost_ref")]
    t22 = row["t22_approval_ref"]
    binding = dict(day=proof["day"], receipt=pin(row))
    check(
        all(type(x) is str and x.strip() for x in (*refs, t22))
        and len(set(refs + [t22])) == 4
        and t22 == state.get("t22_approval_ref", t22)
        and all(
            _record(book, "part1_used_evidence", pin(r), book.at) == (binding if recheck else None)
            for r in refs
        ),
        "REUSED_DAILY_EVIDENCE",
    )
    pinning = (
        _record(book, "attestation", pin(row), book.at) if recheck else review_io._pin(book, row, cutoff)
    )
    check(
        pinning
        and pinning["receipt"] == pin(row)
        and pinning["review"]["receipt"] == pin(row)
        and pinning["review"]["review_ref"] == row["review_ref"]
        and pinning["review"]["purpose"] == "daily_shadow"
        and pinning["review"]["reviewer"] in ("professional_supervisor", "independent_qa")
        and pinning["review"]["decision"] == "approved"
        and pinning["review"].get("t22_approval_ref") == t22
        and instant(received) <= instant(pinning["seen"])
        and instant(row["available_at"])
        <= instant(pinning["review"]["reviewed_at"])
        <= instant(pinning["seen"])
        <= instant(cutoff),
        "NO_INDEPENDENT_DAILY_PIN",
    )
    if not recheck:
        state["t22_approval_ref"] = t22
        for ref in refs:
            book.send("part1_used_evidence", pin(ref), binding)
    return dict(
        receipt=pin(row),
        source=pinning["source"],
        review_ref=row["review_ref"],
        t22_approval_ref=row["t22_approval_ref"],
    )


def _recheck_window(book, settings, state):
    """At a decision boundary only, rebuild the previous 59 or 9 observations by key."""
    forward = state["status"] == "FORWARD"
    size = OOS if forward else STREAK
    rows = state["_oos"] if forward else state["_run"]
    if len(rows) < size - 1:
        return
    for sample in rows[-(size - 1) :]:
        day = sample["day"]
        cutoff = et(day, "23:59").isoformat()
        entry = _record(book, "part1_candidate_evaluation", state["candidate"] + "/" + day, book.at)
        proof = _proof(book, settings, day, cutoff, state)
        check(
            entry
            and not proof["reasons"]
            and entry["cutoff"] == cutoff
            and entry["mode"] == "local"
            and (entry["phase"] == "FORWARD") == forward
            and all(entry[k] == v for k, v in proof.items())
            and all(sample[k] == proof[k] for k in ("day", "scores", "net", "stress", "samples")),
            "TRIAL_HISTORY_CHANGED",
        )
        admission = _attest(book, settings, state, proof, cutoff, recheck=True)
        check(
            entry["admission"] == admission and sample["review"] == pin(admission), "TRIAL_REVIEW_CHANGED"
        )


def _tests(rows):
    """All comparisons use exactly the same dates, including zero-effect days."""
    check(len({r["day"] for r in rows}) == len(rows), "DUPLICATE_TRIAL_DAY")
    tests = {}
    for k in CONTROLS:
        by_day = {r["day"]: [shadow._difference(r["scores"]["trial"], r["scores"][k])] for r in rows}
        tests[k] = training.day_test(by_day, aggregation="mean", alternative="greater")
    return tests


def _net_test(rows):
    report = training.day_test(
        {r["day"]: [r["net"]] for r in rows}, aggregation="mean", alternative="less"
    )
    stress = training.day_test(
        {r["day"]: [r["stress"]] for r in rows}, aggregation="mean", alternative="less"
    )
    net = dict(
        status=report["status"],
        net_bps_per_day=report["mean"],
        p_negative=report.get("p_raw"),
        stress_bps_per_day=stress["mean"],
        stress_p_negative=stress.get("p_raw"),
    )
    return dict(
        net,
        paired_position="identical",
        net_lift_bps=0.0,
        stress_lift_bps=0.0,
        passed=training._net_gate(net, overlay()["T22"]["one_sided"]),
    )


def _screen(rows):
    check(len(rows) == OOS, "OOS_WINDOW")
    check([r["day"] for r in rows] == sorted(r["day"] for r in rows), "OOS_ORDER")
    tests = _tests(rows)
    family = training.family_tests(CONTROLS, tests)
    net = _net_test(rows)
    failed = [
        "OOS_" + k.upper()
        for k, t in tests.items()
        if not training._comparison(t, len(rows)) or t["mean"] <= 0
    ]
    if not net["passed"]:
        failed.append("OOS_T22")
    return dict(
        first=rows[0]["day"],
        last=rows[-1]["day"],
        n=len(rows),
        tests=tests,
        family=family,
        net=net,
        blockers=failed,
        inputs=pin(rows),
    )


def _shadow_check(rows):
    check(
        len(rows) == STREAK
        and all(_session(a["day"])["next_session"] == b["day"] for a, b in zip(rows, rows[1:])),
        "SHADOW_SEQUENCE",
    )
    results, failed = {}, []
    for k in CONTROLS:
        observations = [
            (r["day"], shadow._difference(r["scores"]["trial"], r["scores"][k])) for r in rows
        ]
        pair, alarm, _, missing = shadow._paired(observations, no_ofi=False)
        results[k] = pair
        if alarm:
            failed.append("S39_" + k.upper())
        elif (
            missing or pair.get("paired_sessions") != STREAK or pair["mean_log_score_delta_nats_day"] <= 0
        ):
            failed.append("SHADOW_" + k.upper())
    net = _net_test(rows)
    if not net["passed"]:
        failed.append("SHADOW_T22")
    if not failed:
        change_review._duration(len(rows), True, False)
    return dict(
        first=rows[0]["day"],
        last=rows[-1]["day"],
        n=len(rows),
        tests=results,
        net=net,
        blockers=failed,
        inputs=pin(rows),
    )


def _advance(state, record, next_target):
    """One row per exchange day. No discretionary resets or reuse of the holdout."""
    day = record["day"]
    check(state["_last"] and _session(state["_last"])["next_session"] == day, "TRIAL_SEQUENCE")
    state["_last"] = state["last_evaluated"] = day
    scores = record.get("scores")
    if scores and all(scores.get(k) is not None for k in ("trial", *CONTROLS)):
        state["paired_days"] += 1
        state["last_deltas"] = {k: scores["trial"] - scores[k] for k in CONTROLS}
    state["reasons"] = sorted(set(record["reasons"]))
    if state["reasons"]:
        for gap in state["reasons"]:
            counts = state["gap_counts"]
            counts[gap] = counts.get(gap, 0) + 1
        if state["status"] == "VALIDATED_RESEARCH":
            state.update(status="SHADOW", ready=False, effective_from=None)
        state.update(_run=[], live_streak=0)
        return
    check(record["admission"] and record["mode"] == "local", "DAILY_REVIEW_REQUIRED")
    sample = {k: record[k] for k in ("day", "scores", "net", "stress", "samples")}
    sample["review"] = pin(record["admission"])
    _apply_sample(state, sample, next_target)


def _apply_sample(state, sample, next_target):
    """Numerical state transition after independent admission and history checks."""
    if state["status"] == "FORWARD":
        state["_oos"].append(sample)
        state["oos_days"] += 1
        state["reasons"] = ["OOS_WARMUP"]
        if state["oos_days"] == OOS:
            result = _screen(state["_oos"])
            state.update(
                oos=result,
                _oos=[],
                reasons=result["blockers"] or ["SHADOW_WARMUP"],
                status="REJECTED" if result["blockers"] else "SHADOW",
            )
        return
    check(state["status"] in ("SHADOW", "VALIDATED_RESEARCH"), "TRIAL_PHASE")
    state["shadow_days"] += 1
    state["live_streak"] += 1
    state["_run"] = (state["_run"] + [sample])[-STREAK:]
    if len(state["_run"]) < STREAK:
        state["reasons"] = ["SHADOW_WARMUP"]
        return
    result = state["shadow"] = _shadow_check(state["_run"])
    if result["blockers"]:
        alarm = any(r.startswith("S39_") for r in result["blockers"])
        state.update(
            status="ROLLBACK_ALERT" if alarm else "REJECTED",
            ready=False,
            effective_from=None,
            reasons=result["blockers"],
        )
    elif not state["ready"]:
        state.update(status="VALIDATED_RESEARCH", ready=True, effective_from=next_target)


def _settle(book, settings, common, cp, state):
    """Seal the previous day once using the mandatory 23:59 ET evidence boundary."""
    target = common["target"]
    effective = _session(target)["next_session"] if cp["revision"] == "v2" else target
    while state["status"] not in END:
        day = _session(state["_last"])["next_session"]
        if day >= target or et(day, "23:59") > instant(common["at"]):
            break
        cutoff = et(day, "23:59").isoformat()
        try:
            proof = _proof(book, settings, day, cutoff, state)
        except ERRORS as exc:
            proof = dict(candidate=state["candidate"], day=day, scores=None, reasons=[_error(exc)])
        if book.mode != "local":
            proof["reasons"].append("NON_LIVE_NO_CREDIT")
        elif instant(book.at) >= instant(cutoff) + timedelta(minutes=1):
            proof["reasons"].append("MISSED_DAILY_SEAL")
        if proof.get("phase", state["status"]) != state["status"]:
            proof["reasons"].append("TRIAL_PHASE_MISMATCH")
        review = None
        if not proof["reasons"]:
            try:
                review = _attest(book, settings, state, proof, cutoff)
            except ERRORS as exc:
                proof["reasons"].append(_error(exc))
        if not proof["reasons"]:
            try:
                _recheck_window(book, settings, state)
            except ERRORS as exc:
                state.update(status="REJECTED", ready=False, effective_from=None)
                proof["reasons"].extend(["BROKEN_TRIAL_HISTORY", _error(exc)])
        record = dict(
            proof,
            mode=book.mode,
            admission=review,
            cutoff=cutoff,
            phase=state["status"],
            previous=state["_chain"],
            production=False,
            orders=False,
        )
        _advance(state, record, effective)
        state["_chain"] = pin(record)
        book.send("part1_candidate_evaluation", state["candidate"] + "/" + day, record)


def _prepare(book, settings, common, checkpoint, errors, feed):
    at, target, cp = common["at"], common["target"], checkpoint
    check(feed.book is book and instant(at) <= instant(book.at), "TRIAL_CONTEXT")
    state = _state(book, settings, at)
    if getattr(book, "initializing", False) or state["status"] in END:
        return _public(state)
    if not state["candidate"]:
        # Today's settlement can be a few seconds after the scheduled input freeze.
        # It can open a registration now, never contribute to this checkpoint.
        return _late(book, settings, book.at) or _public(state)
    if instant(state["registered_at"]) >= instant(at):
        return _public(state)
    if state["_last"]:
        _settle(book, settings, common, cp, state)
    if state["status"] in END:
        return _save(book, state)
    revision = cp["revision"]
    if revision == "v1" and not state["_last"] and cp["eligible"]:
        state.update(status="FORWARD", _last=_session(target)["previous_session"], reasons=["OOS_WARMUP"])
    if not state["_last"] or revision not in ("v1", "v2", "friday"):
        return _save(book, state)
    state["card_ref"] = None
    # A failed candidate computation cannot erase the previous day's seal.
    book.conn.execute("SAVEPOINT part1_forecast")
    try:
        check(cp["eligible"] and not cp["holds"] and cp["baseline"], "INCUMBENT_UNAVAILABLE")
        if revision == "v2":
            key = pin([state["candidate"], target, "v1", cp["parent"]])
            parent = _record(book, "part1_candidate_prepared", key, at)
            check(
                parent
                and parent["stable_ref"] == cp["parent"]
                and parent["target"] == target
                and parent["candidate"] == state["candidate"]
                and parent["revision"] == "v1"
                and instant(parent["at"]) < instant(at),
                "TRIAL_V1_REQUIRED",
            )
        _forecast(book, settings, common, cp, errors, state)
    except Exception as exc:
        book.conn.execute("ROLLBACK TO part1_forecast")
        state["reasons"] = sorted(set(state["reasons"] + [_error(exc)]))
    finally:
        book.conn.execute("RELEASE part1_forecast")
    return _save(book, state)


def prepare(*, book, common, checkpoint, labels=None, errors, feed):
    """Reuse the already fitted weekly parent, including its labels and clock."""
    return _isolated(
        book, common["settings"], _prepare, common=common, checkpoint=checkpoint, errors=errors, feed=feed
    )
