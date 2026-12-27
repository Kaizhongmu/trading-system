"""Accept a reviewed gate only when the independent M3 documents name the exact trial."""
from __future__ import annotations

import re
from .. import conditional_gate as gate, slot_opening
from ..core import check, instant, canonical, decode
from . import approved_candidates as candidate, flow_switch as switch, signal_training as train
from .inputs import Feed, utc
from .outcomes import bind


def bindings(draft):
    """Content references for a reviewer. This is neither an evaluation nor an approval."""
    fit = draft["fit"]
    errors = fit["standard_errors"]
    coefficients = {}
    for regime in ("trend", "range", "event"):
        coefficients["range_bound" if regime == "range" else regime] = [
            dict(
                factor_id=name,
                weight_bps=fit["regimes"][regime][name],
                uncertainty_ref=bind([regime, name, errors[regime][name]]),
            )
            for name in fit["factors"]
        ]
    return dict(
        training_window_ref=bind([draft["cutoff"], draft["fit_days"], draft["parameters"]]),
        feature_snapshot_ref=bind([draft["panels"], draft["evidence"]]),
        uncertainty_ref=bind(errors),
        g_diagnostics_ref=bind([draft["method"], draft["trial"]]),
        coefficients=coefficients,
        training_sessions=train.TRAIN,
        training_observations=fit["observations"],
    )


def _key(ctx):
    task = ctx.model["model"]["task"]
    ref = task.get("comparison_ref", "")
    if not ref.startswith("approved-gate/"):
        return
    check(
        task["kind"] in ("RECHECK", "RETRAIN")
        and ref.startswith(candidate.PREFIX)
        and re.fullmatch("[a-f0-9]{64}", ref[len(candidate.PREFIX) :]),
        "GATE_LINK",
    )
    return ref[len(candidate.PREFIX) :]


def _trial(b, key, at):
    draft, stamp, job = candidate._verified(b, candidate.DRAFT, key, at)
    check(
        bind(draft) == key
        and draft["schema"] == "conditional-review/1"
        and draft["status"] == "REVIEW_REQUIRED"
        and draft["job"] == job
        and utc(draft["at"]) == stamp
        and not (draft["orders"] or draft["production"] or draft["day_credit"]),
        "GATE_LINK",
    )
    note, observed, owner = candidate._verified(b, candidate.TRAINING, job, at)
    state = note["conditional_candidate"]
    trial = draft["trial"]
    check(
        owner == job
        and stamp == observed == utc(note["at"])
        and bind({k: v for k, v in note.items() if k != "version"}) == note["version"]
        and note["decision"] == "RETAIN"
        and note["weekly"]
        and note["revision"] == "friday"
        and state["status"] == "REVIEW_REQUIRED"
        and state["submission"] == key
        and state["comparison_ref"] == candidate.PREFIX + key
        and state["origin"] == draft["origin"]
        and state["series"] == draft["series"]
        and state["table_ref"] == bind(draft["fit"]["gate"])
        and state["parameters"] == note["parameters"] == draft["parameters"]
        and state["valid_from"] == draft["target"] == note["target"]
        and note["settings"] == draft["settings"]
        and note["symbol"] == draft["symbol"]
        and note["cutoff"] == draft["cutoff"]
        and draft["used_windows"] == {**dict.fromkeys(draft["fit_days"], []), **note["used_windows"]}
        and draft["panels"] == {d: note["panels"][d] for d in draft["used_windows"]}
        and note.get("fit_model", note["model"]) == draft["base"]
        and note["comparison_plan"] == draft["plan"]
        and note["trials"][candidate.NAME] == trial
        and note["factors"] == draft["fit"]["factors"]
        and state["fitted"] == draft["fit"]["observations"]
        and state["last_test"]["first"] == trial["first"]
        and state["last_test"]["last"] == trial["last"]
        and state["last_test"]["sessions"] == trial["sessions"]
        and state["last_test"]["family"] == bind(note["family"])
        and state["last_test"]["cutoff"] == draft["cutoff"]
        and state["last_test"]["job"] == job
        and state["last_test"]["common"] == trial["common_sessions"] >= train.OOS
        and state["last_test"]["through"] == state["after_day"] >= trial["last"]
        and not trial["reasons"]
        and all(v["passed"] for v in trial["comparisons"].values())
        and draft["after_day"] == trial["after_day"] < trial["first"]
        and instant(draft["origin"]["received"])
        <= instant(state["registered_at"])
        < instant(draft["cutoff"])
        <= instant(stamp)
        and draft["origin"]["card"]["session"] <= trial["after_day"]
        and draft["method"] == gate.VERSION
        and draft["bindings"] == bindings(draft),
        "GATE_LINK",
    )
    from .signal_checks import GAINS

    # JSON sorts map keys. Recover the exact hypothesis order declared
    # before the trials, including every failed and unmeasured comparison.
    order = [*("without/" + f for f in note["factors"]), candidate.NAME]
    check(
        set(order) == set(note["trials"])
        and all(set(note["trials"][n]["comparisons"]) == set(GAINS) for n in order),
        "GATE_FAMILY",
    )
    restored = {
        name: dict(comparisons={k: note["trials"][name]["comparisons"][k] for k in GAINS})
        for name in order
    }
    expected = candidate._family(
        bind([state["series"], state["origin"]["card_ref"], note["cutoff"], note["family"]]),
        restored,
        note["family"],
    )
    check(canonical(expected) == canonical(draft["family"]), "GATE_FAMILY")
    return draft, note


