"""业务与风险材料离线复核。从 R1 连续传入至目标批，所有清单以独立回执为准。"""

import argparse
import json
import re
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from cash_review import local, prior_message, reject, time, trace
from disclosure_research import ARTICLE, FAULT, envelope, manifest
from eligibility_review import document, review as check_eligibility, stamps
from selection_research import digest, load_batch, require_refs
from statement_review import registration
from upstream_research import ET, check, controlled, rules

BOUNDS = (0, 4, 7, 10, 15, 20)
REPORT = "记录核查/业务索引.json"
GAP_CODES = ["UNVERIFIED_TRADING_STATUS", "PARTIAL_COVERAGE", "COMPANY_AND_SCORE_NOT_APPROVED"]


def fields(row, names):
    check(isinstance(row, dict) and set(row) == set(names.split()), "缺少字段或额外字段")


def read_batch(root, members):
    required = {"登记索引.json", REPORT, "业务与风险核查.md"}
    symbols = [member["symbols"][0] for member in members]
    for symbol in symbols:
        check(Path(symbol).name == symbol, "证券标记无效")
        required.update({f"研究/{symbol}.json", f"研究/{symbol}说明.md"})
    listed = manifest(root, required)
    pairs = load_batch(root)
    channels = {f"{d}/{k}.json" for k in pairs for d in ("communicate", "records")}
    check(listed == required | channels, "受验文件范围不符")
    return dict(pairs=pairs, index=local(root, "登记索引.json"),
                report=local(root / "记录核查", "业务索引.json"),
                drafts={s: local(root / "研究", s + ".json") for s in symbols},
                notes={s: controlled(root / "研究", s + "说明.md") for s in symbols})


def risk_keys(tests):
    return tuple((t["priority"], t["line"], t["line_sha256"], tuple(t["inputs"])) for t in tests)


def source_keys(rows):
    # 单独锁住由原件核定的内容，避免同时替换底稿与消息中同一字段。
    return tuple(digest(json.dumps(v, sort_keys=True).encode()) for v in rows)


def bindings(current):
    # 已与独立清单比对。保留人工核定的署名、原件、说明行及行内引用次序。
    return (MappingProxyType({i["cik"]: risk_keys(i["tests"]) for i in current["report"]["issuers"]}),
            MappingProxyType({s: source_keys(rows) for s, rows in current["drafts"].items()}))


def history_item(n, key, msg, item, schema, prior, retired=False):
    check(not retired and n not in (1, 22) and item["time_precision"] == "unknown"
          and item["admission"] == "pending" and item["revision"] == 1
          and item["published_at"] is None and not msg["depends_on"]
          and not msg["input_snapshot_refs"], "历史用途或版本越界")
    prior_message(n, key, msg, item, schema, prior)
    return time(msg["effective_from"]), msg["message_id"], item["first_seen_at"]


def earlier(roots, urls, schema):
    """历史材料只用于出处核对。早批特殊授权及修订不顺延。"""
    sec_urls = [url for url in urls if "sec.gov/" in url]
    wanted = {document(url)[1]: url for url in sec_urls}
    check(len(wanted) == len(sec_urls), "同一文件出现多个地址")
    history = defaultdict(list)
    for n, root in enumerate(roots[:22], 1):
        if n in (15, 21):
            continue
        batches = [(load_batch(root), False)]
        if n == 3:
            batches.append((load_batch(root / "历史"), True))
        for batch, retired in batches:
            for key, (msg, item) in batch.items():
                url = item.get("source_url") or ""
                if "sec.gov/" in url:
                    _, identity = document(url)
                    check(identity not in wanted or wanted[identity] == url,
                          "同一申报文件的主体或网址不符")
                if url not in urls:
                    continue
                history[url].append(history_item(n, key, msg, item, schema, history[url], retired))
    return history


def history_probes(roots, history, schema):
    first = next(refs[0] for refs in history.values() if refs)
    run, key = first[1].split("/")
    n = int(run.removeprefix("Q02-R"))
    msg, item = load_batch(roots[n-1])[key]
    check(history_item(n, key, msg, item, schema, []) == first, "首次登记未绑定")
    for edit in (dict(time_precision="exact"), dict(admission="evidence"), dict(revision=2)):
        reject(history_item, n, key, msg, dict(item, **edit), schema, [])
    reject(history_item, n, key, dict(msg, depends_on=[first[1]]), item, schema, [])
    reject(history_item, n, key, msg, item, schema, [], True)
    reject(history_item, 22, key, msg, item, schema, [])
    return 6


