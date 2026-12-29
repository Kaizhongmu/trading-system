"""Loopback-only research UI. The browser never receives raw archive or order APIs."""
from __future__ import annotations

from contextlib import ExitStack, closing
from datetime import date, timedelta
from functools import lru_cache
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import sqlite3
from urllib.parse import parse_qs, urlsplit

from ..core import ET, canonical, check, decode, digest, instant
from .book import Book, WEIGHTS, selection

# Bind core and the shadow reader together at launch. An old listener must
# never import a newer shadow implementation on its first page request.
from .approved_view import current as shadow_current, historical as shadow_outcome
from .clock import date_at, day_tasks, et, SCHEDULE_NOTICE
from ..trading_clock import calendar_rows
from .inputs import desk_reads, utc
from .workspace import REPO, STUDY_NAME, child, check_study, read_report, report_view

WEB = REPO / "web"
FILES = {
    "/": ("console.html", "text/html"),
    "/console.js": ("console.js", "text/javascript"),
    "/day-canvas.js": ("day-canvas.js", "text/javascript"),
    "/day-tape.js": ("day-tape.js", "text/javascript"),
    "/price-board.js": ("price-board.js", "text/javascript"),
    "/agent-flow.js": ("agent-flow.js", "text/javascript"),
    "/agent-flow.css": ("agent-flow.css", "text/css"),
    "/public-research.js": ("public-research.js", "text/javascript"),
    "/public-research.css": ("public-research.css", "text/css"),
    "/owner-flow.js": ("owner-flow.js", "text/javascript"),
    "/owner-flow.css": ("owner-flow.css", "text/css"),
    "/replay-dialog.js": ("replay-dialog.js", "text/javascript"),
    "/results.js": ("results.js", "text/javascript"),
    "/research-evidence.js": ("research-evidence.js", "text/javascript"),
    "/console.css": ("console.css", "text/css"),
    "/rank.js": ("rank.js", "text/javascript"),
}


def _brief(row):
    if not row:
        return None
    return {k: row.get(k) for k in ("day", "slot", "end", "at", "symbol", "prediction", "frozen")}


def _company_preview(archive, at, settings):
    from .research_visible import preview

    return preview(archive, at=at, weights=settings["weights"])


@lru_cache(maxsize=64)
def _slot_plan(day, width):
    """Use the scheduler's session and last full six-minute horizon."""
    d = date.fromisoformat(day)
    (session,) = calendar_rows(d, d, available_at=SCHEDULE_NOTICE)
    jobs = tuple(j for j in day_tasks(day, {day: session}, width) if j.name == "slot")
    return session["next_session"], session["open_at"], session["close_at"], jobs


def _last_issue(book, symbol, at, first):
    # No value or label is shown here. Detail remains in the dated history.
    found = book.conn.execute(
        """SELECT m.id,m.body FROM messages m JOIN messages task
           ON task.topic='task' AND task.id=m.job
           WHERE m.topic='slot' AND m.at<=? AND m.at>=?
           AND json_extract(CAST(m.body AS TEXT),'$.symbol')=?
           AND json_type(CAST(m.body AS TEXT),'$.prediction.mean_bps') IN ('integer','real')
           AND coalesce(json_extract(CAST(task.body AS TEXT),'$.initialization'),0)=0
           ORDER BY m.at DESC,m.seq DESC LIMIT 1""",
        (utc(at), utc(et(first, "00:00").isoformat()) if first else "", symbol),
    ).fetchone()
    if found:
        key, raw = found
        row = decode(raw)
        if key == row["day"] + "/" + str(row["slot"]) and instant(row["end"]) <= instant(
            row["at"]
        ) <= instant(at):
            return dict(symbol=symbol, day=row["day"], slot=row["slot"], end=row["end"])


def _issue_ref(book, daily, current, end, opening):
    """Check the original issue against activation before hiding expired costs for display."""
    from .outcomes import bind
    from .signal_kernel import verified, verify_model

    try:
        cp, card, settings = daily["checkpoint"], daily["card"], daily["settings"]
        model = book.read("model", cp["model"])
        pred, features = current["prediction"], current["features"]
        verify_model(model, settings, instant(opening))
        cutoff, issued = instant(current["input_cutoff"]), instant(current["at"])
        check(
            daily["issued"]
            and cp["eligible"]
            and cp["settings"] == settings
            and daily["day"] == card["target"] == current["day"] == features["day"] == pred["day"]
            and daily["symbol"] == card["symbol"] == current["symbol"] == settings["symbol"]
            and current["selection"] == bind(settings)
            and current["slot"] == pred["slot"] == features["slot"]
            and cp["model"] == bind(model)
            and cp["card"] == bind(card) == features["card_digest"]
            and card == book.read("prior", cp["card"])
            and pred["card_version"] == card["version"]
            and pred["model_version"] == model["version"]
            and pred["state_digest"] == model["digest"]
            and pred["features_digest"] == features["digest"]
            and verified(features)
            and verified(pred)
            and instant(card["at"]) <= instant(daily["at"]) <= end
            and end == instant(current["end"]) == instant(features["slot_end"]) == instant(pred["slot_end"])
            and end <= cutoff <= issued <= end + timedelta(seconds=10)
            and cutoff == instant(features["available_at"]) == instant(pred["input_cutoff"])
            and issued == instant(pred["issued_at"])
            and instant(pred["horizon_end"]) == end + timedelta(minutes=6)
            and instant(pred["expires_at"]) == end + timedelta(minutes=settings["minutes"]),
            "SLOT_BINDING",
        )
        return pred["digest"]
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _slot_status(book, day, at, requested, settings, daily, current, first):
    """Describe only what had arrived for the selected company at this cursor."""
    if not settings:
        return None
    now = instant(at)
    symbol = settings["symbol"]
    following, opening, closing, jobs = _slot_plan(day, settings["minutes"])
    result = dict(
        day=day,
        symbol=symbol,
        next_day=following,
        opening=opening,
        closing=closing,
        last=_last_issue(book, symbol, at, first),
    )
    if daily and not daily.get("minute_scheduled", True):
        return dict(result, state="DAILY_ONLY")
    if not opening:
        return dict(result, state="CLOSED")
    # A failed or late scheduler task leaves no slot envelope. Do not quietly
    # fall back to a previous forecast in its place, even in a replay.
    due = next(
        (
            task
            for task in reversed(jobs)
            if task.when <= now and (requested is None or str(requested) == task.part)
        ),
        None,
    )
    next_due = next((j.when for j in jobs if j.when > now), None)
    result["next_end"] = (next_due - timedelta(seconds=8)).isoformat() if next_due else None
    result["next_due"] = next_due.isoformat() if next_due else None
    if not due:
        return dict(result, state="BEFORE" if now < instant(opening) else "FIRST_SLOT")
    end = due.when - timedelta(seconds=8)
    result.update(slot=int(due.part), end=end.isoformat(), due=due.when.isoformat())
    if current and current["symbol"] == symbol and current["slot"] == result["slot"]:
        prediction = current["prediction"]
        if prediction.get("mean_bps") is None:
            return dict(result, state="STOPPED")
        ref = _issue_ref(book, daily, current, end, opening)
        if not ref:
            return dict(result, state="STOPPED", error="SLOT_BINDING")
        return dict(result, state="ISSUED", issue_ref=ref)
    task = book.read("task", due.key)
    if task and instant(task["at"]) <= now and task.get("status") in ("MISSED", "FAULT"):
        return dict(result, state=task["status"], error=task.get("error"))
    return dict(result, state="PROCESSING" if now <= due.when + timedelta(seconds=2) else "NO_RECEIPT")


