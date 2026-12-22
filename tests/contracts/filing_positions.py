"""在已锁定的 13F 底稿上验证档案、文件版本、行级口径及两季算术差。"""

import re
from collections import defaultdict
from copy import deepcopy
from datetime import date, timedelta

from business_review import fields
from cash_review import reject, time
from upstream_research import check


def periods_valid(periods):
    check(len(periods) == 2, "缺相邻自然季末")
    first, second = map(date.fromisoformat, periods)
    for d in (first, second):
        nxt = d + timedelta(days=1)
        check(nxt.day == 1 and nxt.month in (1, 4, 7, 10), "不是自然季末")
    check(89 <= (second - first).days <= 92, "不是相邻自然季度")


def versions(report, source, pairs):
    """本次只接原报及明确整份重述。增列与不完整链须另审，不能按替换处理。"""
    groups, info = report["groups"], report["manager_filings"]
    check(set(info) == set(groups), "缺少管理人范围")
    chains = defaultdict(list)
    for number, record in info.items():
        fields(record, "manager_cik file_number period filed accepted_et report_type version "
                       "amendment replaces coverage ready")
        doc = groups[number]
        files = doc["files"]
        form = doc["form"]
        notice = form == "13F-NT"
        check(form in {"13F-HR", "13F-HR/A", "13F-NT"}, "未经核定的申报形式")
        roles = set(files)
        check(roles == {"index", "notice"} if notice else
              roles in ({"index", "cover"}, {"index", "cover", "table"}), "索引不能代替正文")
        index = source[files["index"]]
        scope = " ".join(index["facts"])
        accepted = time(record["accepted_et"])
        check(record["period"] in report["periods"] and record["period"] in scope
              and record["filed"] == doc["filed"][:10] and record["filed"] in scope
              and accepted.strftime("%Y-%m-%d %H:%M:%S") in scope
              and date.fromisoformat(record["period"]) < date.fromisoformat(record["filed"])
              and accepted <= time(index["seen_at"]), "报告期、申报日、受理或观察时间不符")
        check(roles and all(source[k]["publisher"] == doc["publisher"] for k in files.values())
              and re.fullmatch(r"028-\d{5}", record["file_number"])
              and record["file_number"] in scope and record["manager_cik"] in scope
              and any(f["url"] == index["url"] and f["archive"]["cik"] == record["manager_cik"]
                      for f in report["files"]), "管理人档案不符")
        check(record["report_type"] in ({"notice"} if notice else {"combination", "holdings"})
              and record["coverage"] in ({"notification"} if notice else
                  {"matched", "not_located"} if "table" in files else {"missing_table"}),
              "通知、缺表或未命中不能作为持仓")
        check(time(record["ready"]) == max(time(pairs[r.split("/")[1]][0]["effective_from"])
                                           for r in files.values()), "组内仍有材料未就绪")
        group = (doc["symbol"], record["manager_cik"], record["file_number"], record["period"])
        chain = chains[group]
        check(type(record["amendment"]) is int and record["amendment"] == len(chain)
              and doc["other_filings_in_review"] == chain, "缺少同主体同季度的版本")
        if form.endswith("/A"):
            check(chain and record["version"] == "restatement" and record["replaces"] == chain[-1]
                  and time(info[chain[-1]]["accepted_et"]) < accepted, "整份重述未绑定前版")
        else:
            check(not chain and record["version"] == "original" and record["replaces"] is None,
                  "原报不能覆盖已有版本")
        chain.append(number)
    return [chain[-1] for chain in chains.values() if info[chain[-1]]["report_type"] != "notice"]


