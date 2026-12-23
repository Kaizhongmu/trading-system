"""Append only anonymous historical development metrics after a complete on-disk replay."""
from trading_system import late_state, stock_scale_reports as reports
from trading_system.core import ET, canonical, check, decode, instant
from trading_system.shadow_exchange import private_read
from .replay_projection import _snapshot


def _project(row,base,through):
    check(base["phase"]=="development" and base["day"]==row["day"] and base["through"]==row["through"]==through
          and row["prior"][:12]==base["version"],"STOCK_VIEW_SOURCE")
    # The parent minute series includes the market. The contrast covers stocks only.
    check(row["counts"]["paired"]<=base["scored"] and row["counts"]["issued"]<=base["issued"],
          "STOCK_VIEW_COVERAGE")
    out = dict(day=row["day"],version=reports.run._pin(row["version"])[:12],through=through)
    for clock in ("all","fixed6"):
        g = row[clock]
        check(g is None or g["day"]==row["day"],"STOCK_VIEW_DATE")
        out[clock] = {k:g[k] for k in ("n","active_n","side")} if g else None
    return out


def overlay(page,manifest,refs):
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(value["schema"]==manifest["schema"] and late_state.no_credit(value) and late_state.no_credit(manifest)
          and {"center","center_at"}<=value.keys() and not {"stock","stock_at"}.intersection(value),
          "STOCK_TEMPLATE")
    source = refs[0]["source"]
    parent = decode(private_read(source["plan_path"],source["pin"]))
    check(parent["minute_pin"]==manifest["minute_sha256"], "STOCK_TEMPLATE_ORIGIN")
    _,books,proof = reports.read(refs)
    when = instant(proof["checked"])
    check(instant(value["center_at"])<when, "STOCK_TEMPLATE_TIME")
    value["stock_at"] = when.astimezone(ET).isoformat(timespec="microseconds")
    rows = [r for b in books for r in b["rows"]]
    prior = value["minute"]
    check(len(rows)==39 and len(prior)==127,"STOCK_VIEW_LENGTH")
    value["stock"] = [_project(row,prior[i],prior[i-2]["day"]) for i,row in enumerate(rows,61)]
    return canonical(value)


def lineage(base,refs):
    (args,summary,state,_,receipt),expected = refs
    return dict(base,center_projection=base["projection_sha256"],projection_sha256=expected,
                stock_sha256=summary,stock_plan_sha256=args["pin"],stock_state_sha256=state,
                stock_receipt_sha256=receipt)
