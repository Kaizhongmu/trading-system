"""R38 技术复验。只对接已验原件，不把表内行数或股数差解释成成交。"""

import json
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime

from business_review import fields
from cash_review import local, reject, time, wrong_offset
from filing_followup import POSITIONS, REPORT
from selection_research import digest, load_batch
from upstream_research import ET, check, controlled


def same(a, b):
    # 数量、布尔值、空缺分别比较，避免 Python 的 0 == False。
    check(json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False),
          "字段或类型与所据原件不符")


def documents(roots, clocks):
    docs, refs = {}, defaultdict(list)
    for n, clock in clocks.items():
        root = roots[int(n) - 1]
        pairs = load_batch(root)
        for ref, row in local(root, "登记索引.json").items():
            msg, article = pairs[ref]
            key = msg["message_id"]
            check(key not in docs and msg["consumer"] == "qa" and article["admission"] == "pending"
                  and msg["snapshot_hash"] == row["sha256"] and row["url"] == article["source_url"]
                  and time(article["first_seen_at"]) <= time(row["seen_at"])
                  <= time(msg["effective_from"]) <= time(clock), "文件版本、来源或复核时钟不符")
            docs[key] = dict(batch=int(n), file=ref, symbol=row["symbol"], accession=row["accession"],
                             publisher=article["publisher"], first_seen_at=article["first_seen_at"],
                             seen_at=row["seen_at"], effective_from=msg["effective_from"],
                             source_url=row["url"], published_text=article["published_text"],
                             published_at=article["published_at"], scope=article["evidence_level"],
                             sha256=row["sha256"])
            refs[int(n), row["symbol"]].append(key)
    return docs, refs


def manager_map(ledger):
    names = "manager_cik file_number period filed accepted_et version replaces ready".split()
    result = {}
    for number, filing in ledger["manager_filings"].items():
        group = ledger["groups"][number]
        result[number] = dict(accession=number, manager=group["publisher"], refs=group["files"],
                              **{k: filing[k] for k in names})
    return result


def missing(ledger, tables, clocks, roster):
    result = []
    for number, filing in ledger["manager_filings"].items():
        if filing["coverage"] != "missing_table":
            continue
        group = ledger["groups"][number]
        symbol = group["symbol"]
        row = ledger["comparisons"][symbol]
        check("table" not in group["files"] and number in row["filings"]
              and row["share_change"] is None, "缺失表不可作可比依据")
        sources = [dict(batch=31, ref=f"记录核查/{REPORT}#/comparisons/{symbol}",
                        symbols=[symbol], indexed_at=clocks["31"])]
        for n, batch in tables.items():
            matches = [(i, q) for i, q in enumerate(batch["missing_tables"]) if q["accession"] == number]
            check(len(matches) == 1, "缺表跨批归属不明")
            index, evidence = matches[0]
            symbols = [t["symbol"] for t in batch["targets"]]
            check(symbols == [s for c in roster if c["business_batch"] == n - 8 for s in c["symbols"]]
                  and evidence["cover_ref"] == group["files"]["cover"]
                  and evidence["period_end"] == filing["period"]
                  and all(c["manager_cik"] != filing["manager_cik"] for c in batch["comparisons"]),
                  "缺表被错批、错股类引用或计入比较")
            sources.append(dict(batch=n, ref=f"记录核查/{POSITIONS}#/missing_tables/{index}",
                                symbols=symbols, indexed_at=clocks[str(n)]))
        result.append(dict(accession=number, period_end=filing["period"], cover_ref=group["files"]["cover"],
                           manager=group["publisher"], manager_cik=filing["manager_cik"],
                           source_ready=filing["ready"], state=filing["coverage"], coverage=sources))
    return result


def initial(symbol, ledger, managers, item):
    source = ledger["comparisons"][symbol]
    periods = []
    positions = {row["accession"]: row for row in ledger["positions"]}
    for index, number in enumerate(source["filings"]):
        info = managers[number]
        row = positions.get(number)
        check(info["period"] == ledger["periods"][index] and (not row or row["symbol"] == symbol),
              "首批持仓期次或股类不符")
        periods.append(dict(filing=number, web_lines=[row["display_line"]] if row else [],
                            shares=row["shares"] if row else None,
                            query_state=ledger["manager_filings"][number]["coverage"]))
    same(source["shares"], [p["shares"] for p in periods])
    # 首批仅对一个管理人。补写的缺证说明由外部清单逐字锁定。
    info = managers[periods[-1]["filing"]]
    return [dict(symbol=symbol, source_batch=31, manager=info["manager"], manager_cik=info["manager_cik"],
                 periods=periods, required=source["required"], source_ready=source["ready"],
                 share_change=source["share_change"], gap=item["D33"][0]["gap"])]


