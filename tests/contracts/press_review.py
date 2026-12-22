"""R36、R37、R41 的只读复验。入口先锁定各批原件和交接。"""

from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from typing import NamedTuple
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from business_review import GAP_CODES, fields
from cash_review import local, reject, time, wrong_offset
from disclosure_research import ARTICLE, FAULT, ROUTES, envelope
from eligibility_review import stamps
from filing_review import gap_ready, stamp
from selection_research import digest, load_batch, require_refs
from upstream_research import ET, check, controlled, rules


def project(row, keys):
    return {k: row[k] for k in keys.split()}


class Sources(NamedTuple):
    byline: str
    publication: tuple
    facts: tuple
    index: str
    messages: tuple
    parent: str
    press: str
    search: str


def sources(roots):
    """在入口逐件核验后单独读原件，不从待测副本或其自报摘要取得基准。"""
    root = roots[40]
    index = local(root, "登记索引.json")
    pairs = {key: (local(root / "communicate", key + ".json"), local(root / "records", key + ".json"))
             for key in ("R41-F-01@1", "R41-Gap@1")}
    article = pairs["R41-F-01@1"][1]
    messages = tuple((key, stamp(msg), stamp(payload)) for key, (msg, payload) in pairs.items())
    return Sources(index["attempts"][1]["byline"], (article["published_text"], article["published_at"]),
                   tuple(article["facts"]), stamp(index), messages,
                   stamp(local(roots[34] / "communicate", "R35-Gap@1.json")),
                   stamp(local(roots[35] / "研究", "读报复核.json")),
                   stamp(local(roots[36] / "研究", "覆盖缺口.json")))


def check_sources(batch, fixed):
    index, pairs = batch["index"], batch["pairs"]
    article = pairs["R41-F-01@1"][1]
    check(index["attempts"][1]["byline"] == fixed.byline, "署名与核准记录不符")
    check((article["published_text"], article["published_at"]) == fixed.publication, "刊发字面或归一化时刻被改写")
    check(tuple(article["facts"]) == fixed.facts, "局部事实与登记原件不符")
    check(stamp(batch["parent"]) == fixed.parent and stamp(index) == fixed.index, "父阻断或访问索引被替换")
    for key, message, payload in fixed.messages:
        check(stamp(pairs[key][0]) == message and stamp(pairs[key][1]) == payload, "登记或阻断与原件不符")
    check(stamp(batch["press"]) == fixed.press and stamp(batch["search"]) == fixed.search,
          "前批归属或覆盖记录被改写")


def check_article(row, original, excluded, cutoff):
    """只核转述对应的字段、发言人和权限，措辞与立场仍须人工核对。"""
    common = "message_ref envelope_ref envelope_sha256 record_ref record_sha256 origin has_source_url time scope "
    fields(row, common + ("exclusion" if excluded else "match matched_ciks match_basis fact attributed_views "
                          "review_limit D32_applicable D34_applicable"))
    msg, record, envelope_digest = original[row["message_ref"]]
    ref = msg["versions"]["data"]
    check(row["envelope_ref"] == f"communicate/{ref}.json" and row["envelope_sha256"] == envelope_digest
          and row["record_ref"] == msg["payload_ref"] and row["record_sha256"] == msg["snapshot_hash"]
          and row["origin"] == project(record, "source_record_ref channel publisher credibility")
          and row["has_source_url"] is bool(record["source_url"]), "登记身份或原件摘要不符")
    check(row["scope"] == {**project(record, "evidence_level admission coverage missing_fields"),
                           **project(msg, "consumer status reason_codes")}
          and row["time"] == dict(project(record, "published_text published_at time_precision first_seen_at available_at"),
                                  message_available_at=msg["available_at"], message_effective_from=msg["effective_from"])
          and time(record["first_seen_at"]) <= time(record["available_at"]) <= time(msg["available_at"])
          <= time(msg["effective_from"]) <= cutoff, "证据范围或原始可知时间不符")
    if excluded:
        check(record["admission"] == "pending" and record["published_at"] is None
              and msg["consumer"] == "qa" and row["exclusion"].strip(), "待核记录须隔离")
        return
    check(record["admission"] == "evidence" and record["evidence_level"] == "body"
          and record["time_precision"] == "exact" and time(record["published_at"]) <= time(record["first_seen_at"])
          and msg["consumer"] == "skill2" and row["D32_applicable"] is row["D34_applicable"] is False
          and all(row[k].strip() for k in ("match", "match_basis", "review_limit")), "用途或正文有误")
    fact = row["fact"]
    fields(fact, "field attribution claim")
    check(fact["field"] == "/facts/0" and len(record["facts"]) == 1
          and fact["claim"].strip() and fact["attribution"].strip(), "事实定位缺失")
    views = record["attributed_opinions"]
    check(len(views) == len(row["attributed_views"]), "转述数量不符")
    for j, view in enumerate(row["attributed_views"]):
        fields(view, "field speaker role view")
        check(view["field"] == f"/attributed_opinions/{j}" and view["speaker"] == views[j]["speaker"]
              and view["role"].strip() and view["view"].strip(), "发言人或观点定位不符")


