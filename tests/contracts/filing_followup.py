"""只读验收剩余公司的申报配对、修订、行内计划说明和旧表引用。"""

import argparse
import json
import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from jsonschema import FormatChecker

import filing_review as prior
from business_review import fields
from cash_review import local, reject, time
from disclosure_research import ARTICLE, FAULT, manifest
from filing_identity import OWNERS, REPORTS, ROOT, bind_row, check_group, parse_url
from filing_reuse import review_reuse, reuse_probes
from selection_research import digest, load_batch
from statement_review import registration
from upstream_research import ET, check, controlled, rules

SLICES = {32: (4, 7), 33: (7, 10), 34: (10, 15), 35: (15, 20)}
REPORT = "申报索引.json"
POSITIONS = "持仓行.json"


def read_batch(root, n, members):
    folder = root / "记录核查"
    check(not folder.is_symlink(), "拒绝核查目录链接")
    files = {p.name for p in folder.iterdir() if p.name != REPORT}
    required = {POSITIONS, ("三家" if n < 34 else "") + "持仓说明.md"}
    check(required <= files and all(f.endswith("跨目录核对.json") for f in files - required),
          "核查附表范围不符")
    expected = {"申报核查.md", "登记索引.json"} | {"记录核查/" + f for f in files | {REPORT}}
    for symbol in members:
        expected.update({f"研究/{symbol}.json", f"研究/{symbol}说明.md"})
    names = manifest(root, expected)
    pairs = load_batch(root)
    check(names == expected | {f"{folder}/{k}.json" for k in pairs for folder in ("records", "communicate")},
          "底稿与登记文件未一一对应")
    report = local(folder, REPORT)
    extra = {"记录核查/" + f: digest(controlled(folder, f)) for f in files}
    check(extra == report["related_files"], "附表版本不符")
    drafts = {}
    for s in members:
        rows = local(root / "研究", s + ".json")
        text = controlled(root / "研究", s + "说明.md").decode()
        check(rows and len(rows) % 2 == 0 and all(r["symbol"] == s for r in rows)
              and re.findall(r"\]\((https://[^)]+)\)", text) == [r["url"] for r in rows],
              "底稿主体、配对或说明次序不符")
        drafts[s] = rows
    return dict(index=local(root, "登记索引.json"), pairs=pairs, drafts=drafts, report=report,
                reuse=local(folder, POSITIONS), cross=[local(folder, f) for f in sorted(files - required)])


def check_paths(n, current, bindings):
    """跨目录必须逐件核准原索引的实际目标，不从文件名猜测归属。"""
    cross = {}
    for receipt in current["cross"]:
        fields(receipt, "work_order scope business_use reviewed evidence")
        check(receipt["work_order"] == "Q02-R32-02" and receipt["scope"] == "LOCAL_QA_ONLY"
              and receipt["business_use"] is False and receipt["evidence"]
              and time(receipt["reviewed"]) <= time(current["report"]["indexed_at"]),
              "缺少跨目录核对回执")
        for row in receipt["evidence"]:
            fields(row, "symbol index_position body_position issuer publisher issuer_cik index_url "
                        "form accession date_text index_item rendered_url registered_url route basis")
            number = row["accession"]
            check(number not in cross and row["basis"].strip(), "重复申报号或无跨目录依据")
            cross[number] = row, time(receipt["reviewed"])
    numbers = set()
    for ix, doc in zip(bindings[::2], bindings[1::2]):
        check(ix.role == "index" and doc.role == "body" and ix.form in OWNERS | REPORTS
              and ix.accession == doc.accession and ix.accession not in numbers, "须逐件配对索引正文")
        numbers.add(ix.accession)
        if ix.archive.cik == doc.archive.cik == ix.issuer_cik:
            check_group(n, [ix, doc])
            continue
        row, reviewed = cross.pop(ix.accession)
        for attr in ("form", "issuer", "symbol", "publisher", "date_text", "issuer_cik"):
            check(getattr(ix, attr) == getattr(doc, attr) == row[attr], "跨档申报身份冲突")
        pos = row["index_position"]
        source = current["drafts"][doc.symbol]
        check(type(pos) is int and pos > 0 and pos % 2 and row["body_position"] == pos + 1
              and ix.url == row["index_url"] == source[pos-1]["url"]
              and doc.url == row["registered_url"] == source[pos]["url"]
              and max(time(r["seen_at"]) for r in source[pos-1:pos+1]) <= reviewed
              and doc.form in OWNERS and row["index_item"] == 1 and doc.issuer_cik in ix.index_ciks,
              "跨档索引、位置或时间冲突")
        target = parse_url(row["rendered_url"])
        check(target.accession == doc.accession and target.filename == doc.archive.filename
              and target.xsl == doc.archive.xsl and not target.is_index
              and row["route"] == ("index_link" if row["rendered_url"] == doc.url else "compared_rendering"),
              "实际链接与核实呈现方式不符")
    check(not cross, "跨档证据未用尽")


