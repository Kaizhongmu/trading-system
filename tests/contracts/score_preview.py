"""Q02-CR01 离线自测。只验契约中的字段投影，不构造公司、评分或消息样本。"""

import json
from copy import deepcopy
from itertools import product
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker


ROOT = Path(__file__).resolve().parents[2]
SCORES = {
    "0.1.0": "contracts/news/score.schema.json",
    "1.0.0": "candidates/1.0.0/news/score.schema.json",
}


def read_schema(path):
    schema = json.loads((ROOT / path).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def mode_rule(schema):
    rule, = (clause for clause in schema["allOf"] if "mode" in clause["if"]["properties"])
    return rule


def check_diff(legacy, candidate):
    expected = deepcopy(legacy)
    expected["properties"]["effective_session"]["type"] = ["string", "null"]
    rule = mode_rule(expected)
    rule["then"]["properties"]["effective_session"] = {"type": "null"}
    rule["else"] = {"properties": {"effective_session": {"type": "string"}}}
    assert json.dumps(candidate, sort_keys=True) == json.dumps(expected, sort_keys=True), (
        "候选有超出 Q02-CR01 的差异"
    )


def check_modes(schema, version, checker):
    # 只保留模式相关条件，避免缺少 membership 等字段时误命中无关的 if。
    keys = {"mode", "effective_session", "precision_eligible"}
    assert keys <= set(schema["required"])
    projection = {
        "type": schema["type"],
        "properties": {key: schema["properties"][key] for key in keys},
        "required": [key for key in schema["required"] if key in keys],
        "allOf": [mode_rule(schema)],
    }
    validator = Draft202012Validator(projection, format_checker=checker)
    missing = object()
    good = "2024-02-29"
    cases = (missing, None, good, "2026-02-30")
    for mode, date, precision in product(("preview", "effective"), cases, (False, True)):
        values = {"mode": mode, "precision_eligible": precision}
        if date is not missing:
            values["effective_session"] = date
        if mode == "preview":
            expected = not precision and (date is None if version == "1.0.0" else date == good)
        else:
            expected = date == good
        assert validator.is_valid(values) == expected, (version, values, expected)


def main():
    if not __debug__:
        raise SystemExit("须启用 Python 断言")
    checker = FormatChecker()
    assert "date" in checker.checkers, "未加载日期检查"
    scores = {version: read_schema(path) for version, path in SCORES.items()}
    check_diff(scores["0.1.0"], scores["1.0.0"])
    for version, schema in scores.items():
        check_modes(schema, version, checker)
    envelope = read_schema("contracts/communicate/envelope.schema.json")
    assert "news.score" in envelope["properties"]["message_type"]["enum"]
    assert "schema_version" in envelope["required"]
    version_field = Draft202012Validator(envelope["properties"]["schema_version"])
    assert version_field.is_valid("0.1.0") and not version_field.is_valid("1.0.0")
    print("Q02-CR01 通过。两版差异受限，32 组模式、日期与精度边界通过，旧信封拒收新版。")


if __name__ == "__main__":
    main()