def check_issuers(press, catalog):
    names = catalog["issuers"]
    check(len(press["issuers"]) == len(names) == 20, "发行人范围不符")
    links = {}
    for item in press["articles"]:
        ciks = item["matched_ciks"]
        check(len(ciks) <= 1, "本次没有多主体的直接评价")
        if ciks:
            # 仅限这批经人工确认的三处名义归属，不能用作通用实体匹配。
            first = item["attributed_views"][0]["speaker"].split()[0]
            matches = [n["cik"] for n in names if n["issuer"].split()[0] == first]
            check(matches == ciks and ciks[0] not in links, "发言人与直接主体错配")
            links[ciks[0]] = [item["message_ref"]]
    check(len(links) == 3, "直接相关范围变动")
    absent = dict.fromkeys("named_rating named_target_price rating_distribution rating_as_of rating_denominator "
                           "mean_target_price target_as_of target_denominator".split())
    sides = dict(bullish=[], bearish=[])
    for i, (company, name) in enumerate(zip(press["issuers"], names)):
        fields(company, "issuer cik symbols identity_ref article_refs D32 D32_gap D34 D34_gap")
        check(project(company, "issuer cik symbols") == project(name, "issuer cik symbols")
              and company["identity_ref"] == f"研究证据.json#/issuers/{i}"
              and company["article_refs"] == links.get(name["cik"], []), "主体与原报道错配")
        check(company["D32"] == [dict(absent, symbol=s) for s in name["symbols"]]
              and company["D34"] == dict(media=sides, community=sides)
              and company["D32_gap"].strip() and company["D34_gap"].strip(), "未获评价，不得补值")


def check_press(press, original, trend, catalog):
    fields(press, "version commit business_use scope manifests window time_zone window_basis identity_indexed_at "
                  "identity_basis indexed_at counts interpretation articles excluded issuers")
    cutoff = time(trend["analysis_as_of"])
    check(press["version"] == "Q02-R36-01" and press["commit"].startswith("178e317")
          and press["window"] == project(trend, "window_start window_end analysis_as_of")
          and press["time_zone"] == ET.key and press["identity_indexed_at"] == catalog["indexed_at"]
          and all(trend["window_start"] <= time(row["time"]["published_at"]).date().isoformat()
                  <= trend["window_end"] for row in press["articles"])
          and cutoff <= time(catalog["indexed_at"]) <= time(press["indexed_at"]), "回看时钟或版本不符")
    articles = press["articles"]
    rows = articles + press["excluded"]
    check(Counter(r["message_ref"] for r in rows) == Counter(original.keys()), "原件重复或遗漏")
    for group in ("articles", "excluded"):
        for row in press[group]:
            check_article(row, original, group == "excluded", cutoff)
    check_issuers(press, catalog)
    counts = Counter(row["scope"]["status"] for row in rows)
    check(counts == dict(READY=6, PARTIAL=5, REVIEW_REQUIRED=3)
          and press["counts"] == dict(ready=6, partial=5, excluded=3, issuers=20,
                                      symbols=sum(len(n["symbols"]) for n in catalog["issuers"]),
                                      direct_issuers=3, attributed_views=sum(len(r["attributed_views"]) for r in articles)),
          "报道或评价统计不符")


