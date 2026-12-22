"""Q02 离线核对受控申报的身份、用途、文件关系与登记时间。"""

import argparse
import json
import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from business_review import GAP_CODES, fields, history_item, review as check_business
from cash_review import local, reject, time
from disclosure_research import ARTICLE, FAULT, envelope, manifest
from eligibility_review import stamps
from filing_identity import ROOT, bind_filings, check_filings, filing_probes, parse_url
from filing_positions import position_probes, review_positions
from selection_research import digest, load_batch, require_refs
from statement_review import registration
from upstream_research import ET, check, controlled, rules


def profile_index(root, pins, baseline):
    """本地汇编不产生信封。先核外部回执，再查每个文件及其前件。"""
    check(not (root / "communicate").exists() and not (root / "records").exists(),
          "汇编不得夹带消息")
    index = local(root, "研究证据.json")
    check(index["scope"] == "LOCAL_QA_ONLY" and index["business_use"] is False
          and index["version"] == "Q02-R28-01" and index["commit"].startswith("8072ae7")
          and index["manifests"] == {str(n): pins[n] for n in range(20, 28)}
          and time(index["reviewed_at"]) <= time(index["latest_input"]) <= time(index["indexed_at"]),
          "汇编前件或时序有误")
    names = {"研究证据.json", "公司研究与覆盖矩阵.md"}
    members = {}
    for item in index["issuers"]:
        symbol = item["symbols"][0]
        check(Path(symbol).name == symbol and symbol not in members, "汇编主体重复或无效")
        members[symbol] = item["cik"].zfill(10)
        names.add(f"公司/{symbol}.md")
    check([(x["cik"], x["symbols"]) for x in index["issuers"]] ==
          [(x["cik"], x["symbols"]) for x in baseline["issuers"]], "主体、股类或次序不符")
    for line in controlled(root, "SHA256SUMS").decode().splitlines():
        expected, name = line.split("  ", 1)
        check(name in names, "汇编范围变动")
        names.remove(name)
        p = root / name
        check(digest(controlled(p.parent, p.name)) == expected, "汇编摘要不符")
    check(not names, "汇编缺件")
    return members, time(index["indexed_at"])


def read_batch(root, members):
    files = {"申报核查.md", "登记索引.json", "记录核查/申报索引.json"}
    for symbol in members:
        files.update({f"研究/{symbol}.json", f"研究/{symbol}说明.md"})
    listed = manifest(root, files)
    pairs = load_batch(root)
    check(listed == files | {f"{d}/{k}.json" for k in pairs for d in ("records", "communicate")},
          "受验文件范围不符")
    drafts = {}
    for s in members:
        rows = local(root / "研究", s + ".json")
        notes = controlled(root / "研究", s + "说明.md").decode()
        check(rows and all(r["symbol"] == s for r in rows) and
              re.findall(r"\]\((https://[^)]+)\)", notes) == [r["url"] for r in rows],
              "原件与说明顺序或主体不符")
        drafts[s] = rows
    return dict(index=local(root, "登记索引.json"), pairs=pairs, drafts=drafts,
                report=local(root / "记录核查", "申报索引.json"))


def identity(archive):
    # 跨目录同号同名也须人工确认，不按申报号前缀推断申报人。
    return archive.accession, "index" if archive.is_index else archive.filename


def earlier(roots, urls, schema):
    wanted = {identity(parse_url(u)): u for u in urls if u.startswith(ROOT)}
    check(len(wanted) == sum(u.startswith(ROOT) for u in urls), "同一档案出现多个地址")
    numbers = {key[0] for key in wanted}
    originals = [m[1] for u in urls if not u.startswith(ROOT)
                 if (m := re.search(r"/(\d{10}-\d{2}-\d{6})/", u))]
    check(len(originals) == len(set(originals)) and numbers.isdisjoint(originals),
          "发行人原件与申报档案重复")
    history = defaultdict(list)
    for n, root in enumerate(roots[:27], 1):
        if n in (15, 21):
            continue
        for folder in (root, root / "历史") if n == 3 else (root,):
            for key, (m, data) in load_batch(folder).items():
                url = data.get("source_url") or ""
                if url.startswith(ROOT):
                    archive = parse_url(url)
                    check(archive.accession not in originals and
                          wanted.get(identity(archive), url) == url,
                          "疑似跨档或多呈现的同一文件，须复核")
                else:
                    number = re.search(r"/(\d{10}-\d{2}-\d{6})/", url)
                    check(not number or number[1] not in numbers | set(originals), "旧发行人页申报号重复")
                if url not in urls:
                    continue
                prior = history[url]
                if n <= 22:
                    prior.append(history_item(n, key, m, data, schema, prior, folder != root))
                else:
                    # 前五批已整批验过。这里仍只允许待核、无修订例外的历史指针。
                    check(data["time_precision"] == "unknown" and data["published_at"] is None
                          and data["admission"] == "pending" and data["revision"] == 1
                          and not m["depends_on"], "旧版准入不得顺延")
                    prior.append((time(m["effective_from"]), m["message_id"], data["first_seen_at"]))
    return history