def followup(symbol, n, batch, periods, managers):
    tables = {entry["accession"]: entry for entry in batch["tables"]}
    result = []
    for comp in batch["comparisons"]:
        if comp["symbol"] != symbol:
            continue
        links, clocks, required = [], [], []
        change = comp["reported_share_change"]
        for i, side in enumerate(("prior", "current")):
            number = comp[side + "_accession"]
            table, info = tables[number], managers[number]
            check(info["manager_cik"] == comp["manager_cik"] and info["period"] == periods[i]
                  and info["refs"]["table"] == table["table_ref"], "表、期次或管理人不符")
            found = [q for q in table["queries"] if q["symbol"] == symbol]
            check(len(found) == 1, "股类查询重复或缺失")
            query = found[0]
            rows = query.get("rows", [query["row"]] if query.get("row") else [])
            quantity = None
            if change is not None:
                check(len(rows) == 1 and not rows[0]["put_call"], "股数不可比")
                quantity = rows[0]["shares"]
            if info["replaces"]:
                required.append(info["replaces"])
                clocks.append(tables[info["replaces"]]["confirmed_from_r31_at"])
            required.append(number)
            checked = table["confirmed_from_r31_at"]
            clocks.extend([checked, info["ready"]])
            links.append(dict(filing=number, web_lines=[r["web_line"] for r in rows],
                              shares=quantity, query_state=query["status"], checked_at=checked))
        result.append(dict(symbol=symbol, source_batch=n, manager=info["manager"],
                           manager_cik=comp["manager_cik"], periods=links, required=required,
                           source_ready=max(clocks, key=time), share_change=change, gap=comp["gap"]))
    check(len(result) == len({row["manager_cik"] for row in result}) == 3, "管理人覆盖不符")
    return result


def check_change(comp, managers, cutoff):
    a, b = comp["periods"]
    check(all(time(managers[k]["ready"]) <= time(comp["source_ready"]) <= time(cutoff)
              for k in comp["required"]), "持仓可知时钟不符")
    if comp["share_change"] is None:
        check(isinstance(comp["gap"], str) and comp["gap"].strip(), "缺证未说明")
        return
    check(comp["gap"] is None and all(type(z["shares"]) is int for z in (a, b))
          and b["shares"] - a["shares"] == comp["share_change"], "股数差不符")

def sources(roots):
    def hashes(name):
        return {str(i): digest(controlled(roots[i-1], name)) for i in range(28, 38)}

    catalog = local(roots[27], "研究证据.json")
    press = local(roots[35] / "研究", "读报复核.json")
    search = local(roots[36] / "研究", "覆盖缺口.json")
    reports = {n: local(roots[n-1] / "记录核查", REPORT) for n in range(29, 36)}
    tables = {n: local(roots[n-1] / "记录核查", POSITIONS) for n in range(32, 36)}
    clocks = {str(n): r["indexed_at"] for n, r in reports.items()}
    latest = max([*clocks.values(), catalog["indexed_at"], press["indexed_at"], search["indexed_at"]],
                 key=time)
    docs, refs = documents(roots, clocks)
    ledger = reports[31]
    header = dict(manifests=hashes("SHA256SUMS"), handoffs=hashes("交接与验收.md"),
                  source_indexes=clocks, latest_input=latest, coverage_cutoff=search["through"],
                  documents=docs, periods=ledger["periods"], managers=manager_map(ledger),
                  missing_reports=missing(ledger, tables, clocks, catalog["issuers"]))
    return header, refs, reports, tables, catalog["issuers"], press["issuers"], search


