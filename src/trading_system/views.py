"""Offline communicate adapter. Only the projection may cross into the browser.

The independent reviewer authenticates the complete latest snapshot, access
rights, status of each approval, and permission to show the selected text.
No input path, URL, signature or reference is opened here.
"""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from fractions import Fraction
from urllib.parse import urlsplit

from .core import ET, canonical, check, decode, digest, instant, validate
from .intake import check_original, complete_article, invalidation_sources, usable_claims
from .sessions import validate_session
from .fiscal import check_batch, check_company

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


def _company_details(row):
    """Display one company's evidence aliases without exposing local references."""
    item = deepcopy(_pick(row, _IDENTITY + " " + _RESEARCH))
    names = {}
    for e in item["evidence"]:
        e["source_ref"] = names.setdefault(e["source_ref"], f"资料 {len(names)+1}")
    units = {}
    for end, name, label in row["_units"]:
        units.setdefault(end, {})[name] = label
    for q in item["quarters"]:
        q["source_ref"] = names[q["source_ref"]]
        q["unit_labels"] = units.get(q["period_end"], {})
    item["guidance_history_ref"] = names.get(item["guidance_history_ref"])
    if item["analyst_snapshot"] is not None:
        a = item["analyst_snapshot"]
        a["rating_distribution_ref"] = names.get(a["rating_distribution_ref"])
    for holding in item["institutional_holdings"]:
        holding["change_ref"] = names.get(holding["change_ref"])
    for trade in item["insider_transaction_refs"]:
        trade["source_ref"] = names.get(trade["source_ref"])
    for field in ("bull_case_refs", "bear_case_refs"):
        item[field] = [names.get(r) for r in item[field]]
    if item["transmission"] is not None:
        t = item["transmission"]
        item["transmission"] = dict(link=t["link"], mechanism=t["mechanism"],
                                    evidence_refs=[names.get(r) for r in t["evidence_refs"]])
    return item


def _visible(page, kind, row):
    if kind == "articles":
        item = _pick(row, _ARTICLE)
        item["source_url"] = _link(row["source_url"])
        usable = _evidence(row)
        item["incomplete"] = (row.get("_complete") is not True or
                              (item["admission"] == "evidence" and not usable))
        if not usable:
            # Only the display copy is downgraded. Keep the registered bytes intact.
            if item["admission"] == "evidence":
                item["admission"] = "pending"
            item["claim_type"] = "unverified"
        if page == "page_1":
            item.update(_pick(row, "summary facts attributed_opinions") if usable else
                        dict(summary=None, facts=[], attributed_opinions=[]))
        return item
    if kind == "companies":
        return _company_details(row) if page == "page_1" else _pick(row, _IDENTITY)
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


def _daily_aliases(items):
    """Per-view, per-kind labels. A reference never proves receipt of a request."""
    aliases = {}

    def label(kind, value):
        if value is None:
            return None
        if not value.strip():
            return "待核"
        table = aliases.setdefault(kind, {})
        return table.setdefault(value, f"{kind} {len(table)+1}（引用待核）")

    for item in items:
        item["upcoming_refs"] = [label("事项", ref) for ref in item["upcoming_refs"]]
        for record in item["invalidation_checks"]:
            record["condition_ref"] = label("条件", record["condition_ref"])
            record["alert_ref"] = label("编号", record["alert_ref"])
            record["reassessment_request_ref"] = label("申请", record["reassessment_request_ref"])


def _visible_groups(page, groups):
    # Only an article key is needed to join a trend or daily news row.
    # The other envelope references have served their purpose in _join.
    result = {}
    for kind, rows in groups.items():
        items = []
        for row in rows.values():
            item = _visible(page, kind, row)
            if kind == "articles":
                item["ref"] = row["ref"]
            items.append(item)
        if kind == "observations":
            _daily_aliases(items)
        result[kind] = items
    return result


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


def _evidence(article):
    return (article.get("_complete") is True and article.get("admission") == "evidence"
            and article["evidence_level"] == "body" and article["time_precision"] == "exact"
            and article["published_at"] is not None and article["duplicate_of"] is None
            and "pending_relation" not in article and usable_claims(article))


def _article(rows, ref, cutoff, evidence):
    check(ref in rows and instant(rows[ref]["available_at"]) <= cutoff, "VIEW_ARTICLE_CLOCK")
    article = rows[ref]
    check(not evidence or _evidence(article), "VIEW_LEAD")
    return article


