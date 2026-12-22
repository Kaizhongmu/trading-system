"""Q02 仅复核独立清单锁定的跨批 13F 行引用。原表选择及检索覆盖另审。"""

import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta

from business_review import fields
from cash_review import reject, time, wrong_offset
from filing_identity import parse_url
from filing_positions import periods_valid
from upstream_research import ET, check, controlled


def present(value):
    return isinstance(value, str) and value.strip()


def share_class(label):
    """目录和展示表的股类用词不同。原行跨期比较时仍须逐字相同。"""
    name = label.upper()
    if name in ("COMMON STOCK", "COM") or re.fullmatch(r"COM PAR \$[0-9]+\.[0-9]+", name):
        return "common"
    if name in ("ORDINARY SHARE", "ORDINARY SHARES", "SHS"):
        return "ordinary"
    match = re.fullmatch(r"(?:COM )?CL ([A-Z])|CLASS ([A-Z]) COMMON STOCK", name)
    check(match, "未核股类")
    return match[1] or match[2]


def targets(n, items, catalog):
    # 沿用各业务批次受控范围，保留同一主体的所有股类。
    members = [m for m in catalog["issuers"] if m["business_batch"] == n - 8]
    roster = [(m, i) for m in members for i in m["identity"]]
    check(roster and [t["symbol"] for t in items] == [s for m in members for s in m["symbols"]]
          and len(items) == len(roster), "证券、股类或次序不符")
    result, codes = {}, set()
    for t, (member, directory) in zip(items, roster):
        fields(t, "symbol issuer_cik directory_ref directory_line directory_name share_class observed_cusip")
        symbol, cik, code = t["symbol"], t["issuer_cik"], t["observed_cusip"]
        check(symbol == directory["symbol"] and symbol not in result
              and cik == directory["cik"].zfill(10) == member["cik"].zfill(10)
              and t["directory_ref"] == "Q02-R22/" + directory["directory_ref"]
              and type(t["directory_line"]) is int and t["directory_line"] == directory["row"]
              and t["directory_name"] == directory["directory_name"], "目录行或发行人不符")
        source, label = directory["identity"], directory["share_class"]
        if n < 34 or code is None:
            check(label == t["share_class"], "原目录股类被替换")
        elif label is None:
            check(source == "class_from_cover" and directory["manual_evidence"]
                  and t["share_class"] == "SHS", "目录未列股类，缺封面依据")
        else:
            check(share_class(t["share_class"]) == share_class(label), "展示股类与目录不符")
        if code is None:
            # 缺该股类的完整代码时，仅接收同发行人已核另一股类的查询前缀。
            sibling = [v["observed_cusip"] for v in items if v["issuer_cik"] == cik and v is not t]
            check(source == "dual_class" and len(sibling) == 1 and sibling[0], "缺少同主体股类依据")
            term = sibling[0][:6]
        else:
            check(re.fullmatch("[A-Z0-9]{9}", code) and code not in codes, "证券代码重复或不完整")
            codes.add(code)
            term = code
        result[symbol] = (t, member["issuer"], source == "name_conflict", term)
    return result


