"""Reconstruct the sealed desk display solely from addressed shadow packets."""
from collections import defaultdict

from .closed_session import _check_bar, make_observation
from .core import ET, canonical, check, digest, instant
from .desk_inputs import settings
from .hierarchical import fit_daily
from .research_scores import _WEIGHTS


def _same(left, right, reason):
    check(canonical(left) == canonical(right), reason)


def _index(messages, started, published):
    deadline = instant(published)
    routes = defaultdict(dict)
    ready = {}
    for packet in messages:
        e, p = packet["envelope"], packet["payload"]
        kind, role = e["message_type"], e["consumer"]
        mid = e["message_id"]
        if kind == "markets.bar":
            key = p["instrument_id"] + "/" + p["session_date"]
        elif kind == "news.article":
            key = p["article_id"]
        elif kind == "predictions.forecast":
            key = p["instrument_id"] + "/" + p["slot_end"]
        elif kind == "communicate.view":
            key = "desk"
        elif kind == "communicate.fault":
            key = instant(p["detected_at"]).astimezone(ET).date().isoformat()
        else:
            key = p.get("instrument_id") or p["session_date"]
        identity = (e["run_id"], e["producer"], role, kind, key)
        check(mid == "msg-" + digest(canonical(identity)) and not e["is_backfill"], "DESK_ID")
        limit = instant(e["generated_at"])
        check(all(ready[parent] <= limit for parent in e["depends_on"]), "PARENT_CLOCK")
        ready[mid] = instant(e["effective_from"])
        if kind != "communicate.view":
            check(ready[mid] <= deadline, "AFTER_VIEW")
        if kind.startswith(("news.", "markets.")):
            check(e["as_of"] == started, "INPUT_CUTOFF")
        routes[kind, role][key] = (e, p)
    return routes


def _prices(routes, originals, receipt):
    calendar = [p for _, p in routes["markets.session", "part1"].values()]
    for role in ("agent3", "data", "part2"):
        _same([p for _, p in routes["markets.session", role].values()],
              calendar[-1:] if role == "part2" else calendar, "CALENDAR_ROUTE")
    sessions = {p["session_date"]: p for p in calendar}
    check(calendar[-1]["session_date"] == receipt["session"], "SESSION_DATE")
    bars = defaultdict(list)
    refs = defaultdict(list)
    observed = routes["markets.bar", "agent3"]
    expected = {}
    model = routes["markets.bar", "part1"]
    check(len(model) == receipt["records"], "BAR_COUNT")
    for key, (e, p) in model.items():
        symbol = p["instrument_id"]
        equity = symbol in originals
        check(p["kind"] == ("equity" if equity else "etf")
              and e["input_snapshot_refs"] == [p["source_ref"]], "PRICE_SOURCE")
        if equity:
            expected[key] = p
        else:
            _check_bar(p, sessions[p["session_date"]], symbol, receipt["started"])
        refs[symbol].append(e["message_id"])
        bars[symbol].append(p)
    _same({key: p for key, (_, p) in observed.items()}, expected, "PRICE_FORK")
    daily = defaultdict(list)
    for e, p in observed.values():
        check(e["input_snapshot_refs"] == [p["source_ref"]], "PRICE_SOURCE")
        daily[p["instrument_id"]].append(e["message_id"])
    days = [day for day, row in sessions.items() if row["close_at"]]
    for symbol, rows in bars.items():
        dates = [p["session_date"] for p in rows]
        check(dates == days[days.index(dates[0]):][:len(rows)]
              and len({p["source_ref"] for p in rows}) == 1, "PRICE_SEQUENCE")
    failed = set(receipt["failures"])
    check(not failed.intersection(bars) and set(originals) <= failed.union(bars), "PRICE_GAP")
    return calendar, bars, refs, daily


