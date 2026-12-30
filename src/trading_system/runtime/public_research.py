"""Low-frequency public research on the desk's own clock and Communicate journal.

The I/O thread owns no database handle. A successful handoff authorizes only a
directory comparison. It is never a signed news delivery or a roster change.
"""
from __future__ import annotations

from concurrent.futures import Future
from datetime import timedelta
from threading import Thread

from ..core import ET, check, instant
from .inputs import Feed
from .owner_flow import _due, _later_decision, _notice, _pinned, _send
from .research_evidence import ref

_METHOD = "public-contracts/1"
_RUNNING = ("running-agent1", "running-agent2")
_BLOCKED = {
    "source": "未取得完整采购收件，或原件、时间核对未通过。",
    "evidence": "未找到两家不同采购机关对同一细分的独立正向合同。",
    "no_demand": "本批未取得合格的买方新闻或跨机关合同。请查看各来源缺项。",
    "directory_unavailable": "交易所目录不完整、过期或版本不一致。",
    "no_match": "目录中未找到能够核对的承约方或母公司，不能据此判为未上市。",
    "no_direct": "本轮仅匹配到待核关系，没有可直接对应的承约方，未发布新名单。",
    "buyer_unavailable": "补收的需求方新闻未取齐且没有合格观察，未发布新名单。",
    "buyer_empty": "补收未发现有需求方依据的新方向，未用联邦采购重复出刊。",
    "company": "公司材料与交接版本无法核对，暂停展示。",
    "interrupted": "上次研究中断，保留原记录。等待重新取件。",
}


def _scope(book, settings, at):
    restart = book.latest("direction_restart", at) or {}
    return dict(weeks=settings["weeks"], restart=restart.get("version"), method=_METHOD)


def _valid(row):
    return bool(row and row.get("version") == ref({k: v for k, v in row.items() if k != "version"}))


def _edition(book, topic, key, at):
    row = book.read(topic, key) if key else None
    check(row and row["version"] == key and instant(row["at"]) <= instant(at), "PUBLIC_VERSION")
    data = {k: v for k, v in row.items() if k != "version"}
    check(ref([topic, data]) == key, "PUBLIC_VERSION")
    return row


def _proposal(book, state, at):
    data = book.read("public_proposal", state["proposal"])
    handoff = _edition(book, "direction_handoff", state["handoff"], at)
    review = _edition(book, "public_source_check", handoff["review"], at)
    check(_valid(data) and state["proposal"] == data["version"] == handoff["proposal"] == review["proposal"]
          and handoff["actor"] == "communicate" and handoff["lane"] == _METHOD
          and handoff["batch"] == review["batch"] == state["batch"] and review["passed"] is True
          and data["weeks"] == state["scope"]["weeks"] and data["directions"]
          and handoff["directions"] == sorted(d["ref"] for d in data["directions"])
          and instant(state["started_at"]) <= instant(data["started_at"]) <= instant(data["at"])
          <= instant(review["at"]) <= instant(handoff["at"]) <= instant(at)
          < instant(_due(data["at"], data["weeks"])), "PUBLIC_HANDOFF")
    return data, handoff


def _ready(book, state, at):
    proposal, handoff = _proposal(book, state, at)
    census = book.read("public_companies", state["census"])
    use = _edition(book, "public_consumed", state["consumed"], at)
    check(_valid(census) and use["actor"] == "agent2" and use["proposal"] == proposal["version"]
          and use["handoff"] == handoff["version"]
          and use["census"] == census["version"] == state["census"]
          and census["proposal"] == proposal["version"] and census["companies"]
          and instant(handoff["at"]) <= instant(census["started_at"]) <= instant(census["at"])
          <= instant(use["at"]) <= instant(state["at"]), "PUBLIC_CENSUS")
    return proposal, handoff, census


def _state(book, state, at, status, **fields):
    body = {key: state[key] for key in ("scope", "batch", "started_at", "headlines", "proposal",
                                        "handoff", "buyer_news", "refresh_of", "refresh_until")
            if key in state}
    if (status == "blocked" and body.get("refresh_of") and not fields.get("retry_directory")
            and instant(at) < instant(body["refresh_until"])):
        # A supplement is one bounded scan. A directory retry reuses its own
        # handoff; an empty or failed search must not schedule repeated scans.
        fields["next_at"] = body["refresh_until"]
    return _send(book, "public_cycle", dict(body, at=at, status=status, **fields))