def positive(value):
    return type(value) is int and value > 0


def corrections(changes, groups, bodies, pairs):
    """此批只承认原报保留行与新增代扣行能够逐项对应的更正。"""
    covered, predecessors = set(), set()
    for item in changes:
        fields(item, "symbol original amendment ready role date retained added before withheld after")
        old, new = item["original"], item["amendment"]
        a, b = bodies[old], bodies[new]
        early, original = pairs[old]
        late, revised = pairs[new]
        check(a.form == "Form 4" and b.form == "Form 4/A" and new not in covered
              and old not in predecessors and a.symbol == b.symbol == item["symbol"]
              and a.publisher == b.publisher == item["role"]
              and a.accession in revised["summary"] and item["date"] in original["summary"]
              and item["date"] in revised["summary"] and date.fromisoformat(item["date"]) <= time(early["as_of"]).date()
              and time(early["effective_from"]) < time(late["effective_from"])
              and late["effective_from"] == item["ready"], "更正身份或就绪时间有误")
        covered.add(new)
        predecessors.add(old)
        groups[b.accession]["other_filings_in_review"] = [a.accession]
        kept, added = item["retained"], item["added"]
        for r in kept:
            fields(r, "old_line new_line code shares")
            check(r["code"] == "M" and positive(r["shares"])
                  and all(f"{r['shares']:,}" in doc["summary"] for doc in (original, revised)),
                  "保留行与原申报不符")
        for r in added:
            fields(r, "line code shares")
            check(r["code"] == "F" and positive(r["shares"]) and f"{r['shares']:,}" in revised["summary"],
                  "更正代扣行错误")
        order = [r["new_line"] for r in kept] + [r["line"] for r in added]
        check(kept and added and [r["old_line"] for r in kept] == list(range(1, len(kept)+1))
              and sorted(order) == list(range(1, len(order)+1))
              and all(positive(item[k]) for k in ("before", "after", "withheld"))
              and item["before"] - item["after"] == item["withheld"] == sum(r["shares"] for r in added),
              "更正后持股余额、代扣或行号不符")
    check(covered == {ref for ref, doc in bodies.items() if doc.form == "Form 4/A"},
          "更正须有唯一且明确的原件")