def _models(originals, notes, calendar, bars, refs, receipt):
    stamp = receipt["started"]
    complete = {p["session_date"]: p["close_at"] for p in calendar
                if p["close_at"] and instant(p["close_at"]) <= instant(stamp)}
    closes = {s: {p["session_date"]: p["close"] for p in rows} for s, rows in bars.items()}
    # The archive records both funds without naming their roles. Require one
    # consistent market assignment across all fits, including degraded ones.
    markets = None
    sectors = {}
    for symbol, company in originals.items():
        note = notes[symbol, "diagnostic"]
        peers = [s for s, c in originals.items() if s != symbol and c["category"] == company["category"]]
        funds = set(note["refs"]) - originals.keys()
        check(len(funds) == 2 and funds <= set(bars).union(receipt["failures"])
              and sectors.setdefault(company["category"], funds) == funds, "FACTOR_SCOPE")
        _same(note["refs"], {s: refs[s][-22:] for s in (symbol, *peers, *funds)}, "MODEL_TRACE")
        matches = set()
        for market in funds:
            sector, = funds - {market}
            fit = fit_daily(closes, instrument_id=symbol, peers=peers, market=market, sector=sector,
                            as_of=stamp, dates=list(complete), close_times=complete, adjusted=False)
            if canonical(fit) == canonical(note["fit"]):
                matches.add(market)
        markets = matches if markets is None else markets & matches
        check(markets, "MODEL_REPLAY")


def _score(company, packet, projection, version, session):
    e, p = packet
    check(p["list_version"] == version and p["score_version"] == projection["batch"] + "-T01-preview"
          and p["membership"] == "regular" and p["provisional"]
          and instant(projection["as_of"]).astimezone(ET).date().isoformat()
          <= p["effective_session"] <= session
          and instant(company["observation_at"]) <= instant(projection["as_of"])
          <= instant(e["as_of"]) and len(e["input_snapshot_refs"]) == 2
          and e["input_snapshot_refs"][0] == p["company_snapshot_ref"], "SCORE_SOURCE")
    _same([(p["scores"][k], p["rationales"][k]) for k in _WEIGHTS],
          [(item["value"], item["reason"]) for item in company["scores"]], "SCORE_REPLAY")


def _daily(symbol, category, version, packet, rows, ids, articles, used, calendar, stamp):
    e, p = packet
    links, news = [], []
    for item in p["news"]:
        ref = item["article_ref"]
        check(ref in articles, "ARTICLE_ROUTE")
        article = articles[ref]
        used.add(ref)
        links.append(dict(article_ref=ref, credibility=article["credibility"],
                          available_at=article["available_at"]))
        news.append(dict(title=article["translated_title"] or article["title"],
                         url=article["source_url"], source=article["channel"],
                         observed_at=article["first_seen_at"]))
    check(e["depends_on"] == ids + [n["article_ref"] for n in links], "OBSERVATION_ROUTE")
    rebuilt = make_observation(symbol, category, version, rows, sessions=calendar,
                               as_of=stamp, links=links)
    _same(p, rebuilt, "OBSERVATION_REPLAY")
    return dict(kind="daily", symbol=symbol, refs=ids, news=news,
                observed_at=rows[-1]["received_at"] if rows else None,
                daily=[dict(date=r["session_date"], **{k: r[k] for k in
                            ("open", "high", "low", "close", "volume")}) for r in rows])


def _forecasts(routes, receipt, calendar, companies, quality):
    from .desk import _live_grid, _stop_codes
    result = {}
    stamps = set()
    minutes = settings()["slot_minutes"]
    for e, p in routes["predictions.forecast", "review"].values():
        symbol = p["instrument_id"]
        stamp = e["as_of"]
        stamps.add(stamp)
        _, slot = _live_grid(calendar[-1], minutes, stamp)
        qid = quality[0]["message_id"]
        check(symbol in companies and symbol not in result and p["observed_at"] == stamp
              and p["slot_end"] == slot and p["slot_minutes"] == minutes and p["affected_scope"] == "ALL"
              and p["target_session"] == receipt["session"] and p["quality_ref"] == qid
              and e["depends_on"] == [qid] and instant(quality[0]["effective_from"]) <= instant(stamp),
              "STOP_ROUTE")
        codes = quality[1]["alerts"]
        if "previously_withheld" in receipt:
            codes = _stop_codes(codes, instant(stamp) - instant(slot))
        check(p["reason_codes"] == codes, "STOP_CODES")
        result[symbol] = (e["message_id"], {k: p[k] for k in ("kind", "slot_end", "reason_codes")})
    prior = receipt.get("previously_withheld", 0)
    check(type(prior) is int and prior >= 0, "STOP_PRIOR")
    count = len(result) + prior
    check(len(stamps) <= 1 and count in (0, len(companies)), "STOP_COVERAGE")
    return result


