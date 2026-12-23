"""Read-only S94 diagnostics on the already inspected HIST-27 prefix."""
from math import fsum, isclose, isfinite, log

from . import phase_metrics, phase_reports, phase_replay, phase_scale, risk_bands
from .core import canonical, check, decode
from .shadow_exchange import private_read

COUNT = ("issued", "n", "hits", "votes")
TERMS = ("aligned", "opposed", "penalty", "scale", "mean")


def _close(x, y):
    check(isfinite(x) and isfinite(y) and isclose(x, y, abs_tol=1e-11, rel_tol=1e-10),
          "ATTRIBUTION_MISMATCH")


def _terms(p, y):
    # The zero prediction has the same sigma as the new forecast.
    mu, s, old = p["mu"], p["sd"]["primary"], p["sd"]["base"]
    align = (mu / s) * (y / s)
    cost = (mu / s)**2 / 2
    change = log(old / s) + (((y - mu) / old)**2 - ((y - mu) / s)**2) / 2
    vote = bool(mu and y)
    return dict(n=1, hits=int(vote and (mu > 0) == (y > 0)), votes=int(vote),
                aligned=max(align, 0.), opposed=min(align, 0.), penalty=cost,
                scale=change, mean=align - cost)


def _sum(rows, divisor):
    counts = {k:sum(r[k] for r in rows) for k in COUNT}
    # Missing days are not observations. An empty cell on a scored day contributes zero.
    values = {k:fsum(r[k] for r in rows) / divisor if divisor else None for k in TERMS}
    if divisor:
        _close(values["aligned"] + values["opposed"] - values["penalty"], values["mean"])
        check(all(isfinite(v) for v in values.values()), "ATTRIBUTION_NONFINITE")
    return dict(counts, **values)


def _grid(points, labels, steps, expected):
    by_cell = [[] for _ in phase_scale.CELLS]
    for p in points:
        step = p["step"]
        if step not in steps:
            continue
        row = dict(issued=1, n=0, hits=0, votes=0, **dict.fromkeys(TERMS, 0.))
        if step in labels:
            row.update(_terms(p, labels[step]))
        by_cell[p["cell"]].append(row)
    n = sum(r["n"] for part in by_cell for r in part)
    cells = [_sum(part, n) for part in by_cell]
    total = _sum(cells, int(bool(n)))
    sides = expected["side"]
    current = sides["primary"]
    counts = [expected["issued"], expected["n"], current["hits"], current["votes"]]
    check(canonical([total[k] for k in COUNT]) == canonical(counts)
          and expected["missing"] == total["issued"] - n, "ATTRIBUTION_COUNTS")
    if n:
        _close(total["mean"], current["log_score"] - sides["zero"]["log_score"])
        _close(total["scale"], current["log_score"] - sides["base"]["log_score"])
    return dict(total=total, cells=cells)


def split(points, labels, expected):
    """Original slot grid only. Do not renumber partial days or refit the forecasts."""
    phase_metrics._check_inputs(points, labels)
    check(all(p["cell"] // 3 == phase_scale.BLOCKS[j] for j, p in enumerate(points)),
          "ATTRIBUTION_TIME")
    try:
        return {key:_grid(points, labels, frozenset(steps), expected[key])
                for key, steps in risk_bands.GRIDS.items()}
    except ArithmeticError as exc:
        raise ValueError("ATTRIBUTION_OVERFLOW") from exc


def _pool(days):
    def combine(rows):
        active = [r for r in rows if r["total"]["n"]]
        def reduce_part(items):
            result = _sum([r for r in items if r["mean"] is not None], len(active))
            result.update({k:sum(r[k] for r in items) for k in COUNT})
            return result
        cells = [reduce_part([r["cells"][j] for r in rows]) for j in phase_scale.CELLS]
        return dict(days=len(active), total=reduce_part([r["total"] for r in rows]),
                    cells=cells)
    return {g:combine([day[g] for day in days]) for g in risk_bands.GRIDS}


def read(refs):
    """Rebind actuals and estimates to the independently checked, fixed development horizon."""
    summary, closes, _ = phase_reports.read(refs)
    args, summary_pin, state_pin, _, proof_pin = refs
    _, index, before, prices, origin, _, end = phase_replay._context(**args)
    check(len(index) == len(closes), "ATTRIBUTION_SCOPE")
    parent, folder = args["parent"], args["output"]
    audit = phase_replay.prior
    daily = []
    for (day, ip, cp), row in zip(index, closes):
        check(row["day"] == day and row["price"] == cp, "ATTRIBUTION_DAY")
        issue = decode(private_read(folder / (day + ".issue.json"), row["issue"]))
        fit = decode(private_read(folder / (day + ".model.json"), issue["fit"]))
        price, source = audit._open(parent, day, row["cap"], before, prices, ip)
        check(issue["parent"] == price["bound_issue"], "ATTRIBUTION_PARENT")
        before, labels, full, reason = audit._close(parent, day, ip, cp, price, source)
        check(row["parent"] == before and row["full"] is full and row["reason"] == reason,
              "ATTRIBUTION_RESULT")
        prices = cp
        observed, feedback = phase_scale.settle(day, source["forecasts"], issue["points"],
                                                 issue["seal"], fit["model"], labels, full)
        check(phase_reports._pin(feedback) == row["feedback"], "ATTRIBUTION_FEEDBACK")
        daily.append(dict(day=day, **split(issue["points"], observed, row["grids"])))
    check(before == origin["head"] and prices == end and closes[-1]["receipt"] == summary["head"],
          "ATTRIBUTION_TAIL")
    return dict(schema="HIST-27/attribution-v1", summary=summary_pin, proof=proof_pin,
                state=state_pin, diagnostic=True, **phase_replay.LIMITS, days=daily,
                full=_pool(daily), recent=_pool([r for r in daily if r["day"][:4] == "2026"]))