def _article_key(row, source):
    check(type(row["revision"]) is int, "VIEW_ARTICLE_REF")
    key = "{}@{}".format(row["article_id"], row["revision"])
    check(not any(c in key for c in "/\\\0") and source["versions"]["data"] == key
          and source["payload_ref"] == "records/" + key + ".json", "VIEW_ARTICLE_REF")
    return key


def _display_article(row, source, limit):
    """The forwarding envelope has its own checked ID and clocks in _packet."""
    ref = _article_key(row, source)
    check(all(row[key].strip() for key in ("article_id", "publisher", "channel", "title",
                                           "source_record_ref")), "VIEW_ARTICLE_ID")
    check(usable_claims(row), "VIEW_BLANK_CLAIM")
    check(source["missing_fields"] == row["missing_fields"], "VIEW_MISSING_MISMATCH")
    complete = complete_article(source, row)
    check(complete or (source["status"] == "DEGRADED" and source["quality_ref"]
                       and source["reason_codes"] and all(code.strip() for code in source["reason_codes"])),
          "VIEW_ARTICLE_STATUS")
    seen, ready = instant(row["first_seen_at"]), instant(row["available_at"])
    check(seen <= ready <= min(limit, instant(source["ingested_at"]))
          and (row["published_at"] is None or instant(row["published_at"]) <= seen),
          "VIEW_ARTICLE_CLOCK")
    return dict(row, ref=ref, _raw_hash=source["snapshot_hash"], _complete=complete)


class _ArticleVersions:
    """Index independently pinned, complete histories once per information cutoff."""

    def __init__(self, manifest, displayed):
        self._displayed = displayed
        self._raw = manifest.get("article_history")
        self._by_time = None
        self._checked = {}
        self._known = set()

    def at(self, cutoff):
        if self._by_time is None:
            check(type(self._raw) is dict, "VIEW_ARTICLE_HISTORY")
            self._by_time = {instant(stamp): rows for stamp, rows in self._raw.items()}
            check(len(self._by_time) == len(self._raw), "VIEW_ARTICLE_HISTORY")
            self._pending = deque(sorted(self._by_time))
        check(cutoff in self._by_time, "VIEW_ARTICLE_HISTORY")
        # Check only the prefix through this cutoff. A later revision cannot
        # invalidate an earlier observation, even for unordered trend inputs.
        while self._pending and self._pending[0] <= cutoff:
            at = self._pending[0]
            refs = self._by_time[at]
            check(type(refs) is list, "VIEW_ARTICLE_HISTORY")
            latest, history = {}, set()
            for ref in refs:
                check(type(ref) is str and ref not in history, "VIEW_ARTICLE_HISTORY")
                name, _, suffix = ref.rpartition("@")
                check(name.strip() and not any(c in name for c in "/\\\0") and suffix.isascii()
                      and suffix.isdecimal() and not suffix.startswith("0"), "VIEW_ARTICLE_HISTORY")
                history.add(ref)
                latest[name] = max(latest.get(name, 0), int(suffix))
            check(self._known <= history, "VIEW_HISTORY_REGRESSION")
            check(all(ref in history or instant(row["available_at"]) > at
                      for ref, row in self._displayed.items()), "VIEW_ARTICLE_HISTORY")
            # Known future IDs must not be recategorized as external records.
            self._known = history
            self._checked[at] = (frozenset(history.union(self._displayed)), frozenset(
                f"{name}@{number}" for name, number in latest.items()))
            self._pending.popleft()
        return self._checked[cutoff]

    def require(self, ref, cutoff):
        check(ref in self.at(cutoff)[1], "VIEW_SUPERSEDED")


def _trend_evidence(trend, article, original, *, versions, seen, originals):
    """Check the original Skill2 receipt, not the subsequent display packet."""
    at = trend["analysis_as_of"]
    check(_evidence(article) and complete_article(original, article), "VIEW_LEAD")
    check(not original["run_id"].startswith("Q02-") and not original["depends_on"]
          and not original["input_snapshot_refs"] and original["quality_ref"] is None,
          "SKILL2_BINDING")
    check_original(original, article, expected_ref="records/" + article["ref"] + ".json",
                   route="skill2", cutoff=at, frozen_at=at, snapshot_hash=article["_raw_hash"])
    mid = original["message_id"]
    binding = (article["ref"], article["_raw_hash"], digest(canonical(original)))
    check(mid not in seen and originals.setdefault(mid, binding) == binding, "VIEW_ORIGINAL_ID")
    cutoff = instant(at)
    versions.require(article["ref"], cutoff)
    published = instant(article["published_at"]).astimezone(ET).date().isoformat()
    check(trend["window_start"] <= published <= trend["window_end"]
          <= cutoff.astimezone(ET).date().isoformat(), "VIEW_TREND_WINDOW")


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