def gap_ready(n, parent, pairs, entries, schema):
    run, key = f"Q02-R{n}", f"R{n}-Gap@1"
    check(entries and set(pairs) == set(entries) | {key} and key not in entries,
          "缺少登记或唯一阻断")
    for ref, (m, data) in pairs.items():
        envelope(ref, m, data, schema, run, parent["run_id"], FAULT if ref == key else ARTICLE)
        stamps(m)
        check(m["schema_version"] == "0.1.0" and m["versions"] == dict(
            code="Q02-8072ae7", data=ref, prompt="D10-D48-" + run, model=None,
            factor=None, parameter="D16-D48-RESEARCH-ONLY", rules=run + "-01"),
            "工作单或版本不符")
    m, fault = pairs[key]
    refs = sorted(run + "/" + k for k in entries)
    require_refs(m, refs)
    check(fault["incident_id"] + "@1" == key and fault["scope"] == "batch"
          and fault["state"] == "gap" and fault["was_tripped"] is False
          and all(fault[k] is None for k in ("recovery_ref", "mu_approval_ref", "notified_at",
                                            "last_valid_at", "latency_ms"))
          and sorted(fault["affected_refs"]) == refs
          and fault["reason_codes"] == m["reason_codes"] == GAP_CODES
          and max(time(pairs[k][0]["effective_from"]) for k in entries)
          <= time(fault["detected_at"]) == time(m["as_of"]), "缺口覆盖或时序有误")
    return m


def check_row(raw, entry, msg, article, source, history, selection):
    fields(raw, "symbol issuer publisher title url channel date_text published_at facts "
                "opinions locator role gap seen_at")
    fields(entry, "symbol accession url seen_at first_seen_at prior_url_ref history_refs "
                  "source_file sha256")
    url, symbol = raw["url"], raw["symbol"]
    check(entry["url"] == url == article["source_url"] and symbol == entry["symbol"]
          and entry["source_file"] == f"研究/{symbol}.json" and raw["published_at"] is None
          and all(raw[k].strip() for k in ("locator", "gap", "role", "publisher", "issuer"))
          and raw["facts"] and not raw["opinions"] and all(x.strip() for x in raw["facts"]),
          "底稿身份或核查范围有误")
    lead = False
    if source:
        check(entry["accession"] == source.accession.replace("-", ""), "申报组错误")
        lead = source.role in {"index", "notice"} or source.form == "DEF 14A"
    else:
        addr = urlsplit(url)
        check(raw["channel"] == "issuer_ir" and entry["accession"] is None
              and addr.scheme == "https" and addr.hostname == addr.netloc
              and addr.hostname and not addr.fragment and not addr.query
              and not addr.hostname.endswith(".sec.gov"), "发行人原件地址不符")
    seen = time(raw["seen_at"])
    old = sorted(history.get(url, []))
    origin = old[0][1] if old else None
    first = old[0][2] if old else raw["seen_at"]
    check(not old or old[-1][0] <= seen, "复读早于前件生效")
    check(entry["sha256"] == msg["snapshot_hash"] and entry["seen_at"] == raw["seen_at"]
          and entry["history_refs"] == [ref for _, ref, _ in old]
          and entry["prior_url_ref"] == article["duplicate_of"] == origin
          and first == entry["first_seen_at"] == article["first_seen_at"]
          and time(selection["recorded_at"]) <= seen <= time(article["available_at"]),
          "历史或就绪时间不符")
    codes = ["RESEARCH_ONLY", "UNKNOWN_PUBLICATION_TIME", "PARTIAL_COVERAGE"]
    check(msg["reason_codes"] == codes + (["PRIOR_URL"] if old else [])
          and article["time_precision"] == "unknown" and article["coverage"] == "partial"
          and article["missing_fields"] == ["full_document_scope", "published_at"]
          and article["translated_title"] is None and "pending_relation" not in article
          and article["source_record_ref"] == article["article_id"]
          and article["credibility"] == "official", "登记范围越界")
    check(all(article[k] == raw[k] for k in ("title", "publisher", "channel"))
          and article["published_text"] == raw["date_text"]
          and article["domains"] == [selection["subsector"], raw["role"]]
          and article["attributed_opinions"] == []
          and article["evidence_level"] == ("lead" if lead else "body")
          and article["claim_type"] == ("unverified" if lead else "fact")
          and article["facts"] == ([] if lead else raw["facts"])
          and article["summary"] == (None if lead else " ".join(raw["facts"])),
          "来源线索被当作正文或登记内容被改写")


