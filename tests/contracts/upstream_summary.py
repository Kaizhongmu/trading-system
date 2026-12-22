"""Q02 只读联合复验。外部回执及其独立摘要由获准本机提供。"""

import argparse
import re
from pathlib import Path

import comparison_review
import filing_followup
import filing_summary
import press_review
import status_review
from cash_review import reject
from selection_research import digest
from upstream_research import check, controlled

LAST = 43
SUMS = "SHA256SUMS"
HANDOFF = "交接与验收.md"


def private_file(folder, name):
    data = controlled(folder, name)
    info = (folder / name).stat()
    check(info.st_nlink == 1 and not info.st_mode & 0o077, "须为受控本机文件")
    return data


def receipts(raw, expected):
    check(digest(raw) == expected, "回执未通过外部摘要核对")
    pins = []
    for i, line in enumerate(raw.decode("ascii").splitlines(), 1):
        number, files, handoff = line.split("\t")
        check(number == str(i) and all(re.fullmatch("[a-f0-9]{64}", s) for s in (files, handoff)),
              "须按受验顺序输入两份独立摘要")
        pins.append((files, handoff))
    check(len(pins) == LAST and len(set().union(*pins)) == 2 * LAST, "回执数量或唯一性不符")
    return pins


def contents(raw):
    entries = {}
    for line in raw.decode().splitlines():
        expected, name = line.split("  ", 1)
        path = Path(name)
        check(re.fullmatch("[a-f0-9]{64}", expected) and not path.is_absolute()
              and ".." not in path.parts and path.name and str(path) == name
              and name not in entries and name not in (SUMS, HANDOFF), "异常清单条目")
        entries[name] = expected
    check(entries, "空清单")
    return entries


def identity(raw, handoff, pins):
    check((digest(raw), digest(handoff)) == pins and pins[0] in handoff.decode(),
          "清单或清单外交接与受验版本不符")


def inventory(root, n, pins):
    raw = private_file(root, SUMS)
    identity(raw, private_file(root, HANDOFF), pins)
    listed = contents(raw)
    found = set()
    pending = [root]
    while pending:
        folder = pending.pop()
        check(not folder.stat().st_mode & 0o077, "目录权限不符")
        for path in folder.iterdir():
            check(not path.is_symlink(), "拒绝目录内链接")
            if path.is_dir():
                pending.append(path)
                continue
            name = path.relative_to(root)
            check(path.is_file(), "异常文件类型")
            if str(name) in (SUMS, HANDOFF):
                continue
            # 早期工作簿的清单外诊断输出从未作为输入。只跳过该目录下的诊断附件。
            if n == 2 and name.parts[0] == "outputs" and path.name.endswith(".inspect.ndjson"):
                continue
            key = str(name)
            check(key in listed and digest(private_file(folder, path.name)) == listed[key],
                  "原件版本或归属不符")
            found.add(key)
    check(found == set(listed), "受验原件不齐")
    if n >= 36:
        expected = {"records", "communicate"} if n == 41 else set()
        check({d for d in ("records", "communicate") if (root / d).exists()} == expected,
              "仅允许已核有消息批")
    return len(found)


def probes(raw, expected, roots, pins):
    reject(receipts, raw, pins[-1][0])
    swapped = raw.splitlines(keepends=True)
    swapped[-2:] = reversed(swapped[-2:])
    other = b"".join(swapped)
    reject(receipts, other, digest(other))
    reject(receipts, raw + raw, expected)
    total = 3
    for i in range(35, LAST):
        current, sibling = roots[i], roots[i - 1]
        raw_sum = private_file(current, SUMS)
        hand = private_file(current, HANDOFF)
        reject(identity, raw_sum, private_file(sibling, HANDOFF), pins[i])
        reject(identity, private_file(sibling, SUMS), hand, pins[i])
        reject(inventory, sibling, i + 1, pins[i])
        total += 3
    return total


def review(paths, receipt, expected, run_probes=False):
    check(len(paths) == LAST and all(p.is_dir() and not p.is_symlink() for p in paths)
          and not receipt.is_symlink(), "缺批或入口链接")
    roots = [p.resolve(strict=True) for p in paths]
    receipt = receipt.resolve(strict=True)
    check(len(set(roots)) == LAST and all(p not in receipt.parents for p in roots),
          "批次重复或回执来源不独立")
    raw = private_file(receipt.parent, receipt.name)
    pins = receipts(raw, expected)
    counts = [inventory(p, n, pins[n - 1]) for n, p in enumerate(roots, 1)]
    print(f"清单内 {sum(counts)} 件及清单外 {len(pins)} 份交接版本相符。")
    filing_followup.review(roots[:35], pins[34][0], [pair[0] for pair in pins[19:34]])
    totals = [probes(raw, expected, roots, pins) if run_probes else 0]
    for module in (press_review, filing_summary, comparison_review, status_review):
        totals.append(module.review(roots, run_probes))
    if run_probes:
        check(all(type(n) is int and n > 0 for n in totals), "缺少分项拒收复验")
        print(f"回执、读报、申报、比较、资格与标杆各组拒收数 {totals}，合计 {sum(totals)}。")
    check(raw == private_file(receipt.parent, receipt.name)
          and counts == [inventory(p, n, pins[n - 1]) for n, p in enumerate(roots, 1)],
          "验收过程中受验件发生变化")
    print("R36 至 R43 离线复验通过。未批准业务使用。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--probes", action="store_true")
    args = parser.parse_args()
    try:
        review(args.roots, args.receipts, args.receipt_sha256, args.probes)
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError,
            RuntimeError, ArithmeticError) as error:
        raise SystemExit(f"拒收。请在受控本机核对 {type(error).__name__}。") from None