def gap_ready(n, pairs, index, schema):
    run, key = f"Q02-R{n}", f"R{n}-Gap@1"
    check(index and key not in index and set(pairs) == set(index) | {key}, "缺口或登记不全")
    for ref, (msg, item) in pairs.items():
        envelope(ref, msg, item, schema, run, f"Q02-R{n-1}", FAULT if ref == key else ARTICLE)
        stamps(msg)
        check(msg["schema_version"] == "0.1.0"
              and msg["versions"] == dict(code="Q02-3de9825", data=ref, prompt="D10-D48-" + run,
                                          model=None, factor=None, parameter="D16-D48-RESEARCH-ONLY",
                                          rules=run + "-01"), "批次或登记版本不符")
    msg, gap = pairs[key]
    refs = [run + "/" + ref for ref in index]
    require_refs(msg, refs)
    absent = ("recovery_ref", "mu_approval_ref", "notified_at", "last_valid_at", "latency_ms")
    check(gap["incident_id"] + "@1" == key and gap["scope"] == "batch"
          and gap["state"] == "gap" and gap["was_tripped"] is False
          and all(gap[k] is None for k in absent)
          and sorted(gap["affected_refs"]) == sorted(refs)
          and gap["reason_codes"] == msg["reason_codes"] == GAP_CODES
          and max(time(pairs[k][0]["effective_from"]) for k in index)
          <= time(gap["detected_at"]) == time(msg["as_of"]), "普通缺口有误或未覆盖全部登记")
    return msg


def registered(draft, entry, msg, item, symbol, cik, history, selection):
    fields(draft, "symbol issuer publisher title url channel date_text published_at facts "
                  "opinions locator role gap seen_at")
    fields(entry, "symbol accession url seen_at first_seen_at prior_url_ref history_refs "
                  "source_file sha256")
    check(draft["issuer"].strip() and draft["symbol"] == symbol and draft["role"].strip()
          and draft["date_text"].strip() and draft["published_at"] is None
          and all(text.strip() for text in draft["facts"] + draft["opinions"]),
          "底稿缺项或主体不符")
    trace(msg, item, entry, (f"研究/{symbol}.json", draft), history, selection)
    if draft["channel"] == "SEC EDGAR":
        company, identity = document(draft["url"])
        check(company == cik and identity[0] == entry["accession"], "申报人或申报组不符")
        return identity
    addr = urlsplit(draft["url"])
    check(not addr.fragment and not addr.hostname.endswith(".sec.gov"), "发行人原发页不符")
    return draft["url"]


def risks(issuer, inputs, note, approved):
    tests = issuer["tests"]
    check(type(issuer["horizon_quarters"]) is int and issuer["horizon_quarters"] == 2
          and 1 <= len(tests) <= 3, "核查窗口或风险条数不符")
    lines = note.decode().splitlines()
    last = 0
    for priority, test in enumerate(tests, 1):
        fields(test, "priority line line_sha256 inputs")
        pos, refs = test["line"], test["inputs"]
        check(type(pos) is int and last < pos <= len(lines)
              and type(test["priority"]) is int and test["priority"] == priority
              and refs and len(set(refs)) == len(refs) and set(refs) <= set(inputs),
              "风险序号、行号或引用范围错误")
        line = lines[pos - 1]
        check(digest(line.encode()) == test["line_sha256"]
              and re.match(rf"^\s*\|\s*{priority}(?!\d)", line), "风险说明行错配")
        last = pos
    # 区间、行内代号及文字引用不使用同一格式，保留逐行人工绑定。
    check(risk_keys(tests) == approved, "已核风险引用被替换")


