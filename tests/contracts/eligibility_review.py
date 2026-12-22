"""R22 证券身份与停复牌页面离线复验。连续传入 R1 至 R22 受控目录。"""

import argparse
import re
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from jsonschema import FormatChecker

from cash_review import local, reject, time
from disclosure_research import ARTICLE, FAULT, PRIOR, envelope, manifest
from selection_research import audit as check_selection, digest, load_batch, require_refs
from statement_review import parent_ready, registration
from upstream_research import ET, check, controlled, rules

DIRECTORY = "研究/目录证据.json"
HALTS = "研究/停复牌页面.json"
COVERS = "研究/冲突核对.json"
RESULT = "记录核查/逐证券核对.json"
OLD_HALTS = "记录核查/停复牌核对.json"
LISTS = ("otherlisted", "nasdaqlisted")
NYSE = "https://www.nyse.com/trade/trading-halts"
NASDAQ = "https://www.nasdaqtrader.com/trader.aspx?id="
PAGES = {"NYSE-1": NYSE, "NYSE-2": NYSE, "Nasdaq-1": NASDAQ + "tradehalts"}
OBSERVATION = ["RESEARCH_ONLY", "UNKNOWN_PUBLICATION_TIME", "PARTIAL_COVERAGE",
               "UNVERIFIED_TRADING_STATUS"]
MISSING = ["full_document_scope", "published_at", "live_tradability"]
GAP = "R22-Gap@1"


def index_only(root, number):
    for name in ("records", "communicate"):
        path = root / name
        check(not path.exists() and not path.is_symlink(), "索引不能投递")
    files = {"逐季索引.json", "四季研究证据索引.md"}
    if number == 21:
        folder = root / "公司"
        check(folder.is_dir() and not folder.is_symlink(), "索引明细目录无效")
        files = {"财务对照.json", "四季财务对照.md"}
        files.update(str(p.relative_to(root)) for p in folder.glob("*.md"))
        check(len(files) == 22, "索引明细不全")
    for line in controlled(root, "SHA256SUMS").decode().splitlines():
        value, name = line.split("  ", 1)
        path = root / name
        check(name in files and digest(controlled(path.parent, path.name)) == value,
              "索引字节不符")
        files.remove(name)
    check(not files, "索引缺件")


def anchors(roots, expected, index_digest, parent_digest):
    check(len(roots) == len(set(roots)) == 22, "目录数量或顺序不符")
    checksums = [digest(controlled(r, "SHA256SUMS")) for r in roots]
    check(checksums[-3:] == [parent_digest, index_digest, expected], "独立回执不符")
    index_only(roots[20], 21)
    table = local(roots[20], "财务对照.json")
    check(table["version"] == "Q02-R21-01" and table["scope"] == "LOCAL_QA_ONLY"
          and table["business_use"] is False and table["manifests"] ==
          {str(i): h for i, h in enumerate(checksums[:20], 1)}, "汇总用途或历史清单不符")
    index_only(roots[14], 15)
    base = local(roots[14], "逐季索引.json")
    check(base["version"] == "Q02-R15-01" and base["scope"] == "LOCAL_QA_INDEX_ONLY"
          and base["approved_business_use"] is False
          and all(v["trading_status"] is None for v in base["issuers"]), "旧索引越权")

    def roster(doc):
        result = {s: (v["cik"], v["issuer"]) for v in doc["issuers"] for s in v["symbols"]}
        check(len(result) == sum(len(v["symbols"]) for v in doc["issuers"]) == 21
              and len({v["cik"] for v in doc["issuers"]}) == len(doc["issuers"]) == 20,
              "重复主体或证券")
        return result

    members = roster(base)
    check(members == roster(table), "股类或主体变更")
    required = {DIRECTORY, HALTS, COVERS, RESULT, "研究/目录核查.md",
                "登记索引.json", "证券身份与交易状态.md"}
    files = manifest(roots[-1], required)
    check(len(files) == 25, "受验文件范围不符")
    return members, table


def document(url):
    match = re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d{18})/([\w.-]+)", url)
    check(match, "申报文件地址无效")
    cik, accession, name = match.groups()
    return cik, (accession, name)


def stamps(msg):
    fields = ("as_of", "ingested_at", "generated_at", "available_at", "effective_from")
    return [time(msg[k]) for k in fields]