def table_sources(reuse, prior):
    """从前批按实际文件角色确定应有的表及缺表，不依赖本批申报号列表。"""
    groups, records = prior["groups"], prior["manager_filings"]
    periods_valid(prior["periods"])
    files = defaultdict(dict)
    position = defaultdict(int)
    for f in prior["files"]:
        symbol, number, role = f["symbol"], f["archive"]["accession"], f["role"]
        position[symbol] += 1
        check(role not in files[number] and symbol == groups[number]["symbol"]
              and f["publisher"] == groups[number]["publisher"]
              and f["form"] == groups[number]["form"] and role in groups[number]["files"]
              and f["archive"] == asdict(parse_url(f["url"])), "前批申报或文件角色不符")
        files[number][role] = (position[symbol], f["url"])
    required = {k for k, doc in files.items() if "table" in doc}
    absent = {k for k, r in records.items() if r["coverage"] == "missing_table"}
    for rows, expected in ((reuse["tables"], required), (reuse["missing_tables"], absent)):
        check({t["accession"] for t in rows} == expected and len(rows) == len(expected),
              "持仓表或缺表范围不符")
    for item in reuse["missing_tables"]:
        fields(item, "manager period_end accession reason cover_ref")
        number = item["accession"]
        group = groups[number]
        check(set(files[number]) == {"index", "cover"} and item["manager"] == group["publisher"]
              and item["period_end"] == records[number]["period"]
              and item["cover_ref"] == group["files"]["cover"] and present(item["reason"]),
              "缺表出处有误")
    replaced = set()
    for t in reuse["tables"]:
        names = ("manager manager_cik period_end form accession filed_date restatement_of r31_ref url "
                 "queries table_ref cover_ref report_type version file_number confirmed_from_r31_at")
        fields(t, names + (" failed_direct_attempts" if "failed_direct_attempts" in t else ""))
        number = t["accession"]
        group, info, source = groups[number], records[number], files[number]
        check(set(source) == {"index", "cover", "table"} and info["report_type"] in ("holdings", "combination")
              and t["manager"] == group["publisher"] and t["form"] == group["form"]
              and t["table_ref"] == group["files"]["table"] and t["cover_ref"] == group["files"]["cover"]
              and t["period_end"] == info["period"] and t["filed_date"] == info["filed"]
              and all(t[k] == info[k] for k in ("manager_cik", "file_number", "report_type", "version"))
              and t["url"] == source["table"][1] and parse_url(t["url"]).cik == info["manager_cik"]
              and time(info["ready"]) <= time(prior["indexed_at"]), "前批申报版本或引用错件")
        ref = t["r31_ref"]
        fields(ref, "file index_position cover_position table_position")
        check(ref["file"] == f"研究/{group['symbol']}.json"
              and all(type(ref[k + "_position"]) is int and ref[k + "_position"] == v[0]
                      for k, v in source.items()), "原件位置错误")
        old = t["restatement_of"]
        check(old == info["replaces"], "修订前件不符")
        if old is not None:
            check(t["version"] == "restatement" and t["form"] == "13F-HR/A"
                  and old in required - replaced and time(records[old]["accepted_et"]) < time(info["accepted_et"])
                  and all(records[old][k] == info[k] for k in ("period", "manager_cik", "file_number")),
                  "未对应同一管理人、同季的在先版本")
            replaced.add(old)
        else:
            check(t["version"] == "original" and t["form"] == "13F-HR", "原报版本不符")
    active = defaultdict(dict)
    for number in required - replaced:
        r = records[number]
        periods = active[r["manager_cik"]]
        check(r["period"] not in periods, "同一管理人同季重复取件")
        periods[r["period"]] = number
    for periods in active.values():
        check(sorted(periods) == prior["periods"], "缺管理人报告期")
        first, last = (periods[p] for p in prior["periods"])
        check([first, last] == prior["comparisons"][groups[first]["symbol"]]["filings"]
              and all(records[first][k] == records[last][k] for k in ("file_number", "report_type")),
              "两期有效版本或管理人范围不符")
    return active


def manager_files(prior, root):
    """列七编号仅在各自的申报内有效。用已核封面说明交叉检查每份表的映射。"""
    result, notes = {}, {}
    check(not root.is_symlink(), "拒收链接目录")
    directory = root.resolve(strict=True) / "研究"
    for p in prior["positions"]:
        number = p["accession"]
        group = prior["groups"][number]
        codes, files = p["column7"], p["included_manager_files"]
        check(p["table_ref"] == group["files"]["table"] and number not in result
              and p["symbol"] == group["symbol"] and len(set(codes)) == len(codes)
              and len(codes) == len(files) == len(set(files))
              and all(type(i) is int and i > 0 for i in codes), "共同管理档案映射缺失或重复")
        if codes:
            if p["symbol"] not in notes:
                notes[p["symbol"]] = controlled(directory, p["symbol"] + "说明.md").decode()
            note = notes[p["symbol"]]
            covers = [f["url"] for f in prior["files"] if f["role"] == "cover"
                      and f["archive"]["accession"] == number]
            check(len(covers) == 1 and f"]({covers[0]})" in note, "缺少对应的申报封面")
            lines = [line.strip("|").split("|") for line in note.splitlines()
                     if line.startswith(("| 第 7 列编号 |", "| 028- 后五位 |"))]
            check(len(lines) == 2 and [str(i) for i in codes] == [v.strip() for v in lines[0][1:]]
                  and files == ["028-" + v.strip() for v in lines[1][1:]]
                  and all(re.fullmatch(r"028-[0-9]{5}", f) for f in files),
                  "共同管理编号或对应档案号与已核说明不符")
        result[number] = {str(i): f for i, f in zip(codes, files)}
    check(set(result) == {k for k, v in prior["manager_filings"].items() if v["coverage"] == "matched"},
          "前批行依据不全")
    return result


