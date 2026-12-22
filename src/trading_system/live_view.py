"""Read-only M5 projection. There is deliberately no numerical release path."""
from __future__ import annotations

from datetime import timedelta
from math import erfc, expm1, sqrt
import re

from .core import ET, canonical, check, digest, instant
from .costs import checked_cost, cost_display
from .health import source_faults
from .sessions import validate_session
from .slots import HORIZON, latency_status, step
from .views import _MODES, _packet, _pick

_PAGE = "real_time"
_CODE = re.compile("[A-Za-z][A-Za-z0-9_]*")


def unavailable():
    return dict(page=_PAGE, mode="unavailable", published_at=None, valid_until=None,
                list_version=None, notices=[], rows=[], status={})


def _slot(opening, close, end, minutes, published, now):
    width = step(minutes)
    expires = min(end + width, close)
    check(opening < end <= published <= now < expires and not (end - opening) % width,
          "LIVE_SLOT")
    return expires


def _latency(end, issued, published, milliseconds):
    check(end <= issued <= published and latency_status(published - end) == "READY"
          and (issued - end) / timedelta(milliseconds=1) == milliseconds, "LIVE_LATENCY")


def _arithmetic(drift, contributions, sigma, bps, percent, probability):
    """Match kernel.diagnostics including its summation order and log-return units."""
    check(contributions and sigma > 0 and abs(drift) <= sigma * 0.5
          and drift + sum(contributions) == bps
          and percent == 100 * expm1(bps / 10000)
          and probability == 0.5 * erfc(-bps / sigma / sqrt(2)), "LIVE_ARITHMETIC")


def _feature_clock(proof, end, issued, minutes, session_date):
    """Use the last closed bar and the original feature freeze, not the later issue."""
    freeze = instant(proof["available_at"])
    check(end.astimezone(ET).date().isoformat() == session_date
          and instant(proof["slot_end"]) == end == instant(proof["last_bar_end"])
          and instant(proof["last_bar_start"]) == end - step(minutes)
          and end <= instant(proof["received_at"]) <= freeze <= issued, "LIVE_FEATURE_CLOCK")
    return freeze


def _freshness(age_slots, health, end, freeze, minutes):
    # A nullable daily metric cannot on its own certify current required sources.
    if age_slots is not None:
        check(0 <= age_slots <= 1, "LIVE_AGE")
    check(not source_faults(health, end, freeze, minutes), "LIVE_HEALTH")


def _audit_cost(decision, bps, instrument_id, proof, refs):
    total, ref = None, proof.get("cost_ref")
    if proof.get("cost") is not None:
        check(ref in refs and ref not in (proof["feature_ref"], proof["prior_ref"]), "LIVE_COST_REF")
        receipt = proof["cost_receipt"]
        freeze = instant(proof["available_at"])
        check(receipt["payload_ref"] == ref
              and instant(proof["cost"]["as_of"]) <= instant(receipt["available_at"])
              <= instant(receipt["effective_from"]) <= freeze
              and (receipt["valid_until"] is None or freeze < instant(receipt["valid_until"])),
              "LIVE_COST_CLOCK")
        total = checked_cost(proof["cost"], instrument_id=instrument_id,
                             time_bucket=proof["time_bucket"], as_of=proof["available_at"],
                             method="historical_median")
    check(decision == cost_display(bps, total, ref), "LIVE_COST")


