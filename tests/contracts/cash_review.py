"""离线核查受控现金流研究材料。按先后传入从首批起的全部目录。"""

import argparse
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from disclosure_research import ARTICLE, FAULT, PRIOR, VERSIONS, envelope, manifest, sources
from selection_research import digest, load_batch, require_refs
from upstream_research import check, controlled, read, rules, time as as_et


def time(value):
    result = as_et(value)
    check(datetime.fromisoformat(value.replace("Z", "+00:00")).utcoffset()
          == result.utcoffset(), "时刻偏移与纽约不符")
    return result


def wrong_offset(value):
    # 同一瞬间换为错误的季节偏移，排除单纯时序错乱造成的拒收。
    instant = time(value)
    hours = -4 if instant.utcoffset() == timedelta(hours=-5) else -5
    return instant.astimezone(timezone(timedelta(hours=hours))).isoformat()


def local(root, name):
    return read(controlled(root, name))


def research_code(n):
    if 5 <= n <= 8:
        return "Q02-0c7bd3e"
    if 9 <= n <= 14:
        return "Q02-70927c4"
    if 16 <= n <= 20:
        return "Q02-21ab7a1"
    raise ValueError("未核定研究版本")


def business_parent(n):
    # R15 是本机索引，没有业务信封。
    return {2: None, 3: "Q02-R1", 16: "Q02-R14"}.get(n, f"Q02-R{n - 1}")


def fingerprint(m, data):
    return digest(json.dumps([m, data], sort_keys=True).encode())


def prior_message(n, key, m, data, schema, earlier, pinned=None):
    """早期精确时刻只作受控历史指针，不传递证据身份。"""
    check(n >= 2, "未经核定的前件类型")
    run = f"Q02-R{n}"
    parent = business_parent(n)
    check(schema["envelope"].is_valid(m) and schema[ARTICLE].is_valid(data), "前件契约")
    check(m["message_type"] == ARTICLE and m["run_id"] == run
          and m["message_id"] == run + "/" + key and m["parent_run_id"] == parent
          and (m["producer"], m["consumer"], m["status"]) == ("skill1", "qa", "REVIEW_REQUIRED")
          and m["calendar_version"] == "not-applicable-civil-date-ET"
          and not m["is_shadow"] and not m["is_backfill"] and all(m[k] is None for k in
          ("review_ref", "quality_ref", "approval_ref", "valid_until")), "前件身份或用途不符")
    stamps = [time(m[k]) for k in ("as_of", "ingested_at", "generated_at",
                                    "available_at", "effective_from")]
    check(stamps == sorted(stamps) and time(data["first_seen_at"]) <=
          time(data["available_at"]) == stamps[0], "前件时序不符")
    check(data["duplicate_of"] == (min(earlier)[1] if earlier else None),
          "前件必须指向同一网址首次登记")
    if earlier:
        check(max(earlier)[0] <= stamps[0] and data["first_seen_at"] == min(earlier)[2],
              "前件早于依赖或首次观察时间不符")
    exact = data["time_precision"] == "exact"
    if pinned is not None:
        check(exact and fingerprint(m, data) == pinned, "历史指针已变动")
    if exact:
        check(pinned and n in (2, 3) and data["revision"] == 1
              and data["channel"] == "issuer_ir"
              and data["admission"] == ("evidence" if n == 2 else "pending")
              and bool(earlier) == (n == 3)
              and time(data["published_at"]) <= time(data["first_seen_at"]),
              "未获核验的历史时刻")
    else:
        check(data["admission"] == "pending" and data["time_precision"] == "unknown"
              and data["published_at"] is None, "历史准入不符")
    check(data["coverage"] == "partial"
          and data["evidence_level"] == "body" and "pending_relation" not in data
          and data["source_record_ref"] == data["article_id"]
          and key == data["article_id"] + "@" + str(data["revision"]), "前件范围不符")
    revised = data["revision"] == 2
    check(data["revision"] == 1 or (n == 3 and revised), "未核版本")
    require_refs(m, [run + "/" + data["article_id"] + "@1"] if revised else [])
    if run in PRIOR:
        version, reason, missing = PRIOR[run]
        codes = ["SOURCE_ATTRIBUTION_CORRECTED" if revised else reason]
        if exact:
            missing = (["original_wire_time_not_independently_checked"] if n == 2
                       else ["full_document_scope"])
        else:
            codes.append("NO_EXACT_PUBLICATION_TIME")
        if data["duplicate_of"]:
            codes.append("RECHECKED_SOURCE" if n == 3 else "PREVIOUSLY_REGISTERED")
    else:
        version = VERSIONS if n == 4 else dict(VERSIONS, code=research_code(n),
                                               prompt="D10-D48-" + run, rules=run + "-01")
        missing = ["full_document_scope", "published_at"]
        codes = ["RESEARCH_ONLY", "UNKNOWN_PUBLICATION_TIME", "PARTIAL_COVERAGE"]
        if data["duplicate_of"]:
            codes.append("PRIOR_URL")
    check(m["versions"] == dict(version, data=key) and m["reason_codes"] == codes
          and m["missing_fields"] == data["missing_fields"] == missing, "前件版本或缺项不符")


