"""Offline communicate adapter. Only the projection may cross into the browser.

The independent reviewer authenticates the complete latest snapshot, access
rights, status of each approval, and permission to show the selected text.
No input path, URL, signature or reference is opened here.
"""
from __future__ import annotations

from fractions import Fraction
from urllib.parse import urlsplit

from .core import ET, canonical, check, decode, digest, instant, validate
from .sessions import validate_session

_COMMON = {"news.article": "articles", "news.company": "companies", "news.score": "scores"}
_ROUTES = {
    "page_1": {**_COMMON, "news.trend": "trends"},
    "page_2": {**_COMMON, "news.observation": "observations"},
}
_MODES = {"ready": {"READY"}, "degraded": {"DEGRADED"}, "stale": {"STALE"},
          "unavailable": {"BLOCKED", "CIRCUIT_OPEN", "DEFERRED", "REJECTED"}}
_ARTICLE = """article_id revision title translated_title publisher channel credibility
published_at published_text time_precision first_seen_at domains evidence_level claim_type
admission coverage missing_fields"""
_IDENTITY = """company_id company_name list_version category_ids primary_category_id
membership instrument_id symbol exchange instrument_type trading_status"""
_RESEARCH = """origin transmission research_as_of conclusion product_route barriers
failure_conditions incumbent_comparison native_comparison quarters guidance_history_ref
valuation analyst_snapshot institutional_holdings bull_case_refs bear_case_refs
insider_transaction_refs risks evidence missing_fields"""
_SCORE = """instrument_id membership list_version score_version weight_version mode effective_session
scores weights contributions total provisional provisional_interval covered_weight rank
rule40_pct missing_fields"""


def unavailable(page):
    """Local empty state, never an empty claim about the market or a signed view."""
    check(page in _ROUTES, "RESEARCH_PAGE")
    return dict(page=page, mode="unavailable", published_at=None, list_version=None,
                articles=[], trends=[], companies=[], scores=[], observations=[], notices=[])


def _pick(row, fields):
    return {name: row[name] for name in fields.split()}


def _link(url):
    if not url or any(c.isspace() or ord(c) < 32 or c == chr(92) for c in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname and parts.username is None
                and parts.password is None and parts.port in (None, 443)):
            return url
    except ValueError:
        pass
    return None


def _visible(page, kind, row):
    if kind == "articles":
        item = _pick(row, _ARTICLE)
        item["source_url"] = _link(row["source_url"])
        if page == "page_1":
            item.update(_pick(row, "summary facts attributed_opinions"))
        return item
    if kind == "companies":
        return _pick(row, _IDENTITY + (" " + _RESEARCH if page == "page_1" else ""))
    if kind == "scores":
        return _pick(row, _SCORE + (" rationales" if page == "page_1" else ""))
    if kind == "trends":
        return _pick(row, """trend_id revision category_id sector subsector kind duration
                     window_start window_end expected_window logic drivers demand_scale impact
                     probability confidence falsifiers rank article_refs analysis_as_of""")
    check(kind == "observations", "PAGE_FIELD")
    item = _pick(row, "instrument_id membership list_version category_id as_of upcoming_refs missing_fields")
    item["news"] = [_pick(r, "article_ref credibility direction reason") for r in row["news"]]
    item["observations"] = [_pick(r, """trading_date volume_ratio return_bps gap_bps open_position
                             close_position after_hours_bps ma_distance_sigma pattern_text missing_fields""")
                            for r in row["observations"]]
    item["market_structure"] = (None if row["market_structure"] is None else
                                _pick(row["market_structure"], "explanation confidence"))
    item["observed_inferences"] = [_pick(r, "explanation confidence")
                                   for r in row["observed_inferences"]]
    item["historical_match"] = _pick(row["historical_match"], "sample_count mode summary confidence")
    item["invalidation_checks"] = [_pick(r, "condition_ref state alert_ref reassessment_request_ref")
                                   for r in row["invalidation_checks"]]
    return item


def _clock(env, latest, now):
    cutoff, generated = instant(env["as_of"]), instant(env["generated_at"])
    check(max(cutoff, instant(env["ingested_at"])) <= generated <= instant(env["available_at"])
          <= instant(env["effective_from"]) <= latest
          and (env["valid_until"] is None or now < instant(env["valid_until"])), "VIEW_CLOCK")
    return cutoff