def old_page(msg, item, schema, url):
    # R2 交易所页面有自己的缺项与原因码，不能套用同批财报规则。
    key = item["article_id"] + "@1"
    times = stamps(msg)
    check(schema["envelope"].is_valid(msg) and schema[ARTICLE].is_valid(item)
          and msg["run_id"] == "Q02-R2" and msg["parent_run_id"] is None
          and msg["message_id"] == "Q02-R2/" + key and msg["message_type"] == ARTICLE
          and msg["versions"] == dict(PRIOR["Q02-R2"][0], data=key)
          and (msg["producer"], msg["consumer"], msg["status"]) ==
          ("skill1", "qa", "REVIEW_REQUIRED")
          and not msg["is_shadow"] and not msg["is_backfill"]
          and all(msg[k] is None for k in ("valid_until", "quality_ref", "review_ref", "approval_ref"))
          and msg["reason_codes"] == ["HALT_PAGE_OBSERVATION_ONLY", "NO_EXACT_PUBLICATION_TIME"]
          and msg["missing_fields"] == item["missing_fields"] == MISSING[1:]
          and item["source_url"] == url and item["channel"] == "exchange_website"
          and item["admission"] == "pending" and item["coverage"] == "partial"
          and item["time_precision"] == "unknown" and item["published_at"] is None
          and item["revision"] == 1 and item["duplicate_of"] is None
          and times == sorted(times) and time(item["first_seen_at"]) <=
          time(item["available_at"]) == times[0], "旧页面的观察或用途不符")
    require_refs(msg, [])


def history(roots, table, schema):
    archive, documents = {}, set()
    for number, root in enumerate(roots[:20], 1):
        if number == 15:
            continue
        required = {4: {f"核验/目录/{n}.json" for n in LISTS}, 5: {OLD_HALTS}}
        files = manifest(root, required.get(number, set()))
        pairs = load_batch(root)
        for key, (msg, item) in pairs.items():
            ref = f"Q02-R{number}/{key}"
            check(msg["message_id"] == ref and msg["run_id"] == f"Q02-R{number}",
                  "历史消息身份错误")
            archive[ref] = msg, item
        if number == 3:
            check("方向确认.json" in files, "未绑定选择")
            retired = load_batch(root / "历史")
            check(all(f"历史/{d}/{key}.json" in files for key in retired
                      for d in ("records", "communicate")), "缺历史修订")
            pairs = {**pairs, **retired}
        if number == 20:
            end = parent_ready(20, pairs, schema)
        for msg, item in pairs.values():
            url = item.get("source_url") or ""
            if "sec.gov/" in url:
                documents.add(document(url)[1])
    check_selection(roots[2], roots[0], False)
    selection = local(roots[2], "方向确认.json")
    refs = []
    for url in (NYSE, NASDAQ + "TradeHalts"):
        found = [(msg, a) for msg, a in archive.values() if msg["run_id"] == "Q02-R2"
                 and a.get("source_url") == url]
        check(len(found) == 1, "缺少历史交易所页面")
        msg, a = found[0]
        old_page(msg, a, schema, url)
        refs.append(msg["message_id"])
    check(end <= time(table["latest_input"]) <= time(table["indexed_at"]) <= datetime.now(ET),
          "汇总早于父批或尚未发生")
    return archive, documents, selection, refs, end