def _audit(row, env, proof, quality, close, published):
    """Validate a reviewed candidate without returning the values or authorizing it."""
    end, issued = instant(row["slot_end"]), instant(row["issued_at"])
    _latency(end, issued, published, row["latency_ms"])
    minutes = row["slot_minutes"]
    freeze = _feature_clock(proof, end, issued, minutes, row["target_session"])
    _freshness(quality["age_slots"], proof.get("health"), end, freeze, minutes)
    check(end + HORIZON == instant(row["horizon_end"]) <= close
          and quality["session_date"] == row["target_session"]
          and issued <= instant(env["generated_at"]) <= published
          and env["status"] in ("READY", "DEGRADED")
          and row["ofi_mode"] == proof["ofi_mode"] == quality["ofi_mode"]
          and (row["ofi_mode"] == "TRUE_OFI" or env["status"] == "DEGRADED"), "LIVE_FEED")
    refs = set(env["input_snapshot_refs"])
    check(all(row[k] == proof[k] for k in ("instrument_id", "target_session", "forecast_id",
              "prior_card_id", "feature_snapshot_id", "slot_minutes", "g", "g_branch"))
          and {proof["prior_ref"], proof["feature_ref"]} <= refs
          and proof["prior_ref"] != proof["feature_ref"]
          and proof["model"] == env["versions"]["model"]
          and proof["factor"] == env["versions"]["factor"], "LIVE_INPUT")
    ids = [r["factor_id"] for r in row["contributions"]]
    check(ids == proof["factor_ids"] and len(ids) == len(set(ids)), "LIVE_FACTORS")
    _arithmetic(row["drift_bps"], [c["contribution_bps"] for c in row["contributions"]],
                row["sigma_6min_bps"], row["r_hat_bps"], row["r_hat_percent"], row["p_up"])
    _audit_cost(row["cost"], row["r_hat_bps"], row["instrument_id"], proof, refs)


def _scope(reasons, scope):
    check(all(_CODE.fullmatch(code) for code in reasons), "LIVE_CODE")
    check(scope == "ALL" or not any(code.lower().startswith(("market_", "sector_"))
                                    for code in reasons), "LIVE_GLOBAL_FAULT")
    check(scope == "INSTRUMENT" or not any(code.lower().startswith("equity_")
          or code.upper() in {"HALTED", "WARMING"} for code in reasons), "LIVE_LOCAL_FAULT")


def _tail(end, close, reasons):
    check((end + HORIZON > close) == ("INCOMPLETE_HORIZON" in reasons), "LIVE_TAIL")


def _stop(row, env, company, manifest, report, published, close):
    identity = _pick(company, "symbol instrument_id company_name")
    if row["kind"] == "NO_PREDICTION":
        check(env["status"] == row["kind"] and set(row["reason_codes"]) == set(env["reason_codes"])
              and instant(row["slot_end"]) <= instant(row["observed_at"])
              <= instant(env["generated_at"]), "LIVE_STOP")
        reasons, scope = row["reason_codes"], row["affected_scope"]
        _scope(reasons, scope)
        _tail(instant(row["slot_end"]), close, reasons)
    else:
        check(company["trading_status"] == "active", "LIVE_HALTED")
        _audit(row, env, manifest["reviewed_inputs"][row["instrument_id"]], report, close, published)
        reasons, scope = ["OFFLINE_ONLY"], "INSTRUMENT"
    return dict(identity, kind="NO_PREDICTION", reason_codes=reasons, affected_scope=scope,
                slot_end=row["slot_end"], slot_minutes=row["slot_minutes"])


def _status(report, factor_report_id):
    check(_CODE.fullmatch(report["h_state"]) and _CODE.fullmatch(report["g_state"]),
          "LIVE_STATUS")
    result = dict(event_days=report["mature_event_days"], h=report["h_state"], g=report["g_state"])
    if factor_report_id and factor_report_id.strip() and factor_report_id == report["report_id"]:
        result["factor_days"] = report["shadow_days"]
    return result