def _refresh_due(state, at):
    """An existing procurement-only publication predates buyer-news collection."""
    return (state.get("status") == "ready" and "buyer_news" not in state
            and "refresh_of" not in state and instant(state["at"]) < instant(at) < instant(state["next_at"]))


def _published(book, state, at):
    """Keep the exact previous publication only until its original deadline."""
    if state.get("status") == "ready" or not state.get("refresh_of"):
        return state
    prior = _edition(book, "public_cycle", state["refresh_of"], at)
    check(prior["status"] == "ready" and prior["scope"] == state["scope"]
          and prior["next_at"] == state["refresh_until"]
          and instant(prior["at"]) < instant(state["started_at"]) < instant(prior["next_at"])
          and instant(state["started_at"]) <= instant(state["at"]), "PUBLIC_REFRESH")
    return prior if instant(at) < instant(prior["next_at"]) else state


def _directory_detail(data):
    """Store only clocks and reason codes from a replayed, rejected source pair."""
    files = [{k: row[k] for k in ("kind", "generated_at", "observed_at", "error") if k in row}
             for row in data["sources"] if row["kind"] in ("listed", "other")]
    errors = {row.get("error") for row in files} - {None}
    if errors and errors <= {"DIRECTORY_STALE", "DIRECTORY_PREVIOUS_DAY"}:
        reason = "交易所目录超出时效，须为美东当天生成且实收时不超过两小时。"
    elif errors & {"TLS", "HTTP", "SIZE", "TRANSPORT", "CACHE"}:
        reason = "未取得两份可核对的交易所目录。"
    elif errors:
        reason = "交易所目录内容或生成时间未通过核对。"
    else:
        reason = ""
    if len({f["generated_at"] for f in files if "generated_at" in f}) > 1:
        reason += "两份交易所目录的生成时间不一致。"
    return reason or _BLOCKED["directory_unavailable"], dict(version=data["version"], files=files)


def _block(book, state, at, err, *, rejected=None):
    # A stale overnight directory needs a new directory, not another search
    # or another handoff. Preserve the original proposal and its expiry.
    retry_directory = (err in ("directory_unavailable", "interrupted")
                       and state["status"] == "running-agent2" and "handoff" in state
                       and instant(at) < instant(_due(state["started_at"], state["scope"]["weeks"])))
    reason, detail = _BLOCKED[err], {}
    if retry_directory:
        if err == "interrupted":
            _proposal(book, state, at)
            reason = "公司目录核对中断，保留原方向交接。"
        elif rejected is not None:
            reason, detail["directory_check"] = _directory_detail(rejected)
    delay = timedelta(hours=1 if retry_directory else 6)
    retry = (instant(at).astimezone(ET) + delay).isoformat()
    return _state(book, state, at, "blocked", reason=reason, next_at=retry,
                  retry_directory=retry_directory, **detail)


def _news(book, item, at):
    """Route title-only observations through existing Web lead deduplication."""
    from .search_index import _WebLeads, _save

    if not _valid(item) or instant(item["at"]) > instant(at):
        return dict(inserted=0, gaps=["RSS_UNAVAILABLE"])
    feed = Feed(book)
    known = _WebLeads(feed, at)
    added = conflicts = 0
    for row in item["records"]:
        try:
            check(row["admission"] == "lead" and not row["symbols"] and not row["body_seen_at"]
                  and instant(row["available_at"]) <= instant(item["at"]), "HEADLINE_SCOPE")
            if known.find(row):
                continue
        except (ValueError, KeyError, TypeError):
            conflicts += 1
            continue
        _save(feed, row, at)
        known.note(ref(row), row)
        added += 1
    return dict(version=item["version"], coverage=item["coverage"], gaps=item["gaps"],
                inserted=added, conflicts=conflicts)