def _check_review(ctx, row, draft, dates):
    # Opening.bind has already checked the M3 training and evaluation against
    # the independent family, T22 and reviewer before this additional join.
    m = ctx.model
    model = m["model"]
    review = m["factor_review"]
    evaluation = review["evaluation"]
    trial = draft["trial"]
    controls = trial["comparisons"]
    net = evaluation["net_return"]
    fit = draft["fit"]
    pins = draft["bindings"]
    check(
        draft["target"] <= row["day"]
        and instant(draft["at"])
        <= instant(review["fit_at"])
        <= instant(review["reviewed_at"])
        <= instant(m["as_of"])
        <= instant(ctx.plan["verified_at"])
        and fit["last_day"] in dates
        and instant(dates[fit["last_day"]]["close_at"])
        <= instant(review["training_end"])
        <= instant(draft["cutoff"]),
        "GATE_LINK_CLOCK",
    )
    check(
        bind(row["settings"]) == draft["settings"]
        and row["symbol"] == draft["symbol"]
        and candidate.series(row, fit["factors"]) == draft["series"]
        and draft["execution_scope"] == (row.get("controls") or {}).get("execution")
        and train.parameters(row["settings"]) == draft["parameters"]
        and model["part1_snapshot_ref"] == row["prior"]["prior_card_id"]
        and model["rule_version"] == row["rule_version"]
        and row["model_digest"] == m["verified_digest"]
        and gate.approved(m["table"], model, review)
        and canonical(m["table"]) == canonical(fit["gate"])
        and canonical({k: model[k] for k in pins}) == canonical(pins)
        and fit["sessions"] == len(draft["fit_days"]) >= train.OOS
        and fit["first_day"] == draft["fit_days"][0]
        and fit["last_day"] == draft["fit_days"][-1],
        "GATE_FIT_CHANGED",
    )
    check(
        canonical(review["family"]) == canonical(draft["family"])
        and evaluation["window_start"] == trial["first"]
        and evaluation["window_end"] == trial["last"]
        and evaluation["effective_sessions"] == trial["common_sessions"]
        and evaluation["new_factor"]["status"] == "NOT_APPLICABLE"
        and evaluation["controls"]["ofi_only"]["mode"] == "TRUE_OFI"
        and net["status"] == "MEASURED"
        and net["net_bps_per_day"] == controls["net"]["mean"]
        and net["p_negative"] == 1 - controls["net"]["p_raw"]
        and net["pressure_75_bps_per_day"] == controls["stress"]["mean"],
        "GATE_EVALUATION_CHANGED",
    )


def _evidence(b, draft, row, at, dates, only=None):
    from .approved_training import _panels

    required = {d: v for d, v in draft["panels"].items() if only is None or d in only}
    if not required:
        return
    sessions = {d: dates[d] for d in sorted(required) if d in dates}
    points, versions, _ = _panels(b, row["settings"], sessions, max(required), instant(at), row)
    check(all(versions.get(d) == v for d, v in required.items()), "GATE_PANEL_WITHDRAWN")
    refs = candidate.evidence(points, required, draft["plan"]["first_slot"], draft["used_windows"])
    check(all(draft["evidence"].get(d) == v for d, v in refs.items()), "GATE_PANEL_WITHDRAWN")
    if only is None:
        # A different refit cannot inherit a passed trial merely by copying its table.
        batches = train.complete_flow_batches(
            points,
            draft["fit_days"],
            draft["plan"]["first_slot"],
            instant(draft["cutoff"]),
            names=draft["fit"]["factors"],
        )
        check([g[0]["day"] for g in batches] == draft["fit_days"], "GATE_FIT_CHANGED")
        repeated = train.fit_model(
            [p for g in batches for p in g], draft["fit"]["factors"], draft["parameters"], gated=True
        )
        check(canonical(repeated) == canonical(draft["fit"]), "GATE_FIT_CHANGED")


