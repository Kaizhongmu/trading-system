"""Skill 2 grouping of buyer statements from verified public-news adapters only."""
from collections import defaultdict

from ..core import check, instant
from .research_evidence import packet_reference, ref, text
from .research_sources import _https

_STAGES = {"order": "已承诺采购", "expansion": "已扩容", "deployed": "已上线", "cancel": "已取消"}
_REQUIRED = ("event_id", "buyer", "topic", "publisher", "title", "fact", "url")


def _key(value):
    return " ".join(value.casefold().split())


def _evidence(row):
    check(all(text(row.get(k)) for k in _REQUIRED), "MISSING_FIELD")
    _https(row["url"])
    check(packet_reference(row.get("receipt")), "SOURCE_RECEIPT")
    check(_key(row["fact"]) != _key(row["title"]), "HEADLINE_ONLY")
    supplier = row.get("supplier")
    check(supplier is None or text(supplier), "SUPPLIER")
    check(row.get("stage") in _STAGES, "STAGE")
    data = {k: row[k] for k in (*_REQUIRED, "published_at", "observed_at", "receipt", "voice")}
    for k in ("updated_at", "content_id"):
        if k in row:
            data[k] = row[k]
    data.update(origin="buyer_news", stage_code=row["stage"], stage=_STAGES[row["stage"]],
                source_date=row["published_at"][:10], supplier=supplier)
    return dict(data, ref=ref(data))


def _first(item):
    return instant(item["observed_at"]), item["ref"]


def _progress(rows):
    # Collapse reposts before comparing stages so a late reprint of an
    # order cannot erase an already observed delivery.
    stages = {}
    for item in sorted(rows, key=_first):
        stages.setdefault(item["stage_code"], item)
    return max(stages.values(), key=lambda r: (instant(r.get("updated_at", r["published_at"])), _first(r)))


def group(events, *, since, at):
    """No network, score, company inference or roster change. Only as-of evidence."""
    left, right = instant(since), instant(at)
    check(left <= right, "NEWS_WINDOW")
    counts = dict(received=0, invalid=0, vendor=0, withdrawn=0, unconfirmed=0, duplicates=0,
                  conflicts=0, cancelled=0, projects=0, buyers=0, unknown_supplier=0)
    projects, origins = defaultdict(list), defaultdict(set)
    for row in events:
        try:
            seen = instant(row["observed_at"])
            if seen > right:
                continue
            published = instant(row["published_at"])
            if not left <= published <= right:
                continue
            check(published <= seen, "SOURCE_TIME")
            if "updated_at" in row:
                check(published <= instant(row["updated_at"]) <= seen, "NEWS_REVISION")
            origin = None
            if "content_id" in row:
                check(text(row["content_id"]), "NEWS_ORIGIN")
                origin = _key(row["content_id"])
            claim = None
            if row.get("voice") == "withdrawn":
                check(origin and packet_reference(row.get("receipt")), "NEWS_WITHDRAWAL")
                counts["withdrawn"] += 1
            elif row.get("voice") == "vendor":
                counts["vendor"] += 1
            elif row.get("voice") != "buyer" or row.get("stage") in ("intent", "pilot"):
                counts["unconfirmed"] += 1
            else:
                item = _evidence(row)
                project = _key(item["buyer"]), _key(item["event_id"])
                projects[project].append(item)
                claim = project, _key(item["topic"]), _key(item["supplier"]) if item["supplier"] else None
            # A revision may retain only metadata when a firm order becomes
            # an intention. It must still invalidate the prior positive claim.
            if origin:
                origins[origin].add(claim)
        except (KeyError, ValueError, TypeError):
            counts["invalid"] += 1
        counts["received"] += 1

    disputed = {claim[0] for versions in origins.values() if len(versions) > 1
                for claim in versions if claim is not None}
    positive, negative = defaultdict(list), defaultdict(list)
    buyers = set()
    for project, rows in sorted(projects.items()):
        counts["duplicates"] += len(rows) - 1
        cancelled = [r for r in rows if r["stage_code"] == "cancel"]
        if cancelled:
            item = min(cancelled, key=_first)
            negative[_key(item["topic"])].append(item)
            counts["cancelled"] += 1
            continue
        if (project in disputed or len({_key(r["topic"]) for r in rows}) > 1
                or len({_key(r["supplier"]) for r in rows if r["supplier"]}) > 1):
            counts["conflicts"] += 1
            continue
        item = _progress(rows)
        positive[_key(item["topic"])].append(item)
        buyers.add(project[0])
        counts["projects"] += 1
        counts["unknown_supplier"] += int(item["supplier"] is None)
    counts["buyers"] = len(buyers)

    directions = []
    for topic, evidence in sorted(positive.items()):
        n = len({_key(r["buyer"]) for r in evidence})
        scope = "跨买方观察" if n > 1 else "单项目观察" if len(evidence) == 1 else "单一买方观察"
        direction = dict(
            origin="buyer_news", sector="买方公开披露", segment=evidence[0]["topic"],
            demand=f"{scope}，{n} 个买方、{len(evidence)} 个独立项目。仅为研究线索，未确认收入、评分或正式准入。",
            short_term="本期已披露的进展为" + "、".join(sorted({r["stage"] for r in evidence})) + "。",
            quarter="未来一季度观察是否有新增买方、追加订单或交付，持续性未知。",
            confidence=f"有限，{scope}，不能据此推断全行业增长。",
            evidence=evidence, counterevidence=negative[topic],
            invalidation="项目取消或缩减时撤回对应线索，未见后续交付或新订单则不推断需求延续。",
        )
        directions.append(dict(direction, ref=ref(direction)))

    gaps = [f"{label} {counts[key]} 项。" for key, label in (
        ("invalid", "正文事实、来源、日期或回执缺失或无效"),
        ("vendor", "供应商自述，未计为买方证据"),
        ("withdrawn", "发布方撤回，排除该原件的早期结论"),
        ("unconfirmed", "主体未确认、意向或试点，未计入"),
        ("conflicts", "原件版本、需求对象或供应商冲突，已隔离"),
        ("cancelled", "买方已取消，按反证排除项目"),
        ("unknown_supplier", "供应商未知，不匹配证券"),
    ) if counts[key]]
    if not directions:
        gaps.append("本期未取得合格的买方承诺采购、实际扩容或上线证据。")
    return directions, counts, gaps