@dataclass(frozen=True)
class Evidence:
    bindings: tuple
    current: str
    parent: str
    checked_at: datetime


def stamp(obj):
    # 保留底稿、原始引文、登记与行号的顺序。不能由待测副本重建。
    return digest(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode())


def freeze(current, n, members, parent):
    rows = raw_rows(current)
    return Evidence(bind_filings(n, sec_rows(rows), members), stamp(current),
                    stamp(parent), datetime.now(ET))


def parent_gap(parent, n, pinned):
    number = 27 if n == 29 else n - 1
    run, name = f"Q02-R{number}", f"R{number}-Gap@1"
    check(parent["run_id"] == run and parent["message_id"] == run + "/" + name
          and parent["status"] == "BLOCKED" and parent["message_type"] == FAULT
          and parent["producer"] == "skill3" and parent["consumer"] == "coordinator"
          and parent["versions"]["code"] == ("Q02-3de9825" if n == 29 else "Q02-8072ae7")
          and parent["depends_on"] and parent["reason_codes"] == GAP_CODES
          and not parent["is_backfill"] and not parent["is_shadow"]
          and all(parent[k] is None for k in ("valid_until", "approval_ref", "quality_ref", "review_ref"))
          and time(parent["effective_from"]) <= pinned.checked_at
          and stamp(parent) == pinned.parent, "已核父批阻断或依赖被替换")


def check_originals(rows, originals, groups):
    """发行人发布的申报原件须单列。不能重复计入已经登记的档案。"""
    company = [r for r in rows if r["channel"] == "issuer_ir"]
    check(len(company) == len(originals), "发行人件数不符")
    used = set(groups)
    for source, raw in zip(originals, company):
        fields(source, "accession form url document index_missing")
        name, form, number, label = raw["title"].split(" · ")
        address = urlsplit(raw["url"])
        check(name == raw["issuer"] and form == source["form"] == "Form 4"
              and number == source["accession"] and re.fullmatch(r"\d{10}-\d{2}-\d{6}", number)
              and number not in used and source["index_missing"] is True and label.strip()
              and source["url"] == raw["url"]
              and address.path.endswith(f"/{number}/form4.html")
              and ".." not in address.path and "%" not in address.path,
              "发行人原件错配或重复登记")
        used.add(number)


