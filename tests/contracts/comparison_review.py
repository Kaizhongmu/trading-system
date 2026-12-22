"""入口已按独立回执验过全部字节。这里只复核终版对照、引证、季度和用途。"""

import re
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from business_review import fields
from cash_review import local, reject, time, wrong_offset
from selection_research import digest
from statement_review import amount, validate_amounts
from upstream_research import ET, check, controlled, read


def identical(value, original):
    """逐项核对终版，布尔值、整数和浮点数不能互相替代。"""
    if type(value) is not type(original):
        return False
    if isinstance(value, dict):
        return value.keys() == original.keys() and all(identical(v, original[k]) for k, v in value.items())
    if isinstance(value, list):
        return len(value) == len(original) and all(identical(a, b) for a, b in zip(value, original))
    return value == original


def table(text):
    return [[part.strip() for part in line.strip("|").split("|")]
            for line in text.splitlines() if line.startswith("| [")]


def header(obj, number, key, prior, manifests):
    check(obj["version"] == f"Q02-R{number}-01" and obj["scope"] == "LOCAL_QA_ONLY"
          and obj["business_use"] is False and obj[key] == prior
          and obj["manifests"] == manifests
          and time(prior) <= time(obj["indexed_at"]) <= datetime.now(ET),
          "对照批次、输入版本、时间或用途不符")


def sources(roots, matrix, batches):
    """从既有登记、受控文章和信封取事实、时钟与身份，不追随对照件提供的路径。"""
    result = {}
    for n in batches:
        root = roots[n - 1]
        for key, entry in local(root, "登记索引.json").items():
            ref = f"Q02-R{n}/{key}"
            if ref not in matrix["sources"]:
                continue
            src = matrix["sources"][ref]
            name = key + ".json"
            raw = controlled(root / "records", name)
            article = local(root / "records", name)
            msg = local(root / "communicate", name)
            check(msg["message_id"] == ref and msg["consumer"] == "qa"
                  and msg["approval_ref"] is None and msg["review_ref"] is None
                  and src["admission"] == article["admission"] == "pending"
                  and src["status"] == msg["status"] == "REVIEW_REQUIRED"
                  and digest(raw) == src["hash"] == entry["sha256"] == msg["snapshot_hash"],
                  "原件身份、版本或受限状态不一致")
            base = f"../{root.name}/"
            check(src["document"] == base + "records/" + name
                  and src["source_url"] == entry["url"] == article["source_url"]
                  and src["date_text"] == article["published_text"]
                  and src["publication"] == article["published_at"]
                  and src["first_seen"] == entry["first_seen_at"] == article["first_seen_at"]
                  and src["registered"] == article["available_at"]
                  and src["effective"] == msg["effective_from"]
                  and time(src["first_seen"]) <= time(entry["seen_at"]) <= time(src["registered"])
                  <= time(src["effective"]) <= time(matrix["indexed_at"]),
                  "登记、观察、可见时间或归档位置错误")
            result[ref] = (entry, article, src, base + "communicate/" + name)
    return result


def business_sources(roots, matrix, records):
    result = {}
    for issuer in matrix["issuers"]:
        n = issuer["business_batch"]
        root = roots[n - 1]
        report = local(root / "记录核查", "业务索引.json")
        for item in issuer["evidence"]:
            ref = item["message_id"]
            entry, article, src, envelope = records[ref]
            relative = entry["source_file"]
            check(relative == "研究/" + Path(relative).name, "研究件路径错位")
            row = local(root / "研究", Path(relative).name)[item["position"] - 1]
            check(entry["symbol"] == issuer["symbols"][0] == row["symbol"]
                  and row["url"] == src["source_url"] and row["issuer"] == item["prior_name"]
                  and row["facts"] == article["facts"] == item["facts"]
                  and row["gap"] == item["gap"] and row["locator"] == item["locator"]
                  and row["seen_at"] == entry["seen_at"] == item["observed"]
                  and time(src["effective"]) <= time(report["indexed_at"]) <= time(matrix["indexed_at"]),
                  "业务原件、署名或时点与索引不符")
            result[ref] = dict(
                symbol=entry["symbol"], cik=issuer["cik"], issuer=issuer["issuer"],
                group=item["group"], publisher=article["publisher"], title=article["title"],
                position=item["position"], locator=row["locator"], date_text=row["date_text"],
                published_at=article["published_at"], first_seen_at=entry["first_seen_at"],
                observed_at=entry["seen_at"], article_available_at=article["available_at"],
                available_at=src["effective"], batch_indexed_at=report["indexed_at"],
                source_url=src["source_url"], document="../" + src["document"],
                research=f"../../{root.name}/{relative}", envelope="../" + envelope,
                admission=src["admission"], status=src["status"], hash=src["hash"],
                facts=article["facts"], attributed_opinions=article["attributed_opinions"],
                qualification=item["qualification"], gap=row["gap"])
    return result