def reconcile(current, members, pinned, history, selection):
    report, index, pairs = current["report"], current["index"], current["pairs"]
    tests, approved_sources = pinned
    check(len(report["issuers"]) == len(members), "受验主体不全")
    by_url = {entry["url"]: k for k, entry in index.items()}
    check(len(by_url) == len(index), "重复登记原件")
    checked, identities = set(), set()
    for issuer, member in zip(report["issuers"], members):
        fields(issuer, "cik symbols last_period note note_sha256 sources horizon_quarters tests")
        cik, symbol = member["cik"], member["symbols"][0]
        check(issuer["cik"] == cik and issuer["symbols"] == member["symbols"]
              and issuer["last_period"] == max(q["end"] for q in member["quarters"])
              and issuer["note"] == f"研究/{symbol}说明.md", "主体、股类、财季或说明错配")
        note, drafts = current["notes"][symbol], current["drafts"][symbol]
        check(digest(note) == issuer["note_sha256"] and drafts
              and len(drafts) == len(issuer["sources"]), "说明或原件缺失")
        links = re.findall(r"\]\((https://[^)]+)\)", note.decode())
        check([v["url"] for v in drafts] == links, "说明与原文次序或链接不符")
        inputs = []
        for pos, (draft, source) in enumerate(zip(drafts, issuer["sources"]), 1):
            key = by_url[draft["url"]]
            msg, item = pairs[key]
            identity = registered(draft, index[key], msg, item, symbol, cik, history, selection)
            check(identity not in identities and key not in checked, "重复底稿或文件")
            identities.add(identity)
            checked.add(key)
            inputs.append(msg["message_id"])
            check(source == dict(position=pos, message_id=msg["message_id"],
                                 group=index[key]["accession"] or draft["url"], locator=draft["locator"],
                                 date_text=draft["date_text"], fact_count=len(draft["facts"]),
                                 opinion_count=len(draft["opinions"]), available_at=msg["effective_from"])
                  and all(type(source[k]) is int for k in ("position", "fact_count", "opinion_count")),
                  "原件位置、申报组、事实或意见数目错配")
        check(source_keys(drafts) == approved_sources[symbol], "已核原发材料或实际署名被替换")
        risks(issuer, inputs, note, tests[cik])
    check(checked == set(index), "未覆盖所有登记")


def clock(current, n, parent, indexed, base_digest, prior_digest, gap):
    report = current["report"]
    fields(report, "version scope business_use prior_manifest base_manifest parent_gap "
                   "earliest_registration ready indexed_at issuers")
    first = min((current["pairs"][k][0]["as_of"] for k in current["index"]), key=time)
    check(report["version"] == f"Q02-R{n}-01" and report["scope"] == "LOCAL_QA_ONLY"
          and report["business_use"] is False and report["base_manifest"] == base_digest
          and report["prior_manifest"] == prior_digest
          and report["parent_gap"] == parent["message_id"] == f"Q02-R{n-1}/R{n-1}-Gap@1"
          and parent["run_id"] == f"Q02-R{n-1}" and parent["message_type"] == FAULT
          and parent["status"] == "BLOCKED" and parent["consumer"] == "coordinator"
          and parent["reason_codes"] == GAP_CODES and parent["approval_ref"] is None
          and report["earliest_registration"] == first
          and report["ready"] == gap["effective_from"]
          and time(report["ready"]) <= time(report["indexed_at"]) <= datetime.now(ET),
          "索引用途、前件或时序错误")
    registration(indexed, time(parent["effective_from"]), time(first))


def review(roots, expected, prior, run_probes=False):
    count = len(roots)
    check(23 <= count <= 27 and len(set(roots)) == count and len(prior) == count - 20,
          "目录或回执数目错误")
    digests = dict(enumerate([*prior, expected], 20))
    for n, value in digests.items():
        check(digest(controlled(roots[n - 1], "SHA256SUMS")) == value, "清单回执错误")
    check_eligibility(roots[:22], digests[22], digests[21], digests[20])
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schema = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schema["envelope"] = rules("communicate/envelope", checker)
    selection = local(roots[2], "方向确认.json")
    table = local(roots[20], "财务对照.json")
    parent = load_batch(roots[21])["R22-Gap@1"][0]
    batches = []
    urls = set()
    for n in range(23, count + 1):
        members = table["issuers"][BOUNDS[n-23]:BOUNDS[n-22]]
        current = read_batch(roots[n - 1], members)
        batches.append((n, members, current, bindings(current)))
        urls.update(v["url"] for v in current["index"].values())
    history = earlier(roots, urls, schema)
    prior_tests = history_probes(roots, history, schema) if run_probes else 0
    for n, members, current, pinned in batches:
        args = (members, pinned, history, selection)
        gap = gap_ready(n, current["pairs"], current["index"], schema)
        timing = (n, parent, time(table["indexed_at"]), digests[21], digests[n-1], gap)
        clock(current, *timing)
        reconcile(current, *args)
        if run_probes and n == count:
            tested = probes(current, args, schema, timing) + prior_tests
            gap_ready(n, current["pairs"], current["index"], schema)
            clock(current, *timing)
            reconcile(current, *args)
            print(f"拒收探针 {tested} 项，原件复验通过。")
        for key, entry in current["index"].items():
            msg, item = current["pairs"][key]
            history[entry["url"]].append((time(msg["effective_from"]), msg["message_id"],
                                          item["first_seen_at"]))
        parent = gap
        print(f"R{n} 核对 {len(members)} 个主体、{len(current['index'])} 份登记和唯一缺口。仅供 QA。")