def _invalidations(articles, observations, manifest, versions):
    """Resolve a mixed evidence list by type, without exposing private refs."""
    for key, obs in observations.items():
        checks = obs["invalidation_checks"]
        if not any(c["evidence_refs"] for c in checks):
            continue
        cutoff = instant(obs["as_of"])
        history, latest = versions.at(cutoff)
        other = manifest.get("other_evidence", {})
        check(type(other) is dict and type(other.get(key, {})) is dict, "VIEW_EXTERNAL_EVIDENCE")
        news = invalidation_sources(checks, all_articles=history,
                                    snapshots={r["snapshot_ref"] for r in obs["observations"]},
                                    external=other.get(key, {}),
                                    as_of=obs["as_of"])
        check(news <= latest, "VIEW_SUPERSEDED")
        for ref in news:
            _article(articles, ref, cutoff, True)


def _join(groups, manifest, published, seen):
    articles = {r["ref"]: r for r in groups["articles"].values()}
    versions, originals = _ArticleVersions(manifest, articles), {}
    companies, scores = groups["companies"], groups["scores"]
    if companies:
        check(manifest["list_approval_ref"].strip(), "VIEW_LIST_APPROVAL")
    if scores:
        check(manifest["score_approval_ref"].strip(), "VIEW_SCORE_APPROVAL")
        _scores(scores, companies, manifest["effective_session"], published)
    for trend in groups["trends"].values():
        for ref in trend["article_refs"]:
            article = _article(articles, ref, instant(trend["analysis_as_of"]), False)
            original = manifest["skill2_envelopes"][ref]
            validate("communicate.envelope", original)
            _trend_evidence(trend, article, original, versions=versions, seen=seen,
                            originals=originals)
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
            versions.require(ref, cutoff)
            needs_body = (ref in required or item["direction"] is not None
                          or item["event_revision_ref"] is not None)
            article = _article(articles, ref, cutoff, needs_body)
            check(article["credibility"] == item["credibility"], "VIEW_CREDIBILITY")
            if item["direction"] is not None:
                _event_binding(manifest["reviewed_events"], obs, item)
    _invalidations(articles, groups["observations"], manifest, versions)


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
    For each cited analysis/observation cutoff the verifier pins article_history,
    keyed by offset timestamp, listing all revisions known then, including those
    outside the page. other_evidence maps instruments to the external non-news,
    non-snapshot references and their first availability. company_reviews binds
    each fiscal proof to the original company payload_ref. These pins and the
    full fiscal manifest stay on the verifier side of the display boundary.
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
    reviews = manifest.get("company_reviews", {})
    check(type(reviews) is dict, "VIEW_FISCAL_REVIEWS")
    inspected = {}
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
            row = _display_article(row, source, limit)
            ref = row["ref"]
        elif kind == "trends":
            key = row["trend_id"]
            check(instant(row["analysis_as_of"]) <= limit
                  and set(row["article_refs"]) == set(source["input_snapshot_refs"]),
                  "VIEW_ANALYSIS_CLOCK")
        elif kind == "companies":
            key = key or ("benchmark", row["company_id"])
            check(row["primary_category_id"] in row["category_ids"], "VIEW_COMPANY")
            checked = check_company(row, limit, proof=reviews.get(ref))
            row = dict(row, _units=checked.units)
            inspected[ref] = checked
        elif kind == "observations":
            check(source["review_ref"] and instant(row["as_of"]) == limit, "VIEW_REVIEW")
        check(key not in groups[kind], "DUPLICATE_VIEW_KEY")
        groups[kind][key] = dict(row, ref=ref)
    check(reviews.keys() <= inspected.keys(), "VIEW_UNUSED_FISCAL_REVIEW")
    check_batch(inspected.values())
    _join(groups, manifest, v["published_at"], seen)
    result["valid_until"] = min((v for v in expiries if v), key=instant, default=None)
    result.update(_visible_groups(page, groups))
    return result