def _scope(run, receipt, report):
    from .desk import run_notices
    from .refresh_sources import _sessions
    params = settings()
    rules = receipt["versions"]["rules"]
    check(rules in {"desk-shadow", "desk-shadow-v3", "desk-refresh-v3"}
          and run["source"] == "Market History"
          and run["version"] == params["version"] == receipt["versions"]["parameter"]
          and type(run["required_sessions"]) is int
          and run["required_sessions"] == params["shadow_minimum"]
          and type(run["effective_sessions"]) is int
          and run["effective_sessions"] == report["shadow_days"] == 0, "RUN_METADATA")
    target = None
    errors = receipt["failures"]
    # Pre-v3 receipts did not distinguish a cache scan from a refresh.
    # Require the exact regenerated wording. verify_update also checks the base plan.
    if rules == "desk-refresh-v3" or (
            rules == "desk-shadow" and run["notices"] != run_notices(None, errors)):
        target = _sessions(receipt["started"], params["calendar_version"])[-1]
    _same(run["notices"], run_notices(target, errors), "RUN_NOTICES")
    return target


def verify_projection(server, projection, receipt):
    from .desk import _MODEL, company_issues
    run = projection["runtime"]
    originals = {c["symbol"]: c for c in projection["companies"]}
    stamp = receipt["started"]
    routes = _index(server["messages"], stamp, run["as_of"])
    scores = routes["news.score", "review"]
    observations = routes["news.observation", "review"]
    check(originals and len(originals) == len(projection["companies"])
          and originals.keys() == run["companies"].keys() == scores.keys() == observations.keys(),
          "DESK_UNIVERSE")
    day = receipt["session"]
    check(day == instant(stamp).astimezone(ET).date().isoformat()
          and len({p["company_snapshot_ref"] for _, p in scores.values()}) == len(scores)
          and len({p["effective_session"] for _, p in scores.values()}) == 1, "SCORE_IDENTITY")
    view_e, view = routes["communicate.view", "local_desk"]["desk"]
    quality, report = routes["communicate.quality", "review"][day]
    part2 = routes["communicate.quality", "part2"][day]
    _same(report, part2[1], "QUALITY_FORK")
    target = _scope(run, receipt, report)
    check(view_e["as_of"] == run["as_of"] and view["mode"] == "degraded"
          and view["quality_ref"] == view_e["quality_ref"] == quality["message_id"]
          and view_e["reason_codes"] == report["alerts"]
          and view["forecast_ref"] is None, "VIEW_QUALITY")
    calendar, bars, refs, daily = _prices(routes, originals, receipt)
    forecasts = _forecasts(routes, receipt, calendar, originals, part2)
    notes = {(n["symbol"], n["kind"]): n for n in server["notices"].values()}
    expected_notes = {(symbol, kind) for symbol in originals for kind in ("daily", "diagnostic")}
    if "previously_withheld" in receipt:
        expected_notes.add((None, "directory"))
    check(len(notes) == len(server["notices"]) == len(view["notice_refs"])
          and notes.keys() == expected_notes, "NOTICE_SCOPE")
    screen = notes.get((None, "directory"), {}).get("result")
    prior = set(originals).difference(forecasts) if receipt.get("previously_withheld") else set()
    _models(originals, notes, calendar, bars, refs, receipt)
    articles = {e["message_id"]: p for e, p in routes["news.article", "agent3"].values()}
    used, binding = set(), []
    for symbol, company in originals.items():
        _score(company, scores[symbol], projection, view["list_version"], day)
        observation = observations[symbol]
        binding.extend((scores[symbol][0]["message_id"], observation[0]["message_id"]))
        daily_note = _daily(symbol, company["category"], view["list_version"], observation,
                            bars[symbol], daily[symbol], articles, used, calendar, stamp)
        _same(notes[symbol, "daily"], daily_note, "DAILY_REPLAY")
        fit = notes[symbol, "diagnostic"]["fit"]
        forecast = None
        if symbol in forecasts:
            mid, forecast = forecasts[symbol]
            binding.append(mid)
        row = run["companies"][symbol]
        expected = dict(daily=daily_note["daily"], adjusted=False, observed_at=daily_note["observed_at"],
                        observations=observation[1]["observations"], news=daily_note["news"],
                        model={k: fit.get(k) for k in _MODEL} if bars[symbol] else None,
                        forecast=forecast,
                        issues=company_issues(symbol, target, receipt["failures"], prior,
                                              forecast, screen, fit, daily_note))
        _same(row, expected, "COMPANY_REPLAY")
    check(used == articles.keys() and view["bindings"] == binding
          and view_e["depends_on"] == binding + [quality["message_id"]], "VIEW_COVERAGE")
