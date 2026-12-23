"""Research overlay on the existing replay clock. No mutation of retained receipts.

A dated public archive is a simulation proxy, not a local observation. The
external reviewer verifies content-addressed snapshots and the intersection
of contemporaneous issuer facts before pinning this private input. Other
articles, prices, current membership and validation results do not enter.
"""
from __future__ import annotations

from datetime import timedelta
import re
from urllib.parse import urlsplit

from . import intake, replay_clock, replay_financials, replay_news, system_replay
from .core import ET, canonical, check, decode, digest, instant


def _sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _source(row, parent, root):
    check(row["accession_no"] == parent["accession_no"] and row["cik"] == parent["cik"]
          and re.fullmatch("[A-Za-z0-9_~.+-]+", row["filename"])
          and row["url"] == root + row["filename"], "FILING_ID")
    check(_sha(row["raw_sha256"]) and row["text"] and row["text"].strip()
          and row["text_hash"] == digest(row["text"].encode()), "FILING_HASH")


def _clock(stamp, ledger, release, checked_at):
    # read_at was assigned to the whole batch before the first network request.
    # A commit is the archive snapshot clock, not proof of website availability.
    stop, batch, local = map(instant, (stamp, ledger, checked_at))
    check(batch <= stop <= local, "ARCHIVE_CLOCK")
    if release is None:
        return stamp
    start = instant(release)
    check(start.second == start.microsecond == 0 and start < local, "WIRE_MINUTE")
    end = start + timedelta(minutes=1)
    check(end <= local, "WIRE_NOT_OBSERVED")
    return max(stop, end).isoformat()


def _proof(row, checked_at):
    doc, ledger = row["primary"], row["batch"]
    a, cik = doc["accession_no"], doc["cik"]
    check(re.fullmatch(r"\d{10}-\d{2}-\d{6}", a) and re.fullmatch(r"\d{10}", cik)
          and doc["document_type"] == "8-K" and doc["is_primary"] is True
          and not doc["is_exhibit"] and ledger["accession_no"] == a
          and ledger["cik"] == cik and ledger["primary_status"] == "ok", "ARCHIVE_ITEM")
    root = "https://www.sec.gov/Archives/edgar/data/" + str(int(cik)) + "/" + a.replace("-", "") + "/"
    _source(doc, doc, root)
    linked = row["linked"]
    check(len(linked) == ledger["exhibit_count"] == len({r["filename"] for r in linked})
          and re.fullmatch("[0-9a-f]{40}", row["snapshot"])
          and _sha(row["snapshot_proof"]), "ATTACHMENT_SET")
    for attachment in linked:
        check(attachment["accession_no"] == a and attachment["cik"] == cik, "ATTACHMENT_PARENT")
        if attachment["text_status"] == "read":
            _source(attachment, doc, root)
        else:
            check(attachment["text_status"] in ("not_requested", "unavailable")
                  and not attachment["text"], "ATTACHMENT_STATUS")
    match = row["match"]
    publication, quarter, facts = None, None, []
    if match:
        link = urlsplit(match["url"])
        check(link.scheme == "https" and link.netloc in (
              "www.globenewswire.com", "rss.globenewswire.com", "www.prnewswire.com")
              and link.path.startswith(("/news-releases/", "/news-release/"))
              and _sha(match["wire_proof"]) and match["source_hash"] == doc["text_hash"]
              and match["snapshot"] == row["snapshot"]
              and match["accession"] == a, "RELEASE_BINDING")
        check(match["kind"] in ("earnings_release", "same_fact"), "NOT_RELEASE_BODY")
        publication = match["publication_minute"]
        check(isinstance(publication, str), "NO_PUBLICATION")
        if match["kind"] == "earnings_release":
            claim = match["quarter"]
            parts = [r for r in linked if r["text_hash"] == claim["text_hash"]]
            check(len(parts) == 1 and parts[0]["exhibit_type"].startswith("EX-99"),
                  "EXHIBIT_MATCH")
            quarter = replay_financials.compare(claim, parts[0])
            check(quarter["end"] <= instant(publication).astimezone(ET).date().isoformat(),
                  "REPORT_END")
        else:
            lines = doc["text"].splitlines()
            ids = match["lines"]
            check(ids and sorted(set(ids)) == ids and all(type(i) is int and 0 < i <= len(lines)
                  for i in ids) and digest("\n".join(lines[i-1] for i in ids).encode())
                  == match["lines_hash"], "MATCH_LINES")
        facts = match["facts"]
        check(facts and all(isinstance(f, str) and f.strip() for f in facts), "EMPTY_MATCH")
    proxy = _clock(row["snapshot_at"], ledger["read_at"], publication, checked_at)
    usable = intake.disposition("exact" if publication else "unknown", publication, "body",
                                verified=bool(match)) == "evidence"
    check(usable == bool(match), "MATCH_STATUS")
    return dict(ref=a, issuer=cik, available_at=proxy, published_at=publication, facts=facts,
                source=doc["text_hash"], quarter=quarter, reviewed=usable,
                material=digest(canonical(row)), reason="CROSS_CHECKED" if usable else row["gap"])


