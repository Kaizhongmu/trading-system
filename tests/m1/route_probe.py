"""Offline row choices versus the original full editorial sheet. Only anonymous counts leave."""
import json
from collections import Counter
from dataclasses import replace
from unittest.mock import patch

from trading_system.core import check, digest
from trading_system.editorial import Material, RowPick
from trading_system.publisher_review import PublisherReview
from trading_system.triage import Target

if __package__:
    from . import desk_probe as desk, editorial_probe as web, test_editorial as tokens
else:
    import desk_probe as desk, editorial_probe as web, test_editorial as tokens


def _sealed(case):
    # Capture the actual private work order returned at finish, never rebuild it from a summary.
    sealed = []

    class Capture(PublisherReview):
        def finish(self):
            report, result = super().finish()
            sealed.append(result)
            return report, result

    trial = desk._Desk(case)
    with patch.object(desk, "PublisherReview", Capture):
        report, checkpoint, projections = trial.exercise(True)
    desk._reconcile(trial, report, checkpoint, projections)
    result, = sealed
    return result


def _pairs(case):
    # Control sheet from the original plan. Failed approval creates no rows.
    # Later binding failure instead keeps six withheld positions in the ledger.
    check(case in desk.CASES, "CASE")
    items = tuple(range(42)) if case == "one" else (*range(18), *range(24, 42))
    rows = range(36) if case == "approval_timeout" else items
    return tuple(zip(rows, items))


def _material(k):
    return replace(tokens.SOURCE, batch_ref="b", leader=str(k), record_ref=f"r{k}",
                   publisher=f"p{k // 6}", channel="apple_news", target_ref=f"t{k}", title=f"h{k}")


def _sheet(pairs):
    rows = []
    for row, k in pairs:
        target = Target(str(k), f"p{k // 6}", "apple_news", "s", f"t{k}", f"h{k}", "v",
                        query=f"q{k // 2 % 3}", screen_ref=f"new{k // 2}")
        rows.append(replace(tokens.REQ, position=row, target=target, source=_material(k)))
    return rows


def _review(work, originals, case=None):
    replies, approvals = tokens.answers(work) if case is None else web._answers(work.tasks, case)
    reviewed = work.review(replies, approvals=approvals, originals=originals,
                           as_of=tokens.T[6] if case is None else web.END)
    rows = tuple(reviewed.for_request(i) for i in range(work.summary()["requests"]))
    check(all(not row["registered"] and not row["delivered"] for row in rows), "LOCAL_ONLY")
    return reviewed.summary(), rows, reviewed.open_items()


def _compare(book, sheet, picks, materials, originals, final, as_of, case=None):
    original = book.editorial_work(sheet(), approved=sheet(), originals=originals, as_of=as_of)
    approved = sheet()
    routed = book.editorial_from_rows(picks, materials=materials, approved=approved,
                                      originals=originals, as_of=as_of)
    check(original.tasks == routed.tasks and original.summary() == routed.summary(), "TASKS")
    before = _review(original, final, case)
    after = _review(routed, final, case)
    check(before == after, "FIELD_RESULTS")
    summary, rows, gaps = after
    check(len(picks) == len(rows) == len(approved), "SHEET_SIZE")
    return dict(full_rows_replaced=len(rows), picks=len(picks), approval_rows=len(approved),
                materials=len(materials), tasks=len(routed.tasks), open_items=len(gaps),
                **summary), rows, routed.tasks


def compare(case="one"):
    pairs = _pairs(case)
    picks = tuple(RowPick(row, f"r{k}", "u", "method", "permission", tokens.FIELDS)
                  for row, k in pairs)
    materials = tuple(_material(k) for _, k in reversed(pairs))
    originals = {(f"r{k}", "u"): tokens.RAW for _, k in pairs}
    result = _sealed(case)
    account, checkpoint = result.accounting(), result.checkpoint()
    visible = Counter(p["row"] for r in account["requests"] for p in r["waiting"])
    check(visible == Counter({row: 2 for row, _ in pairs}), "SHARED_POSITIONS")
    findings, _ = checkpoint
    for row, k in pairs:
        check(findings[row].target.origin == str(k) and findings[row].record_ref == f"r{k}", "ROW")
    if case == "binding_timeout":
        check(all(r.reason == "SOURCE_TIMEOUT" and r.record_ref is None for r in findings[18:24]),
              "WITHHELD")
    counts, outputs, tasks = _compare(result, lambda: _sheet(pairs), picks, materials,
                                      originals, originals, tokens.T[3])
    check(tuple((t.field, t.positions) for t in tasks) ==
          tuple((field, (i,)) for i in range(len(pairs)) for field in tokens.FIELDS), "FIELD_ORDER")
    check(all(r["status"] == "checked_fields" and r["values"] == tokens.VALUES for r in outputs),
          "CHECKED_FIELDS")
    check((result.accounting(), result.checkpoint()) == (account, checkpoint), "CHANGED_LEDGER")
    return dict(counts, visible=sum(visible.values()), ledger_rows=len(findings),
                next_source_row=next(row for row, k in pairs if k == 24))


def compare_web(case="shared"):
    check(case in ("shared", "missing", "changed"), "WEB_CASE")
    picks = tuple(RowPick(i, web.OTHER if i == 1 else web.FIRST, article, method, permission, fields)
                  for i, article, method, permission, fields, _ in web.SHEET)
    materials = []
    for record, owner, article in ((web.OTHER, "b", "x"), (web.FIRST, "a", "y"),
                                   (web.FIRST, "a", "x")):
        exact = article == "x"
        materials.append(Material("batch", owner, 1, record, article, "p", "web", "x", "v", "s", "h",
                                  digest(web.ORIGINALS[record, article]), "body",
                                  "exact" if exact else "unknown", web.START if exact else None,
                                  web.START, web.START))
    originals, final = web.ORIGINALS.copy(), web.ORIGINALS.copy()
    plan = web.PLAN
    if case == "missing":
        del originals[web.FIRST, "y"]
        plan = tuple(t for t in plan if t[1][0] != 3)
    if case == "changed":
        final[web.FIRST, "x"] += b" "
    batch, receipts = web._read()
    counts, rows, tasks = _compare(batch, lambda: web._sheet(False), picks, tuple(materials),
                                   originals, final, web.START, case)
    check(tuple((t.field, t.positions) for t in tasks) == plan, "WEB_TASKS")
    check(rows == tuple(web._expected(i, plan, case) for i in range(len(web.SHEET))), "WEB_ROWS")
    return dict(counts, receipts=receipts)


if __name__ == "__main__":
    print(json.dumps(dict(publishers={c: compare(c) for c in desk.CASES},
                          web={c: compare_web(c) for c in ("shared", "missing", "changed")}),
                     sort_keys=True))