def officer_rows(report, pairs, ids):
    """只核原表行、计划声明与后核所需引用。表述是否受原件支持仍须独立审阅。"""
    bodies = {g["files"]["body"]: g for g in report["groups"].values() if "body" in g["files"]}
    originals = report["issuer_originals"]
    for source in originals:
        ref = ids[source["url"]]
        check(source["document"] == ref and ref not in bodies, "发行人引用错配")
        bodies[ref] = source
    checked = set()
    for item in report["officer_rows"]:
        fields(item, "symbol document role table row transaction_day code shares checkbox "
                     "plan_footnote adopted support ready disclosure_ready disclosure match match_method")
        ref, pos = item["document"], item["row"]
        check(ref in bodies and bodies[ref]["form"] == "Form 4"
              and type(pos) is int and pos > 0 and (ref, pos) not in checked
              and item["table"] == "I" and item["code"] in ("P", "S")
              and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", item["shares"])
              and Decimal(item["shares"]) > 0, "申报行重复、无效或不属于普通股买卖")
        checked.add((ref, pos))
        m, a = pairs[ref.split("/")[1]]
        check(m["message_id"] == ref and a["evidence_level"] == "body"
              and a["publisher"] == item["role"] and a["publisher"].endswith("（Officer）")
              and a["publisher"].split("-")[0] == item["symbol"]
              and item["transaction_day"] in a["summary"]
              and date.fromisoformat(item["transaction_day"]) <= time(m["as_of"]).date(),
              "申报人、交易日或正文错配")
        supports = item["support"]
        check(len(supports) == len(set(supports)), "重复佐证")
        times = [time(m["effective_from"])]
        for source in supports:
            other = bodies[source]
            other_msg, info = pairs[source.split("/")[1]]
            check(other["form"].removeprefix("Form ") in ("10-Q", "10-K")
                  and other["symbol"] == item["symbol"] and other_msg["message_id"] == source
                  and info["evidence_level"] == "body", "采纳日佐证错配")
            times.append(time(other_msg["effective_from"]))
        check(item["disclosure_ready"] == m["effective_from"] and time(item["ready"]) == max(times),
              "交易行早于原件或后核佐证")
        foot = item["plan_footnote"]
        check(type(item["checkbox"]) is bool and (foot is None or type(foot) is int and foot > 0),
              "勾选或计划脚注字段错误")
        stated = item["checkbox"] and foot is not None
        check(item["disclosure"] == ("reported_10b5_1" if stated else "unknown"),
              "计划声明不能由成交代码或单一勾选推断")
        adopted = item["adopted"]
        if adopted is None:
            check(item["match"] == "unknown" and item["match_method"] is None and not supports,
                  "未证实采纳日不得匹配或判计划外")
        else:
            check(stated and item["match"] == "matched"
                  and date.fromisoformat(adopted) <= date.fromisoformat(item["transaction_day"])
                  and item["match_method"] == ("later_filings" if supports else "transaction_footnote")
                  and all(adopted in pairs[k.split("/")[1]][1]["summary"] for k in supports or [ref]),
                  "逐行计划采纳日与依据不符")


def related(groups, key):
    # 仅列同一主体、同一表种的候选关系，不倒推实际修订链或覆盖早版。
    row = groups[key]
    form = row["form"].split()[-1]
    if not form.endswith("/A"):
        return []
    return [other for other, candidate in groups.items() if other != key
            and row["symbol"] == candidate["symbol"] and row["publisher"] == candidate["publisher"]
            and form[:-2] == candidate["form"].split()[-1].removesuffix("/A")]


def reported_groups(files, identifiers, report):
    groups = {}
    for doc in files:
        group = groups.setdefault(doc.accession, dict(form=doc.form, symbol=doc.symbol,
                                  publisher=doc.publisher, filed=doc.date_text, files={}))
        group["files"][doc.role] = identifiers[doc.url]
    for key in groups:
        links = related(groups, key)
        if "manager_filings" in report:
            info = report["manager_filings"]
            links = [k for k in links if info[k]["period"] == info[key]["period"]]
        groups[key]["other_filings_in_review"] = links
    return groups


def clock(report, n, pins, parent, base_time, first, gap, checked_at):
    fields(report, "work_order scope business_use prior_manifest base_manifest parent_gap "
                   "earliest_registration ready indexed_at issuers files groups"
                   + (" issuer_originals officer_rows" if n == 30 else "")
                   + (" periods manager_filings positions comparisons" if n == 31 else ""))
    check(report["scope"] == "LOCAL_QA_ONLY" and report["business_use"] is False
          and report["work_order"] == f"Q02-R{n}-01" and report["base_manifest"] == pins[28]
          and report["prior_manifest"] == pins[27 if n == 29 else n - 1]
          and report["parent_gap"] == parent["message_id"]
          and report["earliest_registration"] == first
          and report["ready"] == gap["effective_from"]
          and time(report["ready"]) <= time(report["indexed_at"]) <= checked_at, "索引前件或用途不符")
    registration(base_time, time(parent["effective_from"]), time(first))


def raw_rows(current):
    return [row for rows in current["drafts"].values() for row in rows]


def sec_rows(rows):
    return [r for r in rows if r["channel"] == "SEC EDGAR"]


def reconcile(current, n, members, pinned, history, selection):
    index, pairs, report = current["index"], current["pairs"], current["report"]
    rows = raw_rows(current)
    sources = check_filings(n, sec_rows(rows), members, pinned.bindings)
    lookup = {b.url: b for b in sources}
    check(len(lookup) == len(sources) and len(set(r["url"] for r in rows)) == len(rows)
          and len(index) == len(rows) and report["issuers"] == members
          and report["files"] == json.loads(json.dumps([asdict(b) for b in sources])),
          "申报出处重复、遗漏或与核验表不符")
    ids = {}
    for raw, (key, entry) in zip(rows, index.items()):
        msg, article = pairs[key]
        check(key.startswith(f"R{n}-"), "登记编号越界")
        check_row(raw, entry, msg, article, lookup.get(raw["url"]), history, selection)
        ids[raw["url"]] = msg["message_id"]
    if n == 30:
        check_originals(rows, report["issuer_originals"], report["groups"])
        officer_rows(report, pairs, ids)
    if n == 31:
        review_positions(report, pairs, {ids[r["url"]]: r for r in rows})
    check(report["groups"] == reported_groups(sources, ids, report), "文件角色、组号或关联不符")


