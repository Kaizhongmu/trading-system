"""Joint daily event increments. Labels enter this weekly worker only."""
from __future__ import annotations

from collections import defaultdict
from math import fsum, isfinite

from ..baseline import _number
from ..core import check, instant
from ..events import direction_group
from ..hierarchical import response_scale
from .daily_data import pin


def group(event):
    key = [
        event["type"],
        direction_group(event["direction"]),
        event["surprise"],
        event.get("regime", "unspecified"),
        event.get("era", "unspecified"),
    ]
    check(all(type(s) is str and s and "|" not in s for s in key), "EVENT_GROUP")
    return "|".join(key)


def exposure(event):
    d, i, c = (_number(event[k]) for k in ("direction", "intensity", "credibility"))
    check(-1 <= d <= 1 and 0 <= i <= 1 and 0 <= c <= 1, "EVENT_EXPOSURE")
    return 0.0 if direction_group(d) == "neutral" else d * i * c


def parent_id(event):
    # Agent 3's child and parent IDs include the company. A single issuer
    # document can also affect several tickers. Count that document once.
    return (
        event.get("document_ref")
        or event.get("parent_event_id")
        or event.get("parent_id")
        or event["event_id"]
    )


def _inverse(a):
    """Small connected blocks only. A singular overlap never creates evidence."""
    n = len(a)
    mat = [row + [float(i == j) for j in range(n)] for i, row in enumerate(a)]
    tol = max(a[j][j] for j in range(n)) * 1e-10
    for j in range(n):
        i = max(range(j, n), key=lambda k: abs(mat[k][j]))
        if abs(mat[i][j]) <= tol:
            return None
        mat[i], mat[j] = mat[j], mat[i]
        mat[j] = [v / mat[j][j] for v in mat[j]]
        for k in range(n):
            if k != j and mat[k][j]:
                mat[k] = [x - mat[k][j] * y for x, y in zip(mat[k], mat[j])]
    return [r[n:] for r in mat]


def _blocks(rows):
    neighbors = defaultdict(set)
    for _, _, x, _, _ in rows:
        for col in x:
            neighbors[col].update(x)
    while neighbors:
        pending = [next(iter(neighbors))]
        block = set()
        while pending:
            col = pending.pop()
            if col not in block:
                block.add(col)
                pending.extend(neighbors.pop(col) - block)
        yield sorted(block), [row for row in rows if next(iter(row[2])) in block]


def _fit_block(cols, rows):
    """No intercept. Sandwich variance clusters shared shocks by trading day."""
    ix = {key: i for i, key in enumerate(cols)}
    n = len(cols)
    gram, rhs = [[0.0] * n for _ in cols], [0.0] * n
    for _, _, x, y, w in rows:
        for c, v in x.items():
            i = ix[c]
            rhs[i] += v * w * y
            for b, r in x.items():
                gram[i][ix[b]] += v * w * r
    inverse = _inverse(gram)
    if inverse is None:
        return {}
    coefs = {key: fsum(a * b for a, b in zip(inverse[ix[key]], rhs)) for key in cols}
    scores = defaultdict(lambda: [0.0] * n)
    for day, _, x, y, w in rows:
        err = y - fsum(coefs[key] * value for key, value in x.items())
        for key, value in x.items():
            scores[day][ix[key]] += w * value * err
    if len(scores) <= n:
        return {}
    result = {}
    correction = len(scores) / (len(scores) - 1)
    for key, coef in coefs.items():
        v = correction * fsum(
            fsum(a * b for a, b in zip(inverse[ix[key]], score)) ** 2 for score in scores.values()
        )
        check(isfinite(coef) and isfinite(v), "UNSTABLE_RESPONSE")
        result[key] = coef, v
    return result


def _joint(rows, support, threshold):
    """Remove contaminated rows, then repeat support checks before fitting."""
    while rows:
        parents = defaultdict(set)
        for day, name, x, _, _ in rows:
            for col in x:
                parents[col].update(support[day, name, col])
        short = {col for col, ids in parents.items() if len(ids) < threshold}
        if not short:
            break
        rows = [r for r in rows if short.isdisjoint(r[2])]
    results = {}
    for cols, block in _blocks(rows):
        for col, (value, var) in _fit_block(cols, block).items():
            results[col] = value, var, len(parents[col])
    return results


