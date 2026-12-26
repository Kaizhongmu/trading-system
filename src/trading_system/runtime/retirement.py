"""T15 research-only ablation surveillance, distinct from a fresh S34 trial."""
from __future__ import annotations

from copy import deepcopy

from .. import training
from .signal_checks import GAINS, run_trial
from .signal_factors import RULE, number, pin
from .signal_kernel import incumbent
from .signal_training import EMBARGO, OOS, RETEST, TEST, TRAIN, folds

# T15 is a reversible research choice. It never enables a production action.
POLICY = dict(
    name="T15/research/1",
    interval=RETEST,
    paired_sessions=OOS,
    consecutive=3,
    mean_below=0,
    t_below=-2,
    cooldown=20,
)
PREFIX = "remove/"


def _rule(state):
    """Weekly coefficient estimates may change under one registered fitting rule."""
    fit = incumbent(state)
    factors = list(fit.get("factors", []))
    cards = state.get("candidate_pool", {})
    sources = {key: cards[key]["card"] for key in factors if key in cards}
    version = pin(
        [
            POLICY,
            state["scope"],
            state["mode"],
            RULE,
            state["parameters"],
            [TRAIN, TEST, EMBARGO],
            factors,
            sources,
            fit.get("gate", {}),
            fit.get("rule_version"),
            fit.get("evidence"),
        ]
    )
    return version, factors


def sync(state):
    version, factors = _rule(state)
    old = state.get("retirement") or {}
    if old.get("rule_version") != version:
        state["retirement"] = dict(
            rule_version=version,
            policy=dict(POLICY),
            models=[],
            previous_rule=old.get("rule_version"),
            factors={key: dict(count=0, history=[], request=None) for key in factors},
            last_outcome=old.get("last_outcome"),
            rejected=old.get("rejected", {}),
        )
    return state["retirement"]


def _spec(state, factor):
    fit = incumbent(state)
    names = fit["factors"]
    after = [k for k in names if k != factor]
    gate = bool(fit.get("gate"))
    return dict(
        before=list(names),
        after=after,
        base_gate=gate,
        gate=gate and bool(after),
        allowed_models=list(state["retirement"]["models"]),
    )


def _failed(row):
    return (
        row["status"] == "MEASURED"
        and row["paired_sessions"] >= POLICY["paired_sessions"]
        and number(row["mean"])
        and row["mean"] < POLICY["mean_below"]
        and number(row["t"])
        and row["t"] < POLICY["t_below"]
    )


def _record(book, key, dates, report):
    """Only a new scheduled endpoint may extend a streak. Preserve its evidence."""
    track = book["factors"][key]
    history = track["history"]
    last = history[-1]["through"] if history else None
    if last is not None and report["through"] <= last:
        return
    continuous = bool(last and len(dates) > RETEST and dates[-RETEST - 1] == last)
    report["reset"] = "MISSED_REVIEW" if last and not continuous else None
    if not _failed(report):
        report["reset"] = (
            "SHORT_OR_UNAVAILABLE"
            if report["paired_sessions"] < OOS or report["t"] is None
            else "NOT_SIGNIFICANT"
        )
        track["count"] = 0
    else:
        track["count"] = 1 + (track["count"] if continuous else 0)
    report["count"] = track["count"]
    track["history"] = (history + [report])[-POLICY["consecutive"] :]
    if track["count"] == POLICY["consecutive"]:
        track["request"] = dict(
            registered=report["through"],
            status="PENDING",
            rule_version=book["rule_version"],
            evidence=pin(track["history"]),
            candidate_id=PREFIX + key,
        )


def review(state, days, panel, at):
    """S35. Refit both arms on the same prefix. This never opens a shadow."""
    book = sync(state)
    dates = list(days)
    keys = []
    for key, track in book["factors"].items():
        if track["request"]:
            # Do not examine a candidate's prospective S34 holdout as a
            # selection window after the candidate has been registered.
            continue
        rejected = book["rejected"].get(key)
        if rejected and sum(d > rejected for d in dates) <= POLICY["cooldown"]:
            continue
        previous = track["history"][-1]["through"] if track["history"] else None
        if previous and sum(d > previous for d in dates) < RETEST:
            continue
        keys.append(key)
    if not keys or not dates:
        return
    window = {d: days[d] for d in dates[-TRAIN - EMBARGO - OOS :]}
    parts = list(folds(panel, window))
    targets = dates[-OOS:]
    reports, traces = {}, {}
    for key in keys:
        trial = run_trial(
            _spec(state, key), window, panel, parts, state["parameters"], at, ablation_only=True
        )
        traces[key] = trial["folds"]
        reports[key] = training.day_test(
            {d: trial["daily"].get(d, []) for d in targets},
            aggregation="mean",
            alternative="greater",
        )
    family = training.family_tests(keys, reports)
    state["training"]["ablation_family"] = family
    for key in keys:
        measured = reports[key]
        item = dict(
            factor=key,
            method="T15_REFITTED_ABLATION",
            rule_version=book["rule_version"],
            status=measured["status"],
            first=targets[0],
            through=targets[-1],
            paired_sessions=measured["paired_sessions"],
            missing=list(measured["excluded_sessions"]),
            mean=-measured["mean"] if measured["mean"] is not None else None,
            t=-measured["t"] if "t" in measured else None,
            p_raw=measured.get("p_raw"),
            q_adjusted=family["q_adjusted"].get(key),
            folds=traces[key],
        )
        _record(book, key, dates, item)
        state["factor_reviews"].append(item)