def check_search(search, press):
    fields(search, "work_order scope business_use commit manifests zone first_date through queries first_group "
                   "coverage_probe_only not_queried failed_opens accepted indexed_at")
    symbols = [n["symbols"][0] for n in press["issuers"]]
    check(search["work_order"] == "Q02-R37-01" and search["commit"] == press["commit"]
          and search["scope"] == "LOCAL_QA_ONLY" and search["zone"] == ET.key and search["accepted"] == []
          and search["first_group"] == symbols[:4] and search["coverage_probe_only"] == symbols[4:7]
          and search["not_queried"] == symbols[7:] and search["first_date"] == press["window"]["window_start"],
          "实际检索范围有误")
    queries = search["queries"]
    first = date.fromisoformat(search["first_date"])
    last = time(search["through"]).date()
    dates = f"after:{first - timedelta(days=1)} before:{last + timedelta(days=1)}"
    check(len(queries) == 6 and sum(q["visible_items"] for q in queries) == 48
          and last.isoformat() == press["window"]["window_end"]
          and search["through"] == queries[-1]["finished_at"]
          and time(search["through"]) <= time(search["indexed_at"]), "检索时间或展示数有误")
    previous = time(press["indexed_at"])
    domains = set(queries[0]["domains"])
    for i, q in enumerate(queries):
        fields(q, "query_for q domains started_at finished_at visible_items hosts status")
        scope = set(q["domains"])
        check(previous <= time(q["started_at"]) <= time(q["finished_at"]) and q["q"].endswith(dates)
              and sum(q["hosts"].values()) == q["visible_items"]
              and all(type(v) is int and v > 0 for v in q["hosts"].values())
              and all(any(host == d or host.endswith("." + d) for d in scope) for host in q["hosts"]),
              "检索次序或来源不符")
        if i < 4:
            check(q["query_for"] == symbols[i] and symbols[i] in q["q"] and q["status"] == "displayed"
                  and len(scope) == 7 and scope == domains and q["hosts"], "首组探测不符")
        else:
            check(q["query_for"] == f"g{i-3}" and q["status"] == "not_displayed" and not q["hosts"]
                  and len(scope) == 5 and scope < domains and scope == set(queries[4]["domains"]),
                  "未展示的探测不可作证")
        previous = time(q["finished_at"])
    visits = search["failed_opens"]
    check(len(visits) == len({v["url"] for v in visits}) == 5, "访问缺口数量不符")
    for visit in visits:
        fields(visit, "symbol url host title_as_shown started_at returned_at result published_at body_read business_use")
        addr = urlsplit(visit["url"])
        check(visit["symbol"] in symbols[:4] and addr.scheme == "https"
              and addr.netloc == visit["host"] and addr.netloc in queries[symbols.index(visit["symbol"])]["hosts"]
              and visit["title_as_shown"].strip() and visit["result"] == "inaccessible"
              and visit["published_at"] is None and visit["body_read"] is visit["business_use"] is False
              and time(queries[3]["finished_at"]) <= time(visit["started_at"])
              <= time(visit["returned_at"]) <= time(queries[4]["started_at"]), "访问缺口错配或被用于推断")


def normalized(text):
    return "".join(c for c in text if c.isalnum()).casefold()


def attempts(index, search, article, msg, lower):
    missed, match = index["attempts"]
    fields(missed, "position publisher terms checked_at result opened ref")
    fields(match, "position publisher terms byline first_card detail verified_excerpt_at opened result ref sha256")
    for attempt, position in ((missed, 2), (match, 4)):
        prior = search["failed_opens"][position-1]
        words = normalized(attempt["terms"])
        check(attempt["position"] == position and words and words in normalized(prior["title_as_shown"])
              and attempt["publisher"].split() and all(word.casefold() in prior["host"].split(".")
                                                        for word in attempt["publisher"].split()),
              "定向标题、刊名或来源位置不符")
    check(missed["result"] == "visible_story_other_publisher_and_title" and missed["opened"] is False
          and missed["ref"] is None and match["opened"] is True and match["result"] == "partial_example_only"
          and match["byline"].strip() and match["publisher"] == article["publisher"]
          and match["ref"] == msg["message_id"] and match["sha256"] == msg["snapshot_hash"]
          and article["title"] == search["failed_opens"][3]["title_as_shown"]
          and date.fromisoformat(search["first_date"]) <= time(article["published_at"]).date()
          <= time(search["through"]).date(), "未匹配条目或登记错配")
    check(lower <= time(missed["checked_at"]) <= time(match["first_card"]) == time(article["first_seen_at"])
          <= time(match["detail"]) <= time(match["verified_excerpt_at"]) <= time(index["restored_today_at"])
          <= time(article["available_at"]) == time(msg["as_of"]), "卡片、局部正文、可知或恢复时钟倒置")