def _financial_intake(book, at):
    """Join the last scheduled receipt to any later missed intake and as-of history."""
    last = next(
        (
            x
            for _, x, _ in book.rows("filings", at, descending=True)
            if x.get("financials") or x.get("scheduled")
        ),
        None,
    )
    rows = (last or {}).get("financials", [])
    if book.mode != "local":
        return rows
    # The first scheduled tick can miss its deadline before *any* filing exists.
    # Use its own planned selection, never the preceding receipt's symbol list.
    recent = book.conn.execute(
        "SELECT id,body FROM messages WHERE topic='task' AND id LIKE '%/intake/%' AND at<=? "
        "ORDER BY at DESC,seq DESC LIMIT 1",
        (utc(at),),
    ).fetchone()
    if recent:
        key, body = recent
        task = decode(body)
        planned = task.get("planned") or key.split("/", 1)[0]
        if not last or instant(planned) > instant(last["started"]):
            scope = task.get("financial_scope")
            if scope is None and last:
                # Older receipts did not record the operational mapping.
                selected = book.latest("selection", planned)
                scope = [dict(symbol=selected["symbol"], scope="selection_only")] if selected else []
            if task.get("status") in ("MISSED", "FAULT"):
                rows = [
                    dict(
                        subject,
                        planned=planned,
                        finished=task["at"],
                        status=task["status"].lower(),
                        reason=task.get("reason") or "INTAKE_FAULT",
                    )
                    for subject in scope or []
                ]
            else:
                rows = []
    for row in rows:
        if row.get("quarters"):
            continue
        previous = next(
            (
                s
                for _, s, _ in book.rows("financial_review", row["finished"], descending=True)
                if s["symbol"] == row["symbol"] and s["quarters"]
            ),
            None,
        )
        if previous:
            row["previous"] = {k: previous[k] for k in ("version", "received_at")}
    return rows