def paragraph(block, refs, source, text, area, term, original_block):
    fields(block, "text citations")
    # 文件链接不能区分同一原件内的事实和意见。逐段核对受验序列，再做越界与归属检查。
    check(block["citations"] == original_block["citations"], "段落引证、次序或原件内序号不符")
    links, used, support = [], set(), set()
    for cite in block["citations"]:
        ref = cite["ref"]
        keys = set(cite) - {"ref"}
        check(ref in refs and ref not in used
              and keys and keys <= {"facts", "attributed_opinions", "gap", "qualification"},
              "跨主体引证、重复引用或无指针")
        used.add(ref)
        label = ref.split("/")[1]
        suffix = ""
        for key, marker in (("facts", "事"), ("attributed_opinions", "述")):
            if key not in cite:
                continue
            indexes = cite[key]
            original = source[ref][key]
            check(isinstance(indexes, list) and indexes and len(set(indexes)) == len(indexes)
                  and all(type(i) is int and 1 <= i <= len(original) for i in indexes),
                  "原件事实或署名意见序号越界")
            suffix += " " + marker + "、".join(map(str, indexes))
            if key == "facts" and any(term in original[i - 1] for i in indexes):
                support.add(ref)
        for key, marker in (("gap", "缺"), ("qualification", "更")):
            if key in cite:
                check(cite[key] is True and source[ref][key], "缺口或更正无原始依据")
                suffix += " " + marker
        if area == "园区":
            links.append(f"[{label}{suffix}](#{label.split('@')[0].lower()})")
        else:
            links.append(f"[{label}]({source[ref]['document']})")
    body = block["text"]
    check(links and body.strip() and body + " " + " ".join(links) in text,
          "段落措辞或引证与说明不符")
    if area == "设备":
        check(body.count(term) <= len(support), "修订限定语超出所引事实")
    check(body == original_block["text"], "段落文字与终版不符")
    return used, len(links)