def archive(roots, urls, schema, probes, early=None, *, index_digest=None):
    """本机清单仅验完整性。调用前须与各批独立交接中的摘要比对。"""
    history = defaultdict(list)
    tested = 0
    if early is not None:
        check(len(roots) in (12, 13) and len(early) == 2, "历史复验越界")
        for root, expected in zip(roots[1:3], early):
            check(digest(controlled(root, "SHA256SUMS")) == expected, "早期独立清单不符")
    for n, root in enumerate(roots, 1):
        if n == 15:
            check(15 <= len(roots) <= 19 and index_digest
                  and digest(controlled(root, "SHA256SUMS")) == index_digest
                  and all(not (root / d).exists() and not (root / d).is_symlink()
                          for d in ("communicate", "records")), "索引不可作为业务批次")
            continue
        required = {"方向确认.json"} if n == 3 else set()
        manifest(root, required)
        for key, (m, record) in load_batch(root).items():
            check(m["run_id"] == f"Q02-R{n}" and m["message_id"] == m["run_id"] + "/" + key,
                  "历史批次顺序或身份不符")
            if record.get("source_url") in urls:
                earlier = history[record["source_url"]]
                pinned = None
                if early and n in (2, 3):
                    original = local(root / "records", key + ".json")
                    if original["time_precision"] == "exact":
                        pinned = fingerprint(local(root / "communicate", key + ".json"), original)
                prior_message(n, key, m, record, schema, earlier, pinned)
                if probes:
                    for change in (dict(is_shadow=True), dict(is_backfill=True),
                                   dict(parent_run_id=f"Q02-R{n}"), dict(consumer="skill3"),
                                   dict(versions=dict(m["versions"], rules="wrong")),
                                   dict(effective_from=wrong_offset(m["effective_from"])),
                                   dict(valid_until=m["available_at"]), dict(missing_fields=[])):
                        reject(prior_message, n, key, {**m, **change}, record, schema, earlier, pinned)
                        tested += 1
                    changes = [dict(duplicate_of=m["message_id"]),
                               dict(duplicate_of="Q02-R9/future@1")]
                    if pinned:
                        reject(prior_message, n, key, m, record, schema, earlier)
                        tested += 1
                        changes += [dict(published_at=record["first_seen_at"]),
                                    dict(published_at=(time(record["published_at"])
                                                       - timedelta(minutes=1)).isoformat()),
                                    dict(admission="pending" if n == 2 else "evidence")]
                    if earlier:
                        other = next((group for url, group in history.items()
                                      if url != record["source_url"] and group), None)
                        if other:
                            changes.append(dict(duplicate_of=other[0][1]))
                        changes.append(dict(first_seen_at=record["available_at"]))
                    for change in changes:
                        check(any(record[k] != v for k, v in change.items()), "历史探针未生效")
                        reject(prior_message, n, key, m, {**record, **change}, schema, earlier, pinned)
                        tested += 1
                earlier.append((time(m["effective_from"]), m["message_id"], record["first_seen_at"]))
    return history, tested