def pages(observation, roster, old=False):
    rows = observation["pages"]
    check(observation["scope"] == "QA_ONLY" and len(rows) == len(PAGES)
          and {p["page_ref"] for p in rows} == set(PAGES), "缺页或合并了不同刷新版本")
    measured = time(observation["checked_at" if old else "measured_at"])
    updates = []
    prefixes = {s.split(".")[0] for s in roster if "." in s}
    hits = []
    for p in rows:
        ref, stamp = p["page_ref"], p["displayed_update"]
        seen, symbols = time(p["observed_at"]), p["symbols"]
        check(p["url"] == PAGES[ref] and seen <= measured
              and 0 < p["visible_rows"] == len(symbols), "页面或实际覆盖错误")
        if p["url"] == NYSE:
            check(p["symbol_column"] == "Symbol" and time(stamp) <= seen, "刷新时刻错误")
            updates.append(time(stamp))
        else:
            check(stamp is None and p["symbol_column"] == "Issue Symbol", "不能补页面刷新")
        if not old:
            # 表中首尾行只是可见范围，不构成完整历史区间或已知首发时间。
            def literal(value):
                if p["url"] == NYSE:
                    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
                return datetime.strptime(value.split(".")[0], "%m/%d/%Y %H:%M:%S")

            check(literal(p["last_halt_literal"]) <= literal(p["first_halt_literal"])
                  <= seen.replace(tzinfo=None), "可见首尾记录时序错误")
        visible = [v.strip().upper() for v in symbols]
        check(not set(visible).intersection(roster) and
              not any(s.startswith(prefix) for s in visible for prefix in prefixes),
              "可见行出现受查证券，退回人工核查")
        hits.append(dict(page=ref, matched_rows=[], observed_at=p["observed_at"], updated=stamp))
    check(len(set(updates)) == 2, "同网址两页不得合成一次观察")
    return hits


def directory_rows(directory, roster, previous, old):
    sources = directory["sources"]
    check(directory["scope"] == "QA_ONLY" and directory["batch"] == "Q02-R22-01"
          and directory["single_snapshot"] is False and directory["issuer_count"] == 20
          and directory["security_count"] == len(directory["securities"]) == len(roster)
          and [s["id"] for s in sources] == [*LISTS, "symboldirdefs"]
          and sources[-1]["url"] == NASDAQ + "symboldirdefs"
          and sources[-1]["source_clock"] is None, "目录范围或字段定义不符")
    pages(old, roster, True)
    prior = {c["symbol"]: c for c in old["checks"]}
    check(len(old["checks"]) == len(prior) and set(prior) == set(roster), "历史证券缺项")
    rows = {}
    markets = {"N": "New York Stock Exchange", "Q": "Nasdaq Global Select Market",
               "S": "Nasdaq Capital Market", "G": "Nasdaq Global Market"}
    for source in sources[:2]:
        name = source["id"]
        saved = previous[name]
        clock = source["source_clock"]
        header = source["header"]
        check(source["url"] == saved["url"] and header == saved["header"]
              and source["time_zone"] is saved["time_zone"] is None
              and source["raw_footer"].split("|")[0] == "File Creation Time: " + clock
              and saved["source_clock"] == "File Creation Time: " + source["previous_marker"]
              and clock in source["version"] and clock in source["date_text"]
              and source["complete_file_read"] is False and source["full_file_sha256"] is None
              and source["footer_line"] == source["lines_reported"]
              and time(saved["retrieval_ended_at"]) < time(source["seen_at"]), "生成标记错误")
        matched = {v["row"]: v["line"] for v in saved["matched"]}
        current = [x for x in directory["securities"] if x["source_id"] == name]
        check(len(matched) == source["observed_rows"] == source["same_target_row_text"] ==
              len(current) == len({x["line"] for x in current})
              and [x["symbol"] for x in current] == source["expected_symbols"]
              and [x["symbol"] for x in current if x["line"] != x["previous_line"]] ==
              source["changed_line_numbers"], "目录覆盖或行号变化错误")
        for x in current:
            symbol, row = x["symbol"], x["raw_row"]
            fields = row.split("|")
            raw = dict(zip(header, fields))
            prev = prior[symbol]
            check(symbol not in rows and len(fields) == len(header) and
                  roster[symbol] == (x["cik"], x["prior_issuer"]) and prev["cik"] == x["cik"]
                  and x["directory_cik"] is None and prev["approved"] is False
                  and prev["trading_status"] is x["trading_status"] is x["eligible"] is None
                  and prev["matching_rows"] == {k: [] for k in PAGES}
                  and prev["exchange"] == ("NYSE" if name == "otherlisted" else "Nasdaq")
                  and all(x[k] == source[k] for k in ("url", "seen_at", "version", "source_clock",
                                                      "time_zone")), "身份或历史状态错误")
            flags = ("Test Issue", "ETF", "NextShares", "Financial Status")
            check(x["web_line"] + 1 == x["line"] and 1 < x["line"] < source["footer_line"]
                  and x["same_target_text_as_R4"] is True and matched[row] == x["previous_line"]
                  and raw["Security Name"] == x["directory_name"]
                  and x["symbol_columns"] == {k: v for k, v in raw.items() if k.endswith("Symbol")}
                  and set(x["symbol_columns"].values()) == {symbol}
                  and x["market_field"] == header[2] and x["market_code"] == fields[2]
                  and markets[fields[2]] == x["market"]
                  and int(raw["Round Lot Size"]) == x["round_lot_size"]
                  and x["status_fields"] == {k: raw[k] for k in flags if k in raw}
                  and raw.get("Financial Status") == x["financial_status"], "目录原行不符")
            suffix = re.search(r"(?:Class [A-Z] )?(?:Common Stock|Ordinary Shares?)$",
                               raw["Security Name"].strip(), re.I)
            check(x["share_class"] == (suffix.group() if suffix else None), "股类与目录不符")
            rows[symbol] = x
    check(set(rows) == set(roster), "股类遗漏")
    return rows