def comparisons(doc, area, text, overview, term, matrix, expected, manifests, original_bytes,
                text_bytes, overview_bytes):
    fields(doc, "version scope business_use manifests baseline design upstream_indexed_at indexed_at "
                "time_zone coverage notes issuers sources")
    header(doc, 39, "upstream_indexed_at", matrix["indexed_at"], manifests)
    check(doc["indexed_at"] in text and doc["time_zone"] == ET.key, "对照时间或时区有误")
    source = doc["sources"]
    for ref, item in source.items():
        original = expected[ref]
        # 设备底稿保留原件署名，另一组按研究主体归集。两侧都核对当时发布者。
        if area == "设备":
            original = dict(original, issuer=next(
                z["prior_name"] for i in matrix["issuers"] for z in i["evidence"] if z["message_id"] == ref))
        check(item == original and type(item["position"]) is int and item["document"] in text
              and item["research"] in text and ref in text, "引证原件、字段或归属不符")
    groups = {item["group"] for item in source.values()}
    subjects = doc["issuers"]
    original_doc = read(original_bytes)
    originals = original_doc["issuers"]
    check(len(originals) == len(subjects), "对照底稿主体数变化")
    members = {i["symbols"][0]: (i["cik"], i["issuer"]) for i in matrix["issuers"]}
    used, peers = set(), set()
    total = matched = 0
    # 一组说明按配对归集，不依赖其与总览同序。每组三段须分别落在对应位置。
    lines = re.findall(r"^\*\*[^*\n]+\*\*　(.+)$", text, re.M)
    stride = 3 if area == "园区" else 4
    check(len(subjects) == len(overview) == 10 and len(lines) == stride * 10, "主体或对照段数不符")
    sections = [lines[i + stride - 3:i + stride] for i in range(0, len(lines), stride)]
    keys = ["product", "delivery", "customer", "constraint", "share_gap", "native_capability"]
    keys.insert(4 if area == "园区" else 6, "statement")
    # 园区双向关系共用一张表，主客允许整表对换，逐行错配要拒收。
    blocks = [line.strip("|").split("|") for line in text.splitlines()
              if line.startswith("| ") and line.count("|") == 4 and line.count("](") >= 2]
    check(len(blocks) % len(keys) == 0, "对照表行数不完整")
    for row, summary, original in zip(subjects, overview, originals):
        fields(row, "symbol cik issuer peer need subject comparator incumbent_share fit inference invalidation refs")
        symbol, peer = row["symbol"], row["peer"]
        other = row["comparator"]["symbol"]
        check(row["incumbent_share"] is None and row["subject"]["symbol"] == symbol
              and (row["cik"], row["issuer"]) == members[symbol] and symbol != other
              and peer in (other, None)
              and summary == [f"[{symbol}]({area}/对照.md)", peer or "暂缺", row["need"],
                              row["invalidation"]["text"]], "总览、对照关系或留空约束冲突")
        check(row["need"] == original["need"], "需求与终版不符")
        if peer:
            peers.add(frozenset((symbol, peer)))
            matched += 1
        sides = set()
        pairs = [(left, right) for left, right in ((1, 2), (2, 1))
                 for offset in range(0, len(blocks), len(keys))
                 if all(row["subject"][k]["text"] in blocks[offset+j][left]
                        and row["comparator"][k]["text"] in blocks[offset+j][right]
                        for j, k in enumerate(keys))]
        check(pairs, "主体行与对照行的字段或归属不符")
        for role in ("subject", "comparator"):
            side = row[role]
            fields(side, "symbol cik issuer incumbent_share product delivery customer constraint statement "
                         "share_gap native_capability refs")
            refs = set(side["refs"])
            check(side["incumbent_share"] is None and len(refs) == len(side["refs"])
                  and (side["cik"], side["issuer"]) == members[side["symbol"]]
                  and all(source[r]["cik"] == side["cik"] for r in refs), "主体错配或虚填市场份额")
            cited = set()
            for key in keys:
                ids, count = paragraph(side[key], refs, source, text, area, term, original[role][key])
                cited.update(ids)
                total += count
            check(cited == refs, "主体引证不完整")
            sides.update(refs)
        check(len(sides) == len(row["refs"]) and sides == set(row["refs"]), "对照引用未闭合")
        sections_keys = ("fit", "inference", "invalidation")
        matches = [group for group in sections if all(line.startswith(row[k]["text"] + " ")
                   for line, k in zip(group, sections_keys))]
        check(len(matches) == 1, "可比范围、推断或反证串位")
        sections.remove(matches[0])
        for key, line in zip(sections_keys, matches[0]):
            ids, count = paragraph(row[key], sides, source, line, area, term, original[key])
            if key != "invalidation":
                check({source[r]["symbol"] for r in ids} == {symbol, other}, "对照缺一侧证据")
            total += count
        used.update(sides)
    check(used == set(source) and doc["coverage"] == dict(subjects=len(subjects), with_comparator=matched,
          references=len(source), groups=len(groups)), "覆盖汇总不符")
    start = ("园区", "设备").index(area) * 10
    check(identical(doc, original_doc), "对照底稿与终版不符")
    check(identical(text, text_bytes.decode()), "对照说明与终版不符")
    check(identical(overview, table(overview_bytes.decode())[start:start+10]), "总览列与终版不符")
    return len(peers), len(groups), matched, total


