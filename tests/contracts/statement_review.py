"""按独立回执离线核验四季损益。输入和结论仅供受控审查。"""

import argparse
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from jsonschema import FormatChecker

from cash_review import archive, batch, business_parent, local, reject, research_code, time
from disclosure_research import ARTICLE, FAULT, envelope, manifest, sources
from selection_research import digest, load_batch, require_refs
from upstream_research import ET, check, controlled, rules


def anchors(roots, expected, index_digest, prior):
    """索引绑定 R3–14 原版。其他清单另取受控回执，拒绝由待验目录自签。"""
    n = len(roots)
    check(16 <= n <= 20 and len(set(roots)) == n, "目录顺序或范围错误")
    other = [1, 2, *range(16, n)]
    check(len(prior) == len(other), "缺少前件回执")
    wanted = dict(zip(other, prior))
    wanted[n] = expected
    root = roots[14]
    payload = controlled(root, "SHA256SUMS")
    check(digest(payload) == index_digest, "索引回执不符")
    names = {"逐季索引.json", "四季研究证据索引.md"}
    for line in payload.decode().splitlines():
        value, name = line.split("  ", 1)
        check(name in names and digest(controlled(root, name)) == value, "索引文件不符")
        names.remove(name)
    check(not names, "索引缺件")
    data = local(root, "逐季索引.json")
    check(data["version"] == "Q02-R15-01" and data["scope"] == "LOCAL_QA_INDEX_ONLY"
          and data["approved_business_use"] is False, "索引用途不符")
    for i in range(3, 15):
        src = data["batches"][str(i)]
        check(src["clearance"] == ("REVIEW_PENDING" if i > 12 else "OFFLINE_REVIEW_ONLY"),
              "不可回写初始审核状态")
        wanted[i] = src["manifest_sha256"]
    for i, value in wanted.items():
        check(digest(controlled(roots[i - 1], "SHA256SUMS")) == value, "清单或顺序不符")
    periods = {}
    for company in data["issuers"]:
        symbol = company["symbols"][0]
        quarters = company["quarters"]
        ends = {q["end"] for q in quarters}
        check(symbol not in periods and len(ends) == len(quarters) == 4, "重复主体或季末")
        periods[symbol] = ends
    return periods, time(data["indexed_at"])


def parent_ready(parent, messages, schemas):
    run = f"Q02-R{parent}"
    articles, gaps = {}, []
    for key, (msg, payload) in messages.items():
        kind = msg["message_type"]
        check(kind in (ARTICLE, FAULT), "父批类型越界")
        envelope(key, msg, payload, schemas, run, business_parent(parent), kind)
        check(msg["versions"] == dict(code=research_code(parent), data=key,
              prompt="D10-D48-" + run, model=None, factor=None,
              parameter="D16-D48-RESEARCH-ONLY", rules=run + "-01"), "父批版本不符")
        if kind == ARTICLE:
            articles[msg["message_id"]] = time(msg["effective_from"])
        else:
            gaps.append((key, msg, payload))
    check(articles and len(gaps) == 1, "父批必须有唯一缺口")
    key, msg, gap = gaps[0]
    require_refs(msg, list(articles))
    check(key == f"R{parent}-Gap@1" == gap["incident_id"] + "@1"
          and sorted(gap["affected_refs"]) == sorted(articles)
          and gap["scope"] == "batch" and gap["state"] == "gap" and not gap["was_tripped"]
          and all(gap[k] is None for k in ("recovery_ref", "mu_approval_ref", "notified_at",
                                          "last_valid_at", "latency_ms"))
          and gap["reason_codes"] == msg["reason_codes"] == [
              "UNVERIFIED_TRADING_STATUS", "PARTIAL_COVERAGE", "COMPANY_AND_SCORE_NOT_APPROVED"]
          and max(articles.values()) <= time(gap["detected_at"]) == time(msg["as_of"])
          <= time(msg["effective_from"]), "父批缺口或时点不符")
    return time(msg["effective_from"])


def registration(indexed, parent_end, first):
    # 同一批内最早的登记也要满足先后顺序。允许并行研读。
    check(max(indexed, parent_end) <= first, "早于父批或索引登记")


def amount(number):
    if number is None:
        return None
    check(type(number) in (int, float), "金额类型错误")
    value = Decimal(str(number))
    check(value.is_finite(), "非有限金额")
    return value


