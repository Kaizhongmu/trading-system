"""Q02 离线核对。入口先锁定全部批次、交接及字节，另验两份索引与其原始依据。"""

import re
from collections import Counter
from copy import deepcopy
from datetime import datetime

from business_review import fields
from cash_review import local, reject, time
from eligibility_review import DIRECTORY, HALTS, RESULT, pages
from filing_identity import parse_url
from selection_research import digest
from upstream_research import ET, check, controlled, read

PROFILE = "研究证据.json"
CHECKS = "准入缺证.json"
LEADS = "标杆线索.json"
BASE = "d5d712b"


def pending(roots, identifier, ceiling):
    """本批引用的原件均为部分覆盖、精确首发未知的待核材料。"""
    run, key = identifier.split("/")
    check(re.fullmatch(r"Q02-R[1-9][0-9]*", run) and re.fullmatch(r"R[0-9]+-[A-Z0-9-]+@[1-9][0-9]*", key),
          "登记标识异常")
    batch = int(run[5:])
    check(batch in (3, 4, 5) or 22 <= batch <= 27, "登记来源超范围")
    root = roots[batch - 1]
    raw = controlled(root / "records", key + ".json")
    article = read(raw)
    msg = local(root / "communicate", key + ".json")
    check(msg["run_id"] == run and msg["message_id"] == identifier
          and msg["payload_ref"] == f"records/{key}.json" and msg["snapshot_hash"] == digest(raw)
          and f"{article['article_id']}@{article['revision']}" == key == msg["versions"]["data"]
          and msg["producer"] == "skill1" and msg["consumer"] == "qa"
          and msg["message_type"] == "news.article" and msg["status"] == "REVIEW_REQUIRED"
          and msg["approval_ref"] is None and article["admission"] == "pending"
          and article["published_at"] is None and article["time_precision"] == "unknown"
          and article["coverage"] == "partial", "原件、登记版本或待核状态不符")
    check(article["available_at"] == msg["as_of"] and msg["available_at"] == msg["effective_from"]
          and time(article["first_seen_at"]) <= time(msg["as_of"]) <= time(msg["effective_from"])
          <= time(ceiling), "材料就绪越界")
    return dict(publisher=article["publisher"], source_url=article["source_url"],
                date_text=article["published_text"], hash=digest(raw), publication=None,
                precision=article["time_precision"], first_seen=article["first_seen_at"],
                registered=article["available_at"], effective=msg["effective_from"],
                duplicate=article["duplicate_of"], status=msg["status"], admission=article["admission"])


def bound(roots, n, item, commit, permission):
    check(item["batch"] == f"Q02-R{n}" and item["scope"] == "LOCAL_QA_ONLY"
          and item[permission] is False and re.fullmatch(BASE + r"[0-9a-f]{33}", item[commit])
          and time(item["compiled_at"]) <= datetime.now(ET), "隔离用途、基线或时序错误")
    check(all(p.name not in ("records", "communicate") for p in roots[n-1].iterdir()),
          "离线核对不产生消息")


def status_inputs(roots):
    exchange, profile = roots[21], roots[27]
    report = local(exchange / "记录核查", "逐证券核对.json")
    directory = local(exchange / "研究", "目录证据.json")
    halts = local(exchange / "研究", "停复牌页面.json")
    index = local(exchange, "登记索引.json")
    catalog = local(profile, PROFILE)
    check(report["business_use"] is catalog["business_use"] is False
          and directory["single_snapshot"] is False
          and time(halts["measured_at"]) <= time(report["measured_at"]) <= time(catalog["indexed_at"]),
          "核对依据、分页或编制时序错误")
    refs = {entry["id"]: "Q02-R22/" + key for key, entry in index.items()}
    documents = {str(i): digest(controlled(roots[i-1], "SHA256SUMS")) for i in (22, 28)}
    check(catalog["manifests"]["22"] == documents["22"], "汇编前件不符")
    base = f"../{exchange.name}/"
    guide = dict(file=base + "研究/目录核查.md", clock_zone=None, snapshot=False,
                 definitions=refs[directory["sources"][-1]["id"]],
                 directories=[refs[p["id"]] for p in directory["sources"][:-1]])
    hits = pages(halts, {x["symbol"] for x in report["rows"]})
    observations = [dict(reference=refs[p["page_ref"]], location=f"{base}{HALTS}#/pages/{i}",
                         **{k: p[k] for k in ("page_ref", "symbol_column", "observed_at",
                                              "displayed_update", "visible_rows")})
                    for i, p in enumerate(halts["pages"])]
    expected = dict(manifests=documents, directory_guide=guide, observations=observations,
                    r22_measured_at=report["measured_at"], r28_indexed_at=catalog["indexed_at"])
    return expected, (catalog, directory["securities"], report["rows"], hits, base, f"../{profile.name}/")