def article_source(key, item, entry, file, position, raw, gap):
    page = file == HALTS
    name = raw["page_ref" if page else "id"]
    seen = raw["observed_at" if page else "seen_at"]
    locator = name + " / " + raw["symbol_column"] if page else raw["locator"]
    check(entry["source_file"] == file and entry["position"] == position and entry["id"] == name
          and entry["locator"] == locator and locator.strip() and entry["gap"] == gap and gap.strip()
          and entry["url"] == raw["url"] == item["source_url"]
          and entry["seen_at"] == seen == item["first_seen_at"]
          and item["source_record_ref"] == item["article_id"] == key.split("@")[0]
          and item["summary"] == " ".join(item["facts"]), "登记与底稿不符")
    if page:
        update = raw["displayed_update"]
        check(item["channel"] == "exchange_website" and name in item["title"]
              and item["publisher"] == ("NYSE" if raw["url"] == NYSE else "Nasdaq Trader")
              and (update in item["published_text"] if update else
                   not re.search(r"\d", item["published_text"]))
              and item["summary"].startswith(
                  f"{name} 的 {raw['symbol_column']} 列可读 {raw['visible_rows']} 行。"),
              "分页、刷新或行数错配")
    else:
        check(item["published_text"] == raw["date_text"] and raw["published_at"] is None
              and all(item[k] == raw[k] for k in ("publisher", "channel", "title", "facts")),
              "署名或原文范围不符")


def messages(pairs, index, schema, scope, sources, indexed, parent_end):
    inputs = []
    check(set(pairs) == set(index) | {GAP} and len(index) == len(sources) == 8, "交付范围错误")
    for key, (msg, item) in pairs.items():
        envelope(key, msg, item, schema, "Q02-R22", "Q02-R20", FAULT if key == GAP else ARTICLE)
        stamps(msg)
        check(msg["versions"] == dict(code="Q02-3de9825", data=key, prompt="D10-D48-Q02-R22",
              model=None, factor=None, parameter="D16-D48-RESEARCH-ONLY", rules="Q02-R22-01")
              and msg["schema_version"] == "0.1.0", "登记基线不符")
    for seq, source in enumerate(sources, 1):
        key = f"R22-S-{seq:02d}@1"
        msg, item = pairs[key]
        entry = index[key]
        article_source(key, item, entry, *source)
        check(entry["sha256"] == msg["snapshot_hash"] and msg["reason_codes"] == OBSERVATION
              and item["missing_fields"] == MISSING and item["coverage"] == "partial"
              and item["admission"] == "pending" and item["time_precision"] == "unknown"
              and item["evidence_level"] == "body" and item["credibility"] == "official"
              and item["claim_type"] == "fact" and item["duplicate_of"] is None
              and "pending_relation" not in item and item["domains"][0] == scope["subsector"]
              and time(scope["recorded_at"]) <= time(item["first_seen_at"]) <= time(msg["as_of"]),
              "当前观察不得转正或倒填")
        inputs.append(msg["message_id"])
    registration(indexed, parent_end, min(time(pairs[k][0]["as_of"]) for k in index))
    msg, gap = pairs[GAP]
    require_refs(msg, inputs)
    check(gap["incident_id"] + "@1" == GAP and gap["scope"] == "batch"
          and sorted(gap["affected_refs"]) == sorted(inputs) and gap["state"] == "gap"
          and gap["was_tripped"] is False and all(gap[k] is None for k in
          ("mu_approval_ref", "recovery_ref", "notified_at", "last_valid_at", "latency_ms"))
          and msg["reason_codes"] == gap["reason_codes"] ==
          ["UNVERIFIED_TRADING_STATUS", "PARTIAL_COVERAGE", "COMPANY_AND_SCORE_NOT_APPROVED"]
          and max(time(pairs[k][0]["effective_from"]) for k in index)
          <= time(gap["detected_at"]) == time(msg["as_of"]), "缺口依赖或用途错误")
    return time(msg["effective_from"])