def _quarantine(blocked, calendar, days, ordinal, event, symbols, cutoff):
    """A single residual cannot be reassigned when an overlapping exposure is disputed."""
    for version in (event, *event.get("attributions", ())):
        first = version.get("first_day")
        if first not in ordinal or (
            version.get("available_at") and instant(version["available_at"]) > cutoff
        ):
            continue
        start = ordinal[first]
        publication = version.get("first_published_at")
        # An intraday release cannot affect the already realized overnight move.
        # Otherwise cover both sides unless an explicit time establishes the boundary.
        intraday = version.get("session_type") == "intraday"
        if publication:
            at = instant(publication)
            intraday = instant(calendar[first]["open_at"]) <= at < instant(calendar[first]["close_at"])
        for k, day in enumerate(days[start : start + 11]):
            for symbol in symbols:
                blocked.add((day, symbol, "id"))
                if k or not intraday:
                    blocked.add((day, symbol, "on"))


def _observed(calendar, labels, cutoff, names, held=frozenset()):
    """Resolve by parent and symbol. Never use post-event revisions as initial features."""
    days = list(calendar)
    ordinal = {day: i for i, day in enumerate(days)}
    events, outcomes, observed, snapshots = {}, {}, {}, {}
    candidates = defaultdict(list)
    exclusions = defaultdict(int)
    blocked = set()
    # The event itself may have no mature label at one of the intervening ages.
    # Use the as-of register plus the original labels, never a future revision.
    if isinstance(held, dict):
        for entry in held.values():
            _quarantine(
                blocked,
                calendar,
                days,
                ordinal,
                entry,
                names.intersection(entry.get("symbols", ())),
                cutoff,
            )
    for row in labels:
        day, name = row["day"], row["symbol"]
        if name not in names or day >= days[-1] or instant(row["available_at"]) > cutoff:
            continue
        if day not in ordinal or row["event"]["first_day"] not in ordinal:
            exclusions["OUTSIDE_EVENT_CALENDAR"] += 1
            continue
        session = calendar[day]
        check(instant(session["close_at"]) <= instant(row["available_at"]), "IMMATURE_LABEL")
        event, k = row["event"], row["k"]
        if event.get("event_id") in held:
            _quarantine(blocked, calendar, days, ordinal, event, {name}, cutoff)
            exclusions["DISPUTED_EVENT_LINK"] += 1
            continue
        if event.get("review_reasons") or event.get("is_backfill"):
            exclusions["UNAPPROVED_EVENT_FEATURES"] += 1
            continue
        first = event["first_day"]
        check(type(k) is int and 0 <= k <= 10 and ordinal[day] - ordinal[first] == k, "LABEL_AGE")
        known = instant(event["available_at"])
        check(known <= instant(row["available_at"]) and name in event["symbols"], "LABEL_SCOPE")
        if known >= instant(calendar[first]["close_at"]):
            exclusions["LATE_EVENT_FEATURES"] += 1
            continue
        parent, child = parent_id(event), event["event_id"]
        check(type(parent) is str and parent and type(child) is str and child, "EVENT_PARENT")
        identity = child, name
        check(events.setdefault(identity, event) == event, "LABEL_REVISION_MIX")
        key = child, name, k
        if key in snapshots:
            check(snapshots[key] == row, "LABEL_CONFLICT")
            continue
        snapshots[key] = row
        for side in ("on", "id"):
            value = row[side + "_bps"]
            if value is None or (side == "on" and known >= instant(session["open_at"])):
                continue
            # A partial first day cannot be treated as the whole open-to-close period.
            if k == 0 and known >= instant(session["open_at"]):
                exclusions["PARTIAL_FIRST_DAY"] += 1
                continue
            target = day, name, side
            candidates[target].append((first, child, _number(value), row.get("source"), row.get("beta")))
    rebased = 0
    for target, entries in candidates.items():
        if target in blocked:
            exclusions["DISPUTED_OVERLAP"] += 1
            continue
        # Labels are residuals under their own pre-event fits. In an overlap use
        # one pre-window basis, belonging to the earliest event, for the one
        # realized outcome. Source changes or a disagreement under the same
        # beta are evidence conflicts and the entire observation is withheld.
        keys = {}
        conflict = len({e[3] for e in entries}) > 1
        for _, _, value, source, beta in entries:
            if keys.setdefault(beta, value) != value:
                conflict = True
        if len(set(keys.values())) > 1:
            if not source or None in keys:
                conflict = True
            elif not conflict:
                rebased += 1
        if conflict:
            exclusions["OVERLAP_RETURN_CONFLICT"] += 1
            continue
        outcomes[target] = min(entries, key=lambda e: e[:2])[2]
        for _, child, *_ in entries:
            observed[target, child] = events[child, target[1]]
    audit = dict(rebased_observations=rebased, exclusions=dict(exclusions))
    return ordinal, events, outcomes, observed, pin([snapshots[k] for k in sorted(snapshots)]), audit