def project(book, *, at, day=None, slot=None, archive=None, first=None, with_basis=True, live_panel=False):
    wall = at
    # Navigation can list other dates. All detail panels share one strict cursor.
    days = [r["target"] for r in book.history("calendar", at, 40)]
    if not days:
        days = [r["day"] for r in book.history("daily", at, 40)]
    if day is None:
        newest = book.latest("daily", at)
        day = newest["day"] if newest and book.mode != "local" else date_at(at)
    check(date.fromisoformat(day).isoformat() == day and day <= date_at(wall), "DAY")
    navigation = {}
    if book.mode != "local":
        locked = book.read("daily", day)
        if locked and instant(locked["at"]) <= instant(wall) and locked.get("minute_scheduled", True):
            *_, jobs = _slot_plan(day, locked["settings"]["minutes"])
            navigation = {
                int(job.part): job.when - timedelta(seconds=8)
                for job in jobs
                if job.when <= instant(wall)
            }
    selected = book.read("slot", day + "/" + str(slot)) if slot is not None else None
    if slot is not None:
        check(
            (selected and instant(selected["at"]) <= instant(wall))
            or (not selected and slot in navigation),
            "NO_SLOT",
        )
        if not selected:
            at = min(instant(wall), navigation[slot] + timedelta(seconds=10)).isoformat()
    at = (
        min(instant(at), instant(selected["at"]) if selected else et(day, "23:59:59.999999"))
        .astimezone(ET)
        .isoformat()
    )
    settings = book.latest("selection", at)
    daily = book.read("daily", day)
    if daily and instant(daily["at"]) > instant(at):
        daily = None
    cp = daily["checkpoint"] if daily else book.latest("checkpoint", at)
    when = cp["at"] if cp else at
    preview_card = candidate = preview = None
    analysis = book.read("research", cp["research"]) if cp else book.latest("preview", at)
    if book.mode == "local" and day == date_at(wall):
        preview = book.latest("preview", at)
        from .engine import Engine
        from .outcomes import bind

        if (
            preview
            and settings
            and preview.get("selection_ref") == bind(settings)
            and (not cp or instant(preview["at"]) >= instant(when))
        ):
            analysis = preview
            candidate = book.latest("tentative/" + Engine.research_scope(settings), at)
            if (
                candidate
                and candidate["at"] == preview["at"]
                and candidate["selection"] == bind(settings)
            ):
                if slot is None:
                    preview_card = candidate.get("card")
    visible = {}
    if analysis:
        visible = {
            k: analysis.get(k)
            for k in (
                "at",
                "target",
                "symbol",
                "policy",
                "diagnostic_status",
                "assessment_at",
                "next_assessment_at",
                "score_at",
                "trends",
                "trend_leads",
                "universe",
                "companies",
                "observations",
                "events",
                "quality",
                "review",
                "score",
                "rank",
                "start",
                "gaps",
                "version",
                "upcoming",
                "tasks",
                "event_delta",
            )
        }
        from .search_index import visible_news

        visible["news"] = list(visible_news(analysis.get("news", [])))
        if "schedule_decisions" in analysis:
            visible["schedule_decisions"] = analysis["schedule_decisions"]
        if book.mode == "local":
            visible["updates_pending"] = bool(
                book.conn.execute(
                    "SELECT 1 FROM inputs WHERE kind IN ('news','source_gap') AND ready>? AND ready<=? LIMIT 1",
                    (utc(analysis["at"]), utc(at)),
                ).fetchone()
            )
    card = book.read("prior", cp["card"]) if cp and daily and daily["issued"] else None
    active = bool(
        card
        and cp.get("eligible")
        and card.get("target") == day
        and card.get("symbol") == daily["symbol"]
        and card.get("sigma_day")
    )
    from .inputs import Feed
    from .restrictions import blocked, inactive_peers

    from . import guard

    current_settings = daily["settings"] if daily else settings
    incidents, clearances = guard.status(book, Feed(book), at, (current_settings or {}).get("symbol"))
    active_holds = (
        sorted({"HOLD_" + r["part"] for r in incidents})
        if book.mode in ("local", "fixture") and slot is None
        else []
    )
    restricted = bool(current_settings and blocked(Feed(book), current_settings, at))
    selected_restricted = (
        restricted
        if settings == current_settings
        else bool(settings and blocked(Feed(book), settings, at))
    )
    if restricted or "HOLD_PART1" in active_holds:
        active = False
    peer_holds = inactive_peers(Feed(book), settings, at) if settings and book.mode == "local" else []
    preparation_holds = []
    if settings and book.mode == "local" and day == date_at(wall) and slot is None:
        if guard.outstanding(book, at, settings["symbol"], "PART1"):
            preparation_holds.append("HOLD_PART1")
    preview_holds = list(preparation_holds)
    if preview_card:
        preview_holds.extend(g for g in preview_card.get("gaps", []) if g.startswith("T16_"))
    if selected_restricted or peer_holds or preview_holds:
        preview_card = None
    if not active:
        card = None
    stop_codes = list(daily["gaps"]) if daily and not active else []
    if "HOLD_PART1" in active_holds and "HOLD_PART1" not in stop_codes:
        stop_codes.append("HOLD_PART1")
    if restricted and "INACTIVE_TARGET" not in stop_codes:
        stop_codes.append("INACTIVE_TARGET")
    baseline = book.read("baseline", cp["baseline"]) if cp and cp.get("baseline") else None
    if baseline:
        baseline = {
            k: baseline.get(k)
            for k in (
                "version",
                "at",
                "status",
                "score_weighting",
                "window_end",
                "cohort",
                "parameters",
                "review",
                "gaps",
                "har",
                "responses",
            )
        }
    latest = book.latest("slot", wall)
    current = (
        book.read("slot", day + "/" + str(slot))
        if slot is not None
        else next(
            (
                r
                for _, r, _ in book.rows("slot", at, after=et(day, "00:00").isoformat(), descending=True)
                if r["day"] == day
            ),
            None,
        )
    )
    if current and instant(current["at"]) > instant(at):
        current = None
    locked_settings = daily["settings"] if daily else settings
    slot_status = _slot_status(book, day, at, slot, locked_settings, daily, current, first)
    if (
        current
        and slot_status
        and (current["slot"] != slot_status.get("slot") or current["symbol"] != slot_status["symbol"])
    ):
        current = None
    live = _brief(current)
    unbound = bool(slot_status and slot_status.get("error") == "SLOT_BINDING")
    interruptions = ["SLOT_BINDING"] if unbound else []
    if (
        live
        and not unbound
        and daily
        and book.mode == "local"
        and slot is None
        and current["day"] == date_at(wall)
        and current["prediction"].get("expires_at")
        and instant(wall) < instant(current["prediction"]["expires_at"])
    ):
        from .restrictions import interruption_since

        interruptions = interruption_since(
            Feed(book), daily["settings"], day, current["input_cutoff"], wall
        )
    if (
        live
        and slot is None
        and not active_holds
        and book.mode in ("local", "fixture")
        and live["prediction"].get("mean_bps") is not None
        and guard.withdrawn_since(
            book,
            current["symbol"],
            current["at"],
            at,
            source=("slot", current["day"] + "/" + str(current["slot"])),
        )
    ):
        interruptions.append("WAIT_NEW_SLOT")
    price_gap = "SLOT_BINDING" if unbound else None
    if (
        live
        and not unbound
        and daily
        and slot is None
        and book.mode in ("local", "fixture")
        and current["day"] == date_at(wall)
        and live["prediction"].get("mean_bps") is not None
        and live["prediction"].get("expires_at")
        and instant(wall) < instant(live["prediction"]["expires_at"])
    ):
        from .minute_resume import display_gap

        price_gap = display_gap(Feed(book), daily["settings"], current, wall)
        if price_gap:
            interruptions.append(price_gap)
            slot_status["state"] = "STOPPED"
    if live and (
        restricted or interruptions or active_holds and live["prediction"].get("mean_bps") is not None
    ):
        from .signal_kernel import stopped

        live["prediction"] = stopped(
            *(["INACTIVE_TARGET"] if restricted else []), *interruptions, *active_holds
        )
        live["frozen"] = None
    if live:
        live["quality"] = {} if price_gap else current["features"]["quality"]
        if not price_gap and live["prediction"].get("status") == "NO_PREDICTION":
            from .price_board import stopped_minutes

            live["minute_observations"] = stopped_minutes(book, current, locked_settings)
        live["factors"] = {} if price_gap else current["features"]["raw"]
        if live["prediction"].get("mean_bps") is not None:
            live["candle"] = current["features"].get("candle")
        if book.mode == "local" and slot is None and live["prediction"].get("cost_bps") is not None:
            from ..costs import cost_display
            from .signal_factors import _get_cost

            receipt = live["quality"].get("cost_receipt")
            accepted = None
            if receipt and daily and instant(wall) < instant(receipt["valid_until"]):
                tape = Feed(book).minutes(daily["settings"], wall, day, current["end"])[current["symbol"]]
                if tape:
                    _, accepted = _get_cost(
                        tape[-1],
                        current["symbol"],
                        current["slot"],
                        instant(current["end"]),
                        instant(current["input_cutoff"]),
                    )
            if not accepted or accepted != receipt:
                p = live["prediction"]
                live["prediction"] = dict(
                    p, cost_bps=None, direction="NONE", cost=cost_display(p["mean_bps"], None, None)
                )
                live["frozen"] = None
                live["quality"] = dict(live["quality"], cost_withdrawn=True)
        live["valid"] = bool(
            book.mode == "local"
            and slot is None
            and latest
            and current["at"] == latest["at"]
            and live["prediction"].get("expires_at")
            and instant(wall) < instant(live["prediction"]["expires_at"])
            and current["day"] == date_at(wall)
        )
    series = book.conn.execute(
        "SELECT body FROM messages WHERE topic='slot' AND at>=? AND at<=? " "ORDER BY at",
        (utc(et(day, "00:00").isoformat()), min(utc(at), utc(et(day, "23:59:59").isoformat()))),
    )
    ticks = []
    for (raw,) in series:
        r = decode(raw)
        if locked_settings and r["symbol"] != locked_settings["symbol"]:
            continue
        if unbound and r["slot"] == slot_status["slot"]:
            continue
        p = r["prediction"]
        ticks.append([r["slot"], r["end"], p["mean_bps"], p["sigma_bps"], p["p_up"]])
    if settings and archive and book.mode == "local" and day == date_at(wall) and slot is None:
        try:
            visible["archive"] = _company_preview(archive, at, settings)
        except (OSError, ValueError, TypeError, KeyError):
            visible["archive"] = {"companies": [], "gaps": ["CANDIDATE_PREVIEW_UNAVAILABLE"]}
    counts = {
        topic: n
        for topic, n in book.conn.execute(
            "SELECT topic,count(*) FROM messages WHERE at<=? GROUP BY topic", (utc(at),)
        )
        if "/" not in topic
    }
    from .result import training_view

    training = learning = None
    for key, item, _ in book.rows("training", at, descending=True):
        checkpoint, entry = book.training_parts(key)
        if checkpoint and checkpoint["settings"] == settings:
            training = dict(item, **training_view(book, item, checkpoint))
            learning = entry
            break
    if training and (len(canonical(training)) > 150000):
        overview = training.get("review") or {}
        training = dict(
            {k: v for k, v in training.items() if k != "review"},
            review={
                k: v
                for k, v in overview.items()
                if k
                in (
                    "retirement",
                    "live_day_credit",
                    "observed_sessions",
                    "complete_sessions",
                    "observations",
                    "status",
                    "exclusions",
                )
            },
        )
    from . import daily_shadow

    study = daily_shadow.summary(book, locked_settings, at) if locked_settings else None
    from .briefs import queue
    from .search_index import display as search_display, visible_notes

    notes = list(visible_notes(book.history("research_notes", at, 4)))
    lead_refs = {
        x["article_ref"] for note in notes for x in note.get("checks", []) if x.get("article_ref")
    }
    from .financials import current as financials

    study_card = daily_shadow.research_card(book, locked_settings, day, at) if active else None
    market = None
    from .result import locked_steps, missing_days

    prepared = preview_basis = None
    lock_changed = False
    opening = (
        locked_steps(book, daily) if daily and with_basis and (active or not daily["issued"]) else None
    )
    day_missing = (
        missing_days(book, daily["settings"], daily["card"])
        if daily and not daily["issued"] and daily.get("card")
        else []
    )
    trial_missing = []
    if settings and book.mode == "local" and day == date_at(wall) and slot is None:
        from .market_view import snapshot

        market = snapshot(book, settings, at)
        # An off-session trial is retired at activation (including a refusal)
        # or at the open when the activation itself was missed.
        if (
            preview_card
            and market
            and (
                market["phase"] == "during"
                or preview_card.get("target") != market["next_market"]
                or (daily and preview_card["target"] == day)
            )
        ):
            preview_card = None
        # The result of an off-session preparation is visible immediately. Only
        # activation can turn a scheduled v1/v2 into the intraday input.
        future = book.latest("checkpoint", at)
        lock_changed = bool(
            future
            and market
            and future["target"] == market["next_market"]
            and future["revision"] in ("v1", "v2")
            and (future["target"] > day or (market["phase"] == "before" and daily is None))
            and future["settings"] != settings
        )
        if (
            future
            and market
            and future.get("target") == market["next_market"]
            and (
                future["target"] > day
                or (future["target"] == day and market["phase"] == "before" and daily is None)
            )
            and future.get("settings") == settings
            and instant(future["at"]) <= instant(at)
        ):
            item = (
                book.read("prior", future["card"])
                if future.get("eligible")
                and future.get("card")
                and not selected_restricted
                and not preparation_holds
                and not peer_holds
                else None
            )
            if item and (
                item.get("symbol") != settings["symbol"]
                or item.get("target") != future["target"]
                or instant(item["at"]) > instant(at)
            ):
                item = None
            prepared = dict(
                at=future["at"],
                target=future["target"],
                revision=future["revision"],
                holds=list(
                    dict.fromkeys(
                        [
                            *future.get("holds", []),
                            *preparation_holds,
                            *(["INACTIVE_TARGET"] if selected_restricted else []),
                            *(["INACTIVE_MEMBER"] if peer_holds else []),
                        ]
                    )
                ),
                inactive_peers=peer_holds,
                gaps=future.get("prior_gaps", []),
                card=item,
            )
        if prepared or preview_card:
            from .result import prepared_basis, opening_steps
            from .engine import base_checkpoint

            if preview_card and not preview_card.get("sigma_day"):
                trial_missing = missing_days(book, settings, preview_card)

            # Both pages must agree on eligibility. Only the daily page ships
            # the original inputs and the full explanation to the browser.
            if prepared:
                try:
                    plan = opening_steps(book, settings, future["target"], at, holds=prepared["holds"])
                    check(plan and not plan["changed"], "CHECKPOINT_SCOPE")
                    if prepared["card"] and not prepared["holds"]:
                        evidence = prepared_basis(book, settings, prepared["card"], at, checkpoint=future)
                        if with_basis:
                            prepared["evidence"] = evidence
                    else:
                        prepared["missing"] = missing_days(
                            book,
                            settings,
                            dict(at=future["at"], target=future["target"], gaps=prepared["gaps"]),
                        )
                    # A complete amendment may replace v1. An incomplete one
                    # remains available for comparison beside the actual choice.
                    if plan["picked"] and plan["picked"] != (prepared.get("card") or {}).get("version"):
                        base = base_checkpoint(book, future["target"], at)
                        fallback = book.read("prior", base["card"])
                        check(
                            future["revision"] == "v2"
                            and base["revision"] == "v1"
                            and fallback["version"] == plan["picked"],
                            "OPENING_CHOICE",
                        )
                        original = prepared_basis(book, settings, fallback, at, checkpoint=base)
                        prepared["fallback"] = dict(card=fallback, revision=base["revision"])
                        if with_basis:
                            prepared["fallback"]["evidence"] = original
                    prepared["opening"] = plan
                except (ValueError, TypeError, KeyError, IndexError, ArithmeticError):
                    prepared["holds"].append("PRIOR_INPUTS_UNAVAILABLE")
                    prepared["card"] = None
                    prepared.pop("evidence", None)
            if preview_card and preview_card.get("sigma_day"):
                try:
                    check(
                        preview_card["symbol"] == settings["symbol"]
                        and preview_card["at"] == candidate["at"]
                        and preview_card["target"] == candidate["target"] == preview["target"]
                        and preview_card["research_version"] == preview["version"]
                        and preview_card["version"]
                        == bind({k: v for k, v in preview_card.items() if k != "version"}),
                        "PREVIEW_SCOPE",
                    )
                    # A legacy trial only stored the card. Never substitute
                    # today's fit for it or silently accept a missing new fit.
                    if "trial_baseline" in candidate:
                        evidence = prepared_basis(
                            book, settings, preview_card, at, trial=candidate, preview=preview
                        )
                        if with_basis:
                            preview_basis = evidence
                except (ValueError, TypeError, KeyError, IndexError, ArithmeticError):
                    preview_holds.append("PRIOR_INPUTS_UNAVAILABLE")
                    preview_card = None
        if analysis and analysis.get("selection_ref") != bind(settings):
            visible = {"archive": visible["archive"]} if "archive" in visible else {}
            visible["updates_pending"] = True
    if visible.get("at") and visible.get("symbol"):
        from .research_visible import daily as daily_news, event_status, comparisons

        visible["daily_news"] = daily_news(visible, symbol=visible["symbol"])
        if slot is None:
            visible["event_status"] = event_status(analysis, card)
            if not live_panel:
                visible["comparisons"] = comparisons(visible.get("companies") or [])
        if slot is None and not live_panel and visible.get("observations"):
            from .research_market import observation_inputs

            visible["observation_inputs"] = observation_inputs(Feed(book), visible)
        if (
            slot is None
            and visible.get("events")
            and visible.get("review", {}).get("allow_prior")
            and settings
        ):
            from .result import event_references, event_results, EVENT_DAYS
            from .outcomes import bind

            selection_at_issue = (
                cp["settings"]
                if cp and analysis.get("selection_ref") == bind(cp["settings"])
                else settings
            )
            if analysis.get("selection_ref") == bind(selection_at_issue):
                events = [
                    v
                    for symbol in (selection_at_issue["symbol"], *selection_at_issue["peers"])
                    for v in event_references(visible["events"], symbol)
                ]
                windows = event_results(
                    book, Feed(book), selection_at_issue, visible["target"], at, events
                )
                visible["event_tracking"] = dict(
                    events=events,
                    windows=[x for x in windows if x["k"] in EVENT_DAYS],
                    market=selection_at_issue["market"],
                    sector=selection_at_issue["sector"],
                )
    if not live_panel and settings and archive and book.mode == "local" and day == date_at(wall) and slot is None:
        from .research_visible import history

        # Only the local present-time view can read historical originals. Never
        # add them to a past forecast, simulation, event library or today's news.
        provenance = history(archive, at=wall)
        visible["history"] = provenance
        trial = visible.get("archive") or {}
        if trial.get("companies"):
            records = []
            for company in trial["companies"]:
                seen = history(archive, at=wall, symbol=company["symbol"], day=date_at(trial["as_of"]))
                if seen["changes"]:
                    records.append(
                        dict(
                            day=seen["day"],
                            symbol=seen["symbol"],
                            changes=seen["changes"],
                            valid_until=seen["valid_until"],
                            gaps=seen["gaps"],
                        )
                    )
            visible["old_changes"] = records
    from .candle_signal import controls as candle_controls
    from .minute_resume import known_vetoes

    problems = {}
    for end, reason in known_vetoes(book, et(day, "00:00"), instant(at), at):
        if end[:10] == day:
            problems[reason] = min(end, problems.get(reason, end))
    # Keep current intake separate from the evidence version used by the model.
    scope = None
    ledger = visible.get("event_status")
    if (
        ledger
        and not ledger.get("gap")
        and visible.get("daily_news", {}).get("start")
        and not {"DAILY_EVIDENCE_GAP", "RESEARCH_NOT_AVAILABLE"}.intersection(
            visible["daily_news"]["gaps"]
        )
    ):
        scope = (visible["symbol"], instant(visible["daily_news"]["start"]), instant(visible["at"]))
    handoff = queue(book, at, lead_refs=lead_refs, show_readings=True, event_scope=scope)
    if scope:
        from .research_visible import event_coverage

        ledger["coverage"] = event_coverage(visible, handoff.pop("event_work"))
    return dict(
        minute_conflict=problems.get("MARKET_MINUTE_CONFLICT"),
        minute_evidence_gap=problems.get("MARKET_MINUTE_EVIDENCE"),
        market=market,
        prepared=prepared,
        lock_changed=lock_changed,
        opening=opening,
        day_missing=day_missing,
        day_cutoff=(daily and daily.get("card") or {}).get("at"),
        day_issued=bool(daily and daily["issued"]),
        provisional_missing=trial_missing,
        as_of=at,
        mode=book.mode,
        selection=settings,
        day=day,
        days=days,
        counts=counts,
        daily_study=study,
        study_card=study_card,
        study_fault=book.latest("part1_trial_error", at),
        weights=WEIGHTS,
        candle_controls=candle_controls(),
        research=visible,
        card=card,
        baseline=baseline,
        live=live,
        slot_status=slot_status,
        series=ticks,
        navigation=[[i, t.isoformat()] for i, t in navigation.items()],
        activated=active,
        day_gaps=stop_codes,
        inactive_peers=(daily or {}).get("inactive_peers", []),
        provisional=preview_card,
        provisional_basis=preview_basis,
        provisional_holds=preview_holds,
        active_settings=daily and daily["settings"],
        revision=cp and cp["revision"],
        tasks=book.history("task", at, 15),
        training=training,
        learning=learning,
        intake=book.latest("intake", at),
        daily_refresh=book.latest("daily_refresh", at),
        fault=book.latest("fault", at),
        inbox=book.latest("inbox", at),
        minute_pull=book.latest("minute_pull", at),
        filings=book.latest("filings", at),
        financial_intake=_financial_intake(book, at),
        incidents=incidents,
        clearances=clearances,
        safety=book.latest("safety", at),
        retention=book.latest("retention", at),
        library=book.latest("library", at),
        usage=book.history("usage", at, 12),
        provider_block=book.latest("provider_block", at),
        usage_notes=book.history("usage_note", at, 12),
        notes=notes,
        briefs=handoff,
        financials=financials(book, at, companies=visible.get("companies") or []),
        material_receipts=book.history("material_attempt", at, 16),
        web_index=search_display(book, at, visible.get("news", []))
        if slot is None and book.mode == "local" and not (live_panel and settings)
        else None,
        production=False,
        orders=False,
        shadow_days=0,
        candidate_streak=(training or {}).get("review", {}).get("live_day_credit", 0)
        if book.mode == "local"
        else 0,
    )


