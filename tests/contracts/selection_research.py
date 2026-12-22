"""手工选择后的只读复核。只适用于 Q02-R3 的隔离研究，不是通用收件器。"""

import argparse
import hashlib
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from upstream_research import check, controlled, read, rules, time, verify


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def load_batch(root):
    inbox, payloads = root / "communicate", root / "records"
    for folder in (inbox, payloads):
        check(folder.is_dir() and not folder.is_symlink(), "异常批次目录")
    files = {p.name for p in inbox.glob("*.json")}
    check(files and files == {p.name for p in payloads.glob("*.json")}, "缺原件或信封")
    all_pairs = {}
    for name in sorted(files):
        msg = read(controlled(inbox, name))
        raw = controlled(payloads, name)
        check(msg["snapshot_hash"] == digest(raw), "摘要错配")
        check(msg["payload_ref"] == "records/" + name, "引用错配")
        all_pairs[Path(name).stem] = (msg, read(raw))
    return all_pairs


def require_refs(msg, dependencies):
    refs = [dep.rsplit("/", 1)[1] for dep in dependencies]
    check(sorted(msg["depends_on"]) == sorted(dependencies), "依赖不全")
    check(sorted(msg["input_snapshot_refs"]) == sorted(refs), "快照版本不符")


def review(pairs, selection, source, trend, decision_ref, schema):
    selection_time = time(selection["recorded_at"])
    check(selection["scope"] == "research_only" and selection["selection_by"] == "Mu"
          and selection["future_selector"] == "professional_supervisor", "研究授权不符")
    check(all(selection[k] is False for k in
              ("company_approved", "score_approved", "milestone_approved")), "越权放行")
    check(trend["rank"] == 1 and selection["selected"] == source["message_id"]
          and selection["snapshot_hash"] == source["snapshot_hash"]
          and selection["category_id"] == trend["category_id"]
          and selection["subsector"] == trend["subsector"], "未绑定本轮选择")
    check(source["consumer"] == "manual_selection" and source["status"] == "REVIEW_REQUIRED"
          and not source["is_shadow"] and not source["is_backfill"], "上游状态不符")
    check(max(time(source[k]) for k in ("available_at", "effective_from", "ingested_at"))
          <= selection_time, "过早选择")
    check(source["valid_until"] is None or selection_time < time(source["valid_until"]),
          "选择过期")
    routes = {
        "news.article": ("skill1", "qa", "REVIEW_REQUIRED"),
        "communicate.change": ("manual_selection", "coordinator", "REVIEW_REQUIRED"),
        "communicate.fault": ("skill3", "coordinator", "BLOCKED"),
    }
    inputs, urls, changes, faults = {}, set(), [], []
    for ref, (m, data) in pairs.items():
        kind = m["message_type"]
        check(kind in routes, "本批不能发送评分或正式消息")
        check(schema["envelope"].is_valid(m) and schema[kind].is_valid(data), "契约不符")
        check((m["producer"], m["consumer"], m["status"]) == routes[kind], "路由或状态不符")
        check(m["parent_run_id"] == source["run_id"] and m["run_id"] == "Q02-R3"
              and m["message_id"] == m["run_id"] + "/" + ref
              and m["versions"]["data"] == ref and m["schema_version"] == "0.1.0", "批次不符")
        check(not m["is_shadow"] and not m["is_backfill"] and not m["approval_ref"]
              and not m["review_ref"] and m["valid_until"] is None, "只供当批核查")
        timeline = [time(m[k]) for k in ("as_of", "ingested_at", "generated_at",
                                         "available_at", "effective_from")]
        check(timeline == sorted(timeline) and selection_time <= timeline[0], "时序不符")
        check(m["reason_codes"] and m["missing_fields"] == data.get("missing_fields", []),
              "缺口说明不符")
        if kind == "communicate.change":
            check(ref == data["change_id"] + "@" + data["version"]
                  and data["kind"] == "direction" and data["decision"] == "preview"
                  and data["requested_by"] == "Mu" and data["effective_session"] is None
                  and data["mu_approval_ref"] is None and data["proposed_ref"] == decision_ref
                  and data["impact"] == ["skill3_research_only"]
                  and time(data["submitted_at"]) == timeline[0], "研究选择不可转正")
            require_refs(m, [source["message_id"]])
            changes.append(m)
        elif kind == "news.article":
            check(ref == data["article_id"] + "@" + str(data["revision"])
                  and data["source_record_ref"] == data["article_id"], "材料版本不符")
            check(time(data["first_seen_at"]) <= time(data["available_at"]) <= timeline[0],
                  "材料晚于截止")
            if data["published_at"] is not None:
                check(time(data["published_at"]) <= time(data["first_seen_at"]), "发布时间倒置")
            else:
                check(data["admission"] == "pending" and "published_at" in data["missing_fields"],
                      "首发缺口未隔离")
            check(data["evidence_level"] == "body" and data["source_url"]
                  and data["source_url"] not in urls, "缺正文或原件重复")
            urls.add(data["source_url"])
        else:
            check(ref == data["incident_id"] + "@1" and data["scope"] == "batch"
                  and data["state"] == "gap" and not data["was_tripped"]
                  and data["reason_codes"] == m["reason_codes"] and not data["mu_approval_ref"]
                  and time(data["detected_at"]) == timeline[0], "普通缺口误作放行或熔断")
            faults.append((m, data))
            continue
        inputs[m["message_id"]] = timeline[-1]
    check(len(changes) == len(faults) == 1 and urls, "缺选择或实际核查记录")
    fault, gap = faults[0]
    require_refs(fault, list(inputs))
    check(set(gap["affected_refs"]) == set(inputs)
          and max(inputs.values()) <= time(fault["as_of"]), "遗漏受影响版本或偷用迟到材料")
    return len(urls)