def failed_attempts(n, tables, periods, start):
    """原批三次失败保留原词和过程时刻，不能充当成功查询，也不能跨批沿用。"""
    failed = [t for t in tables if "failed_direct_attempts" in t]
    check(len(failed) == (1 if n == 32 else 0), "缺少原批失败记录或跨批借用")
    if not failed:
        return
    table = failed[0]
    items, attempts = table["queries"], table["failed_direct_attempts"]
    names = [q["name_search"]["term"] for q in items]
    codes = [q["cusip_search"]["term"] for q in items]
    check(table["period_end"] == periods[-1] and table["report_type"] == "combination"
          and [a["terms"] for a in attempts] == [codes, names, codes[:1]], "失败记录与原表不符")
    earliest = min(time(q[k]["started_at"]) for q in items for k in ("name_search", "cusip_search"))
    for attempt in attempts:
        fields(attempt, "terms started_at returned_at result")
        end = time(attempt["returned_at"])
        check(present(attempt["result"]) and start <= time(attempt["started_at"]) <= end <= earliest,
              "失败记录时序不符")
        start = end


def check_row(n, row, name, target, used, mapped, isolated, generic):
    fields(row, "web_line issuer share_class cusip shares unit put_call discretion other_managers voting")
    line, votes = row["web_line"], row["voting"]
    fields(votes, "sole shared none")
    check(type(line) is int and line > 0 and line not in used and row["issuer"].startswith(name)
          and row["cusip"] == target["observed_cusip"] and row["cusip"] is not None,
          "同表行号重复、查询无对应或股类代码缺失")
    used.add(line)
    check(type(row["shares"]) is int and row["shares"] > 0 and row["unit"] == "SH"
          and all(type(v) is int and v >= 0 for v in votes.values())
          and sum(votes.values()) == row["shares"], "投票三栏与原表股数不符")
    col = row["other_managers"]
    check(row["put_call"] in ("", "Put", "Call") and row["discretion"] in ("SOLE", "DFND")
          and (col == "" or (row["discretion"] == "DFND"
               and re.fullmatch(r"[1-9][0-9]*(,[1-9][0-9]*)*", col)
               and len(set(col.split(","))) == len(col.split(",")))), "期权、裁量或共同管理编号有误")
    if col and not isolated:
        check(all(code in mapped for code in col.split(",")), "共同管理编号缺少同表档案依据")
    # 仅限已锁定单期行。目录原股类与展示版通用类别并存，不从异名推算。
    label = row["share_class"]
    if label == "COMMON STOCKS":
        kind = share_class(target["share_class"])
        check(generic and row["discretion"] == "SOLE" and not row["put_call"]
              and ((n == 33 and kind in ("common", "ordinary"))
                   or (n == 35 and row["issuer"].endswith("CLASS " + kind))),
              "通用类别缺相应股类标记")
    elif n < 34:
        check(share_class(label) == share_class(target["share_class"]), "持仓行与目录股类错配")
    else:
        check(label == target["share_class"], "原表股类不同")


def queries(n, table, roster, start, confirmed, used, mapped, generic):
    items = table["queries"]
    check([q["symbol"] for q in items] == list(roster), "查找范围与目标证券不符")
    results = {}
    for q in items:
        fields(q, "symbol name_search cusip_search status reason " + ("row" if n < 34 else "rows"))
        target, issuer, isolated, code = roster[q["symbol"]]
        for query in (q["name_search"], q["cusip_search"]):
            fields(query, "term started_at returned_at")
            check(start <= time(query["started_at"]) <= time(query["returned_at"]) <= confirmed,
                  "查找时间不符或复核早于查找")
        name = q["name_search"]["term"]
        check(present(name) and issuer.upper().startswith(name) and q["cusip_search"]["term"] == code,
              "名称或代码查找错误")
        if n < 34:
            rows = [] if q["row"] is None else [q["row"]]
        else:
            rows = q["rows"]
        check(isinstance(rows, list) and q["status"] == ("matched" if rows else "no_match"),
              "匹配状态与原行不符")
        for row in rows:
            check_row(n, row, name, target, used, mapped, isolated, generic)
        if not rows or isolated or any(r["put_call"] for r in rows):
            check(present(q["reason"]), "未匹配、身份冲突或期权缺说明")
        else:
            check(q["reason"] is None, "普通股行状态不符")
        results[q["symbol"]] = rows
    return results