def _run_inventory(home):
    """Keep custom intervals in the environment menu, not the fortnight picker."""
    folder = home / "replays"
    if not folder.is_dir() or folder.is_symlink():
        return [], []
    found = []
    for run in folder.iterdir():
        try:
            path = child(folder, run.name) / "report.json"
            if not path.is_symlink() and path.is_file():
                # Navigation uses only hints. The selected journal is checked on every open.
                study = None
                if STUDY_NAME.fullmatch(run.name):
                    file = run / "plan.json"
                    check(not file.is_symlink() and file.is_file(), "PLAN_MISSING")
                    plan = decode(file.read_bytes())
                    check_study(run.name, plan["settings"], plan["last"])
                    first, last = date.fromisoformat(plan["first"]), date.fromisoformat(plan["last"])
                    if last - first == timedelta(days=13):
                        study = dict(
                            run=run.name, symbol=plan["settings"]["symbol"], last=last.isoformat()
                        )
                        # An option label only. The opened result still uses
                        # the checked report, never the menu's scope flag.
                        if (plan.get("initialization") or {}).get("bar_study"):
                            study["bar_study"] = True
                        scope = (plan.get("initialization") or {}).get("price_study")
                        if isinstance(scope, dict) and scope.get("daily_only") is True:
                            study["daily_only"] = True
                found.append((path.stat().st_mtime_ns, run.name, study))
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
    found.sort(reverse=True)
    return [name for _, name, _ in found], [hint for _, _, hint in found if hint]


