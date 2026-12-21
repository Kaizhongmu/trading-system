# M0 结构复核

仓库根目录运行以下离线命令，使用 Python 3 和 jsonschema 4.16.0。格式检查依赖 rfc3339-validator 0.1.4 和 rfc3986-validator 0.1.1。请在隔离测试环境准备依赖。开启断言。仅检查契约文件本身、关键边界的结构表示、编号和引用。不构造新闻、行情、评分或假回归样本。真实业务交叉约束见各域 README。以下命令分别报告结构检查与格式探针。只枚举有限条件和标量，不能当作真实载荷或回归记录。每次实际校验也必须显式使用同一 format_checker。

```sh
python3 - <<'PY'
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
import json
import re

from jsonschema import Draft202012Validator, FormatChecker
from itertools import product

formats = Counter()


def unique_pairs(items):
    result = {}
    for key, val in items:
        assert key not in result, key
        result[key] = val
    return result


def walk(node, root):
    if isinstance(node, list):
        for item in node:
            walk(item, root)
    elif isinstance(node, dict):
        if isinstance(node.get("format"), str):
            formats[node["format"]] += 1
        if "$ref" in node:
            assert node["$ref"].startswith("#/")
            target = root
            for part in node["$ref"][2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
        if node.get("additionalProperties") is False:
            assert set(node.get("required", [])) <= set(node["properties"])
        assert "default" not in node
        for subnode in node.values():
            walk(subnode, root)


assert __debug__, "Run without -O"
schemas = {}
for path in sorted(Path("contracts").glob("*/*.schema.json")):
    schema = json.loads(path.read_text(), object_pairs_hook=unique_pairs)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)
    walk(schema, schema)
    schemas[path.parent.name + "." + path.name.split(".")[0]] = schema

env = schemas["communicate.envelope"]
kinds = env["properties"]["message_type"]["enum"]
assert len(schemas) == 29
assert set(kinds) == set(schemas) - {"communicate.envelope"}
label_route = next(rule for rule in env["allOf"]
                   if rule["if"]["properties"].get("message_type") == {"const": "news.label"})
assert set(label_route["then"]["properties"]["consumer"]["enum"]) == {
    "label_store", "response_training", "evaluation", "qa"
}
forecast, stop = schemas["predictions.forecast"]["oneOf"]
assert forecast["properties"]["horizon_minutes"] == {"const": 6}
assert forecast["properties"]["latency_ms"]["maximum"] == 10000
assert stop["properties"]["kind"]["const"] == "NO_PREDICTION"
assert stop["additionalProperties"] is False
assert not {"r_hat_bps", "r_hat_percent", "p_up", "cost", "direction"} & stop["properties"].keys()
assert schemas["news.label"]["properties"]["k"]["maximum"] == 10
article = schemas["news.article"]
relation = article["properties"]["pending_relation"]
assert relation["additionalProperties"] is False
assert set(relation["required"]) == {"group_ref", "actor_ref", "action_ref"}
assert "direction" not in article["properties"] and "intensity" not in article["properties"]
assert {"direction", "intensity", "blind_ballot_refs"} <= set(schemas["news.event"]["required"])
rule = next(r for r in article["allOf"] if r["if"].get("required") == ["pending_relation"])
assert rule["then"]["properties"]["admission"] == {"const": "pending"}
assert rule["then"]["properties"]["duplicate_of"] == {"type": "null"}
change = schemas["communicate.change"]
# Evaluate just the published conditional clauses, without fabricating business samples.
def accepts(schema, field_projection):
    return Draft202012Validator(schema).is_valid(field_projection)


def branch_fields(clause, selectors):
    branch = "then" if accepts(clause["if"], selectors) else "else"
    return clause.get(branch, {}).get("properties", {})


parameter_kinds = {"parameter", "weights", "window", "slot"}
gate, = change["allOf"]
assert set(gate["if"]["properties"]["kind"]["enum"]) == parameter_kinds
assert {"decision", "kind", "regression_ref"} <= set(change["required"])
for kind, decision in product(parameter_kinds, change["properties"]["decision"]["enum"]):
    fields = branch_fields(gate, {"kind": kind, "decision": decision})
    assert ("regression_ref" in fields) == (decision == "approved")
    for ref in (None, "", " ", "\t", "tests/regression/README.md"):
        allowed = accepts(change["properties"]["regression_ref"], ref)
        allowed &= accepts(fields.get("regression_ref", {}), ref)
        assert allowed == (ref == "tests/regression/README.md" or
                           (decision != "approved" and ref is None))

for key, field in (("change", "mu_approval_ref"), ("review", "released_ref"),
                   ("fault", "mu_approval_ref"), ("fault", "recovery_ref")):
    ref_schema = schemas["communicate." + key]["then"]["properties"][field]
    assert all(not accepts(ref_schema, value) for value in (None, "", " ", "\t"))

for precision, scope, linked in product(article["properties"]["time_precision"]["enum"],
                                        article["properties"]["evidence_level"]["enum"], (False, True)):
    selectors = {"time_precision": precision, "evidence_level": scope}
    if linked:
        selectors["pending_relation"] = {}
    possible = set(article["properties"]["admission"]["enum"])
    # Restrict the admission field using rules that consume these selectors.
    for clause in article["allOf"]:
        fields = branch_fields(clause, selectors)
        if "admission" in fields:
            possible = {v for v in possible if accepts(fields["admission"], v)}
    if linked or precision != "exact":
        assert possible == {"pending"}
    elif scope != "body":
        assert possible == {"lead"}
    else:
        assert "evidence" in possible

exchange = {"NYSE": "NYSE", "Nasdaq": "NASDAQ"}
assert set(schemas["news.company"]["properties"]["exchange"]["enum"]) == set(exchange) | {"unlisted"}
assert set(schemas["markets.session"]["properties"]["exchange"]["enum"]) == set(exchange.values())
assert len(exchange) == len(set(exchange.values()))

route = next(r for r in env["allOf"] if r["if"]["properties"].get("message_type")
             == {"const": "predictions.forecast"})["then"]
assert set(route["properties"]["status"]["enum"]) == {"READY", "DEGRADED", "NO_PREDICTION"}
for status in ("READY", "DEGRADED"):
    fields = branch_fields(route, {"status": status})
    factor = fields["versions"]["properties"]["factor"]
    assert not any(accepts(factor, val) for val in (None, "", " "))
    refs = fields["input_snapshot_refs"]
    assert not accepts(refs, []) and not accepts(refs, [" "])
assert not branch_fields(route, {"status": "NO_PREDICTION"})
print("18 admission conditions, 80 change checks, reference, exchange and forecast rules verified")
# Inferential branches require at least two paired trading days.
evaluation = schemas["predictions.evaluation"]
shadow = schemas["predictions.shadow"]
for field in (evaluation["$defs"]["tested"]["properties"]["paired_sessions"],
              shadow["properties"]["paired_scores"]["oneOf"][0]["properties"]["paired_sessions"]):
    assert not accepts(field, 0) and not accepts(field, 1) and accepts(field, 2)
for spec in (evaluation, shadow):
    assert accepts(spec["if"], {"effective_sessions": 1})
    assert not accepts(spec["if"], {"effective_sessions": 2})
checks = evaluation["then"]["properties"]
assert checks["net_return"]["properties"]["status"] == {"const": "UNAVAILABLE"}
controls = evaluation["properties"]["controls"]["oneOf"]
assert set(checks["controls"]["properties"]) == set().union(*(
    set(row["required"]) - {"part"} for row in controls))
assert all(v == {"$ref":"#/$defs/no_test"} for v in checks["controls"]["properties"].values())
assert evaluation["$defs"]["no_test"]["properties"]["status"] == {"const":"UNAVAILABLE"}
assert shadow["then"]["properties"]["paired_scores"]["required"] == ["status"]
assert shadow["then"]["properties"]["paired_scores"]["properties"]["status"] == {"const":"UNAVAILABLE"}
print("Trading-day inference boundaries verified")
print("Schemas", len(schemas), "registered payloads", len(kinds))

registry = json.loads(Path("config/parameters/registry.json").read_text(), object_pairs_hook=unique_pairs)
assert registry["production_enabled"] is False
assert registry["mu_reserved"] == ["R01", "R02", "R03", "R04", "R05"]
rows = registry["parameters"]
assert [r["id"] for r in rows] == [f"S{i:02}" for i in range(1, 74)]
assert all(r["production_value"] is None for r in rows)
assert {r["id"] for r in rows if r["status"] == "conflict"} == {"S27", "S70", "S71", "S72"}
assert {r["id"] for r in rows if r["status"] == "pending"} == {"S65", "S66"}
assert sum(r["status"] == "validation_start" for r in rows) == 67
review = "\n".join(p.read_text() for p in sorted(Path("docs/review").glob("*.md")))
for key, n in (("Q", 39), ("R", 13), ("S", 73), ("T", 30)):
    ids = re.findall(r"^\| (" + key + r"\d{2})\b", review, re.M)
    assert ids == [f"{key}{j:02}" for j in range(1, n+1)], (key, ids)
for row in rows:
    line = next(line for line in review.splitlines() if line.startswith("| " + row["id"] + " "))
    fields = [value.strip() for value in line.split("|")[1:-1]]
    assert fields[0] == row["id"] + " " + row["name"]
    assert {"起点":"validation_start", "冲突":"conflict", "待批":"pending"}[fields[3]] == row["status"]
    assert row["validation_text"] == (fields[2] if fields[3] == "起点" else None)
print("Q39 R13 S73 T30", dict(Counter(r["status"] for r in rows)))

for required in ("DECISIONS.md", "MEMORY.md", "PROGRESS.md", "milestones/M0/handoff.md"):
    assert Path(required).stat().st_size > 0
cases = Path("tests/regression/README.md").read_text()
assert re.findall(r"^\| (C\d+) ", cases, re.M) == ["C01","C02","C03","C04","C05"]
links = 0
for path in Path(".").rglob("*.md"):
    width = None
    for line in path.read_text().splitlines():
        if line.startswith("|"):
            count = len(re.split(r"(?<!\\)\|", line))
            assert width in (None, count), (path, line)
            width = count
        else:
            width = None
        for dest in re.findall(r"\]\(([^)]+)\)", line):
            if dest.startswith(("https://", "http://", "#")):
                continue
            target = (path.parent / unquote(dest.split("#")[0])).resolve()
            assert Path.cwd() in target.parents and target.is_file(), (path, dest)
            links += 1
print("Cases 5, local links", links)
checker = FormatChecker()
missing = set(formats) - set(checker.checkers)
if missing:
    raise SystemExit("BLOCKED: missing format checks " + str(sorted(missing)))
probes = {
    "date": (["2024-02-29"], ["2026-02-30"]),
    "date-time": (["2024-02-29T09:30:00-05:00", "2024-02-29T14:30:00Z"],
                  ["2026-02-30T00:00:00Z", "2024-02-29T14:30:00", "2024-02-29T25:90:00Z"]),
    "uri": (["https://www.nyse.com/trade/hours-calendars"], ["relative/path", "not a uri"]),
}
for fmt in formats:
    validator = Draft202012Validator({"type": "string", "format": fmt}, format_checker=checker)
    good, bad = probes[fmt]
    assert all(validator.is_valid(v) for v in good), fmt
    assert not any(validator.is_valid(v) for v in bad), fmt
print("Format probes passed", dict(formats))
PY
```
