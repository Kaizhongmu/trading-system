"""Resolve local research references. Drafts never carry approvals or market privileges."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date, timedelta

from ..core import check, instant
from ..news_routes import APPLE, WEB
from . import research_companies as companies
from .brief_material import published_time, sources
from .book import ticker
from .inputs import Feed
from .research_evidence import _claims, ref, text, register
from .research_market import indicators
from .source_rules import count_origins, subjects, publisher, expectation


def _article(lead, data, summary, material, at, author, editions, created):
    pub = material.get("published_at")
    check(
        pub
        and instant(pub)
        <= instant(lead["first_seen_at"])
        <= instant(material["body_seen_at"])
        <= instant(at),
        "BRIEF_PUBLICATION",
    )
    check(
        not lead.get("published_at") or instant(lead["published_at"]) == instant(pub), "BRIEF_PUBLICATION"
    )
    from .brief_schema import misplaced_host

    check(not misplaced_host(data["domains"]), "SUBJECT_MISMATCH")
    facts, opinions = data["facts"], data["opinions"]
    symbols = [ticker(k) for k in data["symbols"]]
    if lead["channel"] == APPLE:
        check(
            material["format"] == "apple"
            and data["credibility"] == "media"
            and set(symbols) <= set(material["entities"]),
            "APPLE_EVIDENCE",
        )
    url = material["source_url"]
    identity = "original-" + ref([lead["channel"], url])
    chain = editions.get(identity, [])
    if chain:
        latest = max(chain, key=lambda x: x["revision"])
        check(publisher(lead["publisher"]) == publisher(latest["publisher"]), "PUBLISHER_CHANGED")
        if material["body_sha256"] == latest["body_sha256"] and material.get(
            "edition", material["id"]
        ) == latest.get("source_edition", latest.get("material_ref")):
            check(instant(latest["published_at"]) == instant(pub), "BRIEF_PUBLICATION")
            return latest
        check(
            instant(latest["body_seen_at"]) < instant(material["body_seen_at"])
            and instant(latest["available_at"]) < instant(at),
            "STALE_ORIGIN",
        )
    observed = max(
        (
            lead["first_seen_at"],
            material["body_seen_at"],
            material.get("first_knowable_at", material["at"]),
        ),
        key=instant,
    )
    recorded = max((created, material["at"]), key=instant)
    check(instant(lead["first_seen_at"]) <= instant(material["body_seen_at"]), "BRIEF_FIRST_SEEN")
    row = dict(
        kind="article",
        channel=lead["channel"],
        article_id=identity,
        revision=len(chain) + 1,
        publisher=latest["publisher"] if chain else lead["publisher"],
        original_publisher=data.get("originator") or lead["publisher"],
        **({"source_event": data["source_event"]} if data.get("source_event") else {}),
        source_edition=material.get("edition", material["id"]),
        title=lead["title"],
        translated_title=data["translated_title"] or None,
        locator=url,
        source_url=url,
        topic=data["topic"] if lead["channel"] != APPLE else None,
        credibility=data["credibility"],
        time_precision="exact",
        published_at=pub,
        first_seen_at=lead["first_seen_at"],
        body_seen_at=material["body_seen_at"],
        first_knowable_at=observed,
        available_at=recorded,
        method="reviewed_original",
        coverage="complete",
        evidence_level="body",
        admission="pending",
        domains=data["domains"],
        symbols=symbols,
        summary=summary,
        facts=facts,
        attributed_opinions=opinions,
        claim_type="mixed" if facts and opinions else "fact" if facts else "opinion",
        by=author,
        lead_ref=ref(lead),
        body_sha256=material["body_sha256"],
        material_ref=material["id"],
        source_version=material["version_ref"],
    )
    if material.get("updated_at"):
        check(
            instant(pub) < instant(material["updated_at"]) <= instant(row["body_seen_at"]),
            "SOURCE_MODIFICATION",
        )
        row["updated_at"] = material["updated_at"]
    _claims(row)
    return row


def _subject(kind, proposal, mapping):
    data = deepcopy(proposal)

    def resolve(idx):
        check(idx in mapping, "REFERENCE_OUTSIDE_SUBJECT")
        return mapping[idx]

    articles = [resolve(i) for i in data.pop("sources")]
    check(len(set(articles)) == len(articles), "DUPLICATE_ORIGINAL")
    if kind == "company":
        data["status_ref"] = resolve(data.pop("status_source"))
        liquidity = data.pop("liquidity_source")
        if liquidity is not None:
            data["liquidity_ref"] = resolve(liquidity)
        basis = {}
        for item in data.pop("basis"):
            name = item.pop("dimension")
            check(name not in basis, "DUPLICATE_RATING")
            item["article_refs"] = [resolve(i) for i in item.pop("sources")]
            basis[name] = item
        data["basis"] = basis
        for field in ("claims", "invalidations", "quarters"):
            for item in data[field]:
                item["source_ref"] = resolve(item.pop("source"))
                if field == "quarters":
                    item["basis"] = "quarter"
                if field == "claims":
                    estimate = item.pop("estimate")
                    if estimate is not None:
                        item["estimate_ref"] = resolve(estimate)
                    ratings = item.pop("distribution")
                    item["distribution"] = {x["rating"]: x["count"] for x in ratings}
                    check(len(item["distribution"]) == len(ratings), "DUPLICATE_RATING")
    if kind == "event":
        data["surprise"] = "no_baseline"
    return dict(data, kind=kind, article_refs=articles)


def validate_subject(job, docs, settings, at):
    """Run the same arithmetic and format gates used by the nightly consumers."""
    kind = job["kind"]
    subjects(job, docs)
    if kind == "company":
        if job.get("symbol") is not None:
            check(
                job.get("symbol") in {settings["symbol"], *settings["peers"]}
                or (settings["category"] and job["category"] == settings["category"]),
                "COMPANY_SCOPE",
            )
        row = companies._company(
            dict(job, ref=ref(job), reviewed_at=at), docs, at, {settings["symbol"], *settings["peers"]}
        )
        check("fiscal_evidence_invalid" not in row["gaps"], "FISCAL_EVIDENCE")
        if job["status"] == "active":
            check(row["status"] == "active", "EXPIRED_LISTING")
    if kind == "trend":
        check(
            count_origins(docs.values()) >= 2,
            "TREND_CROSSCHECK",
        )
        check(
            all(job["category"] in r["domains"] for r in docs.values())
            and all(0 <= job[k] <= 1 for k in ("impact", "probability", "confidence"))
            and all(
                text(job[k])
                for k in ("category", "sector", "subsector", "logic", "demand_scale", "expected_window")
            )
            and all(job[k] and all(map(text, job[k])) for k in ("drivers", "falsifiers")),
            "TREND_INVALID",
        )
    if kind == "structure":
        from ..core import ET

        symbol = ticker(job["symbol"])
        check(
            any(symbol in r["symbols"] for r in docs.values())
            and text(job["text"])
            and -1 <= job["direction"] <= 1
            and 0 <= job["confidence"] <= 1
            and date.fromisoformat(job["day"]) <= instant(at).astimezone(ET).date(),
            "INVALID_STRUCTURE",
        )
    if kind == "indicator":
        check(indicators([job], docs, Counter()), "INDICATOR_INVALID")
    if kind == "indicator":
        check(all(job["category"] in r["domains"] for r in docs.values()), "SUBJECT_MISMATCH")
    if kind in ("event", "upcoming"):
        symbol = ticker(job["symbol"])
        check(
            any(symbol in r["symbols"] for r in docs.values()) or text(job.get("transmission")),
            "BRIEF_NO_EVENT_LINK",
        )
        if kind == "upcoming":
            from .research_events import schedules
            from ..core import ET

            today = instant(at).astimezone(ET).date().isoformat()
            errors = Counter()
            schedules(
                [dict(job, reviewed_at=at, ref=ref(job))],
                [dict(symbol=symbol, status="active", start=False)],
                today,
                errors,
            )
            check(not errors, "SCHEDULE_INVALID")
        else:
            check(all(text(job[k]) for k in ("document_id", "window_ref", "reason")), "EVENT_MISSING")


def _paper(draft, material, lead):
    from .learn import TEMPLATES

    proposal = draft["proposal"]
    name = proposal["factor"]
    check(
        name in TEMPLATES
        and all(text(proposal[k]) for k in ("work", "chapter_or_page", "applicability"))
        and 0 < proposal["year"] <= instant(material["at"]).year,
        "PAPER_INCOMPLETE",
    )
    check(not proposal["qualitative"] or TEMPLATES[name][6], "PAPER_LEVELS")
    check(lead["channel"] != APPLE and material["format"] in ("html", "pdf"), "PAPER_ORIGIN")
    return dict(
        factor=name,
        work=proposal["work"],
        year=proposal["year"],
        chapter_or_page=proposal["chapter_or_page"],
        applicability=proposal["applicability"],
        qualitative=proposal["qualitative"],
        first_known_at=material["at"],
        evidence_key=ref([material["body_sha256"], proposal["chapter_or_page"]]),
        document_ref=material["version_ref"],
        source_edition=material.get("edition", material["id"]),
        source_url=material["source_url"],
    )


def material_sources(book, at):
    """Use the same edition and original receipt for the review packet and its display."""
    lookup, head = {}, {}
    for _, material, _ in book.rows("research_material", at):
        if material["mode"] == book.mode:
            # A layout-only re-fetch keeps its independent raw receipt, without
            # changing the byte witness that the original reviewer inspected.
            prior = lookup.get(material["lead"])
            if (
                not prior
                or material.get("format") != "html"
                or material.get("edition", material["id"]) != prior.get("edition", prior["id"])
            ):
                lookup[material["lead"]] = material
            head[(material["channel"], material["source_url"])] = material
    return lookup, head


def pending_papers(book, at, lookup, head, assigned, limit):
    """Resolve unfiled Learning items without turning a note into a proposal."""
    from .brief_schema import PAPER
    from .research_sources import reference
    from .subscription import web_lead

    if book.mode not in ("local", "fixture") or limit == 0:
        return []
    notes = [
        (k, n)
        for k, n, _ in book.rows("research_notes", at, descending=True)
        if n.get("role") == "learning"
        and n.get("usable") is False
        and n.get("status") == "awaiting_source_check"
        and n.get("items")
    ]
    if not notes:
        return []
    usage = {k: u for k, u, _ in book.rows("usage", at) if u.get("role") == "learning"}
    ready = {}
    for seen, lead in Feed(book).envelopes("news", at):
        if lead.get("topic") == "learning" and lead.get("method") == "subscription_web":
            ready.setdefault(ref(lead), []).append(instant(seen))
    result = []
    used = set(assigned)
    for key, note in notes:
        u = usage.get(key)
        if (
            not u
            or u.get("mode") != "subscription"
            or u.get("status") != "leads"
            or u.get("production") is not False
            or u.get("finished_at") != note.get("at")
        ):
            continue
        start, end = u.get("requested_at"), note.get("at")
        try:
            if key != start[:10] + "/learning" or not instant(start) <= instant(end) <= instant(at):
                continue
        except (TypeError, ValueError):
            continue
        if not isinstance(note["items"], list):
            continue
        # Reproduce the exact envelope from the same call for legacy notes.
        # A URL, timestamp, or paper title alone cannot identify an input.
        for i, item in enumerate(note["items"]):
            if (
                not isinstance(item, dict)
                or not text(item.get("publisher"))
                or not text(item.get("title"))
            ):
                continue
            link = reference(item.get("url"))
            if not link:
                continue
            ident = ref(web_lead(item, "learning", start, end))
            if ident in used or ready.get(ident) != [instant(end)]:
                continue
            if "checks" in note:
                checks = note["checks"]
                if not isinstance(checks, list) or len(checks) != len(note["items"]):
                    continue
                check_item = checks[i]
                if not isinstance(check_item, dict) or any(
                    check_item.get(k) != v
                    for k, v in dict(
                        article_ref=ident,
                        role="learning",
                        title=item["title"],
                        at=end,
                        status="awaiting_source_check",
                    ).items()
                ):
                    continue
            used.add(ident)
            row = dict(
                lead=ident,
                first_seen=end,
                title=item["title"],
                publisher=item["publisher"],
                reference=link,
                status="awaiting_material",
                usable=False,
                missing=[k for k in PAPER["required"] if k != "source"],
            )
            m = lookup.get(ident)
            if (
                m
                and m["channel"] == WEB
                and m["source_url"] == link["url"]
                and m["format"] in ("html", "pdf")
                and instant(end) <= instant(m["body_seen_at"]) <= instant(m["at"]) <= instant(at)
            ):
                current = head[(m["channel"], m["source_url"])]
                if current.get("edition", current["id"]) == m.get("edition", m["id"]):
                    row.update(
                        status="awaiting_proposal",
                        received=m["at"],
                        edition=m["version_ref"],
                        document=m["body_sha256"],
                        format=m["format"],
                    )
                else:
                    row.update(status="source_changed")
            result.append(row)
            if len(result) == limit:
                return result
    return result


def assemble(book, draft, at):
    """Build a content-addressed proposal only from documents visible at this cutoff."""
    from .briefs import check_authority

    settings = check_authority(book, draft, at)
    kind = draft["kind"]
    lookup, head = material_sources(book, at)
    editions, filings = {}, []
    feed = Feed(book)
    for _, row in feed.envelopes("news", at):
        if kind == "event" and row.get("method") == "sec_submissions":
            filings.append(row)
        if row.get("method") == "reviewed_original" and row.get("kind") == "article":
            editions.setdefault(row["article_id"], []).append(row)
    evidence, inputs, mapping = {}, [], {}
    packet = dict(
        mode=book.mode,
        role=draft["role"],
        draft=ref(draft),
        stage="editorial",
        kind=kind,
        at=at,
        by=draft["by"],
        symbol=draft["symbol"],
        materials=inputs,
        articles=[],
        production=False,
        orders=False,
    )
    if "context" in draft:
        from .engine import Engine

        context = draft["context"]
        if context.get("assessment"):
            check(context["scope"] == Engine.research_scope(settings), "SELECTION_CHANGED")
        check(instant(context["cutoff"]) <= instant(draft["at"]) <= instant(at), "FUTURE_DRAFT")
        packet.update(context=context, method=draft["method"])
    originals = sources(book, (slot["lead"] for slot in draft["references"]), at)
    for slot in draft["references"]:
        idx, key = slot["index"], slot["lead"]
        original, _ = originals[key]
        if (
            kind == "event"
            and draft["proposal"]["type"] in ("earnings", "guidance")
            and original.get("method") == "sec_submissions"
            and original.get("form") in ("8-K", "8-K/A")
        ):
            raise ValueError("SEC_RELEASE_REQUIRED")
        proof = lookup.get(key)
        check(proof, "SOURCE_MATERIAL_REQUIRED")
        latest = head[(proof["channel"], proof["source_url"])]
        check(
            latest.get("edition", latest["id"]) == proof.get("edition", proof["id"]), "SOURCE_SUPERSEDED"
        )
        check(
            not proof.get("valid_until") or instant(at) < instant(proof["valid_until"]),
            "APPLE_MATERIAL_EXPIRED",
        )
        check(instant(proof["at"]) <= instant(at) and instant(draft["at"]) <= instant(at), "FUTURE_DRAFT")
        inputs.append(proof)
        if kind == "paper":
            return dict(packet, job=_paper(draft, proof, original))
        if slot.get("reported_date"):
            check(
                instant(published_time(slot["reported_date"])) == instant(proof.get("published_at")),
                "BRIEF_PUBLICATION",
            )
        row = _article(
            original, slot["reading"], slot["finding"], proof, at, draft["by"], editions, draft["at"]
        )
        digest = ref(row)
        check(digest not in evidence, "DUPLICATE_ORIGINAL")
        mapping[idx] = digest
        packet["articles"].append(row)
        evidence[digest] = dict(row, reviewed_at=at)
    job = _subject(kind, draft["proposal"], mapping)
    bound = draft.get("context", {}).get("originals", [])
    if kind in ("company", "event") or bound:
        _, active, _, jobs, _, _ = register(
            feed.records("news", at), at=at, start=instant(at) - timedelta(weeks=52)
        )
        check(all(key in active for key in bound), "RESEARCH_CONTEXT_SUPERSEDED")
        for key in evidence:
            if key in active:
                evidence[key] = active[key]
        if kind == "event":
            from .sec_events import attach as attach_disclosure

            attach_disclosure(book, at, job, filings, evidence, lookup, head)
            prior = expectation(job, active | evidence, indicators(jobs["indicator"], active, Counter()))
            if prior:
                packet["consensus_inputs"] = dict(
                    indicator=prior["ref"],
                    articles=prior["article_refs"],
                    reviewed_at=prior["reviewed_at"],
                )
        if job.get("start"):
            selected = {settings["symbol"], *settings["peers"]}
            check(
                job["symbol"]
                and job["symbol"] not in selected
                and job["related_to"] in selected
                and job["category"] == settings["category"]
                and not any(x["symbol"] == job["symbol"] and not x.get("start") for x in jobs["company"]),
                "RELATED_SCOPE",
            )
    if kind == "company":
        from .financials import attach

        packet["financials"] = attach(book, job, evidence, at)
    validate_subject(dict(job, available_at=at, by=draft["by"]), evidence, settings, at)
    packet["job"] = job
    return packet
