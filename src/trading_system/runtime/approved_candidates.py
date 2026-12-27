"""Track a single, source-backed conditional-gate proposal on the approved M3 series."""
from __future__ import annotations

from .. import conditional_gate as gate, learning
from ..core import check, instant
from . import learn, signal_training as train
from .inputs import Feed, utc
from .outcomes import bind

NAME = "gate_lookup"
DRAFT = "approved_gate_submission"
PREFIX = "approved-gate/1/"
TRAINING = "approved_training"


def series(row, names):
    """Daily prior and fit revisions vary. The approved signal definitions cannot."""
    profile = row.get("flow_profile") or {}
    return bind(
        [
            gate.VERSION,
            row["settings"],
            row["rule_version"],
            row["feeds"],
            names,
            profile.get("series_ref"),
            row.get("reversal_profile"),
            row.get("opening_plan"),
            (row.get("controls") or {}).get("best_quotes"),
            *([row["controls"]["execution"]] if "execution" in (row.get("controls") or {}) else []),
        ]
    )


def _verified(b, topic, key, at):
    hit = b.conn.execute(
        "SELECT at,version,job FROM messages WHERE topic=? AND id=? AND at<=?", (topic, key, utc(at))
    ).fetchone()
    check(hit, "GATE_ORIGIN")
    obj = b.read(topic, key)
    check(hit[1] == bind([topic, key, hit[0], obj]), "GATE_ORIGIN")
    return obj, hit[0], hit[2]


def _previous(b, ref, cutoff):
    for key, note, _ in b.rows(TRAINING, cutoff, descending=True):
        state = note.get("conditional_candidate")
        if state and state["series"] == ref:
            check(
                note["version"] == bind({k: v for k, v in note.items() if k != "version"})
                and _verified(b, TRAINING, key, cutoff)[0] == note,
                "SHADOW_TRAIN_CHANGED",
            )
            return state


def _source(evidence, card):
    return any(all(s.get(k) == v for k, v in card["source"].items()) for s in evidence)


def _proposal(b, key, info, at, settings, calendar):
    """Use the admitted Learning card. Never copy research grades, decisions or shadow days."""
    cp, found = b.training_parts(key)
    check(
        cp
        and cp["settings"] == settings
        and found == info
        and cp["target"] == info["target"]
        and cp["at"] == info["at"],
        "GATE_ORIGIN",
    )
    prior = _verified(b, "prior", cp["card"], at)[0]
    check(bind(prior) == cp["card"] and prior["version"] == info["prior"], "GATE_ORIGIN")
    original, received, job = _verified(b, "learning", key, at)
    check(
        job == key
        and original == info
        and instant(info["at"]) <= instant(received)
        and _verified(b, "checkpoint", key, at)[0] == cp,
        "GATE_ORIGIN",
    )
    saved = _verified(b, "model", cp["model"], at)[0]
    check(bind(saved) == cp["model"], "GATE_ORIGIN")
    entry = saved["candidate_pool"][NAME]["card"]
    check(
        [c for c in found["cards"] if c["candidate_id"] == NAME] == [entry]
        and info["at"] == entry["proposed_at"],
        "GATE_ORIGIN",
    )
    # Reconstruct numerical assumptions from the current selection. The free-text
    # difference identifies the originating research model only.
    dates = learn._dates(calendar, info["at"])
    rebuilt = learn._card(entry["source"], dates, info["at"], {}, settings=settings)
    check(
        dict(rebuilt, difference=entry["difference"]) == entry
        and _source(Feed(b).records("learning", info["at"]), entry),
        "GATE_RULE_CHANGED",
    )
    return dict(key=key, received=received, card=entry, card_ref=bind(entry))


def _latest(e, settings, cutoff, before=None):
    for key, info, _ in e.b.rows("learning", e.b.at, descending=True):
        if key == before:
            break
        if instant(info["at"]) > instant(cutoff) or not any(
            c.get("candidate_id") == NAME for c in info.get("cards", [])
        ):
            continue
        cp = e.b.read("checkpoint", key)
        if not cp or cp["settings"] != settings:
            continue
        available = e.b.at if key == e.b.job else cutoff
        return _proposal(e.b, key, info, available, settings, e.calendar)


