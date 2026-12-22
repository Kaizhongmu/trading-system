"""核对本机待核披露。区间比较仅解释公告数字，不评事前表现。"""

import argparse
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from jsonschema import FormatChecker

from cash_review import archive, batch, local, reject, time
from disclosure_research import ARTICLE, FAULT, manifest, sources
from selection_research import digest, load_batch
from upstream_research import check, controlled, rules


def number(raw):
    check(isinstance(raw, str) and raw.strip() == raw, "金额须以原精度记录")
    value = Decimal(raw)
    check(value.is_finite(), "非有限值")
    return value


def difference(actual, bounds):
    """点值报有符号差。闭区间报位置与至最近边界的非负距离。"""
    check(1 <= len(bounds) <= 2 and bounds[0] <= bounds[-1], "错误的上下界")
    if len(bounds) == 1:
        return ["point", str(actual - bounds[0])]
    low, high = bounds
    if actual < low:
        return ["below", str(low - actual)]
    if actual > high:
        return ["above", str(actual - high)]
    return ["within", str(min(actual - low, high - actual))]


def evidence(item, symbol, index, pairs, role, measured):
    key = item["ref"]
    check(index[key]["symbol"] == symbol, "混入其他公司")
    m, article = pairs[key]
    check(time(m["effective_from"]) <= measured, "复算早于登记")
    stamp = date.fromisoformat(item["date"])
    primary = re.match(r"^(?:[A-Za-z]{3}, )?(\d{4}-\d\d-\d\d|\d\d/\d\d/\d{4})(?!\d)",
                       article["published_text"])
    check(primary and primary[1] in (stamp.isoformat(), stamp.strftime("%m/%d/%Y"))
          and stamp <= time(index[key]["seen_at"]).date(), "来源日期不符")
    texts = (article["facts"] if role == "actual" else
             [x["opinion"] for x in article["attributed_opinions"]])
    check(type(item["line"]) is int and 0 <= item["line"] < len(texts),
          "事实或展望定位无效")
    # 核对数值出现在所指摘要中。币种、行义、公告与版本仍须逐项查原文。
    text = texts[item["line"]].replace(",", "").replace("−", "-")
    tokens = {number(t) for t in re.findall(r"(?<!\d)[+-]?[0-9]+(?:\.[0-9]+)?", text)}
    figures = [item["value"]] if role == "actual" else item["bounds"]
    check(all(number(v) in tokens for v in figures), "定位未包含所列数字")
    return stamp


def projection(report):
    """锁定经逐行复核的输入和适用范围，差额独立复算。"""
    rows = [dict(row, versions=[{k: v for k, v in item.items() if k != "result"}
                                for item in row["versions"]]) for row in report["rows"]]
    return digest(json.dumps(dict(report, rows=rows), sort_keys=True).encode())


def fiscal_ends(roots):
    periods = {}
    for root in roots[4:8]:
        manifest(root, {"记录核查/季表复算.json"})
        for line in local(root / "记录核查", "季表复算.json")["rows"]:
            periods.setdefault(line["symbol"], set()).add(date.fromisoformat(line["end"]))
    return periods


def comparisons(report, index, pairs, ready, periods, baseline):
    check(set(report) == {"scope", "measured_at", "rows"} and report["scope"] == "QA_ONLY",
          "禁止转用")
    measured = time(report["measured_at"])
    check(ready <= measured, "核查时间倒置")
    seen = set()
    for row in report["rows"]:
        check(set(row) == {"symbol", "period", "end", "metric", "unit", "actual", "versions",
                           "reason", "note"}, "研究列越界")
        symbol = row["symbol"]
        period = row["period"]
        end = date.fromisoformat(row["end"])
        identity = (symbol, period, end, row["metric"])
        check(identity not in seen and period in ("quarter", "year") and row["unit"].strip()
              and row["metric"].strip() and row["note"].strip(), "缺期间或指标重复")
        seen.add(identity)
        actual = row["actual"]
        check(set(actual) == {"ref", "date", "line", "value", "basis"}, "实绩列不符")
        day = evidence(actual, symbol, index, pairs, "actual", measured)
        check(end <= day and actual["basis"].strip(), "实绩期间不符")
        value = number(actual["value"])
        versions = row["versions"]
        check(row["reason"] in ("matched", "limited", "approx", "scope_change", "unverified", "not_found")
              and bool(versions) == (row["reason"] != "not_found"), "缺口与证据不符")
        previous = None
        for item in versions:
            check(set(item) == {"ref", "date", "line", "bounds", "basis", "result",
                                "period", "end", "unit", "metric"}, "展望列不符")
            announced = evidence(item, symbol, index, pairs, "guidance", measured)
            check(announced < day and (previous is None or previous < announced)
                  and all(item[k] == row[k] for k in ("period", "end", "unit", "metric")),
                  "版次顺序或指标不符")
            previous = announced
            bounds = list(map(number, item["bounds"]))
            check(1 <= len(bounds) <= 2 and bounds[0] <= bounds[-1]
                  and item["basis"].strip(), "披露范围异常")
            if row["reason"] in ("matched", "limited"):
                check(item["basis"] == actual["basis"]
                      and item["result"] == difference(value, bounds), "口径不同或算术错误")
            else:
                check(item["result"] is None, "禁止推断缺失或不可比项")
    for symbol in {v["symbol"] for v in index.values()}:
        ends = {end for s, period, end, _ in seen if s == symbol and period == "quarter"}
        check(len(ends) == 4 and ends == periods[symbol], "与原报季末不符")
    check(bool(seen) and {k[0] for k in seen} == {v["symbol"] for v in index.values()},
          "缺主体或复算为空")
    check(projection(report) == baseline, "与独立复核的输入或范围不符")