def registration(article, msg, index, history):
    check(article["source_record_ref"] == msg["message_id"].removesuffix("@1")
          and article["article_id"] + "@1" == msg["versions"]["data"] and article["revision"] == 1
          and article["duplicate_of"] is None and "pending_relation" not in article
          and article["evidence_level"] == "body" and article["channel"] == "apple_news"
          and article["admission"] == "pending" and article["coverage"] == "partial"
          and article["credibility"] == "media" and article["claim_type"] == "fact"
          and len(article["facts"]) == 1 and article["attributed_opinions"] == []
          and article["source_url"] is None and article["time_precision"] == "exact"
          and article["missing_fields"] == msg["missing_fields"] == ["source_url", "article_end_unverified"]
          and msg["reason_codes"] == ["RESEARCH_ONLY", "PARTIAL_COVERAGE"], "局部正文须待核，不得作观点")
    # 本件的刊发字段同时显示 24 小时和下午标记。按纽约时钟反向核字面及星期。
    published = time(article["published_at"])
    marker = format_datetime(published).rsplit(" ", 1)[0]
    check(published.hour > 12 and article["published_text"] == f"Published {marker} pm {published.tzname()}"
          and published <= time(article["first_seen_at"]), "刊发标记与时间不符")
    check(index["prior_apple_registrations"] == len(history) == 6
          and normalized(article["title"]) not in history, "前件查重不符")


def check_followup(index, pairs, parent, search, earliest, schema, history):
    fields(index, "version scope business_use commit manifests source_context parent_gap prior_apple_registrations "
                  "attempts restored_today_at ready indexed_at")
    check(index["version"] == "Q02-R41-01" and index["commit"].startswith("d5d712b")
          and index["scope"] == "LOCAL_QA_ONLY" and parent["run_id"] == "Q02-R35"
          and parent["message_id"] == index["parent_gap"] == "Q02-R35/R35-Gap@1"
          and parent["message_type"] == FAULT and parent["reason_codes"] == GAP_CODES
          and (parent["producer"], parent["consumer"], parent["status"]) == ROUTES[FAULT]
          and parent["approval_ref"] is None,
          "业务父件或版本不符")
    ref, gap = "R41-F-01@1", "R41-Gap@1"
    check(set(pairs) == {ref, gap}, "只接受唯一登记和阻断")
    run = "Q02-R41"
    for key, (m, data) in pairs.items():
        kind = FAULT if key == gap else ARTICLE
        versions = dict(code="Q02-d5d712b", data=key, prompt="D10-D48-" + run, model=None,
                        factor=None, parameter="D16-D48-RESEARCH-ONLY", rules=index["version"])
        check(m["schema_version"] == "0.1.0" and m["versions"] == versions
              and m["payload_ref"] == f"records/{key}.json"
              and stamps(m) == sorted(stamps(m)), "版本、载荷引用或纽约时刻有误")
        if kind == FAULT:
            envelope(key, m, data, schema, run, parent["run_id"], kind)
        else:
            # 既有披露检查器的文章分支限首发未知，本次已见刊发标记但正文不全。
            check(schema["envelope"].is_valid(m) and schema[kind].is_valid(data)
                  and m["run_id"] == run and m["parent_run_id"] == parent["run_id"]
                  and m["message_id"] == run + "/" + key and m["message_type"] == kind
                  and (m["producer"], m["consumer"], m["status"]) == ROUTES[kind]
                  and not m["is_shadow"] and not m["is_backfill"]
                  and m["calendar_version"] == "not-applicable-civil-date-ET"
                  and all(m[k] is None for k in ("approval_ref", "review_ref", "quality_ref", "valid_until")),
                  "只许将该件送核")
            require_refs(m, [])
            attempts(index, search, data, m, max(earliest, time(parent["effective_from"])))
            registration(data, m, index, history)
    item = pairs[ref][0]
    msg, fault = pairs[gap]
    require_refs(msg, [item["message_id"]])
    check(fault["incident_id"] + "@1" == gap and fault["scope"] == "batch"
          and fault["state"] == "gap" and fault["was_tripped"] is False
          and fault["affected_refs"] == [item["message_id"]]
          and all(fault[k] is None for k in ("recovery_ref", "mu_approval_ref", "notified_at",
                                            "last_valid_at", "latency_ms"))
          and fault["reason_codes"] == msg["reason_codes"] == GAP_CODES and msg["missing_fields"] == []
          and time(item["effective_from"]) <= time(fault["detected_at"]) == time(msg["as_of"])
          and msg["effective_from"] == index["ready"] and time(index["ready"]) <= time(index["indexed_at"]),
          "普通缺口、依赖或就绪有误")