def register(e, last, names, cutoff, days):
    b = e.b
    ref = series(last, names)
    prior = _previous(b, ref, cutoff)
    source = _latest(e, last["settings"], cutoff, prior["origin"]["key"] if prior else None)
    if not (source or prior):
        return None
    through = next(reversed(days))
    applied = bool(last["frozen_model"].get("conditional")) or any(
        last["frozen_model"][k][0] != "validated_unit_fallback" for k in ("normal", "news")
    )
    if prior:
        old = prior["origin"]
        origin = _proposal(
            b, old["key"], b.read("learning", old["key"]), cutoff, last["settings"], e.calendar
        )
        check(old == origin, "GATE_ORIGIN")
        if source and prior["status"] == "REJECTED":
            card = source["card"]
            history = [
                dict(
                    identity=NAME,
                    rule_key=old["card"]["rule_key"],
                    session=prior["closed_on"],
                    rejected_at=prior["closed_at"],
                    evidence_keys=[old["card"]["source"]["evidence_key"]],
                )
            ]
            dates = learn._dates(e.calendar, card["proposed_at"])
            try:
                learning._cooldown(
                    history,
                    {d: i for i, d in enumerate(dates)},
                    card["session"],
                    NAME,
                    card["rule_key"],
                    {card["source"]["evidence_key"]: instant(card["source"]["first_known_at"])},
                    instant(card["proposed_at"]),
                )
            except ValueError:
                source = None
        elif prior["status"] == "EXCLUDED" and not applied:
            # Reverting to the unit gate permits a new trial only. The previous
            # packet cannot silently come back after its original fit expired.
            source = source or origin
        elif prior["status"] != "WITHDRAWN":
            source = None
    if source:
        prior = dict(
            origin=source,
            series=ref,
            status="PENDING",
            registered_at=b.at,
            registered_model=last["model_digest"],
            execution_scope=(last.get("controls") or {}).get("execution"),
            after_day=max(through, source["card"]["session"], (prior or {}).get("after_day", "")),
            reasons=["FRESH_OOS_REQUIRED"],
            parameters=train.parameters(last["settings"]),
        )
    if not _source(e.feed.records("learning", cutoff), prior["origin"]["card"]):
        return dict(prior, status="WITHDRAWN", reasons=["GATE_SOURCE_RETIRED"])
    if prior["status"] in ("WITHDRAWN", "REJECTED"):
        return prior
    if applied:
        return dict(prior, status="EXCLUDED", reasons=["GATE_ALREADY_APPLIED"])
    return prior


def scope_trial(state, days, versions, weekly):
    """Do not spend a fresh test block merely to report partial progress."""
    if state is None or state["status"] not in ("PENDING", "WAITING"):
        return None
    dates = list(days)
    start = train.TRAIN + train.EMBARGO
    blocks = [
        dates[i : i + train.TEST]
        for i in range(start, len(dates) - train.TEST + 1, train.TEST)
        if dates[i] > state["after_day"]
    ]
    fresh = sum(d in versions for block in blocks for d in block)
    state.update(fresh_sessions=fresh, required=train.OOS)
    if not weekly or not blocks or fresh < train.OOS or len(versions) < start + train.OOS:
        state.update(
            status="PENDING",
            reasons=["FRESH_OOS_REQUIRED"]
            if fresh < train.OOS
            else (["S31_S34_WARMUP"] if len(versions) < start + train.OOS else ["WAIT_WEEKLY_REFIT"]),
        )
        return None
    return dict(
        after_day=state["after_day"], through=blocks[-1][-1], execution_scope=state.get("execution_scope")
    )


def _family(key, trials, totals):
    from ..training import family_tests

    names = dict(zero_prediction="zero", market_beta="market", ofi_only="ofi", g_equal_one="unit_gate")
    reports = {}
    for name, result in trials.items():
        for comparison, record in result["comparisons"].items():
            reports[name + "/" + comparison] = {
                k: v for k, v in record.items() if k not in ("passed", "q_adjusted")
            }
    check(totals == family_tests(list(reports), reports), "GATE_FAMILY")
    return dict(
        family_id=key,
        hypotheses=list(reports),
        reports=reports,
        comparison_ids={k: NAME + "/" + v for k, v in names.items()},
    )


def evidence(panel, versions, first_slot, windows):
    """Bind the additional inputs accepted for each fold, not just the issued forecasts.

    The panel already pins the card, features and outcome. An independent OFI
    column can later be withdrawn without changing that panel, as can the cost
    receipt and its associated execution evidence.
    """
    refs = {}
    for day, version in versions.items():
        rows = []
        traded = set(windows[day])
        for p in panel[day]:
            if p["slot"] < first_slot:
                continue
            row = p["row"]
            q = row["features"]["quality"]
            rows.append(
                [
                    p["slot"],
                    p.get("comparison_mode"),
                    p.get("comparison_ref"),
                    p["z"].get("ofi"),
                    [p["cost"], q.get("cost_receipt"), q.get("approved_execution"), row.get("execution")]
                    if p["slot"] in traded
                    else None,
                ]
            )
        check(rows, "GATE_EVIDENCE_CHANGED")
        refs[day] = bind([version, rows])
    return refs