def _packet(packet, *, consumer, allowed, latest, now, seen):
    env = decode(packet.envelope)
    validate("communicate.envelope", env)
    kind, mid = env["message_type"], env["message_id"]
    check(kind in allowed and env["consumer"] == consumer and not env["run_id"].startswith("Q02-")
          and env["producer"] != "qa" and not env["is_shadow"] and not env["is_backfill"],
          "VIEW_ROUTE")
    check(mid.strip() and mid not in seen and env["snapshot_hash"] == digest(packet.raw),
          "VIEW_PACKET")
    seen.add(mid)
    cutoff = _clock(env, latest, now)
    row = decode(packet.raw)
    validate(kind, row)
    return env, row, cutoff


def _weights(weights, parts, scores):
    """Verify exact decimal units. A missing input never earns an imputed point."""
    w = {k: Fraction(str(v)) for k, v in weights.items()}
    check(sum(w.values()) == 1, "VIEW_WEIGHT_SUM")
    known, absent = Fraction(), Fraction()
    for key, weight in w.items():
        if scores[key] is None:
            check(parts[key] is None, "VIEW_NA")
            absent += weight
        else:
            contribution = weight * scores[key]
            check(contribution == Fraction(str(parts[key])), "VIEW_CONTRIBUTION")
            known += contribution
    return known, absent


def _scores(rows, companies, session, published):
    if not rows:
        return
    validate_session(session, published)
    check(session["session_type"] != "closed" and instant(session["open_at"]) <= instant(published),
          "VIEW_EFFECTIVE_DAY")
    first = next(iter(rows.values()))
    ranked = []
    for key, r in rows.items():
        check(r["mode"] == "effective" and r["effective_session"] == session["session_date"]
              and r["weight_version"] == first["weight_version"] and r["weights"] == first["weights"]
              and key in companies and r["membership"] == companies[key]["membership"]
              and r["company_snapshot_ref"] == companies[key]["ref"], "VIEW_SCORE_SCOPE")
        values = r["scores"]
        total, missing = _weights(r["weights"], r["contributions"], values)
        check(Fraction(str(r["covered_weight"])) == 1 - missing, "VIEW_COVERAGE")
        if r["provisional"]:
            interval = r["provisional_interval"]
            check(Fraction(str(interval["lower"])) == total + missing and
                  Fraction(str(interval["upper"])) == total + 5 * missing, "VIEW_RANGE")
        else:
            check(Fraction(str(r["total"])) == total, "VIEW_TOTAL")
            if r["membership"] == "regular":
                ranked.append(((total, values["barrier"], values["demand_fit"]), r["rank"]))
    _rank_order(ranked)


def _rank_order(ranked):
    ordered = sorted(ranked, reverse=True)
    check(not ordered or ordered[0][1] == 1, "VIEW_RANK")
    for (left, a), (right, b) in zip(ordered, ordered[1:]):
        check(a == b if left == right else a < b, "VIEW_RANK")


def _article(rows, ref, cutoff, evidence):
    check(ref in rows and instant(rows[ref]["available_at"]) <= cutoff, "VIEW_ARTICLE_CLOCK")
    article = rows[ref]
    check(not evidence or (article["admission"] == "evidence"
          and article.get("evidence_level") == "body" and article.get("time_precision") == "exact"
          and article.get("published_at") is not None), "VIEW_LEAD")
    return article


def _article_key(row, source):
    key = "{}@{}".format(row["article_id"], row["revision"])
    check(not any(c in key for c in "/\\\0") and source["versions"]["data"] == key
          and source["payload_ref"] == "records/" + key + ".json", "VIEW_ARTICLE_REF")
    return key


def _trend_evidence(trend, article, original):
    """Check the original Skill2 receipt, not the subsequent display packet."""
    cutoff = instant(trend["analysis_as_of"])
    published = instant(article["published_at"]).astimezone(ET).date().isoformat()
    check(trend["window_start"] <= published <= trend["window_end"]
          <= cutoff.astimezone(ET).date().isoformat(), "VIEW_TREND_WINDOW")
    check(original["producer"] == "skill1" and original["consumer"] == "skill2"
          and not original["run_id"].startswith("Q02-") and original["message_type"] == "news.article"
          and original["snapshot_hash"] == article["_raw_hash"]
          and _article_key(article, original) == article["ref"]
          and not original["is_shadow"] and not original["is_backfill"]
          and original["status"] in ("READY", "PARTIAL"), "SKILL2_BINDING")
    check(instant(article["available_at"]) <= _clock(original, cutoff, cutoff)
          <= cutoff, "SKILL2_CLOCK")


