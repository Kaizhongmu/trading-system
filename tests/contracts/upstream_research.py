"""Q02 离线复核。仅接收本机指定批次，不输出原始数据或向外发消息。"""

import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator, FormatChecker


CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
ET = ZoneInfo("America/New_York")


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "JSON 键重复")
    return result


def reject_number(_):
    raise ValueError("JSON 含非有限数字")


def read(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_number)


def rules(name, checker):
    schema = read((CONTRACTS / (name + ".schema.json")).read_bytes())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=checker)


def time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(result.utcoffset() is not None, "缺时区")
    return result.astimezone(ET)


def controlled(folder, name):
    path = folder / name
    check(path.is_file() and not path.is_symlink() and path.resolve().parent == folder,
          "非批次内的普通文件")
    return path.read_bytes()


def verify(root):
    checker = FormatChecker()
    check({"date", "date-time", "uri"} <= checker.checkers.keys(), "缺少格式检查依赖")
    envelope = rules("communicate/envelope", checker)
    payloads = {k: rules("news/" + k, checker) for k in ("article", "trend")}
    inbox, records = root / "communicate", root / "records"
    for directory in (inbox, records):
        check(directory.is_dir() and not directory.is_symlink(), "批次目录不可用")
    articles, trends, ids, batches = {}, {}, set(), set()
    names = {p.name for p in inbox.glob("*.json")}
    check(names and names == {p.name for p in records.glob("*.json")}, "信封与原件不对应")
    for name in sorted(names):
        msg = read(controlled(inbox, name))
        check(envelope.is_valid(msg), "信封格式不符")
        kind = msg["message_type"].removeprefix("news.")
        check(kind in payloads, "本次只核对文章和方向")
        check(msg["payload_ref"] == "records/" + name, "载荷引用不符")
        raw = controlled(records, name)
        check(hashlib.sha256(raw).hexdigest() == msg["snapshot_hash"], "载荷摘要不符")
        data = read(raw)
        check(payloads[kind].is_valid(data), "载荷格式不符")
        key = f"{data[kind + '_id']}@{data['revision']}"
        check(name == key + ".json" and msg["versions"]["data"] == key, "版本不符")
        check(msg["message_id"] == msg["run_id"] + "/" + key, "批次内消息名不符")
        check(msg["message_id"] not in ids, "消息重复")
        ids.add(msg["message_id"])
        batches.add(msg["run_id"])
        check(time(msg["as_of"]) <= time(msg["generated_at"]) <= time(msg["available_at"]),
              "消息未生成即使用")
        check(time(msg["ingested_at"]) <= time(msg["available_at"]), "接收晚于可用时间")
        if msg["valid_until"] is not None:
            check(time(msg["effective_from"]) < time(msg["valid_until"]), "有效期为空或倒置")
        if kind == "article":
            check(msg["producer"] == "skill1", "登记角色不符")
            check(time(data["first_seen_at"]) <= time(data["available_at"]) <= time(msg["as_of"]),
                  "文章可知时间倒置")
            if data["published_at"]:
                check(time(data["published_at"]) <= time(data["first_seen_at"]), "发布晚于观察")
            if data["admission"] == "evidence":
                check(msg["consumer"] == "skill2" and msg["status"] in ("READY", "PARTIAL"),
                      "证据未送到指定角色")
                check(data["time_precision"] == "exact" and data["evidence_level"] == "body"
                      and data["duplicate_of"] is None and data["summary"].strip(), "证据条件不满足")
            else:
                check(msg["consumer"] == "qa" and msg["status"] == "REVIEW_REQUIRED",
                      "待核或线索越权")
            articles[key] = (msg, data)
        else:
            check(msg["producer"] == "skill2" and msg["consumer"] == "manual_selection"
                  and msg["status"] == "REVIEW_REQUIRED" and msg["approval_ref"] is None,
                  "方向只供选择")
            trends[key] = (msg, data)
    check(len(batches) == 1 and articles and trends, "缺少本批次方向或登记")
    ranks = set()
    for msg, tr in trends.values():
        cutoff = time(tr["analysis_as_of"])
        check(time(msg["as_of"]) == cutoff, "方向截止不一致")
        check(tr["window_start"] <= tr["window_end"] <= cutoff.date().isoformat(), "方向回看区间错误")
        check(tr["rank"] not in ranks, "本批次方向名次重复")
        ranks.add(tr["rank"])
        refs = tr["article_refs"]
        check(set(refs) == set(msg["input_snapshot_refs"]), "方向的信封与正文引用不同")
        dependencies = set()
        for ref in refs:
            check(ref in articles, "方向引用不存在")
            parent, item = articles[ref]
            check(item["admission"] == "evidence", "不能引用待核或标题")
            published = time(item["published_at"]).date().isoformat()
            check(tr["window_start"] <= published <= tr["window_end"], "证据在窗外")
            check(time(parent["available_at"]) <= cutoff, "方向使用了截止后证据")
            check(time(parent["ingested_at"]) <= cutoff and time(parent["effective_from"]) <= cutoff,
                  "截止时尚未收到或生效")
            check(parent["valid_until"] is None or cutoff < time(parent["valid_until"]),
                  "截止时证据已过期")
            dependencies.add(parent["message_id"])
        check(dependencies == set(msg["depends_on"]), "依赖清单不完整")
    stats = Counter(a["admission"] for _, a in articles.values())
    print(f"登记 {len(articles)}，证据 {stats['evidence']}，待核 {stats['pending']}，"
          f"线索 {stats['lead']}，待选方向 {len(trends)}。摘要、版本、引用与时序核对通过。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path, help="本机受控批次根目录")
    try:
        verify(parser.parse_args().batch.resolve(strict=True))
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as err:
        raise SystemExit(f"批次未通过。请在受控本机检查 {type(err).__name__}。") from None