def trace(m, data, row, source, history, selection):
    name, raw = source
    url = row["url"]
    addr = urlsplit(url)
    check(addr.scheme == "https" and addr.hostname and not addr.username
          and not addr.password and raw["url"] == url == data["source_url"], "原件地址不符")
    if raw["channel"] == "SEC EDGAR":
        parts = addr.path.split("/")
        check(addr.netloc == "www.sec.gov" and parts[1:4] == ["Archives", "edgar", "data"]
              and len(parts) == 7 and parts[4].isdigit() and parts[5].isdigit()
              and len(parts[5]) == 18 and row["accession"] == parts[5], "申报组不符")
    else:
        check(raw["channel"] == "issuer_ir" and row["accession"] is None, "来源类型不符")
    check(row["sha256"] == m["snapshot_hash"] and row["source_file"] == name
          and row["symbol"] == raw["symbol"] and raw["locator"].strip()
          and raw["facts"] and raw["gap"].strip(), "缺原件或核对范围")
    seen = time(row["seen_at"])
    prior = sorted(history.get(url, []))
    origin = prior[0][1] if prior else None
    first = min((t for _, _, t in prior), default=raw["seen_at"], key=time)
    check(not prior or prior[-1][0] <= seen, "早于前件")
    check([key for _, key, _ in prior] == row["history_refs"]
          and row["prior_url_ref"] == data["duplicate_of"] == origin
          and first == row["first_seen_at"] == data["first_seen_at"]
          and raw["seen_at"] == row["seen_at"] and time(selection["recorded_at"])
          <= seen <= time(data["available_at"]), "重读来源或时序不符")
    codes = ["RESEARCH_ONLY", "UNKNOWN_PUBLICATION_TIME", "PARTIAL_COVERAGE"]
    if prior:
        codes.append("PRIOR_URL")
    check(m["reason_codes"] == codes and data["source_record_ref"] == data["article_id"]
          and data["coverage"] == "partial" and data["time_precision"] == "unknown"
          and data["missing_fields"] == ["full_document_scope", "published_at"]
          and data["evidence_level"] == "body" and data["credibility"] == "official"
          and data["translated_title"] is None and "pending_relation" not in data,
          "研究范围被改写")
    opinions = [dict(speaker=raw["publisher"], opinion=s) for s in raw["opinions"]]
    check(all(data[k] == raw[k] for k in ("publisher", "title", "channel", "facts", "published_at"))
          and data["published_text"] == raw["date_text"] and data["attributed_opinions"] == opinions
          and data["domains"] == [selection["subsector"], raw["role"]]
          and data["claim_type"] == ("mixed" if opinions else "fact")
          and data["summary"] == " ".join(raw["facts"]), "内容与原件不符")


def batch(pairs, index, raw, history, selection, schema, n):
    inputs, gaps = {}, []
    run = f"Q02-R{n}"
    for ref, (m, record) in pairs.items():
        kind = ARTICLE if ref in index else FAULT
        envelope(ref, m, record, schema, run, business_parent(n), kind)
        for field in ("as_of", "ingested_at", "generated_at", "available_at", "effective_from"):
            time(m[field])
        check(m["versions"] == dict(code=research_code(n), data=ref,
              prompt="D10-D48-" + run, model=None, factor=None,
              parameter="D16-D48-RESEARCH-ONLY", rules=run + "-01"), "非本批研究版本")
        if kind == ARTICLE:
            row = index[ref]
            trace(m, record, row, raw[row["url"]], history, selection)
            inputs[m["message_id"]] = time(m["effective_from"])
        else:
            gaps.append((ref, m, record))
    check(len(gaps) == 1 and len(inputs) == len(index) > 0,
          "批次版本混用或缺依赖")
    key, m, gap = gaps[0]
    require_refs(m, list(inputs))
    check(key == gap["incident_id"] + "@1" and gap["scope"] == "batch" and gap["state"] == "gap"
          and not gap["was_tripped"] and sorted(gap["affected_refs"]) == sorted(inputs)
          and all(gap[k] is None for k in ("recovery_ref", "mu_approval_ref", "notified_at",
                                          "last_valid_at", "latency_ms"))
          and gap["reason_codes"] == m["reason_codes"] == [
              "UNVERIFIED_TRADING_STATUS", "PARTIAL_COVERAGE", "COMPANY_AND_SCORE_NOT_APPROVED"]
          and max(inputs.values()) <= time(gap["detected_at"]) == time(m["as_of"]),
          "缺口状态或时点不符")
    return key