def share_change(first, last, isolated, mappings):
    check(not (first and last and any(r["share_class"] == "COMMON STOCKS" for r in first + last)),
          "单期通用类别不得跨期沿用")
    if isolated or len(first) != 1 or len(last) != 1:
        return None
    a, b = first[0], last[0]
    keys = ("issuer", "share_class", "cusip", "unit", "put_call", "discretion", "other_managers")
    if a["put_call"] or any(a[k] != b[k] for k in keys):
        return None
    if a["discretion"] == "DFND":
        check(a["other_managers"], "共同管理行缺少编号")
        codes = a["other_managers"].split(",")
        check([mappings[0][c] for c in codes] == [mappings[1][c] for c in codes],
              "共同管理编号相同但档案不符")
    return b["shares"] - a["shares"]


def compare(n, comparisons, active, roster, rows, periods, managers):
    pending = {(manager, symbol) for manager in active for symbol in roster}
    for c in comparisons:
        suffix = "" if n < 34 else "s"
        fields(c, "manager_cik symbol prior_accession current_accession reported_share_change gap "
                  f"prior_web_line{suffix} current_web_line{suffix}")
        manager, symbol = c["manager_cik"], c["symbol"]
        check((manager, symbol) in pending, "持仓对照重复或超范围")
        pending.remove((manager, symbol))
        pair = []
        for prefix, period in zip(("prior", "current"), periods):
            number = active[manager][period]
            check(c[prefix + "_accession"] == number, "对照缺少有效版本")
            matched = rows[number][symbol]
            value = c[prefix + "_web_line" + suffix]
            lines = value if suffix else ([] if value is None else [value])
            check(lines == [r["web_line"] for r in matched] and all(type(v) is int for v in lines),
                  "原表行号或分行数不符")
            pair.append(matched)
        mappings = [managers.get(active[manager][period], {}) for period in periods]
        expected = share_change(*pair, roster[symbol][2], mappings)
        amount = c["reported_share_change"]
        if expected is None:
            check(amount is None and present(c["gap"]), "不可比或缺期不得填数")
        else:
            check(type(amount) is int and amount == expected and c["gap"] is None, "两期表列股数差有误")
    check(not pending, "持仓对照缺项")


def review_reuse(n, reuse, catalog, prior, indexed_at, r31_root):
    """调用前须核 R28、R31、当批清单及原件摘要。只核关联、时序和同口径行差。"""
    fields(reuse, "batch scope business_use basis query_time_basis field_basis targets tables "
                  "missing_tables comparisons r31_indexed_at version_note comparison_basis")
    check(n in range(32, 36) and reuse["batch"] == f"Q02-R{n}-01"
          and catalog["version"] == "Q02-R28-01" and prior["work_order"] == "Q02-R31-01"
          and all(r["scope"] == "LOCAL_QA_ONLY" and r["business_use"] is False
                  for r in (reuse, catalog, prior)), "工作单、用途或前批错误")
    cutoff, indexed = time(indexed_at), time(prior["indexed_at"])
    check(reuse["r31_indexed_at"] == prior["indexed_at"]
          and time(catalog["indexed_at"]) <= indexed <= cutoff <= datetime.now(ET), "索引时序不符")
    start = time(catalog["indexed_at"]) if n == 32 else indexed
    roster = targets(n, reuse["targets"], catalog)
    active = table_sources(reuse, prior)
    managers = manager_files(prior, r31_root)
    failed_attempts(n, reuse["tables"], prior["periods"], start)
    rows, used, generic = {}, defaultdict(set), set()
    for position in prior["positions"]:
        used[position["table_ref"]].add(position["display_line"])
        if position["share_class"] == "COMMON STOCKS":
            generic.add(position["table_ref"])
    for t in reuse["tables"]:
        confirmed = time(t["confirmed_from_r31_at"])
        check(indexed <= confirmed <= cutoff, "同表后核时刻不符")
        rows[t["accession"]] = queries(n, t, roster, start, confirmed, used[t["table_ref"]],
                                       managers.get(t["accession"], {}), t["table_ref"] in generic)
    for symbol, (target, _, _, _) in roster.items():
        check(any(table[symbol] for table in rows.values()) == (target["observed_cusip"] is not None),
              "只有查询前缀或未取得对应行，不得填完整代码")
    compare(n, reuse["comparisons"], active, roster, rows, prior["periods"], managers)