def clock(ref, records, versions):
    entry, article, src, _ = records[ref]
    version = versions[ref]
    check(version["hash"] == src["hash"] and version["ready"] == src["effective"]
          and version["status"] == src["status"], "财务来源版本错配")
    return dict(id=ref, url=src["source_url"], filed_text=article["published_text"],
                seen_at=entry["first_seen_at"], published_at=article["published_at"],
                effective_from=src["effective"], sha256=src["hash"])


def quarter(row, statement, detail, summary, clocks, note, disposition, latest, original):
    fields(row, "symbol cik end yoy operating_margin held unit op_basis inputs source_note source_refs "
                "ready_at measured evidence_status source_note_path source_clocks display_steps "
                "source_unit_precision_note op_scope why_held")
    raw, ratios = statement["inputs"], statement["ratios"]
    held = ratios["comparison_held"]
    growth, _, margin = validate_amounts(raw, held)
    basis = raw["op_basis"]
    scope = "missing" if basis == "missing" else ("before_property_disposition" if disposition else "as_reported")
    status = ("同比暂挂" if held else "缺合并营业损益" if basis == "missing" else
              "营业损益为累计差" if basis == "derived" else "两项可读")
    check(row["source_clocks"] == clocks and row["source_refs"] == [x["id"] for x in clocks]
          and [x["url"] for x in clocks] == raw["urls"] and row["source_note_path"] == note
          and row["ready_at"] == ratios["ready_at"] == max((v["effective_from"] for v in clocks), key=time)
          and row["measured"] == statement["measured"]
          and time(row["ready_at"]) <= time(row["measured"]) <= time(latest),
          "逐季原件、来源时钟或推导时点不符")
    check(row["symbol"] == raw["symbol"] and row["end"] == raw["end"]
          and row["unit"] == raw["unit"] and row["op_basis"] == basis and row["op_scope"] == scope
          and row["source_note"] == raw["note"] and row["held"] is held
          and row["yoy"] == ratios["yoy_pct"] == growth
          and row["operating_margin"] == ratios["operating_margin_pct"] == margin
          and row["evidence_status"] == status, "财季、停用、可比范围或百分比不符")
    if held:
        check(row["why_held"] and any(all(v in line for v in (row["symbol"], row["end"], row["why_held"]))
              for line in summary.splitlines()), "缺停用原因")
    else:
        check(row["why_held"] is None, "未停用财季混入原因")
    check(detail[:2] == [f"[{row['symbol']}]({note})", row["end"]] and len(detail) == 9
          and row["unit"] in detail[2] and detail[6:8] == [growth or "—", margin or "—"]
          and ("暂挂" in detail[8]) == held and ("累计" in detail[8]) == (basis == "derived")
          and ("处置" in detail[8]) == disposition and ("合并" in detail[8]) == (basis == "missing"),
          "明细口径、数值或证据说明冲突")
    # 原披露精度不能靠金额能否整除反推。三列步长与说明须同主体、同一期。
    check(row["display_steps"] == original["display_steps"]
          and row["source_unit_precision_note"] == original["source_unit_precision_note"]
          and (row["cik"], row["end"]) == (original["cik"], original["end"]),
          "金额步长、精度说明或所属财季不符")
    check(len(row["inputs"]) == len(row["display_steps"]) == 3, "输入列数不符")
    for i, key in enumerate(("revenue", "prior", "operating")):
        value = amount(row["inputs"][i])
        step = amount(row["display_steps"][i])
        cell = detail[3 + i]
        check(value == amount(raw[key]), "金额与原件不符")
        if value is None:
            check(step is None and cell == "—", "缺值误填")
        else:
            check(step is not None and step > 0 and value % step == 0
                  and Decimal(cell.replace(",", "")) == value, "显示精度或金额不符")