def check_history(root, pairs, index, schemas):
    old_root = root / "历史"
    check(old_root.is_dir() and not old_root.is_symlink(), "缺历史隔离目录")
    archive = load_batch(old_root)
    review_history(archive, pairs, index, schemas)
    return archive


def review_history(archive, pairs, index, schemas):
    active = {k: pair for k, pair in pairs.items() if pair[0]["message_type"] == "news.article"}
    listing = {row["ref"]: row for row in index["active"]}
    retired = {row["ref"]: row for row in index["history"]}
    check(index["only"] == "QA_ONLY" and len(listing) == len(index["active"])
          and len(retired) == len(index["history"]) and set(active) == set(listing)
          and set(archive) == set(retired), "隔离清单不符")
    revisions = set()
    for k, (m, data) in active.items():
        row = listing[k]
        check(row["use"] == "QA_ONLY" and data["publisher"] == row["publisher"]
              and row["locator"].strip() and row["subject"].strip()
              and data["duplicate_of"] == row["prior_for_dedup_only"]
              and time(data["first_seen_at"]) <= time(row["observed_at"]) <= time(data["available_at"])
              and data["available_at"] == row["available_at"], "观察或发布者与索引不符")
        url = urlsplit(data["source_url"])
        check(url.scheme == "https" and url.netloc and not url.username and not url.password,
              "来源链接无效")
        if data["channel"] == "SEC EDGAR":
            check(url.netloc == "www.sec.gov" and url.path.startswith("/Archives/edgar/data/"),
                  "申报域名或目录不符")
            accession = url.path.split("/")[-2]
            check(len(accession) == 18 and accession.isdigit()
                  and row["unit"] == "SEC/" + accession, "同一申报未归组")
        else:
            check(data["channel"] == "issuer_ir" and row["unit"] == data["source_url"],
                  "发行人原件不符")
        if data["revision"] == 1:
            require_refs(m, [])
            continue
        key = data["article_id"] + "@1"
        check(data["revision"] == 2 and key in archive and key not in revisions, "修订断链")
        revisions.add(key)
        old, previous = archive[key]
        check(schemas["envelope"].is_valid(old) and schemas["news.article"].is_valid(previous)
              and previous["revision"] == 1 and old["run_id"] == m["run_id"]
              and old["message_id"] == m["run_id"] + "/" + key and old["versions"]["data"] == key
              and old["parent_run_id"] == m["parent_run_id"]
              and old["schema_version"] == m["schema_version"] == "0.1.0"
              and old["versions"] == dict(m["versions"], data=key)
              and old["time_zone"] == m["time_zone"] == "America/New_York"
              and old["calendar_version"] == m["calendar_version"]
              and old["is_backfill"] is False and old["is_shadow"] is False
              and old["valid_until"] is None and old["quality_ref"] is None
              and old["missing_fields"] == previous["missing_fields"]
              and old["reason_codes"] and all(code.strip() for code in old["reason_codes"])
              and old["message_type"] == "news.article" and old["producer"] == "skill1"
              and old["consumer"] == "qa" and old["status"] == "REVIEW_REQUIRED"
              and retired[key]["use"] == "HISTORY_ONLY" and retired[key]["sha256"] == old["snapshot_hash"]
              and old["approval_ref"] is None and old["review_ref"] is None, "旧版身份不符")
        require_refs(old, [])
        require_refs(m, [old["message_id"]])
        check(time(previous["first_seen_at"]) <= time(previous["available_at"])
              <= time(old["as_of"]) <= time(old["ingested_at"]) <= time(old["generated_at"])
              <= time(old["available_at"]) <= time(old["effective_from"]) < time(data["available_at"]),
              "修订时序倒置")
        expected = deepcopy(previous)
        expected.update(revision=2, available_at=data["available_at"], publisher=row["publisher"])
        # 只核这次已逐条确认的署名变更。报道引用的第三方不自动改成发布者。
        if previous["attributed_opinions"]:
            check(len(previous["attributed_opinions"]) == 1
                  and previous["attributed_opinions"][0]["speaker"] == previous["publisher"]
                  and data["channel"] == "SEC EDGAR", "需人工复核独立说话人")
            expected["attributed_opinions"][0]["speaker"] = row["publisher"]
        check(expected == data and previous["publisher"] != data["publisher"], "署名修订夹带其他变动")
    check(revisions == set(archive), "历史与当前不对应")