def study_key(name):
    """An opaque bookmark for a local run, not an authorization token."""
    return digest(name.encode("utf-8"))[:24]


def display(home, params, archive, clock, mode, *, approved=False, runtime=None, tape=None, live_panel=False):
    run, day, slot = (params.get(k, [None])[0] for k in ("run", "day", "slot"))
    # Research, intraday and log pages need the current journal and the menu,
    # not a second verification of the last historical simulation at startup.
    requested_report = params == {"view": ["report"]}
    current = "view" in params and not requested_report
    live_panel = live_panel and params == {"view": ["current"]} and mode in ("local", "fixture")
    if "view" in params:
        check(
            mode in ("local", "fixture") and (requested_report or params == {"view": ["current"]}),
            "DESK_QUERY",
        )
    inventory, studies = _run_inventory(home)
    if "study" in params:
        key = params["study"][0]
        check(not run and re.fullmatch(r"[0-9a-f]{24}", key), "STUDY_KEY")
        matches = [name for name in inventory if study_key(name) == key]
        check(len(matches) == 1, "UNKNOWN_REPLAY")
        run = matches[0]
    report_error = None
    archived_default = False
    try:
        summary = None if current else read_report(home, run, defer_archive=not requested_report)
        if not run and summary and not day and slot is None:
            summary = report_view(home, summary)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        if run:
            raise
        archived_default = str(exc) == "ARCHIVE_DEFERRED"
        summary, report_error = None, None if archived_default else "REPORT_UNVERIFIED"
    if run:
        check(summary and run == summary["run"], "UNKNOWN_REPLAY")
        check(not day or summary["first"] <= day <= summary["last"], "RUN_DATES")
        folder, mode = child(home / "replays", run), "replay"
        at = summary["as_of"]
    else:
        folder = home / mode
        at = clock().astimezone(ET).isoformat()
    if slot is not None:
        check(re.fullmatch(r"[0-9]{1,3}", slot), "SLOT")
        slot = int(slot)
    if not run:
        check((folder / "journal.sqlite3").is_file(), "MISSING_WORKSPACE")
    book = Book(folder, mode, readonly=True)
    with closing(book), ExitStack() as stack:
        book.conn.execute("PRAGMA query_only=ON")
        book.conn.execute("BEGIN")
        if run:
            if day or slot is not None:
                check(
                    book.read("result", "final")["report"] == digest(canonical(summary)), "REPORT_CHANGED"
                )
            else:
                summary = report_view(home, summary, opened=book)
        # A running fixture uses its supplied wall clock, including days off.
        # A mounted historical replay still opens on its saved session.
        cursor_day = day
        if not day and slot is None:
            if mode == "fixture":
                cursor_day = date_at(at)
            elif run:
                last = book.latest("daily", at)
                if not last or not summary["first"] <= last["day"] <= summary["last"]:
                    cursor_day = summary["last"]
        if current:
            stack.enter_context(desk_reads(book))
        value = project(
            book,
            at=at,
            day=cursor_day,
            slot=slot,
            archive=archive,
            first=summary["first"] if run else None,
            with_basis=not current,
            live_panel=live_panel,
        )
        value["report"] = None if day or slot is not None else summary
        if run:
            value["price_study"] = (summary.get("initialization") or {}).get("price_study")
            value["bar_study"] = (summary.get("initialization") or {}).get("bar_study")
        selected = summary["run"] if summary else None
        value["runs"] = sorted(inventory, key=lambda name: name != selected)
        value["studies"] = studies
        if run:
            value["run"] = run
            value["study_key"] = study_key(run)
            value["days"] = [r["day"] for r in reversed(summary["days"])]
            value["study_range"] = [summary["first"], summary["last"]]
            check_study(run, value["selection"], summary["last"])
        if current:
            value["view"] = "current"
        value["report_error"] = report_error
        if archived_default:
            value["archived_default"] = True
        if value["selection"]:
            from . import price_board

            try:
                value["chart"] = price_board.project(
                    book,
                    value["selection"],
                    value["as_of"],
                    current=not run and not day and slot is None,
                    market=value.get("market"),
                    tape=tape,
                )
            except (ValueError, TypeError, KeyError, OSError, OverflowError, sqlite3.Error):
                # A failed display feed must not hide or create a model result.
                value["chart"] = dict(symbol=value["selection"]["symbol"], error="CHART_UNAVAILABLE")
        if mode != "replay":
            # An edit opened on a past day must never borrow the newest selection revision.
            field = "selection_revision" if not day and slot is None else "edit_revision"
            value[field] = book.selection_revision(value["as_of"])
        if mode != "replay" and not day and slot is None:
            from .result import navigation
            from .prior_poll import current as draft_current
            from .owner_flow import PREVIEW_INDEX, discovery_settings, project as owner_status

            value["owner_flow"] = owner_status(
                book, value["selection"] or discovery_settings(), at, handoff=value["briefs"]
            )
            if runtime is not None and "public_research" in runtime:
                from .public_research import project as public_status

                owner = value["owner_flow"]
                try:
                    report = public_status(book, value["selection"] or discovery_settings(), at, runtime,
                                           compact=bool(live_panel and value["selection"]))
                except (KeyError, TypeError, ValueError, OSError, OverflowError):
                    report = dict(status="blocked", reason="公开研究版本无法对应，暂停展示。")
                owner["public_research"] = report
                # Keep paid-provider reservation checks independent of the free research clock.
                if runtime.get("public_research") and not owner.get("proposal"):
                    owner.update(due=report["status"] in ("waiting", "expired"), next_at=report.get("next_at"))
            if mode == "local" and archive and archive == home.parent:
                value["owner_flow"]["saved_drafts"] = (archive / PREVIEW_INDEX).is_file()
            if not value["selection"] and value["owner_flow"].get("news") and mode == "local":
                from .search_index import display as search_display

                value["web_index"] = search_display(book, at, value["owner_flow"]["news"])
            value["prior_drafts"] = draft_current(book, value["selection"], date_at(at), at)
            value["local_history"] = navigation(book, at)
            value["approved"] = shadow_current(book, at, enabled=approved)
        if mode == "local" and not day and slot is None:
            from .streak_view import summarize
            from .archived_history import marked

            value["archived_history"] = marked(archive)

            value["forward"] = summarize(home, at=at)
            value["shadow_days"] = value["forward"]["live_streak"]
        from . import agent_activity, agent_flow

        try:
            value["agent_flow"] = agent_flow.project(
                book, value, current=not run and not day and slot is None
            )
        except (sqlite3.Error, ValueError, KeyError, TypeError, OverflowError, OSError):
            # No activity is a safer answer than unverified status. Preserve the desk itself.
            value["agent_flow"] = None
        # Strip private provider join fields even when the base flow cannot be shown.
        try:
            agent_activity.apply(book, value, runtime)
        except (sqlite3.Error, ValueError, KeyError, TypeError, OverflowError, OSError):
            value["agent_flow"] = None
        if live_panel and value.get("selection"):
            # Only trim after Agent/owner projection. The research and log tabs
            # fetch their own full snapshot. Never trim live.quality or the card.
            value["panel"] = "live"
            for key in ("briefs", "notes", "web_index"):
                value.pop(key, None)
            value["owner_flow"].pop("news", None)
            research = value["research"]
            research.pop("news", None)
            research.pop("quality", None)
            trial = research.get("archive")
            if trial and trial.get("companies"):
                # Settings can open without a round trip. Preserve the same
                # verified scores, version, scope and expiry for preview.
                preview = {k: v for k, v in trial.items() if k not in ("companies", "comparisons")}
                preview["companies"] = [
                    {k: c[k] for k in ("symbol", "category", "scores") if k in c}
                    for c in trial["companies"]
                ]
                research["archive"] = preview
        return value