def proposals(state):
    """Use only the three registered reports, never a short-term warning."""
    book = state.get("retirement") or {}
    specs = {}
    for key, track in book.get("factors", {}).items():
        request = track["request"]
        if request and request["status"] in ("PENDING", "QUEUED") and _valid(book, key):
            specs[PREFIX + key] = dict(_spec(state, key), after_day=request["registered"])
    return specs


def _valid(book, key):
    track = book.get("factors", {}).get(key, {})
    request = track.get("request")
    history = track.get("history", [])
    return bool(
        request
        and request["candidate_id"] == PREFIX + key
        and request["rule_version"] == book["rule_version"]
        and track["count"] == len(history) == POLICY["consecutive"]
        and request["registered"] == history[-1]["through"]
        and request["evidence"] == pin(history)
        and all(
            item["factor"] == key
            and item["rule_version"] == book["rule_version"]
            and item["count"] == i
            and _failed(item)
            for i, item in enumerate(history, 1)
        )
    )


def may_open(state, name, results):
    book = state.get("retirement") or {}
    key = name[len(PREFIX) :]
    if not _valid(book, key) or book["rule_version"] != _rule(state)[0]:
        return False
    request = book["factors"][key]["request"]
    checks = results.get("comparisons", {})
    if not all(
        checks.get(k, {}).get("passed") is True and checks[k].get("paired_sessions", 0) >= OOS
        for k in GAINS
    ):
        return False
    removal = checks["without"]
    return bool(
        results.get("reasons") == []
        and results.get("common_sessions", 0) >= OOS
        and results.get("first")
        and results["first"] > request["registered"]
        and all(
            number(checks[k].get("t")) and checks[k]["t"] > 2
            for k in ("zero", "market", "ofi", "net_increment")
        )
        and number(removal.get("t"))
        and number(removal.get("q_adjusted"))
        and 0 <= removal["q_adjusted"] <= 1
        and training.factor_screen(
            removal["paired_sessions"],
            removal["t"],
            removal["q_adjusted"],
        )
    )


def valid_shadow(state, shadow):
    """A version frozen before T15 evidence existed cannot inherit live days."""
    name = shadow["candidate_id"]
    key = name[len(PREFIX) :]
    if not shadow.get("retirement_ref") or not may_open(state, name, shadow.get("validation") or {}):
        return False
    request = state["retirement"]["factors"][key]["request"]
    spec = shadow.get("removal_spec")
    return (
        request["status"] == "SHADOW"
        and spec
        and shadow["version"]
        == pin([name, state["scope"], spec, shadow["fit"], shadow["started_at"], shadow["validation"]])
        and shadow["retirement_ref"] == request["evidence"]
        and shadow["incumbent"] == incumbent(state)
        and shadow["fit"]["factors"] == _spec(state, key)["after"]
    )


def set_status(state, name, status):
    key = name[len(PREFIX) :]
    book = state.get("retirement") or {}
    track = book.get("factors", {}).get(key)
    if not track or not track["request"]:
        return
    if status in ("PENDING", "QUEUED", "SHADOW"):
        track["request"]["status"] = status
        return
    day = state["training"]["through"]
    book["last_outcome"] = dict(track["request"], status=status, through=day)
    if status != "VALIDATED_RESEARCH":
        book["rejected"][key] = day
    track.update(count=0, history=[], request=None)


def close_shadow(state, shadow, status, at):
    """Rollback is local to this research comparison. Preserve the exact control."""
    name = shadow["candidate_id"]
    key = name[len(PREFIX) :]
    set_status(state, name, status)
    if status != "VALIDATED_RESEARCH":
        if not state["active"]:
            state["study"] = deepcopy(shadow["incumbent"])
        return
    previous = state["candidate_pool"].get(key)
    card = previous["card"] if previous else {}
    if previous:
        previous.update(status="RETIRED", reasons=["T15_VALIDATED_RESEARCH"])
    state["rejections"].append(
        dict(
            identity=key,
            rule_key=card.get("rule_key", pin(["seed", key])),
            rejected_at=at,
            session=state["training"]["through"],
            evidence_keys=[card["source"]["evidence_key"]] if card else [],
        )
    )


def seal(state):
    """Only versions actually selected by this scope may provide future test rows."""
    book = sync(state)
    if book["factors"] and state["version"] not in book["models"]:
        book["models"].append(state["version"])
    shadow = state.get("shadow")
    if shadow and shadow.get("retirement_ref") and state["version"] not in shadow["control_versions"]:
        shadow["control_versions"].append(state["version"])
    summaries = []
    for key, track in book["factors"].items():
        last = track["history"][-1] if track["history"] else {}
        request = track["request"]
        summaries.append(
            dict(
                factor=key,
                count=track["count"],
                status=request["status"] if request else last.get("status", "WAITING"),
                through=last.get("through"),
                paired_sessions=last.get("paired_sessions", 0),
                mean=last.get("mean"),
                t=last.get("t"),
                request=deepcopy(request),
            )
        )
    state["training"]["retirement"] = dict(
        rule_version=book["rule_version"],
        policy=dict(POLICY),
        factors=summaries,
        previous_rule=book["previous_rule"],
        last_outcome=book["last_outcome"],
    )
