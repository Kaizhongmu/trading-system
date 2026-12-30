"""Read an issued estimate and its later observation without moving the prediction cursor."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from math import erfc, sqrt
import re

from ..core import canonical, check, decode, digest, instant
from ..trading_clock import calendar_rows
from .book import Book, ticker
from .clock import date_at, SCHEDULE_NOTICE
from .inputs import Feed, names, utc
from .integrity import adjustment_kind
from .metrics import _point, scores
from . import evaluation
from .workspace import child, read_report


def _label(book, topic, key, at):
    return book.recorded(topic, key, at)


def _bar(b):
    if not b:
        return None
    return {
        k: adjustment_kind(b) if k == "adjustment" else b.get(k)
        for k in (
            "symbol",
            "day",
            "end",
            "open",
            "close",
            "volume",
            "high",
            "low",
            "archive_received_at",
            "bar_clock",
            "source",
            "available_at",
            "adjustment",
            "adjustment_version",
            "receipt",
        )
    }


def _line(method, estimate, y):
    if not estimate or estimate[0] is None:
        return dict(method=method, available=False)
    mu, s = estimate
    stat = scores([(y, mu, s)] if y is not None else [])
    return dict(
        method=method,
        available=True,
        mean_bps=mu,
        sigma_bps=s,
        p_up=erfc(-mu / (sqrt(2) * s)) / 2,
        error_bps=stat["bias_bps"],
        absolute_error_bps=stat["mae_bps"],
        log_score=stat["log_score"],
        hit=bool(stat["hits"]) if stat["votes"] else None,
    )


def _forecast(key, estimate, values):
    if values:
        actual, mu, risk, pairs = values[0]
        check((mu, risk) == estimate, "POINT_VERSION")
    else:
        actual, pairs = None, {}
    return dict(
        target=key,
        actual_bps=actual,
        model=_line("model", estimate, actual),
        controls=[_line(k, v, actual) for k, v in pairs.items()],
    )


def _training_model(book, item, cp):
    state = book.read("model", cp["model"])
    check(
        item["model_version"] == state["version"]
        and digest(canonical(state)) == cp["model"]
        and item["target"] == cp["target"]
        and item["at"] == cp["at"],
        "TRAINING_REFERENCE",
    )
    return state


def _paper_number(url):
    if type(url) is not str:
        return None
    match = re.fullmatch(r"https://arxiv\.org/(?:pdf|abs)/(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?", url)
    return "arXiv:" + match[1] if match else None


def _same_citation(s, item, key, at):
    # A version suffix is significant. Never match by title or factor alone.
    try:
        return (
            s.get("work") == item["title"]
            and type(s.get("evidence_key")) is str
            and s["evidence_key"].split("/", 1)[0] == key
            and ("source_url" not in s or _paper_number(s["source_url"]) == key)
            and s.get("applicability_checked") is True
            and type(s.get("factor")) is str
            and s["factor"].strip()
            and type(s.get("verified_ref")) is str
            and s["verified_ref"].strip()
            and instant(item["first_seen"])
            == instant(s["first_known_at"])
            <= instant(s.get("original_verified_at", s["verified_at"]))
            <= instant(s["verified_at"])
            <= instant(at)
        )
    except (KeyError, TypeError, ValueError):
        return False


def paper_citations(book, papers, at):
    """Show a separately verified citation, never identity with a later PDF."""
    if not papers:
        return
    feed = Feed(book)
    records = feed.records("learning", at)
    settings = book.latest("selection", at)
    for item in papers:
        key = _paper_number(item["reference"]["url"])
        if not key:
            continue
        matches = [s for s in records if _same_citation(s, item, key, at)]
        if len(matches) != 1:
            item["citation_count"] = len(matches)
            continue
        source = matches[0]
        previous = dict(
            factor=source["factor"],
            reference=source["verified_ref"],
            evidence_key=source["evidence_key"],
            first_known_at=source["first_known_at"],
            checked=source.get("original_verified_at", source["verified_at"]),
            available=source["verified_at"],
            same_edition=None,
            decisions=[],
        )
        item["previous"] = previous
        if settings:
            previous["decisions"] = _paper_decisions(book, settings, source, at)


def _paper_decisions(book, settings, source, at):
    from ..learning import _rule_key
    from .signal_factors import scope
    from .signal_kernel import verified

    # These are exactly the citation and evidence fields retained by learn._card.
    fields = (
        "factor",
        "work",
        "year",
        "chapter_or_page",
        "applicability",
        "first_known_at",
        "verified_at",
        "verified_ref",
        "evidence_key",
        "applicability_checked",
        "qualitative",
    )
    if any(k not in source for k in fields):
        return []
    evidence = {k: source[k] for k in fields}
    name = evidence["factor"]
    if name in ("seed", "gate_lookup"):
        return []  # those tests may originate independently of any paper
    registered = set()
    decisions = []
    for key, row, _ in book.rows("training", at, after=source["verified_at"]):
        if not instant(source["verified_at"]) <= instant(row["at"]) <= instant(at):
            continue
        cp, entry = book.training_parts(key)
        if (
            not cp
            or cp.get("settings") != settings
            or not entry
            or entry["at"] != row["at"]
            or entry["target"] != row["target"]
        ):
            continue
        try:
            state = _training_model(book, row, cp)
            if not (
                state["mode"] == book.mode
                and verified(state)
                and state["scope"] == scope(settings)
                and state["fit_at"] == row["at"]
                and canonical(row["decisions"]) == canonical(state["candidate_decisions"])
            ):
                continue
            pool = state["candidate_pool"].get(name)
            if not pool:
                continue
            card = pool["card"]
            if (
                canonical(card["source"]) != canonical(evidence)
                or card["candidate_id"] != name
                or card["rule_key"] != _rule_key(card)
            ):
                continue
            identity = digest(canonical(card))
            if card["proposed_at"] == row["at"]:
                prior = book.read("prior", cp["card"])
                if (
                    not prior
                    or digest(canonical(prior)) != cp["card"]
                    or prior["version"] != entry["prior"]
                ):
                    continue
                if sum(canonical(v) == canonical(card) for v in entry["cards"]) != 1:
                    continue
                registered.add(identity)
            choices = [d for d in row["decisions"] if d["candidate_id"] == name]
            if identity not in registered or len(choices) != 1:
                continue
            choice = choices[0]
            if choice["status"] != pool["status"] or choice["reasons"] != pool["reasons"]:
                continue
            adopted = (
                choice["status"] == "VALIDATED_RESEARCH"
                and bool(choice.get("version"))
                and (state.get("active") or {}).get("evidence") == choice["version"]
            )
            if choice["status"] == "VALIDATED_RESEARCH" and not adopted:
                continue
            decisions.append(
                dict(
                    symbol=settings["symbol"],
                    at=row["at"],
                    target=row["target"],
                    proposed=card["proposed_at"],
                    rule=card["rule_key"],
                    samples=row["samples"],
                    status=choice["status"],
                    reasons=choice["reasons"],
                    model=row["model_version"],
                    model_ref=cp["model"],
                    adopted=adopted,
                )
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            # An incomplete legacy decision cannot be attributed to this source.
            continue
    return decisions


def _last_decision(book, settings, through):
    """Keep the original decision clock when subsequent jobs only count pairs."""
    for key, entry, _ in book.rows("training", through, descending=True):
        if not entry.get("decisions") or instant(entry["at"]) > instant(through):
            continue
        cp, _ = book.training_parts(key)
        if not cp or cp["settings"] != settings:
            continue
        state = _training_model(book, entry, cp)
        check(
            canonical(entry["decisions"]) == canonical(state["candidate_decisions"]),
            "DECISION_REFERENCE",
        )
        choices = []
        for item in entry["decisions"]:
            summary = {k: item[k] for k in ("candidate_id", "status", "reasons", "version") if k in item}
            if item.get("review"):
                full = item["review"]
                summary["review"] = {
                    k: full[k] for k in ("common_sessions", "first", "last", "sessions") if k in full
                }
                summary["review"]["comparisons"] = {
                    name: {
                        k: v
                        for k, v in metrics.items()
                        if k
                        in ("mean", "t", "p_raw", "q_adjusted", "paired_sessions", "passed", "status")
                    }
                    for name, metrics in full.get("comparisons", {}).items()
                }
            choices.append(summary)
        return dict(
            at=entry["at"],
            target=entry["target"],
            model_version=entry["model_version"],
            model_ref=cp["model"],
            candidate_version=(state.get("shadow") or state.get("completed_shadow") or {}).get("version"),
            decisions=choices,
        )


def training_view(book, item, cp, *, day=None):
    """Join one training issue to its exact next selection, model and comparison day."""
    state = _training_model(book, item, cp)
    review = item.get("review") or {}
    out = dict(
        symbol=cp["settings"]["symbol"],
        complete_sessions=review.get("complete_sessions"),
        plans=review.get("comparison_plans", {}),
        model_ref=cp["model"],
    )
    if not item.get("decisions"):
        out["last_decision"] = _last_decision(book, cp["settings"], item["at"])
    candidate = state.get("shadow") or state.get("completed_shadow")
    if candidate:
        if day is None:
            day = review.get("through")
        prior = candidate.get("ledger", {}).get(day)
        paired = (prior or {}).get("paired")
        out["candidate"] = dict(
            candidate_id=candidate["candidate_id"],
            version=candidate["version"],
            active=bool(state.get("shadow")),
            first=candidate["effective_from"],
            paired_days=review.get("shadow_days"),
            credited=review.get("live_day_credit"),
            sample=(paired or {}).get("samples"),
            primary=(paired or {}).get("primary"),
            paired=(paired or {}).get("observations"),
            day=day,
            evaluated=prior is not None,
            valid=(prior or {}).get("valid"),
        )
    return out


def _post(book, row, label, at):
    """Next same-settings training attempt and the version actually loaded, if any."""
    day = row["day"]
    next_daily = None
    for k, item, _ in book.rows("daily", at, after=row["at"]):
        if k > day and item["settings"] == row["settings"]:
            cp = item.get("checkpoint")
            info = book.read("model", cp["model"]) if cp and item["issued"] else None
            next_daily = dict(
                day=k,
                at=item["at"],
                issued=item["issued"],
                card_version=item["card"]["version"] if item["issued"] else None,
                model_version=info["version"] if info else None,
                errors_used=cp["matured_errors"] if cp else None,
                revision=item["revision"],
                baseline_version=item["card"]["baseline_version"] if item["issued"] else None,
                gaps=item["gaps"],
                first_consumed=None,
            )
            if info:
                for _, s, _ in book.rows("slot", at, after=item["at"]):
                    if s["day"] != k:
                        break
                    f = s.get("prediction", {})
                    if f.get("mean_bps") is not None:
                        check(
                            f["model_version"] == info["version"]
                            and f["card_version"] == next_daily["card_version"],
                            "NEXT_MODEL_MISMATCH",
                        )
                        next_daily["first_consumed"] = s["end"]
                        break
            break
    training = None
    for k, item, _ in book.rows("training", at, after=row["at"]):
        cp, learning = book.training_parts(k)
        if not cp or cp["settings"] != row["settings"] or cp["target"] <= day:
            continue
        training = {
            a: item.get(a)
            for a in (
                "at",
                "target",
                "model_version",
                "samples",
                "weekly",
                "gaps",
                "decisions",
                "active",
                "shadow",
            )
        }
        training.update(training_view(book, item, cp, day=day))
        training["label_known"] = bool(label and instant(label["available_at"]) <= instant(item["at"]))
        training["errors_used"] = cp["matured_errors"]
        training["learning_reason"] = learning.get("reason")
        training["new_candidates"] = len(learning.get("cards") or [])
        break
    return dict(
        next_activation=next_daily,
        training=training,
        last_decision=None if training else _last_decision(book, row["settings"], row["at"]),
    )


def _session(day):
    d = date.fromisoformat(day)
    return calendar_rows(d, d, available_at=SCHEDULE_NOTICE)[0]


def _research_basis(book, row, baseline):
    """Recover the two research snapshots used by estimation and the locked card."""
    from .daily_data import analysis, pin, verify

    cp, card, settings = row["checkpoint"], row["card"], row["settings"]
    cutoff = instant(card["at"])
    verify(baseline, settings, row["day"], cutoff)
    check(
        pin(baseline) == cp["baseline"] and baseline["version"] == card["baseline_version"],
        "BASELINE_BINDING",
    )
    cohort = baseline["cohort"]
    check(pin({k: v for k, v in cohort.items() if k != "version"}) == cohort["version"], "COHORT_BINDING")
    needed = {card["research_version"], baseline["research_version"]}
    docs = {}
    for key, source, _ in book.rows("research", row["at"], after=baseline["at"], descending=True):
        if source.get("version") not in needed:
            continue
        check(pin(source) == key, "RESEARCH_BINDING")
        docs[source["version"]] = key, source
        if needed == docs.keys():
            break
    check(needed == docs.keys(), "RESEARCH_UNAVAILABLE")
    ref, current = docs[card["research_version"]]
    original, fitted = docs[baseline["research_version"]]
    check(ref == cp["research"] and current["rank"] == card["rank"], "RESEARCH_RANK")
    analysis(current, settings, row["day"], cutoff)
    if fitted is not current:
        analysis(fitted, settings, baseline["target"], instant(baseline["at"]))

    return _basis(settings, card, baseline, current, fitted, original)


def _basis(settings, card, baseline, current, fitted, original):
    from .daily_data import pin
    from .research_companies import reweight

    cutoff = instant(card["at"])
    cohort = baseline["cohort"]
    symbol = settings["symbol"]

    def company(source):
        companies = reweight(source["companies"], settings["weights"])
        (one,) = [c for c in companies if c["symbol"] == symbol]
        check(
            one["rank"] == source["rank"] and (one["total"] if one["rank"] else None) == source["score"],
            "SCORE_BINDING",
        )
        fields = (
            "category",
            "status",
            "score_source",
            "score_version",
            "scores",
            "weights",
            "contributions",
            "missing_fields",
            "reasons",
            "covered_weight",
            "rank",
            "provisional_interval",
        )
        return dict(
            {k: one.get(k) for k in fields},
            symbol=symbol,
            at=source["at"],
            assessed_at=one.get("score_at", source["assessment_at"]),
            first_assessed_at=one.get("first_scored_at", source["assessment_at"]),
            version=source["version"],
            ranked=sum(c["rank"] is not None for c in companies),
            score=source["score"],
            review=source["review"]["status"],
        )

    selected = company(current)
    prior = company(fitted) if fitted is not current else selected
    weighting = baseline["score_weighting"]
    check(weighting["score"] == prior["score"], "WEIGHT_BINDING")
    events = {pin(event): event for event in current["events"]}
    effects = []
    refs = {ref for reason in selected["reasons"].values() for ref in reason.get("article_refs", [])}
    for effect in card["events"]["impacts"]:
        event = events[effect["version"]]
        check(
            event["event_id"] == effect["event_id"]
            and symbol in event["symbols"]
            and instant(event["available_at"]) <= cutoff,
            "EFFECT_BINDING",
        )
        refs.update(event["article_refs"])
        effects.append(
            dict(
                effect,
                kind=event["type"],
                **({"disclosure": event["disclosure"]} if "disclosure" in event else {}),
                first_known_at=event["first_known_at"],
                available_at=event["available_at"],
                sources=event["article_refs"],
            )
        )
    tracked = event_references(current["events"], symbol)
    for item in tracked:
        refs.update(item["sources"])
    titles = [
        {k: x.get(k) for k in ("ref", "title", "channel", "publisher", "first_seen_at", "reviewed_at")}
        for x in current["news"]
        if x["ref"] in refs
    ]
    return dict(
        company=selected,
        fitted_company=prior,
        fitted_research=original,
        fitted_at=baseline["at"],
        coefficient_inputs={
            k: weighting[k] for k in ("mapping", "score", "original", "multiplier", "discounted")
        },
        cohort={
            k: cohort[k] for k in ("peers", "start", "end", "method", "effective_sessions", "version")
        },
        precision=baseline["precision"],
        events=effects,
        tracked_events=tracked,
        titles=titles,
        article_count=len(current["news"]),
        registered=current["quality"]["registered"],
        gaps=current["gaps"],
        weak=card["weak"],
        risk=card["risk"],
    )


def prepared_basis(book, settings, card, at, *, checkpoint=None, trial=None, preview=None):
    """A trial stays separate from the scheduled messages and never reads a later preview."""
    from .daily_data import analysis, pin
    from .daily_result import breakdown

    if checkpoint:
        check(
            checkpoint["eligible"]
            and not checkpoint["holds"]
            and checkpoint["settings"] == settings
            and checkpoint["card"] == pin(card)
            and checkpoint["target"] == card["target"]
            and checkpoint["at"] == card["at"],
            "PREPARED_SCOPE",
        )
        baseline = book.read("baseline", checkpoint["baseline"])
        # The 23:59 cutoff and the actual receipt of that job can differ. Bound
        # the original research by the same checkpoint, not the next preview.
        stored = book.conn.execute(
            """SELECT c.at FROM messages c
               JOIN messages p ON p.topic='prior' AND p.id=? AND p.seq<c.seq AND p.at<=c.at
               JOIN messages r ON r.topic='research' AND r.id=? AND r.seq<c.seq AND r.at<=c.at
               WHERE c.topic='checkpoint' AND c.body=? AND c.at<=? AND c.job=c.id""",
            (checkpoint["card"], checkpoint["research"], canonical(checkpoint), utc(at)),
        ).fetchone()
        check(stored and instant(stored[0]) >= instant(card["at"]), "PRIOR_RECEIPT")
        received = stored[0]
        row = dict(checkpoint=checkpoint, settings=settings, card=card, day=card["target"], at=received)
        basis = _research_basis(book, row, baseline)
    else:
        baseline = trial["trial_baseline"]
        received = trial["at"]
        check(instant(received) <= instant(at), "PREVIEW_FUTURE")
        check(
            trial["selection"] == pin(settings)
            and trial["card"] == card
            and trial["target"] == card["target"]
            and trial["at"] == card["at"] == preview["at"]
            and preview["version"] == card["research_version"] == baseline["research_version"]
            and preview["rank"] == card["rank"]
            and baseline["at"] == card["at"]
            and baseline["target"] == card["target"],
            "PREVIEW_SCOPE",
        )
        analysis(preview, settings, card["target"], instant(card["at"]))
        basis = _basis(settings, card, baseline, preview, preview, pin(preview))
    return dict(
        basis=basis,
        parameters=baseline["parameters"],
        symbol=card["symbol"],
        day=card["target"],
        card_version=card["version"],
        received_at=received,
        attribution=breakdown(Feed(book), settings, card, baseline),
    )


def missing_days(book, settings, card):
    """Report the constituents absent at the actual estimate cutoff only."""
    gaps = card.get("gaps", [])
    days = [code.split(":", 1)[1] for code in gaps if code.startswith("MISSING_DAILY_SESSION:")]
    if not days:
        return []
    keys = names(settings)
    if "BASELINE_BLOCKED" not in gaps:
        keys = keys[:3]
    panel = Feed(book).panel(settings, card["at"], card["target"], only=keys, since=min(days))
    return [
        dict(day=d, symbols=[k for k in keys if k not in panel.get(d, {})]) for d in sorted(set(days))
    ]


def opening_steps(book, settings, target, at, *, activated=None, holds=()):
    """Reconstruct the scheduled choices observable before the day was locked."""
    from .engine import opening_choice
    from .daily_data import pin

    choice, reasons = opening_choice(book, target, at)
    if choice and choice["settings"] != settings:
        return dict(target=target, changed=True, rows=[], picked=None, reasons=["SELECTION_FROZEN"])
    if activated:
        check(
            choice == activated["checkpoint"]
            and choice
            and activated["day"] == target
            and choice["revision"] == activated["revision"]
            and choice["card"] == pin(activated["card"]),
            "ACTIVATION_BINDING",
        )
    sequence = [
        x
        for x in reversed(book.history("checkpoint", at, 12))
        if x["target"] == target and x["settings"] == settings
    ]
    if not sequence:
        return None
    blocked = bool(holds or (choice and (choice["holds"] or not choice["eligible"])))
    rows = []
    picked = None
    for cp in sequence:
        prior = book.read("prior", cp["card"])
        check(
            prior
            and pin(prior) == cp["card"]
            and pin({k: v for k, v in prior.items() if k != "version"}) == prior["version"]
            and prior["symbol"] == settings["symbol"]
            and prior["target"] == target
            and prior["at"] == cp["at"]
            and instant(cp["at"]) <= instant(at),
            "CHECKPOINT_SCOPE",
        )
        usable = not blocked and cp["eligible"] and not cp["holds"] and prior.get("sigma_day") is not None
        selected = bool(usable and cp == choice)
        if selected:
            picked = prior["version"]
        rows.append(
            dict(
                revision=cp["revision"],
                at=cp["at"],
                version=prior["version"],
                selected=selected,
                eligible=cp["eligible"],
                gaps=list(dict.fromkeys(cp["holds"] + cp["prior_gaps"])),
                on=prior["mu_on"] if usable else None,
                id=prior["mu_id"] if usable else None,
                sigma=prior["sigma_day"] if usable else None,
            )
        )
    if choice:
        check(choice in sequence and (blocked or picked), "CHECKPOINT_MISSING")
    issues = [*holds, *reasons]
    if choice and not choice["eligible"]:
        issues.extend(choice["holds"] + choice["prior_gaps"])
    return dict(
        target=target,
        changed=False,
        picked=picked,
        rows=rows,
        reasons=list(dict.fromkeys(issues)),
        activated=bool(activated and activated["issued"]),
    )


def locked_steps(book, row):
    if not row.get("checkpoint"):
        return None
    try:
        return opening_steps(
            book,
            row["settings"],
            row["day"],
            row["at"],
            activated=row,
            holds=[] if row["issued"] else row["gaps"] or ["NO_USABLE_PRIOR"],
        )
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        # The immutable activation remains readable without the optional
        # preparation history, e.g. after restoring an older journal.
        return None


def _base(book, row, at):
    cp = row["checkpoint"]
    card = row["card"]
    model = book.read("model", cp["model"])
    baseline = book.read("baseline", cp["baseline"])
    check(
        cp["eligible"]
        and cp["settings"] == row["settings"]
        and card == book.read("prior", cp["card"])
        and card["target"] == row["day"]
        and card["symbol"] == row["symbol"]
        and cp["card"] == digest(canonical(card))
        and cp["model"] == digest(canonical(model))
        and instant(card["at"]) <= instant(row["at"]) <= instant(at),
        "DAY_BINDING",
    )
    return dict(
        card_version=card["version"],
        opening=locked_steps(book, row),
        revision=row["revision"],
        cutoff=card["at"],
        activated_at=row["at"],
        window_end=card["window_end"],
        model_version=model["version"],
        model_ref=cp["model"],
        baseline_version=card["baseline_version"],
        prior_ref=cp["card"],
        research_ref=cp["research"],
        parameters=baseline["parameters"],
        basis=_research_basis(book, row, baseline),
        regime=card["regime"],
        calibration_errors=cp["matured_errors"],
        direction_allowed=False,
    )


def event_references(events, symbol):
    """Retain all admitted observations, including zero return exposure."""
    from ..events import direction_group
    from .outcomes import bind

    refs = []
    for event in events:
        if symbol not in event["symbols"]:
            continue
        check(
            not event.get("is_backfill")
            and not event.get("review_reasons")
            and event.get("current", True),
            "EVENT_NOT_ADMITTED",
        )
        refs.append(
            dict(
                event_id=event["event_id"],
                version=bind(event),
                symbol=symbol,
                kind=event["type"],
                first_day=event["first_day"],
                first_known_at=event["first_known_at"],
                available_at=event["available_at"],
                direction=event["direction"],
                direction_group=direction_group(event["direction"]),
                intensity=event["intensity"],
                source_tier=event["source_tier"],
                surprise=event["surprise"],
                reason=event["reason"],
                sources=event["article_refs"],
            )
        )
    return refs


def _visible(book, topic, key, at):
    item = book.conn.execute(
        "SELECT body FROM messages WHERE topic=? AND id=? AND at<=?", (topic, key, utc(at))
    ).fetchone()
    return decode(item[0]) if item else None


EVENT_DAYS = (0, 1, 2, 3, 5, 10)


def event_results(book, feed, settings, target, at, decisions):
    """Reproduce each independently registered event day using only visible labels."""
    from .clock import calendar
    from .outcomes import _event_label, bind

    if not decisions:
        return []
    dates = {s["session_date"]: s for s in calendar(target, target)}
    trading_days = [d for d, s in dates.items() if s["open_at"]]
    index = {d: i for i, d in enumerate(trading_days)}
    results = []
    windows = []
    for entry in decisions:
        check(instant(entry["available_at"]) <= instant(at), "EVENT_FROM_FUTURE")
        start = index[entry["first_day"]]
        offset = index[target] - start
        check(0 <= offset <= 10, "EVENT_AGE")
        for k in sorted({*EVENT_DAYS, offset}):
            if start + k >= len(trading_days):
                results.append(
                    dict(
                        symbol=entry["symbol"],
                        event_id=entry["event_id"],
                        version=entry["version"],
                        k=k,
                        day=None,
                        status="unavailable",
                        reason="CALENDAR_RANGE",
                    )
                )
                continue
            windows.append((dict(entry, k=k), trading_days[start + k]))
    for e, day in windows:
        close = instant(dates[day]["close_at"])
        symbol = e["symbol"]
        origin_key = bind([symbol, e["event_id"]])
        key = origin_key + "/" + str(e["k"])
        item = _visible(book, "event_window", key, at)
        origin = _visible(book, "event_origin", origin_key, at)
        info = dict(symbol=symbol, event_id=e["event_id"], version=e["version"], k=e["k"], day=day)
        if not item or not origin:
            results.append(dict(info, status="unavailable", reason="MISSING_EVENT_WINDOW"))
            continue
        if (
            bind(origin["event"]) != e["version"]
            or origin["symbol"] != symbol
            or any(origin[k] != settings[k] for k in ("market", "sector"))
        ):
            results.append(dict(info, status="unavailable", reason="DIFFERENT_EVENT_EDITION"))
            continue
        check(item == dict(origin=origin_key, day=day, k=e["k"]), "EVENT_WINDOW_SCOPE")
        if not origin.get("beta"):
            results.append(dict(info, status="unavailable", reason="NO_PRE_EVENT_BETA"))
            continue
        if instant(at) < close:
            results.append(dict(info, status="pending", reason="BEFORE_CLOSE"))
            continue
        try:
            label = book.recorded("event_window", key, at)
        except ValueError as exc:
            if str(exc) != "LABEL_TIMESTAMP":
                raise
            # An invalid event receipt cannot cancel an independent price result.
            results.append(dict(info, status="unavailable", reason="LABEL_TIMESTAMP"))
            continue
        observed = label.get("input_cutoff", label["available_at"]) if label else at
        check(close <= instant(observed) <= instant(at), "EVENT_TARGET_CLOCK")
        evidence = {}
        value, gap = _event_label(
            feed,
            dates,
            trading_days,
            item,
            origin,
            observed,
            evidence=evidence if label else None,
            legacy_volume=bool(label and "volume_window" not in label),
        )
        if not label:
            results.append(dict(info, status="pending", reason=gap or "PENDING_EVENT_RECEIPT"))
            continue
        check(
            instant(observed) <= instant(label["available_at"]) and value and not gap,
            "EVENT_TARGET_SOURCE",
        )
        expected = (
            dict(value, input_cutoff=observed, available_at=label["available_at"])
            if "input_cutoff" in label
            else value
        )
        check(expected == label, "EVENT_TARGET_MISMATCH")
        results.append(
            dict(
                info,
                status="mature",
                input_cutoff=observed,
                label_at=label["available_at"],
                on_bps=label["on_bps"],
                id_bps=label["id_bps"],
                partial=label["partial"],
                gap=label["gap"],
                volume_ratio=label["volume_ratio"] if "volume_window" in label else None,
                legacy_volume_ratio=label["volume_ratio"] if "volume_window" not in label else None,
                source=label["source"],
                beta=label["beta"],
                market_beta=origin["beta"]["market"],
                sector_beta=origin["beta"]["sector"],
                beta_cutoff=origin["beta"]["cutoff"],
                first_trade_ref=label["first_trade_ref"],
                evidence=evidence,
            )
        )
    return results


def _usage(book, row, at, base):
    first = last = None
    count = stopped = 0
    for _, s, _ in book.rows("slot", at, after=row["at"]):
        if s["day"] != row["day"]:
            break
        pred = s["prediction"]
        if pred.get("mean_bps") is None:
            stopped += 1
            continue
        check(
            s["symbol"] == row["symbol"]
            and s["selection"] == digest(canonical(row["settings"]))
            and pred["model_version"] == base["model_version"]
            and pred["card_version"] == base["card_version"],
            "DAY_CONSUMPTION",
        )
        first = first or s["end"]
        last = s["end"]
        count += 1
    return dict(first=first, last=last, count=count, stopped=stopped)


def _unissued_close(book, row, at):
    """A missing forecast cannot earn a label. A separate first closing print may still be shown."""
    from .restrictions import interrupted_day, window_interrupted
    from .research_market import closing_observations
    from .research_policy import ResearchPolicy
    from .integrity import price_scope
    from .after_hours import after_close

    symbol, day = row["symbol"], row["day"]
    feed, session = Feed(book), _session(day)
    if not session["close_at"] or instant(at) < instant(session["close_at"]):
        return dict(close_reason="BEFORE_WINDOW_END")
    if interrupted_day(feed, row, session, at):
        return dict(close_reason="DAY_INTERRUPTED")
    price = feed.price(symbol, day, at, scope=row.get("price_scope"))
    if not price:
        return dict(close_reason="DAILY_CLOSE_MISSING")
    cutoff = price["available_at"]
    prev = feed.price(symbol, session["previous_session"], cutoff, scope=price_scope(price))
    if prev and window_interrupted(
        feed,
        symbol,
        day,
        at,
        instant(_session(session["previous_session"])["close_at"]),
        instant(session["open_at"]),
        row["settings"]["peers"],
    ):
        prev = None
    return dict(
        closing=closing_observations(
            feed, symbol, day, cutoff, price, prev, ResearchPolicy(), issued=False
        ),
        **after_close(feed, price, at),
    )


def _minute_comparisons(book, row, label, sample):
    """Project the immutable fit only for an issued isolated slot. Never refit on display."""
    if book.mode not in ("fixture", "replay"):
        return {}
    from . import minute_shrink, minute_window

    history = minute_window.history(book, sample, row) if sample.get("window_comparison") else []
    result = _residual(book, row, label, sample=sample, history=history)
    if "shrink_comparison" not in sample:
        return result
    trial = minute_shrink.recorded(book.mode, sample, row, history)
    if not trial:
        return dict(result, shrink_gap="COMPARISON_MISMATCH")
    fit = row["minute_shrink_fit"]
    actual = label["actual_bps"] if label else None
    prior = trial["prior_up"]
    forecast = _line("shrink", (trial["mean_bps"], trial["sigma_bps"]), actual)
    forecast["p_up"] = trial["p_up"]
    scored = actual is not None and actual != 0 and prior is not None
    return dict(
        result,
        shrink_comparison=dict(
            **{
                k: trial[k]
                for k in (
                    "version",
                    "status",
                    "gap",
                    "prior_gap",
                    "issued_at",
                    "horizon_end",
                    "card",
                    "primary",
                    "fit_digest",
                    "coefficient",
                    "prior_up",
                )
            },
            locked_at=fit["at"],
            forecast=forecast,
            days=fit["days"],
            samples=fit["samples"],
            prior_days=fit["prior_days"],
            prior_samples=fit["prior_samples"],
            prior_hit=((prior > 0.5) == (actual > 0)) if scored and prior != 0.5 else None,
            prior_brier=(prior - int(actual > 0)) ** 2 if scored else None,
        ),
    )


def _next_comparison(book, row, sample, actual, history):
    """Read the new paired receipt only when issued with this exact comparison."""
    from . import day_segments, minute_window

    minute = sample is not None
    if minute:
        if "window_comparison" not in sample:
            return {}
        value = minute_window.recorded(book.mode, sample, row, history)
    else:
        if "segment_comparison" not in row:
            return {}
        value = day_segments.recorded(book.mode, row)
    if value is None:
        # Never show an unbound number or obscure the verified original.
        return dict(comparison_gap="COMPARISON_MISMATCH")
    details = dict(
        version=value["version" if minute else "candidate"],
        issued_at=value["issued_at"],
        card_version=value["card" if minute else "card_version"],
        gap=value["gap"] if minute else next(iter(value["gaps"]), None),
        forecast=None,
    )
    if value["status"] == "research":
        if minute:
            estimate = value["mean_bps"], value["sigma_bps"]
            details.update(
                {
                    k: value[k]
                    for k in ("window_start", "window_end", "horizon_end", "slots", "window_bps")
                }
            )
        else:
            estimate = value["mu_close"], value["sigma_close"]
            if "candidate_inputs" in value:
                details["candidate_inputs"] = value["candidate_inputs"]
            details.update(
                mu_on=value["mu_on"],
                mu_id=value["mu_id"],
                weight_on=value["overnight"]["weight"],
                weight_id=value["intraday"]["weight"],
                price=value["implied_close"],
                delta_bps=value["delta_bps"],
                event=value["event_status"],
                unpriced_events=value["unpriced_events"],
            )
        details["forecast"] = dict(
            _line("window" if minute else "segments", estimate, actual), p_up=value["p_up"]
        )
    return dict(alternative=details)


def _residual(book, row, label, *, sample=None, history=()):
    """No retroactive trials on old or real-time journal entries."""
    if book.mode not in ("fixture", "replay"):
        return {}
    from . import day_residual, minute_residual

    if sample is None:
        trial = day_residual.recorded(row)
        if trial is None:
            return {}
        mean, risk = trial["mu_close"], trial["sigma_close"]
        extra = dict(
            version=trial["candidate"],
            event=trial["event_status"],
            beta_method=trial["beta_method"],
            price=trial["implied_close"],
            damping=trial["damping"],
            delta_bps=trial["delta_bps"],
            issued_at=row["at"],
        )
    else:
        if sample.get("residual_gap") == "RESIDUAL_SPEC_UNAVAILABLE":
            return dict(residual_gap="RESIDUAL_SPEC_UNAVAILABLE")
        try:
            trial = minute_residual.recorded(book.mode, sample, row)
        except minute_residual.MissingSpecification:
            return dict(residual_gap="RESIDUAL_SPEC_UNAVAILABLE")
        if trial is None:
            return {}
        mean, risk = trial["mean_bps"], trial["sigma_bps"]
        extra = dict(
            version=trial["version"],
            phase=trial["phase"],
            risk=trial["risk_state"],
            fraction=trial["reversal_fraction"],
            issued_at=sample["at"],
        )
    actual = label.get("close" if sample is None else "actual_bps") if label else None
    return dict(
        residual_comparison=dict(
            **extra,
            **_next_comparison(book, row, sample, actual, history),
            residual_bps=trial["residual_bps"],
            forecast=_line("residual", (mean, risk), actual),
            card_version=row["card"]["version"],
        )
    )


def _daily(book, row, at, feed, base):
    label = book.recorded("daily", row["day"], at)
    values = defaultdict(list)
    from .after_hours import after_close

    prices = closing = None
    close_gap = None
    day_outcome = label.get("day_slot") if label else None
    from .restrictions import interrupted_day

    session = _session(row["day"])
    reason = None
    if not label:
        if interrupted_day(feed, row, session, at):
            reason = "DAY_INTERRUPTED"
        elif instant(at) < instant(session["close_at"]):
            reason = "BEFORE_WINDOW_END"
        elif not feed.price(row["symbol"], row["day"], at):
            reason = "DAILY_CLOSE_MISSING"
        elif not feed.price(row["symbol"], row["day"], at, scope=row.get("price_scope")):
            reason = "LABEL_BASIS_MISMATCH"
        else:
            reason = "WAITING_FOR_SETTLEMENT"
    if label:
        from .outcomes import close_anchor_mismatch

        evaluation._daily(feed, book, row, label, session, values)
        cutoff = label.get("input_cutoff", label["available_at"])
        prev, actual = feed.daily_pair(row, session["previous_session"], cutoff, label=label)
        # Older sealed labels may include a close return based on the first print
        # even when the issued card used a correction. Never change that label.
        if label.get("close_gap") == "CLOSE_ANCHOR_MISMATCH" or (
            (label["on"] is not None or label["close"] is not None) and close_anchor_mismatch(row, prev)
        ):
            close_gap = "CLOSE_ANCHOR_MISMATCH"
            if day_outcome:
                day_outcome = {
                    k: v for k, v in day_outcome.items() if k not in ("up", "up_brier", "error_bps")
                }
        for tag, key in (("intraday", "id"), ("overnight", "on"), ("close", "close")):
            if values[tag]:
                value = None if close_gap and key != "id" else label[key]
                values[tag][0] = (value, *values[tag][0][1:])
        prices = dict(
            previous=_bar(prev) if label["on"] is not None or close_gap else None, session=_bar(actual)
        )
        from .research_market import closing_observations
        from .research_policy import ResearchPolicy

        config = book.read("research", base["research_ref"])["policy"]
        policy = ResearchPolicy(
            **{k: config[k] for k in ("sigma_days", "close_tail", "confidence_strength")}
        )
        closing = closing_observations(
            feed,
            row["symbol"],
            row["day"],
            cutoff,
            actual,
            prev if prices["previous"] else None,
            policy,
            issued=True,
        )
    points = [
        _forecast(key, _point(row["card"], field), values[key])
        for key, field in (("overnight", "on"), ("intraday", "id"), ("close", "close"))
    ]
    # A stale three-series window still permits a return diagnostic. Do not
    # reconstruct a binary forecast or vote that the locked card withheld.
    close = next(p for p in points if p["target"] == "close")
    cards = {"model": row["card"], "frozen": row.get("frozen")}
    for line in (close["model"], *close["controls"]):
        slot = (cards.get(line["method"]) or {}).get("day_slot")
        if slot and slot.get("status") == "lagged" and line["available"]:
            line.update(p_up=None, hit=None)
    panel = feed.panel(row["settings"], base["cutoff"], row["day"])
    source = [
        _bar(panel.get(base["window_end"], {}).get(symbol)) for symbol in names(row["settings"])[:3]
    ]
    from .daily_result import breakdown

    try:
        attribution = breakdown(
            feed,
            row["settings"],
            row["card"],
            book.read("baseline", row["checkpoint"]["baseline"]),
            panel=panel,
        )
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        # Preserve a verified original result when an old series cannot be
        # reconstructed. Never plug in the latest price panel.
        attribution = None
        source = []
    return dict(
        status="mature" if label else "pending",
        reason=None if reason == "BEFORE_WINDOW_END" else reason,
        points=points,
        label_at=label and label["available_at"],
        label_cutoff=label and label.get("input_cutoff", label["available_at"]),
        source=label and label["source"],
        prices=prices,
        closing=closing,
        **(after_close(feed, actual, at) if closing else {}),
        start=session["open_at"],
        end=session["close_at"],
        input_bars=source,
        attribution=attribution,
        implied_close=row["card"].get("implied_close"),
        day_slot=row["card"].get("day_slot"),
        day_outcome=day_outcome,
        **(
            dict(close_gap=close_gap, card_previous_close=row["card"]["previous_close"])
            if close_gap
            else {}
        ),
        **_residual(book, row, None if close_gap else label),
        downstream=_usage(book, row, at, base),
        **_post(book, row, label, at),
    )


def _shadow_forecast(model, p, label, *, card=None, features=None):
    """Only compare a contender actually recorded alongside this issue."""
    trial = model.get("shadow")
    plan = (trial or {}).get("comparison_plan")
    if not plan:
        return None
    from .signal_kernel import eligible_shadow, incumbent, paired_issue
    from .signal_plan import frozen_plan, slot_fields

    checked = frozen_plan(incumbent(model), trial, model["scope"][3])
    expected = slot_fields(checked, p["slot"])
    check(
        all(canonical(p[k]) == canonical(v) for k, v in expected.items())
        and p.get("transform_at") == model["fit_at"],
        "SHADOW_ISSUE_PLAN",
    )
    shadow = p.get("shadow")
    status = "opening" if not p["pair_applicable"] else "missing"
    data = dict(
        candidate_id=trial["candidate_id"],
        version=trial["version"],
        plan=plan,
        status=status,
        effective_from=trial["effective_from"],
        started_at=trial["started_at"],
        validation_days=trial["validation"]["common_sessions"],
        control_available=p["controls"]["ofi"] is not None and p["ofi_mode"] == "TRUE_OFI",
    )
    if not eligible_shadow(trial, model["fit_at"], p["day"], instant(_session(p["day"])["open_at"])):
        check(shadow is None, "SHADOW_ISSUE_PLAN")
        return dict(data, status="ineligible")
    if shadow is None:
        return data
    check(paired_issue(p, trial, card=card, features=features), "SHADOW_ISSUE_MISMATCH")
    actual = label["actual_bps"] if label else None
    return dict(
        data,
        status="mature" if label else "pending",
        issued_at=shadow["issued_at"],
        point=_line("candidate", (shadow["mean_bps"], shadow["sigma_bps"]), actual),
        contributions=shadow["contributions"],
        candle_bps=shadow.get("candle_bps"),
        gate=shadow["gate"],
        forecast_digest=shadow["digest"],
    )


def _issue_cost(sample, bars):
    """Only reconstruct the historical coverage test, never a current direction."""
    from ..costs import cost_display
    from .signal_factors import _get_cost

    pred, feature = sample["prediction"], sample["features"]
    quality = feature["quality"]
    unknown = dict(outcome="UNKNOWN")
    if pred.get("cost_bps") is None:
        if quality.get("cost_expired"):
            return dict(unknown, reason="COST_EXPIRED_AT_ISSUE")
        if "cost_evidence" in quality.get("supplement_conflicts", ()):
            return dict(unknown, reason="CONFLICTING_COSTS")
        return dict(unknown, reason="UNVERIFIED_COST")
    if not bars:
        return dict(unknown, reason="COST_INPUT_MISSING")
    last = bars[-1]
    end, cutoff = instant(sample["end"]), instant(sample["input_cutoff"])
    if instant(last["end"]) != end or last["close"] != feature["close"]:
        return dict(unknown, reason="COST_INPUT_MISMATCH")
    value, receipt = _get_cost(last, sample["symbol"], sample["slot"], end, cutoff)
    if (
        not receipt
        or receipt != quality.get("cost_receipt")
        or value != pred["cost_bps"]
        or value != feature.get("cost_bps")
        or instant(pred["issued_at"]) >= instant(receipt["valid_until"])
    ):
        return dict(unknown, reason="COST_INPUT_MISMATCH")
    display = cost_display(pred["mean_bps"], value, receipt["verified_ref"])
    if pred.get("cost") != display or pred.get("direction") != display["direction"]:
        return dict(unknown, reason="COST_INPUT_MISMATCH")
    base = last["cost_evidence"]["costs"][0]
    return dict(
        outcome=display["outcome"],
        round_trip_bps=value,
        stress_bps=receipt["pressure_bps"],
        evidence={
            k: receipt[k] for k in ("source", "available_at", "valid_until", "verified_ref", "digest")
        },
        basis={
            k: base[k]
            for k in (
                "as_of",
                "spread_bps",
                "entry_slippage_bps",
                "exit_slippage_bps",
                "sample_count",
                "cost_version",
                "time_bucket",
            )
        },
    )


def _minute(book, row, at, feed, base, slot):
    key = row["day"] + "/" + str(slot)
    sample = book.read("slot", key)
    if not sample or instant(sample["at"]) > instant(at):
        return dict(status="missing", reason="NO_SLOT")
    p = sample["prediction"]
    if p.get("mean_bps") is None:
        return dict(status="stopped", gaps=p["gaps"], start=sample["end"])
    features = sample["features"]
    model = book.read("model", base["model_ref"])
    check(
        sample["slot"] == slot
        and sample["day"] == row["day"]
        and sample["symbol"] == row["symbol"]
        and sample["selection"] == digest(canonical(row["settings"]))
        and p["card_version"] == base["card_version"]
        and p["model_version"] == base["model_version"]
        and p["state_digest"] == model["digest"]
        and p["features_digest"] == features["digest"]
        and features["digest"] == digest(canonical({k: v for k, v in features.items() if k != "digest"}))
        and instant(sample["at"]) == instant(p["issued_at"])
        and instant(sample["end"])
        <= instant(sample["input_cutoff"])
        <= instant(sample["at"])
        <= instant(sample["end"]) + timedelta(seconds=10)
        and p["slot"] == slot
        and p["day"] == sample["day"]
        and instant(p["slot_end"]) == instant(sample["end"])
        and p["digest"] == digest(canonical({k: v for k, v in p.items() if k != "digest"}))
        and instant(p["horizon_end"]) == instant(sample["end"]) + timedelta(minutes=6),
        "SLOT_BINDING",
    )
    from .signal_training import _check_feature
    from .signal_kernel import check_transform

    session = _session(row["day"])
    _, end, available = _check_feature(
        features, session, row["settings"], instant(sample["input_cutoff"]), closed=False
    )
    check(
        end == instant(sample["end"])
        and features["slot"] == slot
        and features["card_digest"] == base["prior_ref"]
        and available
        == instant(sample["input_cutoff"])
        == instant(p.get("input_cutoff", sample["input_cutoff"])),
        "FEATURE_CUTOFF",
    )
    correct_inputs = True
    if (model.get("shadow") or {}).get("comparison_plan"):
        correct_inputs = check_transform(p, features, model, isolate_trial=True)
    from .integrity import BASIS_FIELDS
    from .outcomes import minute_targets

    label = book.recorded("slot", key, at)
    through = label.get("input_cutoff", label["available_at"]) if label else at
    legacy = label is not None and len(features["quality"]["feeds"]["symbol"]["basis"]) < len(
        BASIS_FIELDS
    )
    bars, gap = minute_targets(feed, sample, row["settings"]["peers"], through, legacy=legacy)
    if not label:
        from .minute_resume import window_veto

        gap = window_veto(book, instant(sample["end"]), instant(p["horizon_end"]), through) or gap
    values = defaultdict(list)
    prices = None
    if label:
        check(instant(label["end"]) == instant(p["horizon_end"]), "SLOT_WINDOW")
        # A bad nested clock is reported by _shadow_forecast below. Only
        # the original full-ledger check applies to pre-plan historical rows.
        if (model.get("shadow") or {}).get("comparison_plan"):
            evaluation._primary_minute(feed, book, sample, label, values)
        else:
            evaluation._minute(feed, book, sample, label, values)
        check(bars and not gap, "SLOT_PRICE_WINDOW")
        prices = dict(base=features["close"], last=_bar(bars[-1]))
        if values["six_minutes"]:
            values["six_minutes"][0] = (label["actual_bps"], *values["six_minutes"][0][1:])
        if p["model_used"] == "WARMUP_DRIFT":
            values["six_minutes"] = [(label["actual_bps"], p["mean_bps"], p["sigma_bps"], {})]
    try:
        check(correct_inputs, "FROZEN_FACTOR_MISMATCH")
        candidate = _shadow_forecast(model, p, label, card=row["card"], features=features)
    except (KeyError, TypeError, ValueError, OverflowError):
        # The comparison never supplants the independently bound primary issue.
        candidate = dict(status="invalid")
    series = feed.minutes(row["settings"], sample["input_cutoff"], row["day"], sample["end"])
    cost = _issue_cost(sample, series.get(sample["symbol"]))
    inputs = [
        _bar(rows[-1]) if rows and instant(rows[-1]["end"]) == instant(sample["end"]) else None
        for rows in series.values()
    ]
    return dict(
        status="mature" if label else "pending",
        reason=None if label or gap == "BEFORE_WINDOW_END" else (gap or "WAITING_FOR_SETTLEMENT"),
        label_at=label and label["available_at"],
        label_cutoff=label and label.get("input_cutoff", label["available_at"]),
        start=sample["end"],
        end=p["horizon_end"],
        source=label and label["source"],
        prices=prices,
        input_bars=inputs,
        issued_at=p["issued_at"],
        input_cutoff=sample["input_cutoff"],
        features_digest=features["digest"],
        model_used=p["model_used"],
        cost_bps=cost.get("round_trip_bps"),
        cost_coverage=cost,
        prediction_ref=p["digest"],
        candidate=candidate,
        **_minute_comparisons(book, row, label, sample),
        contributions=p["contributions"],
        candle=features.get("candle"),
        candle_bps=p.get("candle_bps"),
        daily_candle_bps=(row["card"].get("day_slot") or {}).get("contribution_bps"),
        gate=p["gate"],
        drift=p["drift"],
        points=[_forecast("six_minutes", (p["mean_bps"], p["sigma_bps"]), values["six_minutes"])],
        **_post(book, row, label, at),
    )


def project(book, at, *, symbol, day, slot=None):
    ticker(symbol)
    check(
        date.fromisoformat(day).isoformat() == day
        and day <= date_at(at)
        and (slot is None or type(slot) is int and 0 <= slot < 390),
        "RESULT_SCOPE",
    )
    scope = dict(
        day=day, symbol=symbol, slot=slot, as_of=at, mode=book.mode, orders=False, production=False
    )
    row = book.read("daily", day)
    if not row or instant(row["at"]) > instant(at):
        return dict(
            scope, status="missing", reason="NO_ACTIVATION" if _session(day)["open_at"] else "CLOSED"
        )
    check(row["symbol"] == symbol == row["settings"]["symbol"] and row["day"] == day, "WRONG_SELECTION")
    if not row["issued"]:
        extra = _unissued_close(book, row, at) if slot is None else {}
        card = row.get("card") or {}
        return dict(
            scope,
            status="stopped",
            gaps=row["gaps"],
            opening=locked_steps(book, row),
            cutoff=card.get("at"),
            missing=missing_days(book, row["settings"], card),
            **extra,
        )
    feed = Feed(book)
    base = _base(book, row, at)
    detail = (
        _daily(book, row, at, feed, base) if slot is None else _minute(book, row, at, feed, base, slot)
    )
    tracks = event_results(book, feed, row["settings"], day, at, base["basis"]["tracked_events"])
    observations = [x for x in tracks if x["day"] == day]
    return dict(
        scope,
        **base,
        **detail,
        window_ended=instant(at) >= instant(detail["end"]) if detail.get("end") else None,
        minute_scheduled=row.get("minute_scheduled", True),
        event_results=observations,
        event_windows=[x for x in tracks if x["k"] in EVENT_DAYS],
    )


def navigation(book, at, *, approved=False):
    """Only the local, present-time page gets this list. Use the locked symbol, never the new selection."""
    daily, slots = ("approved_day", "approved_forecast") if approved else ("daily", "slot")
    t = utc(at)
    days = {}

    def registered(topic, rowid, received, body):
        # False means pending. None means the receipt failed its clock check.
        if rowid is None:
            return False
        try:
            book.outcome(topic, rowid, received, body, strict=True)
            return True
        except ValueError as exc:
            if str(exc) != "LABEL_TIMESTAMP":
                raise
            return None

    for key, raw, *label in book.conn.execute(
        """SELECT m.id,m.body,l.rowid,l.at,l.body FROM messages m
           LEFT JOIN labels l ON m.id=l.id AND m.topic=l.topic AND l.at<=?
           WHERE m.topic=? AND m.at<=? ORDER BY m.id DESC""",
        (t, daily, t),
    ):
        row = decode(raw)
        if row["day"] == key and instant(row["at"]) <= instant(at):
            days[key] = dict(
                day=key,
                symbol=row["symbol"],
                issued=row["issued"],
                labeled=registered(daily, *label),
                slots=[],
            )
    if days:
        # The list contains no predictions or labels. They are verified again on each read.
        for key, end, symbol, emitted, *label in book.conn.execute(
            """SELECT m.id, json_extract(CAST(m.body AS TEXT),'$.end'),
                   json_extract(CAST(m.body AS TEXT),'$.symbol'),
                   CASE WHEN m.topic='slot' THEN json_extract(CAST(m.body AS TEXT),'$.prediction.mean_bps') IS NOT NULL
                        WHEN json_extract(CAST(m.body AS TEXT),'$.application.model_used')='WARMUP_DRIFT'
                          AND json_extract(CAST(m.body AS TEXT),'$.forecast.cost.direction') IN ('UP','DOWN') THEN -1
                        ELSE json_extract(CAST(m.body AS TEXT),'$.forecast.kind')='PREDICTION' END, l.rowid,l.at,l.body
               FROM messages m LEFT JOIN labels l ON m.id=l.id AND m.topic=l.topic AND l.at<=?
               WHERE m.topic=? AND m.at<=? ORDER BY m.at DESC,m.seq DESC""",
            (t, slots, t),
        ):
            day, i = key.split("/")
            if day in days and symbol == days[day]["symbol"] and instant(end) <= instant(at):
                days[day]["slots"].append(
                    [int(i), end, None, False]
                    if emitted == -1
                    else [int(i), end, bool(emitted), registered(slots, *label)]
                )
    return list(days.values())


def historical(home, params, mode, clock):
    check(
        set(params) <= {"symbol", "day", "slot", "run"} and all(len(v) == 1 for v in params.values()),
        "RESULT_QUERY",
    )
    symbol, day = params["symbol"][0], params["day"][0]
    slot = params.get("slot", [None])[0]
    if slot is not None:
        check(re.fullmatch(r"0|[1-9][0-9]{0,2}", slot), "SLOT")
        slot = int(slot)
    run = params.get("run", [None])[0]
    check("run" not in params or run and run.strip() == run, "RESULT_RUN")
    if run:
        summary = read_report(home, run)
        check(
            summary and summary["run"] == run and summary["first"] <= day <= summary["last"], "RUN_DATES"
        )
        folder, mode, at = child(home / "replays", run), "replay", summary["as_of"]
    else:
        folder, at = home / mode, clock().isoformat()
    book = Book(folder, mode, readonly=True)
    try:
        book.conn.execute("BEGIN")
        if run:
            check(book.read("result", "final")["report"] == digest(canonical(summary)), "REPORT_CHANGED")
        else:
            book.verify()
        scope = (summary.get("initialization") or {}).get("bar_study") if run else None
        return dict(
            project(book, at, symbol=symbol, day=day, slot=slot),
            run=run,
            **({"bar_study": scope} if scope else {}),
        )
    finally:
        book.close()