def validate(data, header, refs, reports, tables, roster, press, search):
    fields(data, "work_order commit scope business_use issuers counts limits indexed_at " + " ".join(header))
    check(data["work_order"] == "Q02-R38-01" and data["commit"].startswith("d5d712b")
          and data["scope"] == "LOCAL_QA_ONLY" and data["business_use"] is False
          and time(header["latest_input"]) < time(data["indexed_at"]) <= datetime.now(ET)
          and len(data["limits"]) == 5 and len(data["issuers"]) == len(press) == len(roster)
          and not search["accepted"], "任务、可用时点、范围或主体数不符")
    for key, original in header.items():
        same(data[key], original)
    changes, trades = [], []
    for i, (company, news, row) in enumerate(zip(roster, press, data["issuers"])):
        symbol = company["symbols"][0]
        check(all(company[k] == news[k] for k in ("issuer", "symbols", "cik")), "主体不一致")
        stage = ("individual" if symbol in search["first_group"]
                 else "group_only" if symbol in search["coverage_probe_only"] else "unqueried")
        check((stage == "unqueried") == (symbol in search["not_queried"]), "未查范围冲突")
        n = 30 if i < 4 else company["business_batch"] + 8
        report = reports[n]
        check(report["issuers"][symbol] == company["cik"].zfill(10), "原件主体不符")
        events = [v for v in report.get("officer_rows", report.get("trades")) if v["symbol"] == symbol]
        same({k: v for k, v in row.items() if k != "classes"}, dict(
            position=i, issuer=company["issuer"], cik=report["issuers"][symbol], symbols=company["symbols"],
            press_refs=news["article_refs"], press_stage=stage, D32_gap=news["D32_gap"],
            D34=news["D34"], D34_gap=news["D34_gap"], officer_batch=n,
            prior_identity_refs=refs[29, symbol] if n == 30 else [], officer_refs=refs[n, symbol],
            transactions=events, amendments=[v for v in report.get("changes", []) if v["symbol"] == symbol],
            reviewed_at=report["indexed_at"]))
        for event in events:
            doc = header["documents"][event["document"]]
            ready = max(time(header["documents"][v]["effective_from"])
                        for v in [event["document"], *event["support"]])
            check(doc["symbol"] == symbol and doc["effective_from"] == event["disclosure_ready"]
                  and time(event["ready"]) == ready, "申报行或关联原件时钟不符")
        trades.extend(events)
        check(len(row["classes"]) == len(company["identity"]) == len(news["D32"])
              == len(company["symbols"]), "股类缺失")
        for item, identity, rating in zip(row["classes"], company["identity"], news["D32"]):
            code = identity["symbol"]
            check(code == rating["symbol"] and all(v is None for k, v in rating.items() if k != "symbol"),
                  "不支持分析师估计")
            if n == 30:
                comps = initial(code, reports[31], data["managers"], item)
            else:
                comps = followup(code, n, tables[n], data["periods"], data["managers"])
            same(item, dict(symbol=code, share_class=identity["share_class"], identity=identity["identity"],
                            directory_ref=identity["directory_ref"], directory_row=identity["row"],
                            D32=rating, D33=comps))
            for comp in comps:
                check_change(comp, data["managers"], data["latest_input"])
            changes.extend(comps)
    check(len(trades) == len({(v["document"], v["row"]) for v in trades}), "申报行重复")
    codes = Counter(v["code"] for v in trades)
    counts = dict(P=codes["P"], S=codes["S"],
                  reported=sum(v["disclosure"] == "reported_10b5_1" for v in trades),
                  dated=sum(v["match"] == "matched" for v in trades),
                  conflict=sum(bool(v.get("conflict")) for v in trades),
                  joint=sum(bool(v.get("joint")) for v in trades))
    same(data["counts"], dict(trades=counts, comparisons=len(changes),
                              reported_changes=sum(v["share_change"] is not None for v in changes)))


def review(roots, probes=False):
    original = local(roots[37], "核查索引.json")
    args = sources(roots)
    validate(original, *args)
    if not probes:
        return 0
    count = 0

    def altered(change):
        nonlocal count
        data = deepcopy(original)
        change(data)
        reject(validate, data, *args)
        count += 1

    altered(lambda d: d.update(business_use=True))
    altered(lambda d: d.update(indexed_at=d["latest_input"]))
    altered(lambda d: d.update(indexed_at=wrong_offset(d["indexed_at"])))
    altered(lambda d: d["manifests"].update(d["handoffs"]))
    altered(lambda d: d["handoffs"].popitem())
    altered(lambda d: d["documents"].popitem())
    altered(lambda d: d["managers"].popitem())
    altered(lambda d: d["issuers"].reverse())
    altered(lambda d: d["counts"]["trades"].pop("dated"))
    for i, missing_row in enumerate(original["missing_reports"]):
        altered(lambda d: d["missing_reports"][i].pop("cover_ref"))
        for j, _ in enumerate(missing_row["coverage"]):
            altered(lambda d: d["missing_reports"][i]["coverage"][j]["symbols"].pop())
            altered(lambda d: d["missing_reports"][i]["coverage"][j].update(batch=31 if j else 32))
    for i, row in enumerate(original["issuers"]):
        altered(lambda d: d["issuers"][i].update(reviewed_at=d["indexed_at"]))
        if row["transactions"]:
            altered(lambda d: d["issuers"][i]["transactions"].pop())
        if row["amendments"]:
            altered(lambda d: d["issuers"][i]["amendments"].clear())
        for j, item in enumerate(row["classes"]):
            def group(d):
                return d["issuers"][i]["classes"][j]

            altered(lambda d: group(d)["D32"].pop("rating_denominator"))
            for k, comp in enumerate(item["D33"]):
                def target(d):
                    return group(d)["D33"][k]

                altered(lambda d: target(d)["required"].pop())
                altered(lambda d: target(d)["periods"].reverse())
                if comp["share_change"] is None:
                    altered(lambda d: target(d).update(gap=None))
                    altered(lambda d: target(d).update(share_change=0))
                else:
                    altered(lambda d: target(d).update(share_change=None))
    validate(original, *args)
    return count