def quarters(lines, audit, raw):
    rows = []
    keys = set()
    scales = {"USD": Decimal("0.000001"), "千美元": Decimal("0.001"), "百万美元": Decimal(1)}
    for line in lines:
        key = line["symbol"], line["end"]
        check(key not in keys and line["note"].strip() and line["urls"]
              and len(line["urls"]) == len(set(line["urls"])), "重复或缺源季度")
        keys.add(key)
        for url in line["urls"]:
            source = raw[url][1]
            check(source["symbol"] == key[0]
                  and date.fromisoformat(key[1]) <= time(source["seen_at"]).date()
                  and time(source["seen_at"]) <= time(audit["measured_at"]), "主体或期间不符")
        scale = scales[line["unit"]]
        values = [line[k] for k in ("ocf", "capex", "sbc", "revenue")]
        check(all(x is None or type(x) in (int, float) and Decimal(str(x)).is_finite()
                  for x in values), "金额无效")
        ocf, purchases, sbc, revenue = [None if v is None else Decimal(str(v)) * scale
                                       for v in values]
        delta = None if ocf is None or purchases is None else str(ocf - purchases)
        ratio = None if sbc is None or revenue is None or revenue <= 0 else f"{sbc * 100 / revenue:.2f}"
        rows.append(dict(symbol=key[0], end=key[1], ocf_less_disclosed_purchases=delta,
                         sbc_percent=ratio))
    check(rows and audit["scope"] == "QA_ONLY" and audit["unit"] == "百万美元"
          and rows == audit["rows"], "季度复算或数据用途不符")


def reject(fn, *args):
    try:
        fn(*args)
    except (ValueError, KeyError, IndexError):
        return
    raise ValueError("异常未拦截")


def review(roots, probes):
    check(5 <= len(roots) <= 8 and len(set(roots)) == len(roots), "须从首批传至本次核查批次")
    root = roots[-1]
    selection = local(roots[2], "方向确认.json")
    check(selection["scope"] == "research_only" and selection["selection_by"] == "Mu"
          and selection["future_selector"] == "professional_supervisor"
          and all(selection[k] is False for k in (
              "company_approved", "score_approved", "milestone_approved")), "授权不符")
    listed = manifest(root, {"登记索引.json", "记录核查/季表复算.json"})
    index = local(root, "登记索引.json")
    check({row["source_file"] for row in index.values()} <= listed, "底稿未列入清单")
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schema = {k: rules(k.replace(".", "/"), checker) for k in (ARTICLE, FAULT)}
    schema["envelope"] = rules("communicate/envelope", checker)
    pairs = load_batch(root)
    raw = sources(root, index)
    prior, tested = archive(roots[:-1], raw, schema, probes)
    args = (index, raw, prior, selection, schema, len(roots))
    gap = batch(pairs, *args)
    folder = root / "研究"
    audit_dir = root / "记录核查"
    check(not folder.is_symlink() and not audit_dir.is_symlink(), "异常目录")
    audit = local(audit_dir, "季表复算.json")
    check(time(audit["measured_at"]) >= time(pairs[gap][0]["effective_from"]), "复算早于登记")
    lines = []
    for path in sorted(folder.glob("*季表.json")):
        check(str(path.relative_to(root)) in listed, "季表未列入清单")
        lines.extend(sorted(local(folder, path.name), key=lambda x: (x["symbol"], x["end"])))
    quarters(lines, audit, raw)
    print(f"待核材料 {len(index)}，复算 {len(lines)} 季，仍阻断。")
    if probes:
        ref = next(iter(index))
        repeated = next((k for k, v in index.items() if v["history_refs"]), None)
        edits = [(ref, 0, "is_shadow", True), (ref, 0, "consumer", "skill3"),
                 (ref, 0, "as_of", wrong_offset(pairs[ref][0]["as_of"])),
                 (ref, 0, "versions", {**pairs[ref][0]["versions"], "code": "wrong"}),
                 (ref, 1, "admission", "evidence"), (ref, 1, "missing_fields", []),
                 (gap, 0, "depends_on", []), (gap, 1, "affected_refs", []),
                 (gap, 1, "state", "cleared")]
        if repeated:
            edits.append((repeated, 1, "duplicate_of", None))
        for key, part, field, value in edits:
            item = list(pairs[key])
            check(item[part][field] != value, "探针未生效")
            item[part] = {**item[part], field: value}
            reject(batch, {**pairs, key: item}, *args)
        reject(quarters, lines + [lines[0]], audit, raw)
        reject(quarters, lines, {**audit, "scope": "READY"}, raw)
        reject(quarters, lines, {**audit, "rows": audit["rows"][1:]}, raw)
        reject(quarters, [{**lines[0], "urls": []}] + lines[1:], audit, raw)
        batch(pairs, *args)
        quarters(lines, audit, raw)
        print(f"本批拒收 {len(edits) + 4} 项，历史拒收 {tested} 项。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--probes", action="store_true")
    options = parser.parse_args()
    try:
        review([r.resolve(strict=True) for r in options.roots], options.probes)
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, IndexError, AttributeError) as err:
        raise SystemExit(f"拒收，须在受控本机核对 {type(err).__name__}。") from None