def validate(current, n, members, pinned, history, selection, schema, pins, parent, base_time):
    entries, pairs = current["index"], current["pairs"]
    parent_gap(parent, n, pinned)
    gap = gap_ready(n, parent, pairs, entries, schema)
    first = min((pairs[k][0]["as_of"] for k in entries), key=time)
    clock(current["report"], n, pins, parent, base_time, first, gap, pinned.checked_at)
    reconcile(current, n, members, pinned, history, selection)
    check(stamp(current) == pinned.current, "锁定后底稿、时序、报告或登记被替换")
    return gap


def probes(current, *args):
    n, members, pinned, history, selection, schema, pins, parent, base_time = args
    rows = raw_rows(current)
    tested = filing_probes(n, sec_rows(rows), members, pinned.bindings)
    first = next(iter(current["index"]))
    msg, article = current["pairs"][first]
    key = f"R{n}-Gap@1"
    number = pinned.bindings[0].accession
    report = current["report"]
    gap = current["pairs"][key][0]
    symbol = rows[0]["symbol"]
    changes = [
        (("report", "business_use"), True),
        (("report", "base_manifest"), report["prior_manifest"]),
        (("report", "parent_gap"), gap["message_id"]),
        (("report", "ready"), msg["as_of"]),
        (("report", "indexed_at"), msg["as_of"]),
        (("report", "files", 0, "role"), "unknown"),
        (("report", "groups", number, "files"), {}),
        (("report", "groups", number, "other_filings_in_review"), [number]),
        (("drafts", symbol, 0, "locator"), ""),
        (("drafts", symbol, 0, "gap"), ""),
        (("index", first, "history_refs"), [msg["message_id"]]),
        (("index", first, "first_seen_at"), gap["effective_from"]),
        (("pairs", first, 0, "versions", "code"), parent["versions"]["data"]),
        (("pairs", first, 0, "parent_run_id"), msg["run_id"]),
        (("pairs", first, 0, "consumer"), "coordinator"),
        (("pairs", first, 0, "depends_on"), [parent["message_id"]]),
        (("pairs", first, 1, "duplicate_of"), msg["message_id"]),
        (("pairs", first, 1, "published_at"), msg["as_of"]),
        (("pairs", first, 1, "revision"), 2),
        (("pairs", first, 1, "time_precision"), "exact"),
        (("pairs", first, 1, "admission"), "evidence"),
        (("pairs", first, 1, "evidence_level"), "body" if article["evidence_level"] == "lead" else "lead"),
        (("pairs", key, 0, "status"), "REVIEW_REQUIRED"),
        (("pairs", key, 1, "affected_refs"), []),
        (("pairs", key, 1, "was_tripped"), True),
    ]
    for path, value in changes:
        edited = deepcopy(current)
        target = edited
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        reject(validate, edited, *args)
    pairs = current["pairs"]
    # 同步改写多份副本，不能只验证它们彼此相同。
    old = deepcopy(parent)
    old.update(status="READY", approval_ref=first)
    reject(parent_gap, old, n, pinned)
    future = (pinned.checked_at + timedelta(microseconds=1)).isoformat()
    edited = deepcopy(current)
    edited["report"]["indexed_at"] = future
    reject(validate, edited, *args)
    present = pinned.checked_at.isoformat()
    test = dict(report, indexed_at=present)
    clock(test, n, pins, parent, base_time, report["earliest_registration"], gap, pinned.checked_at)
    reject(clock, dict(test, indexed_at=future), n, pins, parent, base_time,
           report["earliest_registration"], gap, pinned.checked_at)
    tested += 3
    for level in ("lead", "body"):
        k = next(k for k in current["index"] if current["pairs"][k][1]["evidence_level"] == level)
        for case in ("facts", "locator", "time"):
            edited = deepcopy(current)
            entry = edited["index"][k]
            row = next(r for r in raw_rows(edited) if r["url"] == entry["url"])
            m, a = edited["pairs"][k]
            if case == "facts":
                row["facts"] = [row["title"]]
                if level == "body":
                    a.update(facts=row["facts"], summary=row["title"])
            elif case == "locator":
                row["locator"] = row["title"]
            else:
                before = (time(row["seen_at"]) - timedelta(minutes=5)).isoformat()
                entry["seen_at"] = row["seen_at"] = before
                entry["first_seen_at"] = a["first_seen_at"] = before
            m["snapshot_hash"] = entry["sha256"] = digest(
                (json.dumps(a, indent=2, ensure_ascii=False) + "\n").encode())
            reject(validate, edited, *args)
            tested += 1
    if n == 30:
        lines = report["officer_rows"]
        matched = next(i for i, line in enumerate(lines) if line["support"])
        uncertain = next(i for i, line in enumerate(lines) if line["match"] == "unknown")
        for idx, key, value in (
                (matched, "support", []), (matched, "row", 0), (matched, "table", "II"),
                (matched, "checkbox", False), (matched, "plan_footnote", None),
                (matched, "match_method", "transaction_footnote"),
                (matched, "ready", (time(lines[matched]["ready"]) - timedelta(microseconds=1)).isoformat()),
                (uncertain, "match", "outside"), (uncertain, "shares", "0")):
            alt = deepcopy(report)
            alt["officer_rows"][idx][key] = value
            ids = {a["source_url"]: m["message_id"] for m, a in pairs.values() if "source_url" in a}
            reject(officer_rows, alt, pairs, ids)
            tested += 1
        edited = deepcopy(current)
        edited["report"]["officer_rows"].pop()
        reject(validate, edited, *args)
        tested += 1
    if n == 31:
        source = {pairs[k][0]["message_id"]: r for k, r in zip(current["index"], rows)}
        tested += position_probes(report, pairs, source)
    for i, item in enumerate(rows):
        if item["channel"] == "issuer_ir":
            bad = deepcopy(item)
            bad["url"] += "#changed"
            ref, entry = list(current["index"].items())[i]
            reject(check_row, bad, entry, *current["pairs"][ref], None, history, selection)
            tested += 1
    lower = max(base_time, time(parent["effective_from"]))
    registration(base_time, time(parent["effective_from"]), lower)
    reject(registration, base_time, time(parent["effective_from"]), lower - timedelta(microseconds=1))
    validate(current, *args)
    return tested + len(changes) + 1