def _admit(e, ctx, row, at, key):
    draft, note = _trial(e.b, key, at)
    latest = candidate._previous(e.b, draft["series"], at)
    check(
        latest
        and latest["status"] == "REVIEW_REQUIRED"
        and latest["submission"] == key
        and latest["valid_from"] == draft["target"],
        "GATE_NOT_PENDING",
    )
    origin = draft["origin"]
    source = candidate._proposal(
        e.b, origin["key"], e.b.read("learning", origin["key"]), at, row["settings"], e.calendar
    )
    check(
        origin == source and candidate._source(e.feed.records("learning", at), origin["card"]),
        "GATE_SOURCE_RETIRED",
    )
    _check_review(ctx, row, draft, e.dates)
    _evidence(e.b, draft, row, at, e.dates)
    m = ctx.model
    return dict(
        submission=key,
        comparison_ref=candidate.PREFIX + key,
        origin=origin["card_ref"],
        series=draft["series"],
        source_day=note["source_day"],
        submitted_at=draft["at"],
        fit_at=m["factor_review"]["fit_at"],
        reviewed_at=m["factor_review"]["reviewed_at"],
        approved_at=ctx.plan["verified_at"],
        training=m["factor_review"]["training_digest"],
        table_ref=m["model"]["g"]["table_ref"],
        prior_card_id=row["prior"]["prior_card_id"],
        model_digest=row["model_digest"],
        opening_pin=ctx.pin,
        branch=(row.get("flow_profile") or {}).get("factor_id"),
        base=draft["base"],
    )


def admit(e, ctx, row, at):
    """Validate both named grants before making either model available."""
    admitted = {}
    for entry, branch in ((ctx, switch.QUOTE), (ctx.alternate, switch.PROXY)):
        if entry is None:
            continue
        key = _key(entry)
        if key:
            target = switch.model(row, branch)
            admitted[target["model_digest"]] = _admit(e, entry, target, at, key)
    return admitted


def _changed(b, at, after, symbol):
    # Delayed supplements are addressed by the original session. Execution
    # envelopes use their transport day instead and must be read separately.
    days = set()
    for kind, sym, d, data in b.conn.execute(
        """SELECT kind,symbol,day,data FROM inputs WHERE ready>? AND ready<=?
        AND kind IN ('flow_evidence','proxy_flow_evidence','cost_evidence','execution')""",
        (utc(after), utc(at)),
    ):
        if kind == "execution":
            r = decode(data)["record"]
            sym, d = r["symbol"], r["day"]
        if sym == symbol:
            days.add(d)
    from ..core import ET

    for (stamp,) in b.conn.execute(
        "SELECT id FROM messages WHERE topic='minute_veto' AND at>? AND at<=?", (utc(after), utc(at))
    ):
        days.add(instant(stamp).astimezone(ET).date().isoformat())
    return days


def current(b, row, at):
    """Revisit later withdrawals. No approved-day membership is inferred from a model name."""
    links = row.get("gate_links")
    if not links:
        return
    from .clock import calendar

    changes = _changed(b, at, row["at"], row["symbol"])
    papers = Feed(b).records("learning", at)
    for model, link in links.items():
        target = switch.model(row, link["branch"]) if row.get("flow_pair") else row
        key = link["submission"]
        draft, _, _ = candidate._verified(b, candidate.DRAFT, key, at)
        check(
            model == link["model_digest"] == target["model_digest"]
            and link["opening_pin"] == row["opening_pin"]
            and bind(draft) == key
            and draft["origin"]["card_ref"] == link["origin"]
            and link["prior_card_id"] == row["prior"]["prior_card_id"],
            "GATE_LINK",
        )
        check(candidate._source(papers, draft["origin"]["card"]), "GATE_SOURCE_RETIRED")
        if changes.intersection(draft["panels"]):
            dates = {s["session_date"]: s for s in calendar(row["day"], row["day"])}
            _evidence(b, draft, target, at, dates, changes)


def use(row, record):
    """Call only for a verified, actually published prediction, without a warm-up fallback."""
    target = switch.selected(row, record)
    entry = row.get("gate_links", {}).get(target["model_digest"])
    phase = record.get("application")
    if not entry or phase and phase["model_used"] != slot_opening.ACTIVE:
        return
    f = record["forecast"]
    check(
        f["kind"] == "PREDICTION"
        and f["prior_card_id"] == entry["prior_card_id"]
        and target["frozen_model"]["conditional"]["grant"]["table_ref"] == entry["table_ref"]
        and record["features"]["prior_card_id"] == entry["prior_card_id"]
        and instant(row["at"]) <= instant(f["issued_at"]),
        "GATE_LINK",
    )
    return dict(
        slot=record["slot"],
        end=record["end"],
        issued_at=f["issued_at"],
        prior_card_id=f["prior_card_id"],
        forecast_id=f["forecast_id"],
        g=f["g"],
        g_branch=f["g_branch"],
        model_digest=target["model_digest"],
        submission=entry["submission"],
        table_ref=entry["table_ref"],
        model_used=slot_opening.ACTIVE,
    )
