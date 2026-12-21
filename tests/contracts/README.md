# M0 结构复核

仓库根目录运行以下离线命令，使用 Python 3 和 jsonschema 4.16。开启断言。仅检查契约文件本身、关键边界的结构表示、编号和引用。不构造新闻、行情、评分或假回归样本。真实业务交叉约束见各域 README。对实例做校验时还须开启日期及时间格式检查。

```sh
python3 - <<'PY'
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
import json
import re

from jsonschema import Draft202012Validator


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
gate = next(r for r in change["allOf"] if r["if"]["properties"] == {
    "kind": {"const": "parameter"}, "decision": {"const": "approved"}
})
assert {"decision", "kind", "regression_ref"} <= set(change["required"])
evidence = Draft202012Validator(gate["then"]["properties"]["regression_ref"])
assert all(not evidence.is_valid(value) for value in (None, "", "  ", "\t"))
assert evidence.is_valid("tests/regression/README.md")
print("C04 pending relation and approved parameter evidence rules checked")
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
PY
```