def fit_curves(settings, calendar, labels, cutoff, config, *, held=frozenset()):
    symbol = settings["symbol"]
    names = {symbol, *settings["peers"]}
    rule = config["R01"]
    half_life = config["overlay"]["T07"]["half_life_sessions"]
    ordinal, events, outcomes, observed, snapshot, audit = _observed(
        calendar, labels, cutoff, names, held
    )
    active = defaultdict(list)
    for (_, name), event in sorted(events.items()):
        parent = parent_id(event)
        start = ordinal[event["first_day"]]
        for k in range(11):
            active[start + k, name].append((parent, event, k))
    sessions = len({d for d, _, _ in outcomes})
    by_group = defaultdict(set)
    for event in observed.values():
        if exposure(event):
            by_group[group(event)].add(parent_id(event))
    curves = {
        key: dict(
            group_events=len(ids),
            mode="POOLED",
            scale=1.0,
            scale_variance=0.0,
            instrument_events=0,
            h_on=[None] * 11,
            h_id=[None] * 11,
        )
        for key, ids in sorted(by_group.items())
    }
    report = dict(
        snapshot=snapshot,
        mature_sessions=sessions,
        curves=curves,
        gaps=list(audit["exclusions"]),
        **audit,
        half_life=half_life,
        method="joint_increment_day_cluster",
        observations=len(outcomes),
        joint_observations=0,
    )
    if sessions < rule["mature_sessions"]:
        report["gaps"].append("SHORT_EVENT_LIBRARY")
        return report
    scales, target_ids = [], defaultdict(set)
    count = len(ordinal) - 2
    for side in ("on", "id"):
        rows, ids = [], defaultdict(set)
        for (day, name, part), outcome in sorted(outcomes.items()):
            if part != side:
                continue
            x = defaultdict(float)
            entries = active[ordinal[day], name]
            if any(
                k == 0 and instant(e["available_at"]) >= instant(calendar[day]["open_at"])
                for _, e, k in entries
            ):
                continue
            represented = set()
            for parent, event, k in entries:
                value = exposure(event)
                if not value:
                    continue
                col = group(event), k
                if (col, parent) in represented:
                    continue
                represented.add((col, parent))
                if col[0] not in curves:
                    curves[col[0]] = dict(
                        group_events=0,
                        mode="POOLED",
                        scale=1.0,
                        scale_variance=0.0,
                        instrument_events=0,
                        h_on=[None] * 11,
                        h_id=[None] * 11,
                    )
                x[col] += value
                ids[day, name, col].add(parent)
            if x:
                report["joint_observations"] += int(len(entries) > 1)
                rows.append((day, name, x, outcome, 2 ** (-(count - ordinal[day]) / half_life)))
        # For a shared announcement, equalize the total weight across its companies.
        totals = defaultdict(int)
        for day, _, x, _, _ in rows:
            totals[day, tuple(sorted(x.items()))] += 1
        rows = [(d, s, x, y, w / totals[d, tuple(sorted(x.items()))]) for d, s, x, y, w in rows]
        estimates = _joint(rows, ids, rule["group_events"])
        for (key, k), (coef, variance, n) in estimates.items():
            w = n / (n + rule["strength"])
            curves[key]["h_" + side][k] = dict(
                increment_bps=w * coef,
                weight=w,
                raw_bps=coef,
                variance_bps2=w * w * variance,
                eligible_events=n,
            )
        for day, name, x, y, w in rows:
            if name != symbol or not x.keys() <= estimates.keys():
                continue
            z = defaultdict(float)
            for (key, k), value in x.items():
                point = curves[key]["h_" + side][k]
                # Estimate relative scale against the raw shared shape. Using
                # the already shrunk increment here would make an average stock
                # spuriously "stronger" and reverse the R01 pooled shrinkage.
                z[key] += value * point["raw_bps"]
                if value * point["raw_bps"]:
                    target_ids[day, name, key].update(ids[day, name, (key, k)])
            if any(z.values()):
                scales.append((day, name, dict(z), y, w))
    # Scale only identified groups, hold other multipliers at exactly one.
    for key, curve in curves.items():
        curve["instrument_events"] = len(
            {parent for (_, _, g), parents in target_ids.items() if g == key for parent in parents}
        )
    eligible = {g for g, c in curves.items() if c["instrument_events"] >= rule["instrument_events"]}
    scale_rows = []
    for d, s, x, y, w in scales:
        z = {k: v for k, v in x.items() if k in eligible and v}
        if z:
            scale_rows.append((d, s, z, y - fsum(v for k, v in x.items() if k not in z), w))
    for key, (raw, var, n) in _joint(scale_rows, target_ids, rule["instrument_events"]).items():
        scaling = response_scale(n, raw)
        curves[key].update(
            mode="FITTED", raw_scale=raw, scale_variance=var * scaling["weight"] ** 2, **scaling
        )
    if not any(any(c["h_on"]) or any(c["h_id"]) for c in curves.values()):
        report["gaps"].append("NO_IDENTIFIED_CURVE")
    return report