def trade_rows(lines, bodies, pairs):
    seen = set()
    for item in lines:
        fields(item, "symbol document role table row transaction_day code shares holding joint share_class "
                     "checkbox plan_footnote footnote_date adopted support ready disclosure_ready "
                     "disclosure match match_method conflict note")
        ref, row = item["document"], item["row"]
        doc = bodies[ref]
        m, a = pairs[ref]
        text = a["summary"]
        check(doc.form == "Form 4" and a["evidence_level"] == "body"
              and doc.publisher == item["role"] == a["publisher"] and doc.symbol == item["symbol"]
              and "（Officer" in doc.publisher and doc.publisher.startswith(doc.symbol + "-")
              and item["table"] == "I" and positive(row) and (ref, row) not in seen,
              "拒收非高管普通股行、错配或重复")
        seen.add((ref, row))
        day = item["transaction_day"]
        check(day in text and date.fromisoformat(day) <= time(m["as_of"]).date()
              and item["code"] in ("P", "S") and item["code"] in text and item["share_class"].strip()
              and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", item["shares"])
              and Decimal(item["shares"]) > 0 and format(Decimal(item["shares"]), ",") in text,
              "买卖类别、股数或交易日与正文不符")
        joint = "联合申报组" in doc.publisher
        check(item["joint"] is joint and item["holding"] == ("indirect" if joint else "direct")
              and (not joint or item["note"]), "联合申报行须保留间接持股说明")
        foot, box = item["plan_footnote"], item["checkbox"]
        check(type(box) is bool and (foot is None or positive(foot)), "计划字段不符")
        stated = box and foot is not None
        check(item["conflict"] is (foot is not None and not box)
              and item["disclosure"] == ("reported_10b5_1" if stated else "unknown"),
              "冲突不得当作已确认计划")
        when = item["footnote_date"]
        if when is not None:
            check(foot and when in text and date.fromisoformat(when) <= date.fromisoformat(day),
                  "计划脚注日期无对应证据")
        # 此批只核交易原文可以确定的日期。定期报告不能补齐逐行依据。
        matched = stated and when is not None
        check(item["support"] == [] and item["ready"] == item["disclosure_ready"] == m["effective_from"]
              and item["adopted"] == (when if matched else None)
              and item["match"] == ("matched" if matched else "unknown")
              and item["match_method"] == ("direct" if matched else None), "提前就绪或不当认定计划")


def unique_lines(reuse, consumed):
    found = set()
    for table in reuse["tables"]:
        for q in table["queries"]:
            for item in q.get("rows", [q.get("row")]):
                if item is None:
                    continue
                key = table["table_ref"], item["web_line"]
                check(key not in consumed and key not in found, "同一原表行跨批重复")
                found.add(key)
    return found


def reconcile(current, n, members, frozen, history, selection):
    report, pairs = current["report"], current["pairs"]
    raw = prior.raw_rows(current)
    sources = tuple(bind_row(n, r, members) for r in raw)
    check(sources == frozen.bindings and len(raw) == len(current["index"])
          and len({r["url"] for r in raw}) == len(raw) and report["issuers"] == members
          and report["files"] == json.loads(json.dumps([asdict(b) for b in sources])),
          "申报文件或主体重复、遗漏或与锁定件不符")
    check_paths(n, current, sources)
    ids = {}
    for source, row, (key, entry) in zip(sources, raw, current["index"].items()):
        check(key.startswith(f"R{n}-"), "登记编号有误")
        m, a = pairs[key]
        prior.check_row(row, entry, m, a, source, history, selection)
        ids[source.url] = m["message_id"]
    groups = prior.reported_groups(sources, ids, report)
    bodies = {ids[b.url]: b for b in sources if b.role == "body"}
    evidence = {m["message_id"]: (m, a) for m, a in pairs.values()}
    corrections(report["changes"], groups, bodies, evidence)
    trade_rows(report["trades"], bodies, evidence)
    check(groups == report["groups"], "文件角色或前件不是逐件确认的关系")


def validate(current, n, members, frozen, history, selection, schema, pins, parent, earlier_at,
             catalog, original, source_root, consumed):
    prior.parent_gap(parent, n, frozen)
    report, pairs, entries = current["report"], current["pairs"], current["index"]
    fields(report, "work_order scope business_use prior_manifest base_manifest parent_gap "
                   "earliest_registration ready indexed_at issuers files groups trades changes "
                   "related_files r31_manifest r22_manifest")
    gap = prior.gap_ready(n, parent, pairs, entries, schema)
    first = min((pairs[k][0]["as_of"] for k in entries), key=time)
    check(report["scope"] == "LOCAL_QA_ONLY" and report["business_use"] is False
          and report["work_order"] == f"Q02-R{n}-01" and report["prior_manifest"] == pins[n-1]
          and report["base_manifest"] == pins[28] and report["r31_manifest"] == pins[31]
          and report["r22_manifest"] == pins[22] and report["parent_gap"] == parent["message_id"]
          and report["earliest_registration"] == first and report["ready"] == gap["effective_from"]
          and time(report["ready"]) <= time(report["indexed_at"]) <= frozen.checked_at,
          "汇编用途、时序或回执错误")
    registration(earlier_at, time(parent["effective_from"]), time(first))
    reconcile(current, n, members, frozen, history, selection)
    review_reuse(n, current["reuse"], catalog, original, report["indexed_at"], source_root)
    rows = unique_lines(current["reuse"], consumed)
    check(prior.stamp(current) == frozen.current, "锁定后受控记录改变")
    return gap, rows