def reuse_probes(n, reuse, catalog, prior, indexed_at, r31_root):
    """以本批原行分别试错件、错类、倒时、重复行、错误增列及越权计算。"""
    args = catalog, prior, indexed_at, r31_root
    review_reuse(n, reuse, *args)
    tables, items, diffs = reuse["tables"], reuse["targets"], reuse["comparisons"]
    revised = next(i for i, t in enumerate(tables) if t["restatement_of"])
    t = tables[revised]
    other = next(v for v in tables if v["manager_cik"] != t["manager_cik"])
    base = ("tables", revised)
    query = (*base, "queries", 0)
    row = (*query, "row") if n < 34 else (*query, "rows", 0)
    edits = [
        (("business_use",), True), (("tables",), tables[:-1]),
        (("missing_tables",), []), (("missing_tables", 0, "cover_ref"), t["cover_ref"]),
        (("targets", 0, "directory_line"), items[1]["directory_line"]),
        (("targets", 0, "share_class"), ""), (("targets", 0, "observed_cusip"), None),
        ((*base, "table_ref"), t["cover_ref"]), ((*base, "url"), other["url"]),
        ((*base, "r31_ref", "table_position"), t["r31_ref"]["cover_position"]),
        ((*base, "version"), "addition"), ((*base, "restatement_of"), None),
        ((*base, "manager_cik"), other["manager_cik"]),
        ((*base, "confirmed_from_r31_at"), wrong_offset(t["confirmed_from_r31_at"])),
        ((*base, "confirmed_from_r31_at"),
         (time(prior["indexed_at"]) - timedelta(microseconds=1)).isoformat()),
        ((*query, "name_search", "term"), items[1]["observed_cusip"]),
        ((*query, "cusip_search", "term"), items[1]["observed_cusip"]),
        ((*query, "name_search", "returned_at"),
         (time(t["confirmed_from_r31_at"]) + timedelta(microseconds=1)).isoformat()),
        ((*query, "cusip_search", "started_at"), indexed_at),
        ((*query, "status"), "no_match"), ((*row, "unit"), "PRN"),
        ((*row, "share_class"), ""), ((*row, "cusip"), items[1]["observed_cusip"]),
        ((*row, "put_call"), "Call"), ((*row, "voting", "sole"), False),
        ((*row, "shares"), 0), ((*row, "other_managers"), ""),
        (("comparisons",), diffs[:-1]),
    ]
    rows = [q["row"] if n < 34 else q["rows"][0] for q in t["queries"] if q["status"] == "matched"]
    edits.append(((*row, "web_line"), rows[1]["web_line"]))
    for i, c in enumerate(diffs):
        amount = c["reported_share_change"]
        path = ("comparisons", i)
        if c["prior_accession"] == t["accession"] and amount is not None:
            edits.append(((*path, "prior_accession"), t["restatement_of"]))
        edits.append(((*path, "reported_share_change"), 0 if amount is None else amount + 1))
    for i, target in enumerate(items):
        if target["observed_cusip"] is None:
            prefix = t["queries"][i]["cusip_search"]["term"]
            edits.append((("targets", i, "observed_cusip"), prefix))
    for path, value in edits:
        test = deepcopy(reuse)
        obj = test
        for key in path[:-1]:
            obj = obj[key]
        check(obj[path[-1]] != value, "反例未改动受验字段")
        obj[path[-1]] = value
        reject(review_reuse, n, test, *args)
    # 在原件和两期同时替换同一编号，防止只比列表相等而漏掉档案身份。
    changed = deepcopy(prior)
    position = next(p for p in changed["positions"] if p["accession"] == t["accession"])
    files = position["included_manager_files"]
    files[0], files[1] = files[1], files[0]
    reject(review_reuse, n, reuse, catalog, changed, indexed_at, r31_root)
    altered = deepcopy(reuse)
    for table in altered["tables"]:
        if table["manager_cik"] == t["manager_cik"] and table["accession"] != t["restatement_of"]:
            q = table["queries"][0]
            position_row = q["row"] if n < 34 else q["rows"][0]
            position_row["other_managers"] = str(max(position["column7"]) + 1)
    reject(review_reuse, n, altered, *args)
    test = deepcopy(reuse)
    if n == 32:
        failed = next(v for v in test["tables"] if "failed_direct_attempts" in v)
        attempts = failed["failed_direct_attempts"]
        attempts[0]["returned_at"] = failed["confirmed_from_r31_at"]
        reject(review_reuse, n, test, *args)
        del failed["failed_direct_attempts"]
    else:
        test["tables"][0]["failed_direct_attempts"] = []
    reject(review_reuse, n, test, *args)
    review_reuse(n, reuse, *args)
    return len(edits) + 3 + (n == 32)
