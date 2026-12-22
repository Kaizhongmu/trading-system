"""只读复核 Q02-R4 待核披露及普通缺口。前两批仅供查重。"""

import argparse
import re
from pathlib import Path

from jsonschema import FormatChecker

from selection_research import digest, load_batch, require_refs
from upstream_research import check, controlled, read, rules, time


ARTICLE = "news.article"
FAULT = "communicate.fault"
ROUTES = {ARTICLE: ("skill1", "qa", "REVIEW_REQUIRED"),
          FAULT: ("skill3", "coordinator", "BLOCKED")}
VERSIONS = dict(code="Q02-b5eda58", prompt="D10-D48-Q02-R4", model=None,
                factor=None, parameter="D16-D48-RESEARCH-ONLY", rules="Q02-R4-01")
PRIOR = {
    "Q02-R3": (dict(code="Q02-af1022d", prompt="D10-D48-Q02-R3", model=None, factor=None,
                    parameter="D16-D48-RESEARCH-ONLY", rules="Q02-R3-01-02"),
               "REGISTRATION_ONLY", ["full_document_scope", "published_at"]),
    "Q02-R2": (dict(code="Q02-177de84", prompt="D10-D11-Q02-R2", model=None, factor=None,
                    parameter="Q02-SRC01-four-period-review", rules="Q02-R1-F01-Q07"),
               "FINANCIAL_FACT_CHECK_ONLY", ["published_at"]),
}


def manifest(root, required):
    """清单摘要须先与独立技术回执核对。这里只验列名和逐件字节。"""
    listed = set()
    for line in controlled(root, "SHA256SUMS").decode().splitlines():
        expected, name = line.split("  ", 1)
        path = Path(name)
        check(not path.is_absolute() and ".." not in path.parts and name == str(path)
              and name not in listed and path.name, "异常清单条目")
        folder = root
        for part in path.parts[:-1]:
            folder = folder / part
            check(folder.is_dir() and not folder.is_symlink(), "异常清单目录")
        check(digest(controlled(folder, path.name)) == expected, "文件与清单不符")
        listed.add(name)
    messages = {str(p.relative_to(root)) for kind in ("communicate", "records")
                for p in (root / kind).glob("*.json")}
    check(messages and messages | required <= listed, "受验材料未在清单中")
    return listed


def envelope(ref, m, data, schemas, run, parent, kind):
    check(schemas["envelope"].is_valid(m) and schemas[kind].is_valid(data), "契约不符")
    check(m["message_type"] == kind
          and (m["producer"], m["consumer"], m["status"]) == ROUTES[kind], "路由不符")
    check(m["run_id"] == run and m["parent_run_id"] == parent
          and m["message_id"] == run + "/" + ref and m["versions"]["data"] == ref
          and m["calendar_version"] == "not-applicable-civil-date-ET", "批次或版本不符")
    check(not m["is_backfill"] and not m["is_shadow"] and all(m[k] is None for k in
          ("approval_ref", "quality_ref", "review_ref", "valid_until")), "仅供核查")
    check(m["missing_fields"] == data.get("missing_fields", []), "缺项不一致")
    stamps = [time(m[k]) for k in ("as_of", "ingested_at", "generated_at",
                                    "available_at", "effective_from")]
    check(stamps == sorted(stamps), "信封时序倒置")
    if kind == ARTICLE:
        require_refs(m, [])
        check(ref == data["article_id"] + "@1" and data["revision"] == 1
              and data["admission"] == "pending" and data["published_at"] is None
              and "published_at" in data["missing_fields"]
              and time(data["first_seen_at"]) <= time(data["available_at"]) == stamps[0],
              "待核材料身份或时序不符")
        if run in PRIOR:
            versions, reason, missing = PRIOR[run]
            check(m["versions"] == dict(versions, data=ref)
                  and m["reason_codes"] == [reason, "NO_EXACT_PUBLICATION_TIME"]
                  and m["missing_fields"] == missing
                  and data["source_record_ref"] == data["article_id"]
                  and data["duplicate_of"] is None and data["time_precision"] == "unknown"
                  and data["coverage"] == "partial" and data["evidence_level"] == "body",
                  "前序出处或原用途不符")