def validate(batch, original, trend, catalog, pins, archive_at, schema, history, checked_at, fixed):
    press, search, index = (batch[key] for key in ("press", "search", "index"))
    for item, prefix, refs in ((press, "R", (1, 28)), (search, "R", (28, 36)), (index, "", (35, 36, 37, 38))):
        check(item["business_use"] is False and item["manifests"] == {prefix + str(n): pins[n] for n in refs},
              "清单或限定用途不符")
    check_press(press, original, trend, catalog)
    check_search(search, press)
    check(time(search["indexed_at"]) <= archive_at <= time(index["indexed_at"]) <= checked_at,
          "取用早于前件或编制晚于核查")
    check_followup(index, batch["pairs"], batch["parent"], search, archive_at, schema, history)
    # 各项语义检查在前，最后才核独立锁定的原件，避免仅凭版本差异通过反例。
    check_sources(batch, fixed)


def mutations(batch, *args):
    press, search = batch["press"], batch["search"]
    first = press["articles"][0]
    gap, ref = "R41-Gap@1", "R41-F-01@1"
    msg, article = batch["pairs"][ref]
    cases = [
        (("press", "window", "analysis_as_of"), press["indexed_at"]),
        (("press", "identity_indexed_at"), press["indexed_at"]),
        (("press", "articles", 0, "record_sha256"), first["envelope_sha256"]),
        (("press", "articles", 0, "scope", "consumer"), "qa"),
        (("press", "articles", 0, "fact", "field"), first["attributed_views"][0]["field"]),
        (("press", "articles", 0, "fact", "claim"), press["articles"][1]["fact"]["claim"]),
        (("press", "articles", 0, "attributed_views", 0, "speaker"), first["origin"]["publisher"]),
        (("press", "articles", 0, "D34_applicable"), True),
        (("press", "articles", 1, "D32_applicable"), True),
        (("press", "articles", 1, "matched_ciks"), []),
        (("press", "excluded", 0, "fact"), first["fact"]),
        (("press", "excluded", 0, "time", "published_at"), first["time"]["published_at"]),
        (("press", "issuers", 0, "D32", 0, "rating_as_of"), press["indexed_at"]),
        (("press", "issuers", 0, "D34", "media", "bullish"), [first["message_ref"]]),
        (("press", "issuers", 0, "article_refs"), [first["message_ref"]]),
        (("search", "accepted"), search["failed_opens"][:1]),
        (("search", "not_queried"), search["not_queried"][1:]),
        (("search", "queries", -1, "visible_items"), 1),
        (("search", "failed_opens", 0, "returned_at"), search["through"]),
        (("search", "failed_opens", 0, "body_read"), True),
        (("search", "failed_opens", 0, "published_at"), search["through"]),
        (("parent", "run_id"), msg["run_id"]),
        (("parent", "effective_from"), msg["as_of"]),
        (("parent", "approval_ref"), msg["message_id"]),
        (("parent", "consumer"), "qa"),
        (("parent", "snapshot_hash"), msg["snapshot_hash"]),
        (("index", "business_use"), True),
        (("index", "manifests", "35"), batch["index"]["manifests"]["38"]),
        (("index", "parent_gap"), msg["message_id"]),
        (("index", "attempts", 0, "opened"), True),
        (("index", "attempts", 1, "position"), 2),
        (("index", "attempts", 1, "terms"), batch["index"]["attempts"][0]["terms"]),
        (("index", "attempts", 1, "byline"), article["publisher"]),
        (("index", "attempts", 1, "first_card"), article["available_at"]),
        (("index", "attempts", 1, "verified_excerpt_at"), article["first_seen_at"]),
        (("index", "ready"), msg["as_of"]),
        (("pairs", ref, 0, "parent_run_id"), "Q02-R38"),
        (("pairs", ref, 0, "status"), "READY"),
        (("pairs", ref, 0, "consumer"), "skill2"),
        (("pairs", ref, 0, "payload_ref"), batch["pairs"][gap][0]["payload_ref"]),
        (("pairs", ref, 1, "facts"), [first["fact"]["claim"]]),
        (("pairs", ref, 1, "published_at"), article["first_seen_at"]),
        (("pairs", ref, 1, "published_at"), wrong_offset(article["published_at"])),
        (("pairs", ref, 1, "admission"), "evidence"),
        (("pairs", ref, 1, "evidence_level"), "headline"),
        (("pairs", ref, 1, "coverage"), "complete"),
        (("pairs", ref, 1, "claim_type"), "mixed"),
        (("pairs", gap, 0, "parent_run_id"), "Q02-R40"),
        (("pairs", gap, 0, "input_snapshot_refs"), []),
        (("pairs", gap, 0, "payload_ref"), msg["payload_ref"]),
        (("pairs", gap, 1, "affected_refs"), []),
        (("pairs", gap, 1, "was_tripped"), True),
        (("pairs", gap, 1, "detected_at"), article["first_seen_at"]),
    ]
    for path, value in cases:
        changed = deepcopy(batch)
        target = changed
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        reject(validate, changed, *args)
    reject(validate, dict(batch, pairs={ref: batch["pairs"][ref]}), *args)
    # 同时更改刊发字面与归一化时刻，仍可自洽，必须按原件拒收。
    moved = deepcopy(batch)
    earlier = time(article["published_at"]) - timedelta(days=1)
    label = format_datetime(earlier).rsplit(" ", 1)[0]
    moved["pairs"][ref][1].update(published_at=earlier.isoformat(),
                                  published_text=f"Published {label} pm {earlier.tzname()}")
    reject(validate, moved, *args)
    return len(cases) + 2