def review(roots, probes, expected, early=None):
    n = len(roots)
    check(9 <= n <= 14 and len(set(roots)) == n, "未核定批次或目录重复")
    selection = local(roots[2], "方向确认.json")
    check(selection["scope"] == "research_only" and selection["selection_by"] == "Mu"
          and selection["future_selector"] == "professional_supervisor"
          and all(selection[k] is False for k in
                  ("company_approved", "score_approved", "milestone_approved")), "授权不符")
    root = roots[-1]
    check(digest(controlled(root, "SHA256SUMS")) == expected, "独立回执与清单不符")
    listed = manifest(root, {"登记索引.json", "记录核查/指引复算.json"})
    index = local(root, "登记索引.json")
    check({row["source_file"] for row in index.values()} <= listed, "来源未入清单")
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schemas = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schemas["envelope"] = rules("communicate/envelope", checker)
    pairs = load_batch(root)
    raw = sources(root, index)
    check((n in (13, 14)) == (early is not None), "早期清单缺失或超范围")
    prior, tested = archive(roots[:-1], raw, schemas, probes, early)
    args = (index, raw, prior, selection, schemas, n)
    gap = batch(pairs, *args)
    ready = time(pairs[gap][0]["effective_from"])
    report = local(root / "记录核查", "指引复算.json")
    basis = (index, pairs, ready, fiscal_ends(roots), projection(report))
    comparisons(report, *basis)
    print(f"登记 {len(index)}，复核 {len(report['rows'])} 行，不计事前命中。")
    if not probes:
        return
    ref = next(iter(index))
    edits = [(ref, 0, "is_shadow", True), (ref, 0, "consumer", "skill3"),
             (ref, 0, "versions", {**pairs[ref][0]["versions"], "code": "wrong"}),
             (ref, 1, "admission", "evidence"), (ref, 1, "missing_fields", []),
             (gap, 0, "depends_on", []), (gap, 1, "affected_refs", []), (gap, 1, "state", "cleared")]
    for key, part, field, value in edits:
        item = list(pairs[key])
        item[part] = {**item[part], field: value}
        reject(batch, {**pairs, key: item}, *args)
    reject(comparisons, {**report, "scope": "READY"}, *basis)
    rows = report["rows"]
    reject(comparisons, {**report, "rows": rows * 2}, *basis)
    total = len(edits) + 2
    for pos, row in enumerate(rows):
        actual = row["actual"]
        changes = [dict(actual={**actual, "line": -1}), dict(hit=True), dict(end="2000-01-01"),
                   dict(actual={**actual, "value": str(number(actual["value"]).copy_negate())}),
                   dict(actual={**actual, "date": "1900-01-01"})]
        text = pairs[actual["ref"]][1]["published_text"]
        for extra in re.findall(r"\d{4}-\d\d-\d\d", text):
            if extra != actual["date"]:
                changes.append(dict(actual={**actual, "date": extra}))
        if row["versions"]:
            item, *tail = row["versions"]
            if row["reason"] != "matched":
                replacements = [dict(v, result=difference(number(actual["value"]),
                                     list(map(number, v["bounds"])))) for v in row["versions"]]
                changes.append(dict(reason="matched", versions=replacements))
            for change in (dict(period="unknown"), dict(date=actual["date"]),
                           dict(result=["point", "999999"]), dict(line=-1)):
                changes.append(dict(versions=[{**item, **change}, *tail]))
        for change in changes:
            mutated = rows[:pos] + [{**row, **change}] + rows[pos + 1:]
            reject(comparisons, {**report, "rows": mutated}, *basis)
            total += 1
    batch(pairs, *args)
    comparisons(report, *basis)
    print(f"本批拒收 {total} 项，历史拒收 {tested} 项。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--probes", action="store_true")
    parser.add_argument("--manifest-sha256", required=True, help="取自独立交接的本批清单摘要")
    parser.add_argument("--early-manifests", nargs=2, help="仅 R13、R14，依次取 R2、R3 独立回执")
    options = parser.parse_args()
    try:
        review([r.resolve(strict=True) for r in options.roots], options.probes,
               options.manifest_sha256, options.early_manifests)
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, IndexError, AttributeError) as err:
        raise SystemExit(f"拒收，须在受控本机核对 {type(err).__name__}。") from None