def status_sources(roots, data, catalog, cutoff):
    result = {}
    for ref in data["sources"]:
        item = pending(roots, ref, cutoff)
        run, key = ref.split("/")
        path = f"../{roots[int(run[5:])-1].name}/records/{key}.json"
        check(catalog["sources"][ref] == dict(item, document=path), "汇编引用不符")
        result[ref] = item
    check(len(result) == 34, "来源覆盖不符")
    return result


def status(data, context, sources, text, roots):
    bound(roots, 42, data, "commit", "business_use")
    expected, (catalog, securities, checks, hits, base, profile) = context
    fields(data, "batch commit scope business_use compiled_at manifests r22_measured_at "
                 "r28_indexed_at target_session coverage limits directory_guide observations "
                 "page_limits rows sources")
    check(all(data[k] == v for k, v in expected.items()) and data["sources"] == sources
          and time(data["r28_indexed_at"]) <= time(data["compiled_at"])
          and all(data[k] in text for k in ("r22_measured_at", "r28_indexed_at", "compiled_at"))
          and data["target_session"] is None and data["business_use"] is False
          and data["page_limits"] and all(data["limits"]) and len(data["limits"]) == 5,
          "资料、目标时段或覆盖边界不符")
    guide = data["directory_guide"]
    used = {guide["definitions"], *guide["directories"]}
    for observation in data["observations"]:
        ref = observation["reference"]
        check(sources[ref]["first_seen"] == observation["observed_at"], "观察时刻不符")
        used.add(ref)
    links = re.findall(r"\]\(([^)]+)\)", text)
    required = {CHECKS, profile + PROFILE, profile + "SHA256SUMS", base + "SHA256SUMS",
                base + RESULT, base + HALTS, base + DIRECTORY, guide["file"],
                base + "登记索引.json", base + "证券身份与交易状态.md"}
    by_symbol = {x["symbol"]: i for i, x in enumerate(securities)}
    rows = data["rows"]
    check(len(rows) == len(by_symbol) == len(checks) == len(securities) == 21
          and len({r["symbol"] for r in rows}) == len(rows), "缺失或重复的股类")
    pos = 0
    for i, company in enumerate(catalog["issuers"]):
        for j, identity in enumerate(company["identity"]):
            row = rows[pos]
            pos += 1
            fields(row, "symbol cik issuer r28_issuer r28_identity issuer_reference issuer_date_text "
                        "r22_check r22_directory directory_ref row observed_at source_clock source_time_zone "
                        "market market_field market_code directory_name directory_cik share_class financial_status "
                        "raw_row identity r22_identity_note identity_description identity_note manual_evidence "
                        "status_hits trading_status eligibility effective_at gap identity_evidence_needed "
                        "trading_evidence_needed")
            symbol = company["symbols"][j]
            k = by_symbol[symbol]
            security = securities[k]
            ref = row["issuer_reference"]
            source = sources[ref]
            directory = "Q02-R22/" + row["directory_ref"]
            used.update([directory, ref, *row["manual_evidence"]])
            for manual in row["manual_evidence"]:
                if manual.startswith("Q02-R22/"):
                    required.add(base + "records/" + manual.split("/")[1] + ".json")
            note = "证券身份与交易状态.md" if row["manual_evidence"] else "研究/目录核查.md"
            check(identity == checks[k] and all(row[key] == v for key, v in identity.items())
                  and row["symbol"] == symbol and row["cik"] == company["cik"]
                  and row["r22_directory"] == f"{base}{DIRECTORY}#/securities/{k}"
                  and row["r22_check"] == f"{base}{RESULT}#/rows/{k}"
                  and row["r22_identity_note"] == base + note
                  and row["r28_identity"] == f"{profile}{PROFILE}#/issuers/{i}/identity/{j}",
                  "证券身份或跨批位置不符")
            check(all(row[key] == security[key] for key in ("market_code", "market_field", "financial_status",
                                                            "raw_row", "directory_cik", "share_class"))
                  and row["source_time_zone"] is security["time_zone"] is row["directory_cik"] is None
                  and row["observed_at"] == sources[directory]["first_seen"]
                  and sources[directory]["source_url"] == security["url"] and row["status_hits"] == hits
                  and row["eligibility"] is row["trading_status"] is row["effective_at"] is None,
                  "目录、页面观测或待证状态错误")
            check(row["r28_issuer"] == company["issuer"] and row["issuer"] in source["publisher"].split(" / ")
                  and (row["issuer"] != row["r28_issuer"]) == (row["identity"] == "renamed")
                  and row["issuer_date_text"] == source["date_text"]
                  and any(v["message_id"] == ref and v["available_at"] == source["effective"]
                          for v in company["evidence"])
                  and all(parse_url(sources[x]["source_url"]).cik == row["cik"].zfill(10)
                          for x in [ref, *row["manual_evidence"]]), "发行人、曾用名或证据归属不符")
            line = f"| {symbol} | {row['issuer']} · {row['cik']} | "
            if row["identity"] == "directory_only":
                line += (f"{row['row']} | {row['share_class']} | "
                         f"{ref.split('/')[1]} · {source['date_text']} |")
            else:
                line += f"O {row['row']} "
            check(text.count(line) == 1, "表中股类、申报或目录位置不符")
            check(all(row[k] for k in ("identity_note", "identity_description", "identity_evidence_needed", "gap"))
                  and all(row[k] in row["trading_evidence_needed"] for k in ("market", "issuer", "symbol", "cik")),
                  "缺证边界不完整")
    check(set(links) == required and len(links) == len(required), "准入核查链接错配")
    totals = dict(issuer_count=len({r["cik"] for r in rows}), security_count=pos,
                  missing_positive_status=pos, identity=dict(Counter(r["identity"] for r in rows)))
    check(data["coverage"] == totals and pos == len(rows) and used == set(sources), "汇总或引用不全")