def validate_financial(doc, summary, details, roots, matrix, earlier, records, manifests):
    fields(doc, "version commit scope business_use manifests latest_input indexed_at "
                "comparison_approved definitions rows")
    header(doc, 40, "latest_input", matrix["indexed_at"], manifests)
    original = read(controlled(roots[39], "逐季核查.json"))
    fields(doc["definitions"], "inputs display_steps operating_margin yoy")
    check(doc["definitions"] == original["definitions"] and len(doc["rows"]) == len(original["rows"]),
          "财务定义或原表行数不符")
    times = re.findall(r"\d{4}-\d+-\d+T[\d:.+-]+", summary)
    correction = summary.splitlines()[-1]
    check(doc["comparison_approved"] is False and len(times) == 2 and times[0] == doc["indexed_at"]
          and time(times[0]) <= time(times[1]) <= datetime.now(ET) and times[1] in correction
          and all(word in correction for word in ("复算", "两期", "累计", "相减", "周"))
          and doc["definitions"]["inputs"] == ["revenue", "prior", "operating"],
          "联合比较越权、输入顺序或修订说明不全")
    rows, overview = doc["rows"], table(summary)
    check(len(rows) == len(details) == 80 and len(overview) == len(matrix["issuers"])
          == len(earlier["issuers"]) == 20, "季度或主体数错误")
    reports = {n: local(roots[n-1] / "记录核查", "损益复算.json") for n in range(16, 21)}
    refs = []
    for i, issuer in enumerate(matrix["issuers"]):
        old = earlier["issuers"][i]
        group = issuer["financial"]
        symbol = issuer["symbols"][0]
        check(issuer["cik"] == old["cik"] and issuer["symbols"] == old["symbols"]
              and len(group) == len(old["quarters"]) == len({q["end"] for q in group}) == 4,
              "同一主体的四季不齐")
        disposition = any("处置" in q["statement"]["inputs"]["note"] for q in group)
        subset = rows[i*4:i*4+4]
        covered = 0
        for j, (q, r) in enumerate(zip(group, subset)):
            st = q["statement"]
            n = st["batch"]
            report = reports[n]
            path = Path(st["source"])
            check(st == old["quarters"][j]["statement"] and r["cik"] == issuer["cik"]
                  and r["symbol"] == symbol and q["end"] == r["end"]
                  and path.parent == Path("研究") and path.name.endswith("季表.json")
                  and st["inputs"] in local(roots[n-1] / "研究", path.name)
                  and st["ratios"] in report["rows"] and report["scope"] == "QA_ONLY"
                  and st["measured"] == report["measured_at"], "归属、原表或前件复算不一致")
            links = [f"Q02-R{n}/{key}" for key in st["ratios"]["refs"]]
            check(links == st["dependencies"] and len(set(links)) == len(links) > 0
                  and all(records[k][0]["symbol"] == symbol for k in links), "来源重复、跨主体或跨批")
            note = f"../{roots[n-1].name}/" + st["source"].replace("季表.json", "说明.md")
            check(all(note == f"../{roots[n-1].name}/" + records[k][0]["source_file"].replace(".json", "说明.md")
                      for k in links), "原件说明链接错配")
            clocks = [clock(k, records, earlier["source_versions"]) for k in links]
            quarter(r, st, details[4*i+j], summary, clocks, note, disposition, doc["latest_input"],
                    original["rows"][4*i+j])
            covered += r["yoy"] is not None and r["operating_margin"] is not None
            refs.extend(links)
        last = max(subset, key=lambda r: r["end"])
        line = overview[i]
        check(len(line) == 6 and line[:4] == [f"[{symbol}]({last['source_note_path']})", last["end"],
              last["yoy"] or "—", last["operating_margin"] or "—"] and line[5] == f"{covered} / 4",
              "最新财季、说明或两项同时可读数错误")
    check(len(refs) == 210 and len(set(refs)) == 180
          and sum(r["held"] for r in rows) == 3 and sum(r["operating_margin"] is None for r in rows) == 16
          and sum(r["yoy"] is not None and r["operating_margin"] is not None for r in rows) == 61,
          "复算覆盖不符")
    check(identical(doc, original), "逐季核查与终版不符")
    check(identical(summary, controlled(roots[39], "财务可比性.md").decode()), "财务说明与终版不符")
    check(identical(details, table(controlled(roots[39], "四季明细.md").decode())), "明细列与终版不符")