def probes(current, *args):
    n, members, frozen, history, selection, schema, pins, parent, lower, catalog, original, root, used = args
    report, reuse = current["report"], current["reuse"]
    count = reuse_probes(n, reuse, catalog, original, report["indexed_at"], root)
    source = next(iter(current["index"]))
    gap = f"R{n}-Gap@1"
    key = frozen.bindings[0].accession
    symbol = frozen.bindings[0].symbol
    first = current["pairs"][source][0]
    row = report["trades"][0]
    future = (frozen.checked_at + timedelta(microseconds=1)).isoformat()
    cases = [
        (("report", "business_use"), True),
        (("report", "parent_gap"), first["message_id"]),
        (("report", "prior_manifest"), pins[28]),
        (("report", "r22_manifest"), pins[31]),
        (("report", "r31_manifest"), pins[22]),
        (("report", "indexed_at"), future),
        (("report", "earliest_registration"), report["ready"]),
        (("report", "ready"), report["earliest_registration"]),
        (("report", "related_files"), {}),
        (("report", "groups", key, "other_filings_in_review"), [key]),
        (("drafts", symbol, 0, "url"), frozen.bindings[1].url),
        (("drafts", symbol, 0, "locator"), ""),
        (("index", source, "history_refs"), [first["message_id"]]),
        (("pairs", source, 0, "parent_run_id"), first["run_id"]),
        (("pairs", source, 0, "consumer"), "coordinator"),
        (("pairs", source, 1, "published_at"), first["as_of"]),
        (("pairs", source, 1, "revision"), 2),
        (("pairs", source, 1, "admission"), "evidence"),
        (("pairs", source, 1, "evidence_level"), "body"),
        (("pairs", gap, 0, "status"), "READY"),
        (("pairs", gap, 1, "affected_refs"), []),
        (("pairs", gap, 1, "was_tripped"), True),
        (("report", "trades"), report["trades"] + [row]),
        (("report", "trades"), report["trades"][1:]),
    ]
    for path, value in cases:
        altered = deepcopy(current)
        target = altered
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        reject(validate, altered, *args)
    # 直接测各项规则，不依赖整件摘要兜底。
    pairs = {m["message_id"]: (m, a) for m, a in current["pairs"].values()}
    files = {a["source_url"]: ref for ref, (m, a) in pairs.items() if "source_url" in a}
    bodies = {files[b.url]: b for b in frozen.bindings if b.role == "body"}
    for key, replacement in (("shares", "0"), ("code", "M"), ("row", 0), ("table", "II"),
                             ("joint", not row["joint"]), ("ready", future),
                             ("match", "outside"), ("support", [row["document"]]),
                             ("document", first["message_id"]), ("conflict", not row["conflict"])):
        reject(trade_rows, [dict(row, **{key: replacement})], bodies, pairs)
        count += 1
    for item in report["trades"]:
        if item["conflict"]:
            reject(trade_rows, [dict(item, adopted=item["footnote_date"], match="matched",
                                     match_method="direct")], bodies, pairs)
        elif item["joint"]:
            reject(trade_rows, [dict(item, holding="direct")], bodies, pairs)
        elif item["adopted"]:
            reject(trade_rows, [dict(item, checkbox=False)], bodies, pairs)
        else:
            continue
        count += 1
    if report["changes"]:
        for path, value in ((("original",), report["changes"][0]["amendment"]),
                            (("retained", 0, "code"), "S"), (("added", 0, "code"), "P"),
                            (("withheld",), 0), (("ready",), first["as_of"])):
            edits = deepcopy(report["changes"])
            entry = edits[0]
            for part in path[:-1]:
                entry = entry[part]
            entry[path[-1]] = value
            reject(corrections, edits, deepcopy(report["groups"]), bodies, pairs)
            count += 1
        reject(corrections, [], {}, bodies, pairs)
        count += 1
    for receipt in current["cross"]:
        route = receipt["evidence"][0]["route"]
        for field, value in (("route", "index_link" if route != "index_link" else "compared_rendering"),
                             ("index_item", 2), ("rendered_url", frozen.bindings[0].url),
                             ("body_position", 0)):
            alt = deepcopy(current)
            alt["cross"][current["cross"].index(receipt)]["evidence"][0][field] = value
            reject(check_paths, n, alt, frozen.bindings)
            count += 1
    altered = deepcopy(current)
    altered["drafts"][symbol][0]["locator"] = first["message_id"]
    reject(validate, altered, *args)
    reject(unique_lines, reuse, unique_lines(reuse, used))
    reject(prior.parent_gap, dict(parent, status="READY"), n, frozen)
    edge = max(lower, time(parent["effective_from"]))
    registration(lower, time(parent["effective_from"]), edge)
    reject(registration, lower, time(parent["effective_from"]), edge - timedelta(microseconds=1))
    validate(current, *args)
    return count + len(cases) + 4