def benchmark_inputs(roots):
    early, archive = roots[2], roots[14]
    draft = local(early / "候选", "公司核对.json")
    register = local(early, "登记索引.json")
    index = local(archive, "逐季索引.json")
    pins = {f"R{n}": digest(controlled(roots[n-1], "SHA256SUMS")) for n in (3, 15)}
    check(draft["usage"] == register["only"] == "QA_ONLY" and index["approved_business_use"] is False
          and index["batches"]["3"]["manifest_sha256"] == pins["R3"]
          and time(draft["as_of"]) <= time(index["indexed_at"]), "标杆前件错误")
    references = {v["ref"]: v for v in register["active"]}
    by_subject = {x["subject"]: set(x["refs"]) for x in draft["benchmark_leads"]}
    check(len(by_subject) == 3 and index["benchmark_leads"] == [
        dict(subject=x["subject"], evidence=["Q02-R3/" + ref for ref in x["refs"]])
        for x in draft["benchmark_leads"]], "历史线索归属或版本不符")
    originals = {}
    for subject, refs in by_subject.items():
        for ref in refs:
            identifier = "Q02-R3/" + ref
            article = pending(roots, identifier, draft["as_of"])
            record = references[ref]
            filing = parse_url(article["source_url"])
            check(ref not in originals and record["subject"] == subject and record["symbol"] is None
                  and record["use"] == "QA_ONLY" and record["publisher"] == article["publisher"]
                  and record["unit"] == "SEC/" + filing.accession.replace("-", "")
                  and record["observed_at"] == article["first_seen"]
                  and record["available_at"] == article["registered"], "标杆登记错配")
            check(index["references"][identifier] == dict(
                id=identifier, first_observation=article["first_seen"], as_of=article["registered"],
                available=article["effective"], published_as_registered=None, precision="unknown",
                clearance="OFFLINE_REVIEW_ONLY", payload_hash=article["hash"]), "历史回执错配")
            title = local(early / "records", ref + ".json")["title"]
            form = re.search(r"Form (\d+-[A-Z])\b", title)
            check(form or re.search(r"ex99-?1\.", filing.filename), "原件角色未明")
            originals[ref] = dict(
                subject=subject, publisher=article["publisher"], filing_group=record["unit"],
                document=form[1] if form else "8-K 附件 99.1", locator=record["locator"],
                source_url=article["source_url"], date_label=article["date_text"], published_at=None,
                record_sha256=article["hash"], first_seen_at=article["first_seen"],
                record_available_at=article["registered"], offline_review_available_at=article["effective"])
    check(len(originals) == 9 and len({s["filing_group"] for s in originals.values()}) == 6,
          "登记件与申报组须分列")
    return pins, draft["as_of"], index["indexed_at"], by_subject, originals, f"../{early.name}/records/"


