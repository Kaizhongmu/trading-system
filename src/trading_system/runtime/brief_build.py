"""Resolve local research references. Drafts never carry approvals or market privileges."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date, timedelta

from ..core import check, instant
from ..news_routes import APPLE
from . import research_companies as companies
from .brief_material import source
from .book import ticker
from .inputs import Feed
from .research_evidence import _claims, ref, text, register
from .research_market import indicators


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
        check(lead["publisher"] == latest["publisher"], "PUBLISHER_CHANGED")
        if material["body_sha256"] == latest["body_sha256"]:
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
        publisher=lead["publisher"],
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
            len({r["publisher"] for r in docs.values()}) >= 2
            and len({r["body_sha256"] for r in docs.values()}) >= 2,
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
        source_url=material["source_url"],
    )


def _expectation(job, evidence, indicators):
    """A consensus has to be both documented and reviewed strictly before the first publication."""
    item = job.pop("expectation", None)
    if not item:
        return
    first = min(instant(r["published_at"]) for r in evidence.values())
    matches = [
        x
        for x in indicators
        if x.get("purpose") == "consensus"
        and x["symbol"] == job["symbol"]
        and x["metric"] == item["expected_metric"]
        and x["observed_on"] == item["observed_on"]
        and x["unit"] == item["unit"]
        and instant(x["reviewed_at"]) < first
        and not set(job["article_refs"]).intersection(x["article_refs"])
    ]
    if not matches:
        job["expectation_gap"] = "NO_PRE_PUBLICATION_CONSENSUS"
        return
    latest = max(instant(x["reviewed_at"]) for x in matches)
    rows = [x for x in matches if instant(x["reviewed_at"]) == latest]
    if len({companies._amount(r["value"]) for r in rows}) != 1:
        job["expectation_gap"] = "CONFLICTING_CONSENSUS"
        return
    prior = rows[0]
    actual, expected = companies._amount(item["actual"]), companies._amount(prior["value"])
    check(actual is not None and expected is not None, "EXPECTATION_VALUE")
    job.update(
        surprise="above" if actual > expected else "below" if actual < expected else "inline",
        consensus_ref=prior["article_refs"][0],
        comparison=dict(
            item, expected=prior["value"], indicator_ref=prior["ref"], reviewed_at=prior["reviewed_at"]
        ),
    )


def assemble(book, draft, at):
    """Build a content-addressed proposal only from documents visible at this cutoff."""
    settings = book.latest("selection", at)
    check(settings and settings["symbol"] == draft["symbol"], "SELECTION_CHANGED")
    kind = draft["kind"]
    lookup = {}
    for _, material, _ in book.rows("research_material", at):
        if material["mode"] == book.mode:
            lookup[material["lead"]] = material
    editions = {}
    feed = Feed(book)
    for _, row in feed.envelopes("news", at):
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
    for slot in draft["references"]:
        idx, key = slot["index"], slot["lead"]
        original, _ = source(book, key, at)
        proof = lookup.get(key)
        check(proof, "SOURCE_MATERIAL_REQUIRED")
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
                instant(slot["reported_date"]) == instant(proof.get("published_at")), "BRIEF_PUBLICATION"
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
    if kind in ("company", "event"):
        _, active, _, jobs, _, _ = register(
            feed.records("news", at), at=at, start=instant(at) - timedelta(weeks=52)
        )
        for key in evidence:
            if key in active:
                evidence[key] = active[key]
        if kind == "event":
            _expectation(job, evidence, indicators(jobs["indicator"], active, Counter()))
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