def identity(row, security, covers, roster, history_refs, measured):
    symbol, cik = security["symbol"], security["cik"]
    refs = row["manual_evidence"]
    if symbol in covers:
        cover, current = covers[symbol]
        check(refs and refs[-1] == current, "未绑定本次封面")
        if security["directory_name"].startswith(cover["publisher"]):
            check(cover["publisher"] != security["prior_issuer"], "更名证据不符")
            kind, batches = "renamed", [4, 22]
        else:
            check(cover["publisher"] == security["prior_issuer"], "名称差异未隔离")
            kind, batches = "name_conflict", [4, 5, 5, 22]
    elif security["share_class"] is None:
        kind, batches = "class_from_cover", [4]
    elif sum(v[0] == cik for v in roster.values()) > 1:
        kind, batches = "dual_class", [3]
        check(security["share_class"].startswith("Class " + symbol.rsplit(".", 1)[-1] + " "),
              "同一发行人股类混用")
    else:
        kind, batches = "directory_only", []
    check(row["identity"] == kind and len(refs) == len(set(refs)) == len(batches),
          "人工依据或身份结论错误")
    for ref, batch in zip(refs, batches):
        msg, item = history_refs[ref]
        check(msg["run_id"] == f"Q02-R{batch}" and msg["consumer"] == "qa"
              and msg["status"] == "REVIEW_REQUIRED" and item["admission"] == "pending"
              and item["channel"] == "SEC EDGAR" and document(item["source_url"])[0] == cik
              and time(msg["effective_from"]) <= measured, "人工核对跨主体、越时或越权")
    if kind == "name_conflict":
        check(history_refs[refs[2]][1]["duplicate_of"] == refs[0], "同件重读不能重复计证")


def verify(current, roster, previous, old, archive, documents, selection, refs, schema, indexed, end,
           evidence):
    directory, halts, covers, report, index, pairs = current
    rows = directory_rows(directory, roster, previous, old)
    hits = pages(halts, roster)
    sources = [(DIRECTORY, i, s, s["gap"]) for i, s in enumerate(directory["sources"])]
    sources += [(HALTS, i, p, halts["gap"]) for i, p in enumerate(halts["pages"])]
    by_symbol, seen = {}, set()
    for i, cover in enumerate(covers):
        symbol = cover["id"]
        cik, doc = document(cover["url"])
        check(cover["channel"] == "SEC EDGAR" and roster[symbol][0] == cik
              and doc not in documents and doc not in seen and symbol not in by_symbol,
              "申报封面与历史重读或错配")
        seen.add(doc)
        sources.append((COVERS, i, cover, cover["gap"]))
        by_symbol[symbol] = cover, f"Q02-R22/R22-S-{len(sources):02d}@1"
    check(len(by_symbol) == 2, "缺少冲突核对")
    ready = messages(pairs, index, schema, selection, sources, indexed, end)
    measured = time(report["measured_at"])
    for ref in refs:
        prior_msg, prior_item = archive[ref]
        observed = [time(p["observed_at"]) for p in halts["pages"]
                    if p["url"].casefold() == prior_item["source_url"].casefold()]
        check(observed and time(prior_item["first_seen_at"]) < min(observed)
              and time(prior_msg["effective_from"]) <= measured, "历史页不可用或重复观察")
    history_refs = {**archive, **{msg["message_id"]: (msg, item) for msg, item in pairs.values()}}
    expected_refs = refs + [f"Q02-R4/核验/目录/{name}.json" for name in LISTS] + ["Q02-R5/" + OLD_HALTS]
    check(report["scope"] == "QA_ONLY" and report["business_use"] is False
          and report["historical_pages"] == expected_refs
          and ready <= measured <= datetime.now(ET)
          and time(old["checked_at"]) < min(time(h["observed_at"]) for h in hits)
          and time(halts["measured_at"]) <= min(time(pairs[k][0]["as_of"]) for k in index)
          and len(report["rows"]) == len(rows) and {r["symbol"] for r in report["rows"]} == set(rows),
          "受验状态、历史引用或复算时刻不符")
    directory_ids = {e["id"]: key for key, e in index.items() if e["source_file"] == DIRECTORY}
    for row in report["rows"]:
        x = rows[row["symbol"]]
        check(tuple(row["manual_evidence"]) == evidence[row["symbol"]], "替换了受验人工依据")
        identity(row, x, by_symbol, roster, history_refs, measured)
        check(row == dict(symbol=x["symbol"], cik=x["cik"], directory_name=x["directory_name"],
                          row=x["line"], source_clock=x["source_clock"], observed_at=x["seen_at"],
                          market=x["market"], share_class=x["share_class"], status_hits=hits,
                          directory_ref=directory_ids[x["source_id"]], eligibility=None,
                          trading_status=None, effective_at=None, identity=row["identity"],
                          manual_evidence=row["manual_evidence"]), "逐股核对有误或擅自转正")