def benchmarks(data, context, text, roots):
    bound(roots, 43, data, "base_commit", "approved_business_use")
    pins, as_of, indexed_at, by_subject, sources, folder = context
    fields(data, "batch base_commit compiled_at scope approved_business_use purpose coverage timing "
                 "limitations inputs leads sources")
    fields(data["inputs"], "R3 R15")
    for batch, key, value in (("R3", "as_of", as_of), ("R15", "indexed_at", indexed_at)):
        item = data["inputs"][batch]
        fields(item, f"manifest_sha256 {key} source")
        check(item[key] == value and item["manifest_sha256"] == pins[batch] and item["source"],
              "标杆线索回执或时间不符")
    check(data["approved_business_use"] is False and data["sources"] == sources
          and time(indexed_at) <= time(data["compiled_at"])
          and all(data[k] and data[k] in text for k in ("purpose", "coverage", "timing", "limitations",
                                                         "compiled_at")), "线索版本、时序或边界不符")
    check(len(data["leads"]) == len(by_subject)
          and {x["subject"] for x in data["leads"]} == set(by_subject), "缺失或重复的主体")
    citations = []
    statements = set()
    for lead in data["leads"]:
        fields(lead, "subject lead current_unlisted_status current_direct_ownership history cannot_infer gaps")
        check(lead["current_unlisted_status"] is lead["current_direct_ownership"] is None
              and lead["lead"] and lead["subject"].startswith(lead["lead"]) and f"## {lead['lead']}\n" in text
              and lead["cannot_infer"] and all(v and v in text for v in lead["cannot_infer"])
              and len(lead["gaps"]) == 2, "线索被当作已核状态或遗漏限制")
        for gap in lead["gaps"]:
            fields(gap, "missing official_evidence_needed")
            check(all(v and v in text for v in gap.values()), "补证项不符")
        covered = set()
        for row in lead["history"]:
            fields(row, "topic period refs statement latest_source_ready_at")
            refs = row["refs"]
            check(refs and len(refs) == len(set(refs)) and set(refs) <= by_subject[lead["subject"]],
                  "引用重复或跨主体")
            ready = max((sources[r]["offline_review_available_at"] for r in refs), key=time)
            links = "、".join(f"[{r}]({folder}{r}.json)" for r in refs)
            line = " | ".join([row["topic"], row["period"], row["statement"], links,
                               time(ready).time().isoformat()])
            check(row["latest_source_ready_at"] == ready and f"| {line} |" in text
                  and line not in statements,
                  "历史陈述、就绪时间与版本不符")
            covered.update(refs)
            citations.extend(refs)
            statements.add(line)
        check(covered == by_subject[lead["subject"]], "标杆依据缺失")
    links = re.findall(r"\]\(([^)]+)\)", text)
    expected = [folder + r + ".json" for r in citations] + [LEADS]
    expected.extend(folder + r + ".json" for r in sorted(sources))
    for n, names in ((3, ("候选/公司核对.json", "登记索引.json")),
                     (15, ("四季研究证据索引.md", "逐季索引.json"))):
        expected.extend(f"../{roots[n-1].name}/{name}" for name in ("交接与验收.md", *names))
    check(len(statements) == 15 and len(links) == 37 and links == expected, "标杆链接或历史条目缺失")