def prior_urls(previous, earlier, urls, schemas, probes):
    # 从原件反查，不以本批自行填报的前序编号决定查重范围。
    origins = {}
    for root, run, parent in ((previous, "Q02-R3", "Q02-R1"), (earlier, "Q02-R2", None)):
        for ref, (m, data) in load_batch(root).items():
            url = data.get("source_url")
            if url in urls:
                envelope(ref, m, data, schemas, run, parent, ARTICLE)
                if probes:
                    for edit in ({"versions": dict(m["versions"], rules="unverified")},
                                 {"reason_codes": ["RESEARCH_ONLY"]},
                                 {"parent_run_id": "Q02-R4"}):
                        try:
                            envelope(ref, {**m, **edit}, data, schemas, run, parent, ARTICLE)
                        except ValueError:
                            continue
                        raise ValueError("前序探针误放行")
                check(url not in origins, "前序原件有歧义")
                origins[url] = (m["message_id"], data["first_seen_at"], time(m["effective_from"]))
    return origins


def sources(root, index):
    rows = {}
    for name in {row["source_file"] for row in index.values()}:
        path = Path(name)
        check(not path.is_absolute() and len(path.parts) == 2 and ".." not in path.parts
              and path.suffix == ".json", "底稿路径无效")
        folder = root / path.parent
        check(folder.is_dir() and not folder.is_symlink(), "异常底稿目录")
        for row in read(controlled(folder, path.name)):
            check(row["url"] not in rows, "重复底稿")
            rows[row["url"]] = (name, row)
    check(len(index) == len(rows) and {x["url"] for x in index.values()} == set(rows),
          "底稿和索引不一一对应")
    return rows


def article(m, data, row, source, origins, selection):
    name, raw = source
    url = row["url"]
    match = re.fullmatch(r"https://www[.]sec[.]gov/Archives/edgar/data/[0-9]+/([0-9]{18})/[\w.-]+[.]html?", url)
    check(match and match[1] == row["accession"] and data["source_url"] == url
          and row["sha256"] == m["snapshot_hash"] and row["source_file"] == name
          and row["symbol"] == raw["symbol"] and raw["locator"].strip(), "索引不符")
    check(data["source_record_ref"] == data["article_id"] and data["channel"] == "SEC EDGAR"
          and data["credibility"] == "official" and data["translated_title"] is None
          and data["coverage"] == "partial" and data["time_precision"] == "unknown"
          and data["evidence_level"] == "body" and "pending_relation" not in data
          and set(data["missing_fields"]) == {"full_document_scope", "published_at"},
          "待核状态或缺项不符")
    opinions = [dict(speaker=raw["publisher"], opinion=item) for item in raw["opinions"]]
    check(all(data[k] == raw[k] for k in ("publisher", "title", "channel", "facts", "published_at"))
          and data["claim_type"] == ("mixed" if opinions else "fact")
          and data["domains"] == [selection["subsector"], raw["role"]]
          and data["published_text"] == raw["date_text"] and data["attributed_opinions"] == opinions
          and data["summary"] == " ".join(raw["facts"]), "内容或归因与底稿不符")
    prior, first, ready = origins.get(url, (None, row["seen_at"], None))
    seen = time(row["seen_at"])
    codes = {"RESEARCH_ONLY", "UNKNOWN_PUBLICATION_TIME", "PARTIAL_COVERAGE"}
    if prior:
        check(ready <= seen, "重读早于前件")
        codes.add("PRIOR_URL")
    check(data["duplicate_of"] == row["prior_url_ref"] == prior and set(m["reason_codes"]) == codes
          and data["first_seen_at"] == row["first_seen_at"] == first
          and raw["seen_at"] == row["seen_at"] and time(selection["recorded_at"]) <= seen
          <= time(data["available_at"]) == time(m["as_of"]), "重读来源或可知时间不符")