def percent(value, base):
    if value is not None and base is not None and base > 0:
        return format(value * 100 / base, ".2f")
    return None


def validate_amounts(line, held):
    sales, prior, cost, gross, op = [amount(line[k]) for k in
                                     ("revenue", "prior", "cost", "gross", "operating")]
    for basis, value in ((line["gross_basis"], gross), (line["op_basis"], op)):
        check(basis in ("direct", "derived", "missing") and (basis == "missing") == (value is None),
              "原列、推算与缺口冲突")
    if line["gross_basis"] == "derived":
        check(sales is not None and cost is not None and sales - cost == gross,
              "合并口径差额不符")
    if line["op_basis"] == "derived":
        check(len(line["urls"]) >= 2, "累计推算缺来源")
    change = None if held or sales is None or prior is None else sales - prior
    return percent(change, prior), percent(gross, sales), percent(op, sales)


def projection(lines, report):
    # 已经由独立清单固定的原列、版本及人工可比性判断。三项比率另算。
    flags = [row["comparison_held"] for row in report["rows"]]
    return digest(json.dumps([lines, flags], sort_keys=True).encode())


def reconcile(lines, report, index, pairs, periods, ready, baseline):
    check(set(report) == {"scope", "measured_at", "rows", "supplementary_refs"}
          and report["scope"] == "QA_ONLY", "复算用途或字段不符")
    measured = time(report["measured_at"])
    check(ready <= measured <= datetime.now(ET), "复算时间倒置或尚未发生")
    urls = {row["url"]: ref for ref, row in index.items()}
    symbols = {row["symbol"] for row in index.values()}
    expected = {(s, end) for s in symbols for end in periods[s]}
    used = set()
    check(len(lines) == len(report["rows"]) == len(expected) > 0, "季数不符")
    for line, row in zip(lines, report["rows"]):
        check(set(line) == {"symbol", "end", "unit", "revenue", "prior", "operating", "cost",
                            "gross", "op_basis", "gross_basis", "note", "urls"}, "季度字段不符")
        symbol, end = line["symbol"], line["end"]
        check((symbol, end) in expected and line["unit"] in ("USD", "千美元", "百万美元")
              and line["note"].strip(), "主体、期间或单位不符")
        expected.remove((symbol, end))
        refs = [urls[u] for u in line["urls"]]
        check(len(refs) == len(set(refs)) > 0, "缺引用或重复引用")
        used.update(refs)
        for key in refs:
            item = index[key]
            check(item["symbol"] == symbol and date.fromisoformat(end)
                  <= time(item["seen_at"]).date(), "跨主体或未来季度")
        last = max((pairs[k][0]["effective_from"] for k in refs), key=time)
        held = row["comparison_held"]
        check(type(held) is bool and time(last) <= measured, "比较状态或可用时间错误")
        growth, gm, om = validate_amounts(line, held)
        check(row == dict(symbol=symbol, end=end, refs=refs, ready_at=last,
                          yoy_pct=growth, gross_margin_pct=gm, operating_margin_pct=om,
                          comparison_held=held), "复算、引用或就绪时点不符")
    check(not expected and report["supplementary_refs"] == sorted(set(index) - used),
          "缺季度或未说明的附加来源")
    check(projection(lines, report) == baseline, "已核输入发生变动")


def probe(pairs, gap, batch_args, lines, report, args):
    key = next(iter(batch_args[0]))
    edits = [(key, 0, "is_shadow", True), (key, 0, "consumer", "skill3"),
             (key, 0, "parent_run_id", "Q02-R15"), (key, 1, "admission", "evidence"),
             (gap, 0, "depends_on", []), (gap, 0, "parent_run_id", "Q02-R15"),
             (gap, 1, "affected_refs", []), (gap, 1, "state", "cleared")]
    for ref, part, name, value in edits:
        changed = list(pairs[ref])
        check(changed[part][name] != value, "无效探针")
        changed[part] = dict(changed[part], **{name: value})
        reject(batch, {**pairs, ref: changed}, *batch_args)
    reject(reconcile, lines, dict(report, scope="READY"), *args)
    reject(reconcile, lines, dict(report, rows=report["rows"][:-1]), *args)
    total = len(edits) + 2
    for i, line in enumerate(lines):
        changes = [dict(unit="other"), dict(end="1900-01-01"), dict(urls=[]),
                   dict(urls=line["urls"] * 2), dict(revenue=True),
                   dict(gross_basis="missing" if line["gross"] is not None else "derived"),
                   dict(op_basis="missing" if line["operating"] is not None else "direct"),
                   dict(cost=1 if line["cost"] is None else line["cost"] + 1)]
        for diff in changes:
            reject(reconcile, lines[:i] + [{**line, **diff}] + lines[i + 1:], report, *args)
        rows = report["rows"]
        for name in ("refs", "ready_at", "comparison_held", "gross_margin_pct",
                     "operating_margin_pct", "yoy_pct"):
            mutated = rows[:i] + [{**rows[i], name: "invalid"}] + rows[i + 1:]
            reject(reconcile, lines, dict(report, rows=mutated), *args)
        total += len(changes) + 6
    batch(pairs, *batch_args)
    reconcile(lines, report, *args)
    return total