def audit(batch, prior, probes=False):
    verify(prior)
    pairs = load_batch(batch)
    raw = controlled(batch, "方向确认.json")
    selection = read(raw)
    origins = load_batch(prior)
    source, trend = origins[selection["selected"].rsplit("/", 1)[-1]]
    checker = FormatChecker()
    schemas = {k: rules(k.replace(".", "/"), checker) for k in
               ("news.article", "communicate.change", "communicate.fault")}
    schemas["envelope"] = rules("communicate/envelope", checker)
    args = (selection, source, trend, "方向确认.json#sha256=" + digest(raw), schemas)
    index = read(controlled(batch, "登记索引.json"))
    history = check_history(batch, pairs, index, schemas)
    count = review(pairs, *args)
    print(f"已核研究原件 {count}，仅供 QA。方向预览和批次阻断均已核对。")
    if probes:
        change = next(k for k, (m, _) in pairs.items() if m["message_type"] == "communicate.change")
        article = next(k for k, (m, _) in pairs.items() if m["message_type"] == "news.article")
        gap = next(k for k, (m, _) in pairs.items() if m["message_type"] == "communicate.fault")
        revised = next(k for k in pairs if k.endswith("@2"))
        edits = [
            (revised, 0, "depends_on", []), (revised, 1, "publisher", selection["subsector"]),
            (article, 0, "consumer", "skill3"), (article, 0, "is_backfill", True),
            (article, 0, "parent_run_id", None), (article, 0, "status", "READY"),
            (article, 1, "available_at", pairs[gap][0]["available_at"]),
            (change, 1, "decision", "approved"), (change, 1, "proposed_ref", trend["trend_id"]),
            (gap, 0, "depends_on", []), (gap, 1, "affected_refs", [source["message_id"]]),
            (gap, 1, "state", "cleared"), (gap, 0, "status", "DEGRADED"),
        ]
        for key, part, field, value in edits:
            trial = deepcopy(pairs)
            trial[key][part][field] = value
            try:
                check_history(batch, trial, index, schemas)
                review(trial, *args)
            except ValueError:
                continue
            raise ValueError("拒收探针未触发")
        # 使用同一批次的真实旧信封，每次只替换一个字段，保持原件不变。
        rejected = 0
        for key, (old, payload) in history.items():
            changes = {
                "parent_run_id": old["run_id"],
                "is_backfill": True,
                "is_shadow": True,
                "valid_until": source["as_of"],
                "missing_fields": [],
                "reason_codes": [],
                "versions": dict(old["versions"], code=source["versions"]["code"]),
                "calendar_version": old["versions"]["data"],
                "ingested_at": pairs[gap][0]["available_at"],
            }
            for field, value in changes.items():
                check(old[field] != value, "历史探针未改值")
                trial = dict(history)
                trial[key] = (dict(old, **{field: value}), payload)
                try:
                    review_history(trial, pairs, index, schemas)
                except ValueError:
                    rejected += 1
                    continue
                raise ValueError("历史信封误放行")
        review_history(history, pairs, index, schemas)
        print(f"现行拒收探针 {len(edits)} 项，历史拒收探针 {rejected} 项通过，原件复验通过。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("prior", type=Path)
    parser.add_argument("--probes", action="store_true")
    options = parser.parse_args()
    try:
        audit(options.batch.resolve(strict=True), options.prior.resolve(strict=True), options.probes)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, IndexError, AttributeError) as error:
        raise SystemExit(f"拒收。请在受控本机核对 {type(error).__name__}。") from None