def review(roots, expected, prior, run_probes=False):
    count = len(roots)
    check(count in (29, 30, 31) and len(set(roots)) == count and len(prior) == count - 20,
          "目录或外部回执数量不符")
    pins = dict(enumerate([*prior, expected], 20))
    for n, value in pins.items():
        check(digest(controlled(roots[n-1], "SHA256SUMS")) == value, "独立清单回执不符")
    check_business(roots[:27], pins[27], prior[:7])
    table = local(roots[20], "财务对照.json")
    catalog, base_time = profile_index(roots[27], pins, table)
    members = dict(list(catalog.items())[:4])
    selection = local(roots[2], "方向确认.json")
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schema = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schema["envelope"] = rules("communicate/envelope", checker)
    parent = load_batch(roots[26])["R27-Gap@1"][0]
    batches, urls = [], set()
    for n in range(29, count + 1):
        current = read_batch(roots[n-1], members)
        rows = raw_rows(current)
        batches.append((n, current))
        urls.update(r["url"] for r in rows)
    history = earlier(roots, urls, schema)
    for n, current in batches:
        pinned = freeze(current, n, members, parent)
        args = (n, members, pinned, history, selection, schema, pins, parent, base_time)
        parent = validate(current, *args)
        if run_probes and n == count:
            print(f"拒收探针 {probes(current, *args)} 项及原件复验通过。")
        for key, row in current["index"].items():
            msg, article = current["pairs"][key]
            history[row["url"]].append((time(msg["effective_from"]), msg["message_id"],
                                        article["first_seen_at"]))
        print(f"R{n} 已核 {len(current['index'])} 份登记和一条普通阻断，未核准业务投递。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--prior-manifests", nargs="+", required=True)
    parser.add_argument("--probes", action="store_true")
    options = parser.parse_args()
    try:
        check(not any(p.is_symlink() for p in options.roots), "拒收链接目录")
        review([p.resolve(strict=True) for p in options.roots], options.manifest_sha256,
               options.prior_manifests, options.probes)
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError) as error:
        raise SystemExit(f"拒收。请在受控本机核对 {type(error).__name__}。") from None