def supported(submission, panel, versions):
    previous = submission["panels"]
    if not previous or any(versions.get(d) != v for d, v in previous.items()):
        return False
    return bool(submission.get("used_windows")) and submission.get("evidence") == evidence(
        panel, previous, submission["plan"]["first_slot"], submission["used_windows"]
    )


def _draft(b, state, note, stats, days, panel, versions):
    # Refit both sides on exactly the rows allowed for the paired analysis.
    # The general diagnostic fit may have different dates and cannot be copied.
    names = note["factors"]
    dates = list(days)[-train.TRAIN - train.EMBARGO : -train.EMBARGO]
    batches = train.complete_flow_batches(
        panel, dates, stats["comparison_plan"]["first_slot"], instant(note["cutoff"]), names=names
    )
    if len(batches) < train.OOS:
        return None
    rows = [p for group in batches for p in group]
    fit = train.fit_model(rows, names, state["parameters"], gated=True)
    gate.check_table(fit["gate"], bind(fit["gate"]))
    tested = stats["trials"][NAME]
    family = _family(
        bind([state["series"], state["origin"]["card_ref"], note["cutoff"], stats["family"]]),
        stats["trials"],
        stats["family"],
    )
    from .gate_handoff import bindings

    used = dict(stats["used_windows"])
    for batch in batches:
        used.setdefault(batch[0]["day"], [])
    original = {d: versions[d] for d in sorted(used)}
    draft = dict(
        schema="conditional-review/1",
        status="REVIEW_REQUIRED",
        symbol=note["symbol"],
        settings=note["settings"],
        at=note["at"],
        job=b.job,
        cutoff=note["cutoff"],
        target=note["target"],
        origin=state["origin"],
        series=state["series"],
        base=note.get("fit_model", note["model"]),
        execution_scope=state.get("execution_scope"),
        after_day=tested["after_day"],
        method=gate.VERSION,
        parameters=state["parameters"],
        plan=stats["comparison_plan"],
        panels=original,
        used_windows=used,
        evidence=evidence(panel, original, stats["comparison_plan"]["first_slot"], used),
        fit=fit,
        fit_days=[g[0]["day"] for g in batches],
        family=family,
        trial=tested,
        production=False,
        orders=False,
        day_credit=0,
    )
    draft["bindings"] = bindings(draft)
    return draft


def finish(b, state, note, stats, days, panel, versions, plan):
    if not state:
        return
    if plan:
        trial = stats["trials"][NAME]
        trial["after_day"] = plan["after_day"]
        state.update(
            after_day=plan["through"],
            fresh_sessions=0,
            last_test=dict(
                first=trial["first"],
                last=trial["last"],
                sessions=trial["sessions"],
                common=trial["common_sessions"],
                through=plan["through"],
                family=bind(stats["family"]),
                cutoff=note["cutoff"],
                job=b.job,
            ),
        )
        if trial["reasons"]:
            if trial["common_sessions"] < train.OOS:
                state.update(status="WAITING", reasons=trial["reasons"])
            else:
                state.update(
                    status="REJECTED",
                    reasons=trial["reasons"],
                    closed_at=note["at"],
                    closed_on=note["source_day"],
                )
        else:
            draft = _draft(b, state, note, stats, days, panel, versions)
            if draft is None:
                state.update(status="WAITING", reasons=["GATE_REFIT_COVERAGE"])
            else:
                key = bind(draft)
                b.send(DRAFT, key, draft)
                state.update(
                    status="REVIEW_REQUIRED",
                    reasons=["REQUIRES_INDEPENDENT_REVIEW"],
                    submission=key,
                    comparison_ref=PREFIX + key,
                    table_ref=bind(draft["fit"]["gate"]),
                    fitted=draft["fit"]["observations"],
                    valid_from=note["target"],
                )
    elif state["status"] == "REVIEW_REQUIRED":
        old = _verified(b, DRAFT, state["submission"], note["at"])[0]
        check(bind(old) == state["submission"], "GATE_ORIGIN")
        if not supported(old, panel, versions):
            state.update(status="WITHDRAWN", reasons=["GATE_PANEL_WITHDRAWN"])
    note["conditional_candidate"] = state