def clock_probes(current, args):
    count = 0
    tick = timedelta(microseconds=1)
    measured = time(current[3]["measured_at"])
    for ref in args["refs"]:
        msg, item = args["archive"][ref]
        first = min(time(p["observed_at"]) for p in current[1]["pages"]
                    if p["url"].casefold() == item["source_url"].casefold())
        history = args["archive"].copy()
        test = dict(args, archive=history)
        history[ref] = (dict(msg, effective_from=measured.isoformat()), item)
        verify(current, **test)
        history[ref] = (dict(msg, effective_from=(measured + tick).isoformat()), item)
        reject(lambda: verify(current, **test))
        history[ref] = (msg, dict(item, first_seen_at=first.isoformat()))
        reject(lambda: verify(current, **test))
        count += 2
    for pos, name in enumerate(LISTS):
        prior = time(args["previous"][name]["retrieval_ended_at"])
        for stamp in (prior, prior - tick):
            trial = deepcopy(current)
            value = stamp.isoformat()
            trial[0]["sources"][pos]["seen_at"] = value
            key = next(k for k, v in trial[4].items() if v["id"] == name)
            trial[4][key]["seen_at"] = trial[5][key][1]["first_seen_at"] = value
            for security in trial[0]["securities"]:
                if security["source_id"] == name:
                    security["seen_at"] = value
            for row in trial[3]["rows"]:
                if row["directory_ref"] == key:
                    row["observed_at"] = value
            reject(lambda: verify(trial, **args))
            count += 1
    return count