def review(roots, expected, earlier, run_probes=False):
    count = len(roots)
    check(count in SLICES and len(set(roots)) == count and len(earlier) == count - 20,
          "目录或回执数量不符")
    pins = dict(enumerate([*earlier, expected], 20))
    for n, value in pins.items():
        check(digest(controlled(roots[n-1], "SHA256SUMS")) == value, "独立清单不符")
    prior.review(roots[:31], pins[31], earlier[:11])
    selection = local(roots[2], "方向确认.json")
    catalog = local(roots[27], "研究证据.json")
    original = local(roots[30] / "记录核查", REPORT)
    checker = FormatChecker()
    schema = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schema["envelope"] = rules("communicate/envelope", checker)
    batches, urls = [], []
    for n in range(32, count + 1):
        start, end = SLICES[n]
        members = {i["symbols"][0]: i["cik"].zfill(10) for i in catalog["issuers"][start:end]}
        check(len(members) == end - start, "主体数不符")
        current = read_batch(roots[n-1], n, members)
        batches.append((n, members, current))
        urls.extend(r["url"] for r in prior.raw_rows(current))
    check(len(set(urls)) == len(urls), "后续申报跨批重复")
    targets = {prior.identity(parse_url(u)): u for u in urls}
    history = prior.earlier(roots, set(urls), schema)
    for root in roots[28:31]:
        for m, a in load_batch(root).values():
            url = a.get("source_url", "")
            if url.startswith(ROOT):
                key = prior.identity(parse_url(url))
                check(targets.get(key, url) == url, "前批档案异址待复核")
            else:
                match = re.search(r"/(\d{10}-\d{2}-\d{6})/", url)
                check(not match or all(k[0] != match[1] for k in targets), "早批原件呈现方式不同")
            if url in urls:
                history[url].append((time(m["effective_from"]), m["message_id"], a["first_seen_at"]))
    parent = load_batch(roots[30])["R31-Gap@1"][0]
    lower = max(time(original["indexed_at"]), time(catalog["indexed_at"]))
    consumed = {(p["table_ref"], p["display_line"]) for p in original["positions"]}
    for n, members, current in batches:
        bindings = tuple(bind_row(n, r, members) for r in prior.raw_rows(current))
        frozen = prior.Evidence(bindings, prior.stamp(current), prior.stamp(parent), datetime.now(ET))
        args = (n, members, frozen, history, selection, schema, pins, parent, lower,
                catalog, original, roots[30], consumed)
        gap, used = validate(current, *args)
        if run_probes and n == count:
            print(f"拒收探针 {probes(current, *args)} 项及原件复验通过。")
        lower = time(current["report"]["indexed_at"])
        consumed.update(used)
        parent = gap
        print(f"R{n} 已核 {len(current['index'])} 份登记及唯一普通阻断。未批准业务使用。")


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