def positions(report, source):
    groups, info = report["groups"], report["manager_filings"]
    seen, by_number = set(), {}
    for p in report["positions"]:
        fields(p, "symbol accession table_ref display_line cusip share_class unit put_call discretion "
                  "column7 included_manager_files shares voting ready")
        number, key = p["accession"], (p["table_ref"], p["display_line"])
        group = groups[number]
        check(info[number]["coverage"] == "matched" and p["symbol"] == group["symbol"]
              and group["files"].get("table") == p["table_ref"]
              and key not in seen and number not in by_number and p["ready"] == info[number]["ready"],
              "重复、跨档、分拆未核或非信息表")
        seen.add(key)
        raw = source[p["table_ref"]]
        summary = " ".join(raw["facts"])
        check(type(key[1]) is int and key[1] > 0 and f"L{key[1]}" in raw["locator"]
              and info[number]["period"] in summary and p["cusip"] in summary
              and re.fullmatch(r"[A-Z0-9]{9}", p["cusip"])
              and p["share_class"].strip() and p["share_class"] in summary
              and p["unit"] == "SH" and p["put_call"] is None
              and p["discretion"] in ("SOLE", "DFND") and p["discretion"] in summary,
              "行定位、股类或管理口径不符")
        votes = p["voting"]
        check(type(p["shares"]) is int and p["shares"] > 0 and f"{p['shares']:,}" in summary
              and len(votes) == 3 and all(type(v) is int and v >= 0 for v in votes)
              and sum(votes) == p["shares"], "股数或分栏勾稽不符")
        col, managers = p["column7"], p["included_manager_files"]
        check(len(set(col)) == len(col) == len(managers) == len(set(managers))
              and all(type(i) is int and i > 0 for i in col)
              and all(re.fullmatch(r"028-\d{5}", m) for m in managers)
              and (not col or ",".join(map(str, col)) in summary), "共同管理编号或映射有误")
        by_number[number] = p
    check(set(by_number) == {k for k, v in info.items() if v["coverage"] == "matched"},
          "信息表行遗漏或附加")
    return by_number


def review_positions(report, pairs, source):
    periods_valid(report["periods"])
    chosen = versions(report, source, pairs)
    rows = positions(report, source)
    groups, info = report["groups"], report["manager_filings"]
    check(set(report["comparisons"]) == set(report["issuers"]), "比较对象遗漏")
    managers = set()
    for symbol, pair in report["comparisons"].items():
        fields(pair, "filings shares share_change required ready")
        ids = [k for k in chosen if groups[k]["symbol"] == symbol]
        check(pair["filings"] == ids and [info[k]["period"] for k in ids] == report["periods"],
              "未按季末使用重述后的唯一版本")
        match = {(info[k]["manager_cik"], info[k]["file_number"], info[k]["report_type"])
                 for k in ids}
        check(len(match) == 1 and info[ids[0]]["manager_cik"] not in managers, "管理人或报告范围变化")
        managers.add(info[ids[0]]["manager_cik"])
        refs = pair["required"]
        check({k for k, g in groups.items() if g["symbol"] == symbol} <= set(refs)
              and len(set(refs)) == len(refs)
              and time(pair["ready"]) == max(time(info[k]["ready"]) for k in refs),
              "缺少修订、通知或其他依据")
        sizes = [rows[k]["shares"] if k in rows else None for k in ids]
        check(sizes == pair["shares"], "未取得或未匹配不可填零")
        if None in sizes:
            check(pair["share_change"] is None, "缺期不得计算差值")
        else:
            a, b = (rows[k] for k in ids)
            check(all(a[k] == b[k] for k in ("cusip", "share_class", "unit", "put_call",
                  "discretion", "column7", "included_manager_files"))
                  and type(pair["share_change"]) is int and pair["share_change"] == sizes[1] - sizes[0],
                  "股类、单位、裁量、共同管理范围或算术差不符")


def position_probes(report, pairs, source):
    lines, files = report["positions"], report["manager_filings"]
    first = lines[0]
    restated = next(k for k in files if files[k]["version"] == "restatement")
    replaced = files[restated]["replaces"]
    owner = report["groups"][restated]["symbol"]
    gap = next(s for s, diff in report["comparisons"].items() if None in diff["shares"])
    notice = next(k for k, r in files.items() if r["report_type"] == "notice")
    changes = [
        (("periods", 0), report["periods"][-1]),
        (("positions",), lines[:-1]), (("positions",), lines + [first]),
        (("positions", 0, "cusip"), lines[-1]["cusip"]),
        (("positions", 0, "share_class"), "PRN"),
        (("positions", 0, "unit"), "PRN"), (("positions", 0, "put_call"), "Call"),
        (("positions", 0, "table_ref"), lines[-1]["table_ref"]),
        (("positions", 0, "voting"), []),
        (("positions", -1, "column7"), []),
        (("manager_filings", restated, "replaces"), None),
        (("manager_filings", restated, "version"), "addition"),
        (("manager_filings", notice, "coverage"), "matched"),
        (("comparisons", owner, "filings", 0), replaced),
        (("comparisons", owner, "required"), [restated]),
        (("comparisons", owner, "share_change"), 0),
        (("comparisons", gap, "share_change"), 0),
        (("comparisons", gap, "shares"), [0, 0]),
        (("comparisons", owner, "ready"),
         (time(report["comparisons"][owner]["ready"]) - timedelta(microseconds=1)).isoformat()),
    ]
    for path, value in changes:
        edited = deepcopy(report)
        target = edited
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        reject(review_positions, edited, pairs, source)
    return len(changes)