def _event_binding(index, obs, item):
    """The reviewed mapping is external. Never serve the event itself to Page 2."""
    events = index.get(obs["instrument_id"])
    check(isinstance(events, dict), "VIEW_EVENT_REF")
    event = events.get(item["event_revision_ref"])
    check(isinstance(event, dict) and event.get("membership") == obs["membership"]
          and event.get("list_version") == obs["list_version"]
          and type(event.get("direction")) in (int, float)
          and event["direction"] == item["direction"]
          and type(event.get("article_refs")) is list
          and item["article_ref"] in event["article_refs"], "VIEW_EVENT_REF")


def _join(groups, manifest, published):
    articles = {r["ref"]: r for r in groups["articles"].values()}
    companies, scores = groups["companies"], groups["scores"]
    if companies:
        check(manifest["list_approval_ref"].strip(), "VIEW_LIST_APPROVAL")
    if scores:
        check(manifest["score_approval_ref"].strip(), "VIEW_SCORE_APPROVAL")
        _scores(scores, companies, manifest["effective_session"], published)
    for trend in groups["trends"].values():
        for ref in trend["article_refs"]:
            article = _article(articles, ref, instant(trend["analysis_as_of"]), True)
            original = manifest["skill2_envelopes"][ref]
            validate("communicate.envelope", original)
            _trend_evidence(trend, article, original)
    for key, obs in groups["observations"].items():
        check(key in companies and key in scores and obs["membership"] == companies[key]["membership"]
              and obs["category_id"] == companies[key]["primary_category_id"]
              and (obs["membership"] != "start" or obs["start_score_ref"] == scores[key]["ref"]),
              "VIEW_OBSERVATION_SCOPE")
        cutoff = instant(obs["as_of"])
        check(instant(companies[key]["research_as_of"]) <= cutoff, "VIEW_RESEARCH_CLOCK")
        snapshots = {r["snapshot_ref"] for r in obs["observations"]}
        dates = [r["trading_date"] for r in obs["observations"]]
        check(len(snapshots) == len(dates) and dates == sorted(set(dates))
              and all(day <= cutoff.astimezone(ET).date().isoformat() for day in dates)
              and all(set(r["evidence_refs"]) <= snapshots for r in obs["observed_inferences"]),
              "VIEW_OBSERVATION_CLOCK")
        required = set((obs["market_structure"] or {}).get("evidence_refs", ()))
        check(required <= {i["article_ref"] for i in obs["news"]}, "VIEW_STRUCTURE")
        for item in obs["news"]:
            ref = item["article_ref"]
            article = _article(articles, ref, cutoff, ref in required or item["direction"] is not None)
            check(article["credibility"] == item["credibility"], "VIEW_CREDIBILITY")
            if item["direction"] is not None:
                _event_binding(manifest["reviewed_events"], obs, item)


def _quality(report):
    lines = [f"去重 {report['deduplicated']} · 合并 {report['merged']} · 回填 {report['backfilled']}"]
    if report["missing_fields"]:
        lines.append("缺项 " + "、".join(report["missing_fields"]))
    for source in report["source_coverage"]:
        lines.append(" · ".join((source["source_id"], source["channel"], source["state"],
                                 str(source["count"]), source["gap"] or "")).rstrip(" ·"))
    return lines