def review(roots, probes=False):
    check(len(roots) == 43 and all(not (root / folder).exists() for root in roots[35:40]
                                   for folder in ("communicate", "records")), "非消息批夹带业务文件")
    pins = {n: digest(controlled(roots[n-1], "SHA256SUMS")) for n in (1, 28, 35, 36, 37, 38)}
    fixed = sources(roots)
    checker = FormatChecker()
    schema = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schema["envelope"] = rules("communicate/envelope", checker)
    parent = gap_ready(35, load_batch(roots[33])["R34-Gap@1"][0], load_batch(roots[34]),
                       local(roots[34], "登记索引.json"), schema)
    first = load_batch(roots[0])
    original = {m["message_id"]: (m, a, digest(controlled(roots[0] / "communicate", ref + ".json")))
                for ref, (m, a) in first.items() if m["message_type"] == ARTICLE}
    history = [normalized(a["title"]) for root in roots[:35] if (root / "communicate").is_dir()
               for m, a in load_batch(root).values() if m["message_type"] == ARTICLE and a["channel"] == "apple_news"]
    batch = dict(press=local(roots[35] / "研究", "读报复核.json"),
                 search=local(roots[36] / "研究", "覆盖缺口.json"),
                 index=local(roots[40], "登记索引.json"), pairs=load_batch(roots[40]), parent=parent)
    args = (original, first["S2-01@1"][1], local(roots[27], "研究证据.json"), pins,
            time(local(roots[37], "核查索引.json")["indexed_at"]), schema, history, datetime.now(ET), fixed)
    validate(batch, *args)
    return mutations(batch, *args) if probes else 0