def probes(current, args, schema, timing):
    """逐次修改内存副本。分别测试登记、说明、回执，不重写受验清单。"""
    n, parent, indexed, base, prior, gap = timing
    index, pairs, report = current["index"], current["pairs"], current["report"]
    first = next(iter(index))
    gap_key = f"R{n}-Gap@1"
    issuer = report["issuers"][0]
    symbol = issuer["symbols"][0]
    first_test = issuer["tests"][0]
    other = report["issuers"][1]
    same = next((s["message_id"] for s in issuer["sources"]
                 if s["message_id"] not in first_test["inputs"]), None)
    changes = [
        (("report", "issuers", 0, "cik"), other["cik"]),
        (("report", "issuers", 0, "symbols"), other["symbols"]),
        (("report", "issuers", 0, "horizon_quarters"), 3),
        (("report", "issuers", 0, "sources", 0, "group"), ""),
        (("report", "issuers", 0, "sources", 0, "locator"), ""),
        (("report", "issuers", 0, "sources", 0, "position"), 0),
        (("report", "issuers", 0, "sources", 0, "opinion_count"), -1),
        (("report", "issuers", 0, "tests", 0, "priority"), 2),
        (("report", "issuers", 0, "tests", 0, "line"), first_test["line"] + 1),
        (("report", "issuers", 0, "tests", 0, "inputs"), [other["sources"][0]["message_id"]]),
        (("report", "issuers", 0, "tests"), issuer["tests"] * 4),
        (("drafts", symbol, 0, "issuer"), ""),
        (("drafts", symbol, 0, "publisher"), ""),
        (("drafts", symbol, 0, "facts"), []),
        (("drafts", symbol, 0, "symbol"), other["symbols"][0]),
        (("notes", symbol), current["notes"][symbol] + b"\n"),
        (("index", first, "history_refs"), [pairs[first][0]["message_id"]]),
        (("pairs", first, 1, "duplicate_of"), pairs[first][0]["message_id"]),
    ]
    if same:
        changes.append((("report", "issuers", 0, "tests", 0, "inputs"), [same]))
    for path, value in changes:
        test = deepcopy(current)
        obj = test
        for key in path[:-1]:
            obj = obj[key]
        check(obj[path[-1]] != value, "探针未修改字段")
        obj[path[-1]] = value
        reject(reconcile, test, *args)
    extra = deepcopy(current)
    extra["report"]["issuers"][0]["score"] = None
    reject(reconcile, extra, *args)
    linked = deepcopy(current)
    draft = linked["drafts"][symbol][0]
    key = issuer["sources"][0]["message_id"].split("/")[1]
    record = linked["pairs"][key][1]
    record["facts"][0] = draft["facts"][0] = draft["gap"]
    record["summary"] = " ".join(record["facts"])
    reject(reconcile, linked, *args)
    edits = [(first, 0, "parent_run_id", "Q02-R21"), (first, 0, "consumer", "skill3"),
             (first, 0, "is_backfill", True), (first, 1, "admission", "evidence"),
             (first, 0, "versions", dict(pairs[first][0]["versions"], code="")),
             (gap_key, 0, "depends_on", []), (gap_key, 0, "input_snapshot_refs", []),
             (gap_key, 1, "affected_refs", []), (gap_key, 1, "state", "cleared")]
    for key, side, field, value in edits:
        test = deepcopy(pairs)
        test[key][side][field] = value
        reject(gap_ready, n, test, index, schema)
    reject(gap_ready, n, {k: v for k, v in pairs.items() if k != gap_key}, index, schema)
    tick = timedelta(microseconds=1)
    boundary = time(report["earliest_registration"])
    equal = dict(parent, effective_from=boundary.isoformat())
    clock(current, n, equal, boundary, base, prior, gap)
    late = dict(parent, effective_from=(boundary + tick).isoformat())
    reject(clock, current, n, late, indexed, base, prior, gap)
    reject(clock, current, n, parent, boundary + tick, base, prior, gap)
    reject(clock, current, n, dict(parent, status="READY"), indexed, base, prior, gap)
    overrides = [dict(business_use=True), dict(scope=""), dict(approved=True),
                 dict(prior_manifest=""), dict(parent_gap=""),
                 dict(indexed_at=(time(report["ready"]) - tick).isoformat())]
    for change in overrides:
        reject(clock, dict(current, report=dict(report, **change)), *timing)
    return len(changes) + len(edits) + len(overrides) + 6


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