def review(roots, probes, expected, index_digest, prior):
    periods, indexed = anchors(roots, expected, index_digest, prior)
    selection = local(roots[2], "方向确认.json")
    check(selection["scope"] == "research_only" and selection["selection_by"] == "Mu"
          and selection["future_selector"] == "professional_supervisor"
          and all(selection[k] is False for k in
                  ("company_approved", "score_approved", "milestone_approved")), "授权不符")
    root = roots[-1]
    listed = manifest(root, {"登记索引.json", "记录核查/损益复算.json", "四季损益核查.md"})
    index = local(root, "登记索引.json")
    check({row["source_file"] for row in index.values()} <= listed, "来源未入清单")
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schemas = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schemas["envelope"] = rules("communicate/envelope", checker)
    pairs = load_batch(root)
    raw = sources(root, index)
    history, tested = archive(roots[:-1], raw, schemas, probes, index_digest=index_digest)
    batch_args = (index, raw, history, selection, schemas, len(roots))
    gap = batch(pairs, *batch_args)
    ready = time(pairs[gap][0]["effective_from"])
    parent = 14 if len(roots) == 16 else len(roots) - 1
    previous = load_batch(roots[parent - 1])
    parent_end = parent_ready(parent, previous, schemas)
    first = min(time(pairs[key][0]["as_of"]) for key in index)
    registration(indexed, parent_end, first)
    report = local(root / "记录核查", "损益复算.json")
    folder = root / "研究"
    tables = sorted(folder.glob("*季表.json"))
    check(len(tables) == len({v["symbol"] for v in index.values()}), "季表数量不符")
    lines = []
    for table in tables:
        check(str(table.relative_to(root)) in listed, "季表未入清单")
        items = local(folder, table.name)
        check(len(items) == 4 and len({(x["symbol"], x["unit"]) for x in items}) == 1,
              "表内混入其他主体、单位或缺季")
        lines.extend(sorted(items, key=lambda x: x["end"]))
    args = (index, pairs, periods, ready, projection(lines, report))
    reconcile(lines, report, *args)
    print(f"核对 {len(index)} 份登记、{len(lines)} 季。仅供 QA。")
    if probes:
        count = probe(pairs, gap, batch_args, lines, report, args)
        boundary = max(indexed, parent_end)
        registration(indexed, parent_end, boundary)
        reject(registration, indexed, parent_end, boundary - timedelta(microseconds=1))
        reject(registration, indexed, first + timedelta(microseconds=1), first)
        ref = f"R{parent}-Gap@1"
        msg, fault = previous[ref]
        reject(parent_ready, parent, {k: v for k, v in previous.items() if k != ref}, schemas)
        reject(parent_ready, parent, dict(previous, **{ref: (dict(msg, run_id="Q02-R15"), fault)}),
               schemas)
        for edit in (dict(state="cleared"), dict(affected_refs=fault["affected_refs"] * 2),
                     dict(affected_refs=fault["affected_refs"][:-1])):
            reject(parent_ready, parent, {**previous, ref: (msg, {**fault, **edit})}, schemas)
        count += 7
        print(f"本批拒收 {count} 项，历史拒收 {tested} 项。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--probes", action="store_true")
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--prior-manifests", nargs="+", required=True,
                        help="依次提供 R1、R2 以及 R16 起至本批前一批的独立清单摘要")
    options = parser.parse_args()
    try:
        review([r.resolve(strict=True) for r in options.roots], options.probes,
               options.manifest_sha256, options.index_sha256, options.prior_manifests)
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, IndexError, AttributeError) as err:
        raise SystemExit(f"拒收，须在受控本机核对 {type(err).__name__}。") from None