def _deliver(book, state, at, result):
    data, verified, news = result
    first = state["status"] == "running-agent1"
    if first:
        state = dict(state, headlines=_news(book, news, at))
    if not data or not _valid(data) or not (
        instant(state["at"]) <= instant(data["started_at"]) <= instant(data["at"]) <= instant(at)
    ):
        return _block(book, state, at, "source" if first else "company")
    if first:
        passed = verified and data["weeks"] == state["scope"]["weeks"] and bool(data["directions"])
        if verified and "buyer_news" in data:
            state = dict(state, buyer_news=data["buyer_news"])
        # A one-off check of an additional source cannot renew the previous
        # federal sample merely because its contracts were returned again.
        supplement_empty = bool(state.get("refresh_of") and verified and not (
            state.get("buyer_news", {}).get("accepted")
            and any(d.get("origin") == "buyer_news" for d in data["directions"])))
        passed = passed and not supplement_empty
        review = _send(book, "public_source_check", dict(
            at=at, batch=state["batch"], proposal=data["version"], passed=passed, kind="machine",
            coverage=data["coverage"], gaps=data["gaps"], method=_METHOD,
            **({"buyer_news": state["buyer_news"]} if "buyer_news" in state else {}),
        ))
        if not passed:
            if supplement_empty:
                failed = any("error" in r for r in data.get("buyer_receipts", ()))
                return _block(book, state, at, "buyer_unavailable" if failed else "buyer_empty")
            if not data["directions"] and "buyer_news" in state:
                return _block(book, state, at, "no_demand")
            empty = not data["directions"] and not any(r.get("error") for r in data["receipts"])
            return _block(book, state, at, "evidence" if empty else "source")
        book.send("public_proposal", data["version"], data)
        handoff = _send(book, "direction_handoff", dict(
            at=at, actor="communicate", lane=_METHOD, batch=state["batch"], review=review["version"],
            proposal=data["version"], directions=sorted(d["ref"] for d in data["directions"]),
        ))
        _notice(book, at, "handed-to-agent2", handoff["version"])
        return _state(book, state, at, "running-agent2", proposal=data["version"], handoff=handoff["version"])
    proposal, handoff = _proposal(book, state, at)
    if data.get("proposal") != proposal["version"]:
        return _block(book, state, at, "company")
    unmatched_news = False
    if state.get("refresh_of") and verified and data.get("status") == "research_candidates":
        from .public_company import choice_rows

        try:
            eligible, _ = choice_rows(proposal, data)
        except (ValueError, KeyError, TypeError, AttributeError):
            return _block(book, state, at, "company")
        if not eligible:
            return _block(book, state, at, "no_direct")
        if not data.get("news_review"):
            return _block(book, state, at, "company")
        matches = {(r["direction"], symbol) for r in data["news_review"] for symbol in r["matched"]}
        unmatched_news = not any(e.get("origin") == "buyer_news" and (e["direction"], c["symbol"]) in matches
                                 for c in eligible for e in c["evidence"])
        if unmatched_news and matches:
            return _block(book, state, at, "company")
    if verified and data.get("news_review") and (
        unmatched_news or data.get("status") == "no_match" and not data["companies"]
    ):
        # A complete empty lookup is a real Agent 2 receipt, not a company delivery.
        # A failed scan must still get the existing six-hour source retry.
        checked = _send(book, "public_news_checked", dict(
            at=at, actor="agent2", handoff=handoff["version"], proposal=proposal["version"],
            census=data["version"], directory_at=data["directory_at"], news_review=data["news_review"],
        ))
        missing = any("error" in r for r in proposal["receipts"] + proposal["buyer_receipts"])
        reason = "Agent 2 已核对本版，未找到可唯一匹配的同名证券。未具名项目不推定受益公司。"
        next_at = _due(proposal["at"], proposal["weeks"])
        if unmatched_news:
            reason = "Agent 2 未匹配到补收新闻中的具名公司，联邦采购结果不替换当前版。"
        if missing and not state.get("refresh_of"):
            reason += "部分来源未收齐，等待空闲时段重新检索。"
            retry = (instant(at).astimezone(ET) + timedelta(hours=6)).isoformat()
            next_at = min(next_at, retry, key=instant)
        return _state(book, state, at, "blocked", checked=checked["version"],
                      reason=reason, next_at=next_at)
    if not verified or data.get("status") != "research_candidates" or not data["companies"]:
        err = data.get("status")
        return _block(book, state, at, err if err in ("directory_unavailable", "no_match") else "company",
                      rejected=data if verified and err == "directory_unavailable" else None)
    book.send("public_companies", data["version"], data)
    used = _send(book, "public_consumed", dict(
        at=at, actor="agent2", handoff=handoff["version"], census=data["version"], proposal=data["proposal"],
    ))
    _notice(book, at, "research-candidates", data["version"])
    return _state(book, state, at, "ready", consumed=used["version"], census=data["version"], matched=len(data["companies"]),
                  next_at=_due(proposal["at"], proposal["weeks"]))