def mutations(fn, args, changes):
    """每次只替换内存副本的一个字段。原件先验通过，探针不得依赖清单失败。"""
    for path, value in changes:
        candidate = deepcopy(args[0])
        slot = candidate
        for part in path[:-1]:
            slot = slot[part]
        check(not identical(slot[path[-1]], value), "无效的对照检查探针")
        slot[path[-1]] = value
        reject(fn, candidate, *args[1:])
    return len(changes)


def citation_changes(obj):
    """保留原件和可用序号，只换同原件内的事实，另验整组引证次序。"""
    blocks = [row["subject"]["product"]["citations"] for row in obj["issuers"]]
    i, j, alternate = next(
        (i, j, pos) for i, cites in enumerate(blocks) for j, cite in enumerate(cites)
        if len(cite.get("facts", [])) == 1
        for pos in range(1, len(obj["sources"][cite["ref"]]["facts"]) + 1)
        if pos not in cite["facts"])
    k = next(i for i, cites in enumerate(blocks) if len(cites) > 1)
    return [
        (("issuers", i, "subject", "product", "citations", j, "facts"), [alternate]),
        (("issuers", k, "subject", "product", "citations"), blocks[k][::-1]),
    ]


def wording_changes(args):
    """保留引证，分别改说明、同步替换段落与正文、同步替换需求与总览。"""
    obj, area, text, overview, *rest = args
    reject(comparisons, obj, area, "#" + text, overview, *rest)
    candidate = deepcopy(obj)
    row = candidate["issuers"][0]
    before, after = row["fit"]["text"], row["inference"]["text"]
    check(before in text and before != after, "段落替换探针无效")
    row["fit"]["text"] = after
    reject(comparisons, candidate, area, text.replace(before, after), overview, *rest)
    candidate, lines = deepcopy(obj), deepcopy(overview)
    rows = candidate["issuers"]
    rows[0]["need"] = lines[0][2] = next(r["need"] for r in rows if r["need"] != rows[0]["need"])
    reject(comparisons, candidate, area, text, lines, *rest)
    return 3