def project(*, as_of, view, packets, manifest, verified_digest):
    """Project only an independently reviewed current stop snapshot, never a replay.

    Same independent digest convention and verifier obligations as views.project.
    The trusted caller pins list_approval_ref, list_version, watchlist (ordered IDs),
    sessions by exchange, reviews, exact producers, latest circuit/halts, versions and
    permissions. Optional factor_report_id certifies factor-specific shadow days.
    For numeric audits only, reviewed_inputs by ID binds prior/features, models,
    factor order, gate and cost evidence. It includes the feature clock fields
    (slot_end, last_bar_start/end, received_at, available_at), ofi_mode and M3
    health on every numeric audit. Where applicable, cost_receipt binds the
    independent approval and delivery clock. No links or business files are read.
    """
    def pair(packet):
        return [digest(packet.envelope), digest(packet.raw)]

    pins = {key: pair(item) for key, item in packets.items()}
    check(verified_digest == digest(canonical([_PAGE, manifest, pair(view), pins])), "LIVE_BINDING")
    now, seen = instant(as_of), set()
    env, v, end = _packet(view, consumer=_PAGE, allowed={"communicate.view"},
                          latest=now, now=now, seen=seen)
    published = instant(v["published_at"])
    quality = v["quality_ref"]
    check(v["page"] == _PAGE and env["producer"] == "communicate" and env["review_ref"]
          and env["quality_ref"] == quality and env["status"] in _MODES[v["mode"]]
          and end <= instant(env["effective_from"]) <= published <= now, "LIVE_VIEW")
    if v["mode"] in ("stale", "unavailable"):
        return dict(unavailable(), mode=v["mode"])
    watched = manifest["watchlist"]
    check(manifest["list_approval_ref"].strip() and manifest["list_version"] == v["list_version"]
          and v["list_version"].strip() and type(watched) is list and watched
          and len(set(watched)) == len(watched) and all(key.strip() for key in watched), "LIVE_LIST")
    check(set(packets) == set(v["bindings"]) | {quality} and quality not in v["bindings"]
          and set(v["bindings"]) <= set(env["input_snapshot_refs"]), "LIVE_SET")
    expires = instant(env["valid_until"])
    companies, forecasts = {}, {}
    for ref, packet in packets.items():
        source, item, cutoff = _packet(packet, consumer="communicate", seen=seen, now=now,
              latest=instant(env["generated_at"]), allowed={"communicate.quality"}
              if ref == quality else {"news.company", "predictions.forecast"})
        check(source["payload_ref"] == ref and source["review_ref"] and cutoff <= end
              and (source["status"] != "DEGRADED" or v["mode"] == "degraded"), "LIVE_REVIEW")
        if source["valid_until"]:
            expires = min(expires, instant(source["valid_until"]))
        if ref == quality:
            check(source["status"] in ("READY", "DEGRADED"), "LIVE_QUALITY")
            report = item
            continue
        key = item["instrument_id"]
        if source["message_type"] == "news.company":
            check(key not in companies and source["status"] == "READY"
                  and item["list_version"] == v["list_version"] and item["membership"] == "regular"
                  and instant(item["research_as_of"]) <= cutoff and item["symbol"].strip()
                  and item["company_name"].strip(), "LIVE_COMPANY")
            companies[key] = item
        else:
            check(key not in forecasts and item["quality_ref"] == source["quality_ref"] == quality
                  and cutoff == end == instant(item["slot_end"]), "LIVE_FORECAST")
            forecasts[key] = (ref, source, item)
    check(set(watched) == set(companies) == set(forecasts)
          and v["forecast_ref"] in {f[0] for f in forecasts.values()}
          and len({f[2]["slot_minutes"] for f in forecasts.values()}) == 1, "LIVE_ALIGNMENT")
    rows = []
    for key in watched:
        company = companies[key]
        _, source, forecast = forecasts[key]
        exchange = company["exchange"].upper()
        session = manifest["sessions"][exchange]
        validate_session(session, env["as_of"])
        check(session["exchange"] == exchange and session["session_type"] != "closed"
              and session["calendar_version"] == source["calendar_version"]
              and session["session_date"] == report["session_date"] == forecast["target_session"],
              "LIVE_SESSION")
        close = instant(session["close_at"])
        expires = min(expires, _slot(instant(session["open_at"]), close, end,
                                      forecast["slot_minutes"], published, now))
        rows.append(_stop(forecast, source, company, manifest, report, published, close))
    global_codes = list(dict.fromkeys(code for row in rows if row["affected_scope"] == "ALL"
                                      for code in row["reason_codes"]))
    if global_codes:
        for row in rows:
            row.update(affected_scope="ALL", reason_codes=global_codes)
    # Never project unstructured notices, diagnostic text or a synthetic level.
    return dict(unavailable(), mode="degraded", published_at=v["published_at"],
                valid_until=expires.isoformat(), list_version=v["list_version"], rows=rows,
                status=_status(report, manifest.get("factor_report_id")))