def review(pairs, index, rows, origins, selection, schemas):
    inputs = {}
    gaps = []
    for ref, (m, data) in pairs.items():
        kind = ARTICLE if ref in index else FAULT
        envelope(ref, m, data, schemas, "Q02-R4", "Q02-R3", kind)
        check(m["versions"] == dict(VERSIONS, data=ref), "非本批研究版本")
        if kind == ARTICLE:
            row = index[ref]
            article(m, data, row, rows[row["url"]], origins, selection)
            inputs[m["message_id"]] = time(m["effective_from"])
        else:
            gaps.append((ref, m, data))
    check(len(gaps) == 1 and len(inputs) == len(index) > 0, "缺登记或阻断")
    ref, m, gap = gaps[0]
    require_refs(m, list(inputs))
    check(ref == gap["incident_id"] + "@1" and gap["scope"] == "batch"
          and gap["state"] == "gap" and gap["was_tripped"] is False
          and all(gap[k] is None for k in ("recovery_ref", "mu_approval_ref", "notified_at",
                                          "last_valid_at", "latency_ms"))
          and gap["reason_codes"] == m["reason_codes"] and set(m["reason_codes"]) == {
              "UNVERIFIED_TRADING_STATUS", "IDENTITY_CONFLICT", "PARTIAL_COVERAGE",
              "COMPANY_AND_SCORE_NOT_APPROVED"}
          and sorted(gap["affected_refs"]) == sorted(inputs)
          and max(inputs.values()) <= time(gap["detected_at"]) == time(m["as_of"]),
          "普通缺口的状态、依赖或截止不符")
    return ref


def audit(batch, previous, earlier, probes=False):
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺格式检查依赖")
    schemas = {k: rules(k.replace(".", "/"), checker) for k in ROUTES}
    schemas["envelope"] = rules("communicate/envelope", checker)
    listed = manifest(batch, {"登记索引.json"})
    manifest(previous, {"方向确认.json"})
    manifest(earlier, set())
    pairs = load_batch(batch)
    index = read(controlled(batch, "登记索引.json"))
    check({row["source_file"] for row in index.values()} <= listed, "底稿未列入清单")
    rows = sources(batch, index)
    origins = prior_urls(previous, earlier, rows, schemas, probes)
    selection = read(controlled(previous, "方向确认.json"))
    check(selection["scope"] == "research_only" and selection["selection_by"] == "Mu"
          and selection["future_selector"] == "professional_supervisor"
          and all(selection[k] is False for k in
          ("company_approved", "score_approved", "milestone_approved")), "授权不符")
    args = (index, rows, origins, selection, schemas)
    gap = review(pairs, *args)
    print(f"待核 {len(index)}，其中重读 {len(origins)}。普通缺口依赖完整，仍阻断。")
    if probes:
        key = next(k for k in index if index[k]["url"] in origins)
        edits = [(key, 0, "consumer", "skill3"), (key, 0, "is_shadow", True),
                 (key, 1, "available_at", pairs[gap][0]["available_at"]),
                 (key, 1, "duplicate_of", None), (key, 1, "missing_fields", ["published_at"]),
                 (gap, 0, "depends_on", []), (gap, 1, "affected_refs", [pairs[key][0]["message_id"]]),
                 (gap, 0, "status", "READY"), (gap, 1, "state", "cleared")]
        for ref, part, field, value in edits:
            trial = list(pairs[ref])
            check(trial[part][field] != value, "探针未改值")
            trial[part] = dict(trial[part], **{field: value})
            try:
                review({**pairs, ref: trial}, *args)
            except ValueError:
                continue
            raise ValueError("异常误放行")
        review(pairs, *args)
        print(f"拒收探针本批 {len(edits)} 项、前序 {3 * len(origins)} 项及原件复验通过。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("batch", "previous", "earlier"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--probes", action="store_true")
    options = parser.parse_args()
    try:
        audit(options.batch.resolve(strict=True), options.previous.resolve(strict=True),
              options.earlier.resolve(strict=True), options.probes)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, IndexError, AttributeError) as err:
        raise SystemExit(f"拒收。请在受控本机核对 {type(err).__name__}。") from None