def _collect(folder, weeks, proposal):
    from . import buyer_news, public_company, public_discovery, public_headlines

    if proposal:
        data = public_company.collect(folder, proposal)
        unavailable = data["status"] == "directory_unavailable"
        empty = data["status"] == "no_match" and bool(data.get("news_review"))
        return data, public_company.verify(folder, proposal, data, unavailable=unavailable, empty=empty), None
    try:
        news = public_headlines.collect(folder, weeks=weeks)
    except (ValueError, OSError, KeyError, TypeError):
        news = None
    data = public_discovery.collect(folder, weeks=weeks, buyer_fetch=buyer_news.fetch)
    return data, public_discovery.verify(folder, data, empty=not data["directions"]), news


def _background(*args):
    job = Future()

    def run():
        if not job.set_running_or_notify_cancel():
            return
        try:
            job.set_result(_collect(*args))
        except Exception as exc:
            job.set_exception(exc)

    Thread(target=run, name="desk-public-sources", daemon=True).start()
    return job


class PublicCycle:
    """One worker at most. No HTTP on the clock thread or inside a transaction."""

    def __init__(self, home):
        self.home = home
        self.job = self.pin = self.after = None

    def tick(self, book, settings, current, queue, opened, runtime):
        if (book.mode != "local" or not runtime.get("public_research") or opened
                or (queue and queue[0].when - current < timedelta(minutes=3))):
            return
        if self.job is not None and not self.job.done():
            return
        if self.after and current < self.after:
            return
        self.after = current + timedelta(seconds=30)
        runtime.pop("_public_work", None)
        try:
            self._step(book, settings, current)
            if self.job and not self.job.done():
                runtime["_public_work"] = (self.pin, self.job, current.isoformat())
            runtime.pop("public_error", None)
        except Exception as exc:
            # A private source/cache failure must not stop scheduled work.
            runtime["public_error"] = type(exc).__name__
            self.after = current + timedelta(minutes=5)

    def _step(self, book, settings, current):
        from .workspace import private

        at = current.isoformat()
        check(not _later_decision(book, at), "PUBLIC_CLOCK")
        scope = _scope(book, settings, at)
        state = _pinned(book, "public_cycle", at)
        check(state == (book.latest("public_cycle", at) or {}), "PUBLIC_STATE")
        # A restart can leave the start receipt but no in-process result. Do
        # not spend a second news request under the first attempt's identity.
        if (state.get("refresh_of") and state["scope"] == scope and state["status"] in _RUNNING
                and (self.job is None or self.pin != state["version"])):
            book.once("public/interrupt/" + state["version"], at, lambda: _block(book, state, at, "interrupted"))
            return
        if self.job is not None:
            job, self.job = self.job, None
            if state.get("version") == self.pin and state["scope"] == scope:
                output = job.result() if not job.cancelled() and job.exception() is None else (None, False, None)
                book.once("public/deliver/" + self.pin, at, lambda: _deliver(book, state, at, output))
                state = _pinned(book, "public_cycle", at)
        refresh = {}
        if state and state["scope"] == scope:
            if _refresh_due(state, at):
                _ready(book, state, at)
                refresh = dict(refresh_of=state["version"], refresh_until=state["next_at"])
            elif state.get("next_at") and current < instant(state["next_at"]):
                return
            if (state.get("retry_directory")
                    and current < instant(_due(state["started_at"], scope["weeks"]))):
                book.once("public/directory/" + state["version"], at,
                          lambda: _state(book, state, at, "running-agent2"))
                state = _pinned(book, "public_cycle", at)
            if state["status"] in _RUNNING and current - instant(state["at"]) > timedelta(minutes=5):
                book.once("public/interrupt/" + state["version"], at, lambda: _block(book, state, at, "interrupted"))
                return
        if state.get("scope") != scope or state.get("status") not in _RUNNING:
            batch = ref([scope, at])
            state = dict(scope=scope, started_at=at, batch=batch, **refresh)
            job = "public/supplement/" + refresh["refresh_of"] if refresh else "public/start/" + batch
            book.once(job, at, lambda: _state(book, state, at, "running-agent1"))
            state = _pinned(book, "public_cycle", at)
            check(state["batch"] == batch and state["status"] == "running-agent1", "PUBLIC_BATCH")
        # Agent 2 is invoked only with the actual journal edition, never a local return value.
        proposal = _proposal(book, state, at)[0] if state["status"] == "running-agent2" else None
        folder = private(private(self.home / "public-research") / state["batch"])
        self.pin = state["version"]
        self.job = _background(folder, scope["weeks"], proposal)
        self.after = None