def probes(current, args):
    _, halts, covers, report, index, _ = current
    first = next(iter(index))
    page = next(k for k, entry in index.items() if entry["id"] == halts["pages"][0]["page_ref"])
    old_item = args["archive"][args["refs"][0]][1]
    dual = next(i for i, row in enumerate(report["rows"]) if row["identity"] == "dual_class")
    conflict = next(i for i, row in enumerate(report["rows"]) if row["identity"] == "name_conflict")
    case = report["rows"][conflict]
    other = next(ref for ref, (msg, item) in args["archive"].items()
                 if msg["run_id"] == "Q02-R5" and ref not in case["manual_evidence"]
                 and item.get("channel") == "SEC EDGAR"
                 and document(item["source_url"])[0] == case["cik"])
    edits = [
        ((0, "single_snapshot"), True),
        ((0, "securities", dual, "share_class"), None),
        ((0, "securities", 0, "eligible"), True),
        ((0, "sources", 0, "time_zone"), "America/New_York"),
        ((1, "pages", 1, "page_ref"), halts["pages"][0]["page_ref"]),
        ((1, "pages", 1, "displayed_update"), halts["pages"][0]["displayed_update"]),
        ((1, "pages", 2, "displayed_update"), halts["pages"][2]["observed_at"]),
        ((1, "pages", 1, "symbols", 0), report["rows"][0]["symbol"]),
        ((2, 1, "url"), covers[0]["url"]),
        ((3, "business_use"), True),
        ((3, "rows", dual, "symbol"), report["rows"][0]["symbol"]),
        ((3, "rows", conflict, "identity"), "directory_only"),
        ((3, "rows", conflict, "manual_evidence"), []),
        ((3, "rows", conflict, "manual_evidence", 1), other),
        ((3, "rows", 0, "eligibility"), True),
        ((3, "rows", 0, "trading_status"), "active"),
        ((3, "rows", 0, "effective_at"), report["measured_at"]),
        ((3, "rows", 0, "status_hits", 0, "updated"), None),
        ((4, first, "position"), -1),
        ((5, first, 0, "parent_run_id"), "Q02-R21"),
        ((5, first, 0, "consumer"), "skill3"),
        ((5, page, 1, "first_seen_at"), old_item["first_seen_at"]),
        ((5, first, 1, "admission"), "evidence"),
        ((5, GAP, 0, "depends_on"), []),
        ((5, GAP, 1, "affected_refs"), []),
        ((5, GAP, 1, "state"), "cleared")
    ]
    for path, value in edits:
        trial = deepcopy(current)
        obj = trial
        for key in path[:-1]:
            obj = obj[key]
        check(obj[path[-1]] != value, "探针未生效")
        obj[path[-1]] = value
        reject(lambda: verify(trial, **args))
    for pos in range(len(halts["pages"])):
        trial = deepcopy(current)
        sample = trial[1]["pages"][pos]
        sample["visible_rows"] //= 10
        check(sample["visible_rows"] > 0, "截短探针失效")
        sample["symbols"] = sample["symbols"][:sample["visible_rows"]]
        reject(lambda: verify(trial, **args))
    indexed, end = args["indexed"], args["end"]
    boundary = max(indexed, end)
    registration(indexed, end, boundary)
    reject(registration, indexed, end, boundary - timedelta(microseconds=1))
    reject(registration, indexed, boundary + timedelta(microseconds=1), boundary)
    previous = args["documents"] | {document(covers[0]["url"])[1]}
    reject(lambda: verify(current, **dict(args, documents=previous)))
    for ref in args["refs"]:
        msg, item = args["archive"][ref]
        reject(old_page, dict(msg, consumer="skill3"), item, args["schema"], item["source_url"])
    return len(edits) + len(halts["pages"]) + 3 + len(args["refs"]) + clock_probes(current, args)


def review(roots, expected, index_digest, parent_digest, run_probes=False):
    roster, table = anchors(roots, expected, index_digest, parent_digest)
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schema = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schema["envelope"] = rules("communicate/envelope", checker)
    archive, documents, selection, refs, end = history(roots, table, schema)
    previous = {n: local(roots[3] / "核验" / "目录", n + ".json") for n in LISTS}
    old = local(roots[4] / "记录核查", Path(OLD_HALTS).name)
    args = dict(roster=roster, previous=previous, old=old, archive=archive, documents=documents,
                selection=selection, refs=refs, schema=schema, indexed=time(table["indexed_at"]), end=end)
    current = [local(roots[-1] / Path(name).parent, Path(name).name)
               for name in (DIRECTORY, HALTS, COVERS, RESULT, "登记索引.json")]
    current.append(load_batch(roots[-1]))
    # 独立清单已核过逐股表。同一申报人的其他附件不能替代指定原件。
    args["evidence"] = MappingProxyType({r["symbol"]: tuple(r["manual_evidence"])
                                         for r in current[3]["rows"]})
    verify(current, **args)
    if run_probes:
        count = probes(current, args)
        verify(current, **args)
        print(f"内存拒收 {count} 项，原件复验通过。")
    print(f"核对 {len(roster)} 个股类、{len(current[4])} 份登记和唯一缺口。仅供离线 QA。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs=22)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--parent-sha256", required=True)
    parser.add_argument("--probes", action="store_true")
    options = parser.parse_args()
    try:
        check(not any(p.is_symlink() for p in options.roots), "拒收链接目录")
        review([p.resolve(strict=True) for p in options.roots], options.manifest_sha256,
               options.index_sha256, options.parent_sha256, options.probes)
    except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError, AttributeError) as error:
        raise SystemExit(f"拒收。请在受控本机核对 {type(error).__name__}。") from None