def handler(home, archive, mode, clock, token, stopped, notify, runtime, studies=None):
    from .day_tape import Tape

    tape = Tape()

    def service_snapshot():
        data = runtime.copy()
        data.pop("_agent_activity", None)
        data.pop("_public_work", None)
        if "workspace" not in data:
            data["workspace"] = digest(str(home.resolve()).encode())
        if mode in ("local", "fixture"):
            data["current_view"] = True
            data["day_tape"] = True
        return data

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def reply(self, status, body, mime="application/json", *, compress=False):
            data = body if type(body) is bytes else canonical(body)
            headers = {}
            if compress and len(data) >= 8192:
                headers["Vary"] = "Accept-Encoding"
                encodings = self.headers.get("Accept-Encoding", "").lower().split(",")
                if any(enc.strip() == "gzip" for enc in encodings):
                    data = gzip.compress(data, compresslevel=1, mtime=0)
                    headers["Content-Encoding"] = "gzip"
            self.send_response_only(status)
            for key, value in {
                **headers,
                "Content-Type": mime + "; charset=utf-8",
                "Content-Length": str(len(data)),
                "Cache-Control": "no-store",
                "Connection": "close",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            }.items():
                self.send_header(key, value)
            try:
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # A refresh can cancel a pending detail query. A second
                # HTTP reply on that closed socket cannot reach the reader.
                self.close_connection = True

        def check_host(self):
            host = "127.0.0.1:" + str(self.server.server_port)
            check(
                self.headers.get_all("Host") == [host]
                and self.headers.get("Origin", "http://" + host) == "http://" + host
                and self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin"),
                "LOCAL_ONLY",
            )

        def do_GET(self):
            try:
                self.check_host()
                url = urlsplit(self.path)
                if url.path in FILES:
                    name, mime = FILES[url.path]
                    return self.reply(200, (WEB / name).read_bytes(), mime)
                if url.path == "/api/status":
                    return self.reply(
                        200,
                        dict(service="trading-research", mode=mode, token=token, **service_snapshot()),
                    )
                if self.path == "/api/replay" and mode == "local" and studies:
                    options = studies.options()
                    # A resumed older run can finish last without being the latest saved one.
                    return self.reply(200, dict(options, studies=_run_inventory(home)[1]))
                if self.path == "/api/discovery-preview" and mode == "local" and archive == home.parent:
                    from .owner_flow import saved_drafts

                    return self.reply(200, saved_drafts(archive, clock().astimezone(ET).isoformat()))
                if url.path == "/api/history-point" and mode == "local":
                    from .history_point import project as history_point

                    params = parse_qs(
                        url.query, max_num_fields=3, keep_blank_values=True, strict_parsing=True
                    )
                    check(
                        (
                            set(params) <= {"symbol", "day", "slot"}
                            or set(params) == {"sample", "day", "slot"}
                        )
                        and all(len(v) == 1 and v[0] for v in params.values()),
                        "HISTORY_QUERY",
                    )
                    data = history_point(
                        archive,
                        lambda: clock().astimezone(ET).isoformat(),
                        **{k: v[0] for k, v in params.items()},
                    )
                    return self.reply(200, data)
                if url.path == "/api/prior-studies" and mode == "local" and not url.query:
                    from .past_results import historical

                    return self.reply(
                        200, historical(archive, lambda: clock().astimezone(ET).isoformat())
                    )
                if url.path == "/api/shadow-result":
                    params = parse_qs(
                        url.query, max_num_fields=3, keep_blank_values=True, strict_parsing=True
                    )
                    return self.reply(200, shadow_outcome(home, params, mode, clock))
                if url.path == "/api/result":
                    from .result import historical as outcome

                    return self.reply(
                        200,
                        outcome(
                            home,
                            parse_qs(
                                url.query, max_num_fields=4, keep_blank_values=True, strict_parsing=True
                            ),
                            mode,
                            clock,
                        ),
                    )
                if self.path == "/api/day-quote" and mode in ("local", "fixture"):
                    if self.headers.get_all("X-Desk-Token") != [token]:
                        return self.reply(403, dict(error="DAY_TOKEN"))
                    try:
                        result = tape.delta(
                            home,
                            mode,
                            clock().astimezone(ET).isoformat(),
                            day=self.headers.get("X-Session-Day"),
                            symbol=self.headers.get("X-Desk-Symbol"),
                            revision=self.headers.get("X-Selection-Revision"),
                        )
                    except ValueError as exc:
                        if str(exc) == "DAY_SCOPE":
                            return self.reply(409, dict(error="DAY_SCOPE"))
                        raise
                    return self.reply(200, result)
                if url.path == "/api/desk":
                    params = parse_qs(
                        url.query, max_num_fields=4, keep_blank_values=True, strict_parsing=True
                    )
                    check(
                        set(params) <= {"run", "study", "day", "slot", "view"}
                        and all(len(v) == 1 and v[0].strip() for v in params.values()),
                        "DESK_QUERY",
                    )
                    # Never acknowledge a refresh that finished after this
                    # request opened its read snapshot. A later poll can see it.
                    observed_service = service_snapshot()
                    data = display(
                        home,
                        params,
                        archive,
                        clock,
                        mode,
                        approved=runtime.get("approved_shadow") is True,
                        runtime=runtime,
                        tape=tape,
                        live_panel=self.headers.get_all("X-Desk-Panel") == ["live"],
                    )
                    return self.reply(
                        200,
                        dict(
                            data,
                            token=token,
                            service=observed_service,
                            replay_available=bool(studies) and mode == "local",
                        ),
                        compress=True,
                    )
                return self.reply(404, dict(error="NOT_FOUND"))
            except (ValueError, TypeError, KeyError, sqlite3.Error, OSError):
                return self.reply(400, dict(error="READ_FAILED"))

        def do_POST(self):
            try:
                self.check_host()
                check(
                    self.headers.get("Content-Type") == "application/json"
                    and secrets.compare_digest(self.headers.get("X-Desk-Token", ""), token)
                    and "Transfer-Encoding" not in self.headers
                    and len(self.headers.get_all("Content-Length", [])) == 1,
                    "TOKEN",
                )
                n = int(self.headers["Content-Length"])
                check(0 < n <= 8192, "LENGTH")
                body = decode(self.rfile.read(n))
                if self.path == "/api/stop" and not body:
                    self.reply(200, dict(stopping=True))
                    stopped.set()
                    return
                if self.path == "/api/replay" and mode == "local" and studies:
                    try:
                        return self.reply(202, studies.start(body))
                    except ValueError as exc:
                        if str(exc) in (
                            "SELECTION_CHANGED",
                            "PRICE_LIST_CHANGED",
                            "REPLAY_BUSY",
                            "NOT_CLOSED",
                            "PLAN_MISSING",
                            "STOPPING",
                        ):
                            return self.reply(409, dict(error=str(exc)))
                        raise
                if self.path == "/api/owner-choice" and mode in ("local", "fixture"):
                    from .owner_flow import decide

                    check(
                        len(self.headers.get_all("X-Selection-Revision", [])) == 1
                        and self.headers.get_all("X-Desk-Token") == [token],
                        "OWNER_HEADERS",
                    )
                    if "public_census" in body:
                        check(runtime.get("public_research") and not runtime.get("public_error"), "CHOICE_CHANGED")
                    with closing(Book(home / mode, mode)) as book:
                        try:
                            receipt = decide(book, body, clock, self.headers["X-Selection-Revision"])
                        except ValueError as exc:
                            if str(exc) == "CHOICE_CHANGED":
                                return self.reply(409, dict(error="CHOICE_CHANGED"))
                            raise
                    # No selection refresh: a decision must not trigger a price fetch.
                    return self.reply(200, receipt)
                if self.path == "/api/selection":
                    config = selection(**body)
                    book = Book(home / mode, mode)
                    try:
                        at = clock().astimezone(ET).isoformat()
                        expected = self.headers.get("X-Selection-Revision")
                        if expected is None:
                            # A legacy client may initialize an empty book, never replace a choice.
                            expected = "empty"
                        else:
                            check(
                                len(self.headers.get_all("X-Selection-Revision")) == 1
                                and re.fullmatch("empty|[0-9a-f]{64}", expected),
                                "CURSOR",
                            )
                        try:
                            revision = book.select_if_current(at, config, expected)
                        except ValueError as exc:
                            if str(exc) == "SELECTION_CHANGED":
                                return self.reply(409, dict(error="SELECTION_CHANGED"))
                            raise
                    finally:
                        book.close()
                    notify.set()
                    return self.reply(
                        200,
                        dict(
                            settings=config,
                            effective="next_preparation",
                            requested_at=at,
                            selection_revision=revision,
                        ),
                    )
                if self.path == "/api/refresh" and not body:
                    requested_at = clock().astimezone(ET).isoformat()
                    notify.set()
                    return self.reply(202, dict(queued=True, requested_at=requested_at))
                return self.reply(404, dict(error="NOT_FOUND"))
            except (ValueError, TypeError, KeyError, sqlite3.Error, OSError, OverflowError):
                return self.reply(400, dict(error="REQUEST_REJECTED"))

    return Handler


def server(home, port, *, mode, clock, archive, stopped, notify, runtime, studies=None):
    route = handler(home, archive, mode, clock, secrets.token_hex(32), stopped, notify, runtime, studies)
    return ThreadingHTTPServer(("127.0.0.1", port), route)