def _progress(state, at, runtime):
    result = {k: state[k] for k in ("at", "status", "version", "reason") if k in state}
    if state["status"] in _RUNNING:
        active = (runtime or {}).get("_public_work")
        if instant(at) - instant(state["at"]) > timedelta(minutes=5):
            result.update(status="blocked", reason=_BLOCKED["interrupted"])
        elif active and active[0] == state["version"] and active[1].running() and (
            instant(state["at"]) <= instant(active[2]) <= instant(at)
        ):
            result["active_since"] = active[2]
        else:
            result.update(status="waiting", reason="等待本轮研究实际执行或交接回执。")
    elif state.get("retry_directory"):
        result["retry_at"] = state["next_at"]
    return result


def project(book, settings, at, runtime, *, compact=False):
    """The same journal drives the research page, notice and live activity."""
    if book.mode not in ("local", "fixture"):
        return None
    if runtime is not None and not runtime.get("public_research"):
        return dict(status="disabled", reason="本次启动未开启免费公开研究。")
    work = _pinned(book, "public_cycle", at)
    failed = bool(runtime and runtime.get("public_error"))
    if not work or work["scope"] != _scope(book, settings, at):
        if failed:
            return dict(status="blocked", reason="公开研究收件异常，等待下一次核对。")
        return dict(status="waiting", reason="等待空闲时段读取公开资料。")
    state = _published(book, work, at)
    status = state["status"]
    if failed and status != "ready":
        return dict(status="blocked", reason="公开研究收件异常，等待下一次核对。")
    result = _progress(state, at, runtime)
    result.update({k: state[k] for k in ("next_at", "headlines") if k in state})
    if failed:
        result["refresh_error"] = True
    elif work is not state:
        result.update(refresh=_progress(work, at, runtime), refresh_at=work["started_at"])
        # These are receipt counts for the attempt, never sources for the
        # published companies. Keep even an empty, verified read observable.
        news = work.get("buyer_news")
        if (_valid(news) and instant(work["started_at"]) <= instant(news["observed_at"]) <= instant(work["at"])):
            result["refresh"]["news"] = {k: news[k] for k in ("version", "observed_at", "opened", "accepted")}
    elif _refresh_due(state, at):
        result["refresh_due"] = True
    if state.get("retry_directory"):
        # A scheduled retry can wait through market hours. Only the research
        # window ends this handoff, never an individual directory attempt.
        result["next_at"] = _due(state["started_at"], state["scope"]["weeks"])
        if instant(state["next_at"]) < instant(result["next_at"]):
            result["retry_at"] = state["next_at"]
            if instant(at) >= instant(state["next_at"]):
                result["reason"] += " 已到重试时间，等待空闲时段。"
        if not compact and "directory_check" in state:
            result["directory_check"] = state["directory_check"]
    if state.get("checked") and instant(at) >= instant(state["next_at"]):
        # A partial-source retry can be due while the market is open. Keep
        # the checked, nonselectable edition visible until its true expiry.
        proposal = book.read("public_proposal", state["proposal"])
        result["next_at"] = _due(proposal["at"], proposal["weeks"])
        result["source_retry_at"] = state["next_at"]
    if result.get("next_at") and instant(at) >= instant(result["next_at"]):
        return dict(status="expired", reason="资料已到期，等待下一批。", version=state["version"])
    if status in _RUNNING and result["status"] == "blocked":
        return result
    if status == "ready":
        from .public_company import CHOICE_BASIS, choice_rows

        proposal, handoff, census = _ready(book, state, at)
        eligible, pending = choice_rows(proposal, census)
        result.update(matched=len(eligible), pending_count=len(pending), choice_basis=CHOICE_BASIS)
    if compact:
        # The full and compact views must count the same selectable companies, including older editions.
        result.pop("headlines", None)
        return result
    if "buyer_news" in state:
        result["buyer_news"] = state["buyer_news"]
    if "handoff" not in state:
        return result
    if status == "ready":
        preference = _pinned(book, "public_preference", at)
        visible = {k:v for k,v in census.items() if k not in ("unresolved", "companies")}
        result.update(census=dict(visible, companies=eligible), pending_companies=pending,
                      preference=preference if preference.get("census") == state["census"] else None)
        if "news_review" in census:
            result["news_review"] = census["news_review"]
    else:
        proposal, handoff = _proposal(book, state, at)
        if "checked" in state:
            checked = _edition(book, "public_news_checked", state["checked"], at)
            check(checked["proposal"] == proposal["version"] and checked["handoff"] == handoff["version"]
                  and checked["actor"] == "agent2" and instant(handoff["at"]) <= instant(checked["at"])
                  <= instant(state["at"]), "NEWS_HANDOFF")
            result.update(news_review=checked["news_review"], news_checked=checked["version"],
                          directory_at=checked["directory_at"], checked_census=checked["census"])
    check(state.get("buyer_news") == proposal.get("buyer_news"), "NEWS_VERSION")
    result.update(proposal={k:v for k,v in proposal.items() if k not in ("receipts", "buyer_receipts")},
                  handoff=handoff)
    return result