def project(view, *, page, as_of, packets, manifest, verified_digest):
    """Resolve an independently approved communicate.view Packet and its exact inputs.

    Packet has envelope and raw bytes. packets maps each binding and the quality
    reference to its Packet addressed to communicate. The independent verifier
    pins [page, manifest, view hashes, binding->hashes] using canonical JSON.
    It checks producer roles, permissions, source text and notices for display,
    complete evidence and signatures, and list/score approval and calendar.
    manifest supplies notices by ref, list_approval_ref, score_approval_ref,
    effective_session and reviewed_events by instrument and event revision.
    Each reviewed event pins list_version, membership, direction and article_refs.
    Trend evidence needs original audited skill2_envelopes by article_id@revision.
    """
    def pair(packet):
        return [digest(packet.envelope), digest(packet.raw)]

    result = unavailable(page)
    pins = {ref: pair(packet) for ref, packet in packets.items()}
    check(verified_digest == digest(canonical([page, manifest, pair(view), pins])), "VIEW_BINDING")
    now, seen = instant(as_of), set()
    env, v, cutoff = _packet(view, consumer=page, allowed={"communicate.view"},
                             latest=now, now=now, seen=seen)
    published = instant(v["published_at"])
    check(v["page"] == page and env["producer"] == "communicate" and env["review_ref"]
          and env["quality_ref"] == v["quality_ref"] and cutoff <= published <= now
          and env["status"] in _MODES[v["mode"]], "VIEW_SCOPE")
    result.update(_pick(v, "mode published_at list_version"))
    if v["mode"] in ("stale", "unavailable"):
        return result
    check(v["weight_preview_ref"] is None and set(packets) == set(v["bindings"]) | {v["quality_ref"]}
          and set(v["bindings"]) <= set(env["input_snapshot_refs"]), "VIEW_SET")
    notices = manifest["notices"]
    check(set(v["notice_refs"]) == set(notices)
          and all(isinstance(s, str) and s.strip() for s in notices.values()), "VIEW_NOTICE")
    result["notices"] = [notices[k] for k in v["notice_refs"]]
    expiries = [env["valid_until"]]
    groups = {k: {} for k in ("articles", "trends", "companies", "scores", "observations")}
    for ref, packet in packets.items():
        quality = ref == v["quality_ref"]
        source, row, limit = _packet(packet, consumer="communicate",
                                     latest=min(published, instant(env["generated_at"])), now=now,
                                     seen=seen, allowed={"communicate.quality"} if quality
                                     else _ROUTES[page])
        check(source["payload_ref"] == ref and limit <= cutoff and
              source["status"] in (("READY", "DEGRADED") if v["mode"] == "degraded" else ("READY",)),
              "VIEW_SOURCE")
        expiries.append(source["valid_until"])
        if quality:
            result["notices"].extend(_quality(row))
            continue
        kind = _ROUTES[page][source["message_type"]]
        check(row.get("list_version", v["list_version"]) == v["list_version"], "VIEW_LIST")
        key = row.get("instrument_id")
        if kind == "articles":
            key = row["article_id"]
            ref = _article_key(row, source)
            row["_raw_hash"] = source["snapshot_hash"]
            seen_at = instant(row["first_seen_at"])
            check(seen_at <= instant(row["available_at"]) <= limit and
                  (row["published_at"] is None or instant(row["published_at"]) <= seen_at),
                  "VIEW_ARTICLE_CLOCK")
        elif kind == "trends":
            key = row["trend_id"]
            check(instant(row["analysis_as_of"]) <= limit
                  and set(row["article_refs"]) == set(source["input_snapshot_refs"]),
                  "VIEW_ANALYSIS_CLOCK")
        elif kind == "companies":
            key = key or ("benchmark", row["company_id"])
            research = instant(row["research_as_of"])
            day = research.astimezone(ET).date().isoformat()
            check(row["primary_category_id"] in row["category_ids"] and research <= limit
                  and all(instant(item["available_at"]) <= research and item["source_date"] <= day
                          for item in row["evidence"])
                  and all(instant(item["disclosed_at"]) <= research
                          for k in ("quarters", "institutional_holdings") for item in row[k])
                  and row["valuation"]["as_of"] <= day
                  and (row["analyst_snapshot"] is None or row["analyst_snapshot"]["as_of"] <= day),
                  "VIEW_COMPANY")
        elif kind == "observations":
            check(source["review_ref"] and instant(row["as_of"]) == limit, "VIEW_REVIEW")
        check(key not in groups[kind], "DUPLICATE_VIEW_KEY")
        groups[kind][key] = dict(row, ref=ref)
    _join(groups, manifest, v["published_at"])
    result["valid_until"] = min((v for v in expiries if v), key=instant, default=None)
    for kind, rows in groups.items():
        result[kind] = [dict(_visible(page, kind, row), ref=row["ref"]) for row in rows.values()]
    return result