class _Index(replay_news.Index):
    """Independent, non-live evidence side of the existing cycle and window hooks."""

    def __init__(self, rows, checked_at):
        super().__init__((), (), ())
        self._archive = sorted((_proof(row, checked_at) for row in rows),
                               key=lambda x: (instant(x["available_at"]), x["ref"]))
        for key in ("ref", "source"):
            check(len({r[key] for r in self._archive}) == len(rows), "DUPLICATE_PARENT")
        links = [x["match"]["url"] for x in rows if x["match"]]
        check(len(set(links)) == len(links), "DUPLICATE_RELEASE")

    def _known(self, end):
        for row in self._archive:
            if instant(row["available_at"]) > end:
                break
            yield row

    def window(self, start, cutoff):
        first, last = instant(start), instant(cutoff)
        check(first <= last, "INVERTED_NEWS_CLOCK")
        matches, untimed, old = [], [], []
        for row in self._known(last):
            if instant(row["available_at"]) < first:
                continue
            if not row["reviewed"]:
                untimed.append(row["ref"])
            elif instant(row["published_at"]) < first:
                old.append(row["ref"])
            else:
                matches.append(dict(ref=row["ref"], issuer=row["issuer"],
                                    publication=row["published_at"], proxy=row["available_at"],
                                    proof=row["material"], facts=row["facts"]))
        return dict(start=start, cutoff=cutoff, matches=matches, untimed=untimed,
                    earlier_release=old, approved_events=[], formal=False)

    def cycle(self, cutoff):
        end = instant(cutoff)
        start = (end.astimezone(ET).date()-timedelta(days=20)).isoformat()
        batch = self.window(replay_clock.et(start, "00:00"), cutoff)
        series = {}
        for row in self._known(end):
            q = row["quarter"]
            if q is None:
                continue
            periods = series.setdefault(row["issuer"], {})
            check(q["period"] not in periods, "QUARTER_REVISION_REQUIRED")
            periods[q["period"]] = q
        # Only issuers with a fresh matching fact can be assessed. Prior reports
        # are inputs to the financial calculation, not new trend observations.
        selected = sorted({r["issuer"] for r in batch["matches"]})
        parts = {c: replay_financials.component(list(series.get(c, {}).values()))
                 for c in selected}
        return dict(at=cutoff, intake=batch, t01_only=parts, membership=None,
                    formal_scores=0, precision_eligible=False, released=False)


def run(payload, *, packet_pin, days, calendar_pin, as_of):
    """Consume an independently checked packet. Real receipts have no entry point."""
    check(digest(payload) == packet_pin and _sha(calendar_pin)
          and digest(canonical(days)) == calendar_pin, "FILING_PINS")
    data = decode(payload)
    check(set(data) == {"mode", "rows", "checked_at", "calendar", "evidence"}
          and data["calendar"] == calendar_pin and _sha(data["evidence"])
          and data["mode"] == "ARCHIVE_PROXY_ONLY" and data["rows"] and days
          and instant(data["checked_at"]) <= instant(as_of), "ARCHIVE_SCOPE")
    index = _Index(data["rows"], data["checked_at"])
    prior = (instant(days[0]["checkpoints"][0]["cutoff_at"])-timedelta(days=30)).isoformat()
    rows, observed, head = [], set(), None
    for item in days:
        session = item["session"]
        check(item["mode"] == "simulated" and item["day_credit"] == 0
              and instant(session["close_at"]) <= instant(data["checked_at"])
              and (not rows or rows[-1]["day"] == session["previous_session"]), "ARCHIVE_ORDER")
        actions = system_replay._timeline(item, index, None, None, prior)
        for action in actions:
            if action["type"] == "intake":
                window = action["data"]["agent3"]
                window["first_matches"] = [v["ref"] for v in window["matches"]
                                           if v["ref"] not in observed]
                observed.update(window["first_matches"])
        day = dict(day=session["session_date"], actions=actions, prior_hash=head,
                   mode="ARCHIVE_PROXY_ONLY", eligible=False, day_credit=0)
        head = digest(canonical(day))
        rows.append(day)
        prior = actions[-1]["at"]
    return dict(days=rows, head=head, source=packet_pin, calendar=calendar_pin,
                unique_matches=len(observed), approved_events=[], eligible=False,
                training_rows=0, live_predictions=0, day_credit=0)