def mutations(fn, original, args, changes):
    for path, value in changes:
        copy = deepcopy(original)
        obj = copy
        for key in path[:-1]:
            obj = obj[key]
        obj[path[-1]] = value
        reject(fn, copy, *args)
    fn(original, *args)
    return len(changes)


def review(roots, probes=False):
    """须先由总入口逐件核对 R1 至 R43 的独立回执。只变异内存副本。"""
    current, leads = roots[41:43]
    data = local(current, CHECKS)
    context = status_inputs(roots)
    catalog = context[1][0]
    sources = status_sources(roots, data, catalog, catalog["indexed_at"])
    first = (context, sources, controlled(current, "准入缺证.md").decode(), roots)
    status(data, *first)
    history = local(leads, LEADS)
    second = (benchmark_inputs(roots), controlled(leads, "标杆线索.md").decode(), roots)
    benchmarks(history, *second)
    check(history["base_commit"] == data["commit"], "受验基线不同")
    if not probes:
        return 0

    rows = data["rows"]
    conflict = next(i for i, r in enumerate(rows) if r["identity"] == "name_conflict")
    dual = [i for i, r in enumerate(rows) if r["identity"] == "dual_class"]
    changes = [
        (("business_use",), True), (("target_session",), data["compiled_at"]),
        (("compiled_at",), data["r22_measured_at"]), (("directory_guide", "snapshot"), True),
        (("observations", 1), data["observations"][0]),
        (("rows", 0, "issuer_reference"), rows[1]["issuer_reference"]),
        (("rows", conflict, "identity"), rows[0]["identity"]),
        (("rows", conflict, "manual_evidence"), []),
        (("rows", dual[0], "r22_directory"), rows[dual[1]]["r22_directory"]),
        (("rows", dual[0], "share_class"), rows[dual[1]]["share_class"]),
        (("rows", 0, "score"), None),
    ]
    for i, row in enumerate(rows):
        for key in ("eligibility", "trading_status", "effective_at"):
            changes.append((("rows", i, key), row["observed_at"] if key == "effective_at" else False))
    for ref, source in data["sources"].items():
        changes.append((("sources", ref, "publication"), source["first_seen"]))
    count = mutations(status, data, first, changes)

    changes = [(("approved_business_use",), True), (("compiled_at",), history["inputs"]["R3"]["as_of"]),
               (("leads", 0, "history", 0, "refs"), history["leads"][1]["history"][0]["refs"]),
               (("leads", 0, "score"), None), (("leads", 0, "gaps"), [])]
    for i, lead in enumerate(history["leads"]):
        for key in ("current_unlisted_status", "current_direct_ownership"):
            changes.append((("leads", i, key), False))
        for j, row in enumerate(lead["history"]):
            source = history["sources"][row["refs"][0]]
            changes.append((("leads", i, "history", j, "latest_source_ready_at"), source["record_available_at"]))
    for ref, source in history["sources"].items():
        changes.append((("sources", ref, "published_at"), source["first_seen_at"]))
    return count + mutations(benchmarks, history, second, changes)