def _selectable(book, settings, body, at):
    from .public_company import choice_rows

    work = _pinned(book, "public_cycle", at)
    check(work and work["scope"] == _scope(book, settings, at), "CHOICE_CHANGED")
    state = _published(book, work, at)
    check(state.get("status") == "ready"
          and state["census"] == body["public_census"] and instant(at) < instant(state["next_at"]),
          "CHOICE_CHANGED")
    proposal, _, census = _ready(book, state, at)
    eligible, _ = choice_rows(proposal, census)
    check(0 < len(body["symbols"]) <= 50 and set(body["symbols"]) <= {r["symbol"] for r in eligible},
          "INELIGIBLE_COMPANY")
    return state


def current_preference(book, settings, body, at, receipt):
    """Idempotent retries must not report a superseded or ineligible bookmark as saved."""
    latest = _pinned(book, "public_preference", at)
    check(receipt and receipt.get("action") == "public_census" and receipt["version"] == latest.get("version")
          and latest.get("symbols") == body["symbols"] and latest.get("census") == body["public_census"]
          and latest.get("previous") == body["previous"],
          "CHOICE_CHANGED")
    state = _selectable(book, settings, body, at)
    check(latest.get("proposal") == state["proposal"], "CHOICE_CHANGED")
    return receipt


def preference(book, settings, body, at):
    """A local research bookmark, never an Agent 3 scope or formal decision."""
    last = _pinned(book, "public_preference", at)
    check(body["previous"] == (last.get("version") if last.get("census") == body["public_census"] else None),
          "CHOICE_CHANGED")
    state = _selectable(book, settings, body, at)
    return _send(book, "public_preference", dict(
        at=at, census=state["census"], proposal=state["proposal"], symbols=body["symbols"],
        previous=body["previous"], effective="research", production=False,
    ))