def review(roots, probes=False):
    earlier = local(roots[20], "财务对照.json")
    matrix = local(roots[27], "研究证据.json")
    for doc in (earlier, matrix):
        check(doc["scope"] == "LOCAL_QA_ONLY" and doc["business_use"] is False, "前件用途越界")
    check(time(earlier["indexed_at"]) <= time(matrix["indexed_at"]), "财务前件时序错误")
    financial = local(roots[39], "逐季核查.json")
    summary = controlled(roots[39], "财务可比性.md").decode()
    details = table(controlled(roots[39], "四季明细.md").decode())
    sections = ("园区", "设备")
    terms = re.findall("“([^”]+)”", controlled(roots[38], "交接与验收.md").decode())
    overview = controlled(roots[38], "竞品对照总览.md").decode()
    times = re.findall(r"\d{4}-\d+-\d+T[\d:.+-]+", overview)
    lines = table(overview)
    check(len(terms) == len(times) == 1 and len(lines) == 20
          and [r[0].split("]")[0][1:] for r in lines] == [i["symbols"][0] for i in matrix["issuers"]],
          "修订、总览主体或时刻不全")
    business = range(23, 29)
    accounts = [*range(16, 22), 28]
    records = sources(roots, matrix, [*range(16, 21), *range(23, 28)])
    expected = business_sources(roots, matrix, records)

    def manifests(numbers):
        return {str(n): digest(controlled(roots[n-1], "SHA256SUMS")) for n in numbers}

    counts, used = [], set()
    tests = 0
    for i, area in enumerate(sections):
        folder = roots[38] / area
        obj = local(folder, "对照.json")
        text = controlled(folder, "对照.md").decode()
        args = (obj, area, text, lines[10*i:10*i+10], terms[0], matrix, expected,
                manifests(business), controlled(folder, "对照.json"),
                controlled(folder, "对照.md"), controlled(roots[38], "竞品对照总览.md"))
        counts.append(comparisons(*args))
        check(obj["baseline"] == financial["commit"][:7]
              and time(obj["indexed_at"]) <= time(times[0]) <= datetime.now(ET)
              and not used.intersection(obj["sources"]), "工作版本、汇总时钟或分组重复")
        used.update(obj["sources"])
        if probes:
            key, other = list(obj["sources"])[:2]
            tests += wording_changes(args)
            tests += mutations(comparisons, args, [
                *citation_changes(obj),
                (("coverage", "groups"), float(obj["coverage"]["groups"])),
                (("business_use",), True),
                (("indexed_at",), wrong_offset(obj["indexed_at"])),
                (("sources", key, "hash"), obj["sources"][other]["hash"]),
                (("sources", key, "observed_at"), obj["indexed_at"]),
                (("issuers", 0, "incumbent_share"), 0),
                (("issuers", 0, "subject", "product", "citations", 0, "ref"),
                 obj["issuers"][0]["comparator"]["refs"][0]),
                (("issuers", 0, "fit", "text"), obj["issuers"][0]["inference"]["text"]),
                (("issuers", 0, "invalidation", "citations"), []),
            ])
    check(tuple(map(sum, zip(*counts))) == (13, 80, 17, 697) and len(used) == 83,
          "双向对照、引证或覆盖数不符")
    args = financial, summary, details, roots, matrix, earlier, records, manifests(accounts)
    validate_financial(*args)
    if probes:
        rows = financial["rows"]
        held = next(i for i, r in enumerate(rows) if r["held"])
        missing = next(i for i, r in enumerate(rows) if r["operating_margin"] is None)
        inferred = next(i for i, r in enumerate(rows) if r["op_basis"] == "derived")
        coarse = next(i for i, r in enumerate(rows)
                      if r["display_steps"][0] > r["display_steps"][1] > 0)
        integer = next(i for i, r in enumerate(rows) if type(r["display_steps"][0]) is int)
        tests += mutations(validate_financial, args, [
            (("rows", integer, "display_steps", 0), float(rows[integer]["display_steps"][0])),
            (("rows", coarse, "display_steps", 0), rows[coarse]["display_steps"][1]),
            (("rows", coarse, "source_unit_precision_note"), financial["definitions"]["display_steps"]),
            (("definitions", "yoy"), financial["definitions"]["operating_margin"]),
            (("definitions",), {**financial["definitions"], "comparison_approved": True}),
            (("comparison_approved",), True),
            (("business_use",), True),
            (("rows", 0, "source_clocks", 0, "seen_at"), financial["indexed_at"]),
            (("rows", 0, "ready_at"), rows[0]["measured"]),
            (("rows", 0, "inputs", 0), rows[0]["inputs"][1]),
            (("rows", 0, "yoy"), rows[1]["yoy"]),
            (("rows", held, "held"), False),
            (("rows", held, "yoy"), rows[0]["yoy"]),
            (("rows", missing, "operating_margin"), rows[0]["operating_margin"]),
            (("rows", inferred, "op_basis"), "direct"),
            (("rows", inferred, "source_refs"), rows[inferred]["source_refs"][:-1]),
        ])
        reject(validate_financial, financial, summary.rsplit("\n", 2)[0], *args[2:])
        reject(validate_financial, financial, "#" + summary, *args[2:])
        altered = deepcopy(details)
        altered[0][-1] += " "
        reject(validate_financial, financial, summary, altered, *args[3:])
        tests += 3
    return tests
