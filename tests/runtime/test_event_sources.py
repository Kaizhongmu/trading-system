"""Anonymous boundary cases for source revisions, routing and the live ten-minute flag."""
from copy import deepcopy
from unittest import TestCase
from trading_system.news_routes import APPLE
from trading_system.runtime.research import intraday_flag
from test_research_runtime import (
    article,
    checked,
    clock,
    company,
    event,
    ref,
    run,
    CAL,
    SETTINGS,
    TARGET,
    DAY,
)


def timed(t):
    return {
        k: clock("12:%02d" % (t + i))
        for i, k in enumerate(
            ("published_at", "first_seen_at", "body_seen_at", "first_knowable_at", "available_at")
        )
    }


def voted(reports, when, delivery, **values):
    job = event(reports, major=True, available_at=clock(delivery), **values)
    for v in job["ballots"]:
        v.update(intensity=0.89, at=clock(when))
    return job


def flag(data, time):
    return intraday_flag(settings=SETTINGS, at=clock(time), records=data, calendar=CAL)


class Attribution(TestCase):
    def test_reprints_cannot_make_two_earnings_or_restart_an_expired_major_flag(self):
        from trading_system.runtime.research_visible import event_status

        src = article(symbols=["UNIT"], **timed(1))
        copy = article(APPLE, symbols=["UNIT"], body_sha256=src["body_sha256"], **timed(24))
        firm = article(article_id="status", symbols=["UNIT"], body_sha256=ref("status"), **timed(0))
        base = (
            checked(src)
            + checked(firm)
            + checked(company([firm], quarters=[], basis={}, available_at=clock("12:07")))
        )
        first = voted([src], "12:08", "12:09")
        base += checked(first)
        saved = run(base, at=clock("12:10"))
        self.assertTrue(flag(base, "12:10")["major"])
        self.assertFalse(flag(base, "12:32")["major"])
        for refs, edits in (
            ([copy], dict(document_id="second-document")),
            ([copy], {}),
            ([src, copy], {}),
            ([copy], dict(replaces_assessment=ref(first))),
            ([src], dict(document_id="alternate-handle")),
        ):
            with self.subTest(edits=edits, sources=len(refs)):
                later = voted(refs, "12:29", "12:30", **edits)
                data = base + checked(copy) + checked(later)
                self.assertEqual(run(data, at=clock("12:10")), saved)
                self.assertFalse(flag(data, "12:32")["major"])
                after = run(list(reversed(data)), at=clock("12:32"), previous=saved)
                self.assertEqual(after["events"], saved["events"])
                self.assertEqual(after["event_ledger"], saved["event_ledger"])
                self.assertEqual(after["event_delta"], [])
                (state,) = event_status(after)["rows"]
                self.assertEqual(state["status"], "eligible")
                (receipt,) = state["reprints"]
                self.assertEqual(set(receipt["article_refs"]), {ref(r) for r in refs})
                self.assertEqual(receipt["available_at"], clock("12:30"))
        # New event type from a shared release remains a distinct child.
        guide = voted([src], "12:29", "12:30", type="guidance")
        issued = run(base + checked(guide))["events"]
        self.assertEqual({e["type"] for e in issued}, {"earnings", "guidance"})
        self.assertEqual(len({e["parent_event_id"] for e in issued}), 1)
        changed = voted([copy], "12:29", "12:30", document_id="second-document")
        for ballot in changed["ballots"]:
            ballot["direction"] = -0.3
        data = base + checked(copy) + checked(changed)
        hold = run(data, previous=saved)
        self.assertFalse(hold["events"] or flag(data, "12:32")["major"])
        self.assertIn("reprint_conflict", hold["event_ledger"][0]["exclusions"])
        self.assertIn("EVENT_REPRINT_CONFLICT", hold["gaps"])

    def test_one_of_two_originals_copied_alone_is_not_another_earnings_shock(self):
        src = article(symbols=["UNIT"], **timed(1))
        other = article(
            article_id="second",
            symbols=["UNIT"],
            body_sha256=ref("second"),
            source_url="https://example.invalid/second",
            **timed(2),
        )
        copy = article(APPLE, symbols=["UNIT"], body_sha256=src["body_sha256"], **timed(24))
        base = (
            checked(src)
            + checked(other)
            + checked(company([src], quarters=[], basis={}, available_at=clock("12:07")))
            + checked(voted([src, other], "12:08", "12:09"))
        )
        initial = run(base, at=clock("12:10"))
        self.assertTrue(flag(base, "12:10")["major"])
        for evidence in (src, copy):
            for changes in ({}, dict(document_id="renumbered")):
                later = base + checked(copy) + checked(voted([evidence], "12:29", "12:30", **changes))
                self.assertFalse(flag(later, "12:32")["major"])
                result = run(later, at=clock("12:32"), previous=initial)
                self.assertEqual(len(result["events"]), 1)
                self.assertEqual(result["events"][0]["event_id"], initial["events"][0]["event_id"])
                self.assertEqual(run(later, at=clock("12:10")), initial)
                if changes or evidence is copy:
                    self.assertEqual(result["event_versions"], initial["event_versions"])

    def test_only_agreeing_reviewed_corrections_resolve_a_copied_dispute_in_either_order(self):
        from trading_system.runtime.research_visible import event_status

        def revision(row):
            return dict(
                row,
                revision=2,
                updated_at=clock("12:33"),
                body_seen_at=clock("12:34"),
                body_sha256=ref("corrected"),
                first_knowable_at=clock("12:35"),
                available_at=clock("12:36"),
            )

        firm = article(article_id="status", symbols=["UNIT"], body_sha256=ref("issuer"), **timed(0))
        a = article(symbols=["UNIT"], **timed(1))
        b = article(APPLE, symbols=["UNIT"], body_sha256=a["body_sha256"], **timed(24))
        dispute = voted([b], "12:29", "12:30", document_id="alias")
        for vote in dispute["ballots"]:
            vote["direction"] = -0.7
        base = (
            checked(firm)
            + checked(company([firm], quarters=[], basis={}, available_at=clock("12:07")))
            + checked(a)
            + checked(voted([a], "12:08", "12:09"))
            + checked(b)
            + checked(dispute)
        )
        first = run(base, at=clock("12:10"))
        held = run(base, at=clock("12:31"), previous=first)
        self.assertFalse(held["events"])
        self.assertIn("EVENT_REPRINT_CONFLICT", held["gaps"])
        for a_first in (True, False):
            x, y = (revision(a), revision(b)) if a_first else (revision(b), revision(a))
            left = voted([x], "12:37", "12:38", **({} if a_first else dict(document_id="alias")))
            right = voted([y], "12:39", "12:40", **(dict(document_id="alias") if a_first else {}))
            records = base + checked(x) + checked(y) + checked(left) + checked(right)
            interim = run(records, at=clock("12:39"), previous=held)
            self.assertFalse(interim["events"] or flag(records, "12:39")["major"])
            after = run(list(reversed(records)), at=clock("12:41"), previous=interim)
            (event,) = after["events"]
            self.assertEqual(event["prior_revision_ref"], first["events"][0]["version"])
            self.assertNotIn("EVENT_REPRINT_CONFLICT", after["gaps"])
            self.assertTrue(flag(records, "12:41")["major"])
            (row,) = event_status(after)["rows"]
            self.assertEqual(row["status"], "eligible")
            self.assertEqual(row["reprints"][0]["conflict"], "reprint_conflict")
            self.assertEqual(row["reprints"][0]["resolved_at"], clock("12:40"))
            self.assertEqual(run(records, at=clock("12:31"), previous=first), held)

    def test_page_timestamp_update_does_not_restart_an_approved_flag(self):
        from unittest.mock import patch
        import test_briefs as packets

        def early(t, day=DAY):
            return clock(t.replace("13:", "12:"), day)

        with patch.object(packets, "clock", early):
            p = packets.Packets()
            p.setUp()
            self.addCleanup(p.doCleanups)
            firm = article(article_id="status", symbols=["UNIT"], body_sha256=ref("issuer"), **timed(0))
            for item in checked(firm) + checked(
                company([firm], quarters=[], basis={}, available_at=clock("12:07"))
            ):
                p.f.put(dict(kind="news", fixture=True, record=item, available_at=item["available_at"]))

            def submit(minute):
                def t(offset):
                    return f"12:{minute+offset:02d}"

                url = "https://other.example.org/fiction0"
                html = (
                    f'<html><head><link rel="canonical" href="{url}"><meta property="og:url" content="{url}">'
                    f'<meta property="article:published_time" content="{clock("12:01")}">'
                    f'<meta property="article:modified_time" content="{clock(t(-2))}"></head>'
                    "<body><article>Revenue now 73 units.</article></body></html>"
                )
                original = packets.brief_material.acquire(
                    p.b,
                    p.articles[0],
                    clock=lambda: clock(t(-1)),
                    path=packets.write(p.root / "source", html.encode()),
                )
                body = packets.report("agent3")
                body["event"][0]["major"] = True
                draft = p.send("agent3", body, t(0))
                p.review(p.row(draft, t(1))["packet"], t(2))
                poll = p.row(draft, t(3))["poll"]
                for i in (1, 2, 3):
                    p.vote(poll, i, at=clock(t(4)), intensity=0.9)
                p.review(p.row(draft, t(5))["packet"], t(6))
                self.assertEqual(p.row(draft, t(7))["status"], "delivered")
                return original

            first = submit(9)
            prior = p.f.records("news", clock("12:17"))
            self.assertTrue(flag(prior, "12:17")["major"])
            self.assertFalse(flag(prior, "12:27")["major"])
            second = submit(29)
            self.assertEqual(first["body_sha256"], second["body_sha256"])
            self.assertNotEqual(first["edition"], second["edition"])
            late = p.f.records("news", clock("12:37"))
            self.assertFalse(flag(late, "12:37")["major"])
            (change,) = run(late, at=clock("12:37"))["events"]
            self.assertEqual(change["major_since"], clock("12:16"))
            self.assertEqual(change["assessed_at"], clock("12:36"))

    def test_direct_and_indirect_never_borrow_tier_or_clock_in_either_order(self):
        for direct_route in (APPLE, "Web Search"):
            other = "Web Search" if direct_route == APPLE else APPLE
            a = article(direct_route, symbols=["UNIT"])
            b = article(other, symbols=["WRONG"], **timed(1))
            corpus = checked(a) + checked(b) + checked(company([a], quarters=[], basis={}))
            for trans_first in (True, False):
                direct = voted([a], "13:16", "13:19" if trans_first else "13:18", type="macro")
                trans = voted(
                    [b],
                    "13:17",
                    "13:18" if trans_first else "13:19",
                    type="macro",
                    transmission="Higher financing costs",
                )
                data = corpus + checked(trans) + checked(direct)
                before = run(data, at=clock("13:18"))
                self.assertEqual(len(before["events"]), 1)
                after = run(data, at=clock("13:20"), previous=before)
                self.assertEqual(after["events"], [])
                self.assertNotIn("EVENT_CHAIN_INVALID", after["gaps"])
                self.assertEqual(after["event_versions"][0], before["events"][0])
                (current,) = after["event_ledger"]
                self.assertEqual(current["revision"], 2)
                self.assertIn("direct_transmission_conflict", current["exclusions"])
                self.assertEqual(
                    (
                        current["first_day"],
                        current["session_type"],
                        current["source_ref"],
                        current["source_tier"],
                        current["first_published_at"],
                    ),
                    (TARGET, "postmarket", ref(a), a["credibility"], a["published_at"]),
                )
                separate = {row["relation"]: row for row in current["attributions"]}
                self.assertEqual(separate["transmitted"]["first_day"], DAY)
                self.assertEqual(separate["transmitted"]["transmission"], "Higher financing costs")
                self.assertEqual(separate["transmitted"]["source_tier"], b["credibility"])
                self.assertEqual(separate["direct"]["first_published_at"], a["published_at"])
                self.assertEqual(
                    run(list(reversed(data)), at=clock("13:20"), previous=before)["event_ledger"],
                    after["event_ledger"],
                )

    def test_major_is_cleared_on_role_conflict_not_resurrected_by_second_entry(self):
        a = article(symbols=["UNIT"], **timed(3))
        b = article(APPLE, symbols=["WRONG"], **timed(1))
        base = (
            checked(a)
            + checked(b)
            + checked(company([a], quarters=[], basis={}, available_at=clock("12:09")))
        )
        direct = voted([a], "12:12", "12:13", type="macro")
        indirect = voted([b], "12:14", "12:15", type="macro", transmission="Rising cost of funding")
        corpus = base + checked(direct) + checked(indirect)
        self.assertTrue(flag(corpus, "12:13")["major"])
        self.assertFalse(flag(corpus, "12:16")["major"])
        self.assertFalse(run(corpus)["events"])

    def test_a_late_earlier_publication_keeps_first_revision_under_review(self):
        later = article(symbols=["UNIT"])
        earlier = article(APPLE, symbols=["UNIT"], **timed(1))
        base = (
            checked(later)
            + checked(earlier)
            + checked(company([later, earlier]))
            + checked(event([later]))
        )
        before = run(base)
        followup = event([earlier], available_at=clock("13:21"))
        # The second source has its own assessment rather than reusing 13:17 votes.
        for v in followup["ballots"]:
            v["at"] = clock("13:20")
        current = run(base + checked(followup), previous=before)
        self.assertFalse(current["events"])
        self.assertEqual(current["event_versions"][0], before["events"][0])
        self.assertIn("origin_clock_conflict", current["event_ledger"][0]["exclusions"])

    def test_same_scores_do_not_renew_retired_evidence_or_erase_old_history(self):
        a, b = article(**timed(1)), article(APPLE, **timed(1))
        common = (
            checked(a)
            + checked(b)
            + checked(company([a], quarters=[], basis={}, available_at=clock("12:09")))
        )
        old = voted([a, b], "12:17", "12:18")
        initial = common + checked(old)
        original = run(initial, at=clock("12:20"))
        self.assertTrue(flag(initial, "12:20")["major"])
        revised = dict(
            b,
            revision=2,
            updated_at=clock("12:21"),
            body_seen_at=clock("12:22"),
            first_knowable_at=clock("12:23"),
            available_at=clock("12:25"),
            body_sha256=ref("updated"),
        )
        data = initial + checked(revised)
        self.assertFalse(flag(data, "12:26")["major"])
        reference = ref(old)
        correct = voted([a], "12:29", "12:30", replaces_assessment=reference)
        unrelated = voted([a], "12:26", "12:27", replaces_assessment=ref("invalid"))
        stale = voted([a], "12:17", "12:27")
        partial = voted([a], "12:26", "12:27", replaces_assessment=reference)
        partial["ballots"][-1] = old["ballots"][-1]
        for bad in [
            stale,
            dict(stale, replaces_assessment=reference),
            voted([a], "12:26", "12:27"),
            unrelated,
            partial,
        ]:
            failed = data + checked(bad)
            self.assertFalse(flag(failed, "12:28")["major"])
            state = run(failed, previous=original, at=clock("12:28"))
            self.assertNotIn("EVENT_INPUT_REMOVED", state["gaps"])
            self.assertFalse(state["events"])
            self.assertIn("superseded", state["event_ledger"][0]["exclusions"])
            self.assertEqual(state["event_versions"], original["event_versions"])
            fixed = failed + checked(correct)
            self.assertTrue(flag(fixed, "12:31")["major"])
            new = run(fixed, previous=state, at=clock("12:31"))
            self.assertEqual(len(new["event_versions"]), 2)
            self.assertEqual(new["events"][0]["prior_revision_ref"], original["events"][0]["version"])
            self.assertEqual(run(fixed, at=clock("12:20")), original)

    def test_retyping_receipt_times_cannot_reuse_bound_votes(self):
        a, b = article(**timed(1)), article(APPLE, **timed(1))
        common = (
            checked(a)
            + checked(b)
            + checked(company([a], quarters=[], basis={}, available_at=clock("12:09")))
        )
        old = voted([a, b], "12:17", "12:18")
        for i, v in enumerate(old["ballots"], 1):
            v.update(poll="first", seat=i, receipt=ref(i))
        revoked = dict(
            b,
            revision=2,
            updated_at=clock("12:21"),
            body_seen_at=clock("12:22"),
            first_knowable_at=clock("12:23"),
            available_at=clock("12:25"),
            body_sha256=ref("updated"),
        )
        chain = common + checked(old) + checked(revoked)
        successor = voted([a], "12:26", "12:27", replaces_assessment=ref(old))
        for i, v in enumerate(successor["ballots"], 1):
            v.update(poll="second", seat=i, receipt=ref(i))
        self.assertFalse(flag(chain + checked(successor), "12:28")["major"])
        for i, v in enumerate(successor["ballots"], 1):
            v["receipt"] = ref(100 + i)
        self.assertTrue(flag(chain + checked(successor), "12:28")["major"])
        same_poll = deepcopy(successor)
        for ballot in same_poll["ballots"]:
            ballot["poll"] = "first"
        self.assertFalse(flag(chain + checked(same_poll), "12:28")["major"])
        for change in (dict(poll="first"), dict(seat=3), dict(receipt=ref(102))):
            bad = deepcopy(successor)
            bad["ballots"][0].update(change)
            self.assertFalse(flag(chain + checked(bad), "12:28")["major"])

    def test_reused_poll_or_one_historical_seat_never_reactivates_a_later_review(self):
        from datetime import datetime, timedelta

        a, b = article(**timed(1)), article(APPLE, **timed(1))

        def revision(n, t):
            return dict(
                b,
                revision=n,
                updated_at=clock("12:%02d" % (t - 4)),
                body_seen_at=clock("12:%02d" % (t - 3)),
                first_knowable_at=clock("12:%02d" % (t - 2)),
                available_at=clock("12:%02d" % t),
                body_sha256=ref(("revised", n)),
            )

        def ballot(material, t, ident, start, parent=None):
            job = voted(material, "12:%02d" % t, "12:%02d" % (t + 1))
            if parent:
                job["replaces_assessment"] = ref(parent)
            if ident:
                for seat, v in enumerate(job["ballots"], 1):
                    v.update(poll=ident, receipt=ref(start + seat), seat=seat)
            return job

        b2, b3 = revision(2, 25), revision(3, 33)
        first = ballot([a, b], 17, "first", 0)
        second = ballot([a, b2], 26, "second", 10, first)
        prefix = (
            checked(a)
            + checked(b)
            + checked(company([a], quarters=[], basis={}, available_at=clock("12:09")))
            + checked(first)
        )
        # No revision at all. Adding or dropping a source must not renew old votes.
        unlinked = dict(first, article_refs=[ref(a)], available_at=clock("12:31"))
        self.assertFalse(flag(prefix + checked(unlinked), "12:32")["major"])
        for micros in (-1, 0, 1):
            boundary = ballot([a], 26, "second", 10, first)
            boundary["ballots"][-1]["at"] = (
                datetime.fromisoformat(clock("12:25")) + timedelta(microseconds=micros)
            ).isoformat()
            self.assertEqual(flag(prefix + checked(b2) + checked(boundary), "12:28")["major"], micros > 0)
        history = prefix + checked(b2) + checked(second) + checked(b3)
        self.assertTrue(flag(history, "12:28")["major"])
        self.assertFalse(flag(history, "12:34")["major"])
        proper = ballot([a, b3], 38, "third", 20, second)
        bad_seat = ballot([a, b3], 35, "third", 20, second)
        bad_seat["ballots"][1]["receipt"] = ref(1).upper()
        for bad in [
            bad_seat,
            ballot([a, b3], 35, "second", 20, second),
            ballot([a, b3], 35, "first", 20, second),
            ballot([a, b3], 35, " FiRST ", 20, second),
            ballot([a, b3], 35, "third", 0, second),
            ballot([a, b3], 35, None, 0, second),
            ballot([a, b3], 35, "third", 20, first),
        ]:
            failed = history + checked(bad)
            self.assertFalse(flag(failed, "12:37")["major"])
            state = run(failed, at=clock("12:37"))
            self.assertFalse(state["events"])
            self.assertEqual(len(state["event_versions"]), 2)
            self.assertIn("superseded", state["event_ledger"][0]["exclusions"])
            recovered = failed + checked(proper)
            self.assertTrue(flag(recovered, "12:40")["major"])
            after = run(recovered, previous=state, at=clock("12:40"))
            self.assertEqual(after["event_versions"][:-1], state["event_versions"])
            self.assertEqual(after["events"][0]["revision"], 3)

    def test_all_import_formats_check_the_whole_chain_including_single_legacy_votes(self):
        from datetime import datetime, timezone

        a, b = article(**timed(1)), article(APPLE, **timed(1))
        common = (
            checked(a)
            + checked(b)
            + checked(company([a], quarters=[], basis={}, available_at=clock("12:09")))
        )
        for sources, next_sources in (([a], [a, b]), ([a, b], [a])):
            first = voted(sources, "12:10", "12:11")
            second = voted(next_sources, "12:12", "12:13")
            base = common + checked(first) + checked(second)
            previous = run(base, at=clock("12:28"))
            self.assertEqual(len(previous["event_versions"]), 2)
            self.assertFalse(flag(base, "12:28")["major"])
            fresh = voted(sources, "12:29", "12:30")
            one = deepcopy(fresh)
            one["ballots"][1] = deepcopy(first["ballots"][1])
            edited = deepcopy(one)
            v = edited["ballots"][1]
            v["at"] = datetime.fromisoformat(v["at"]).astimezone(timezone.utc).isoformat()
            v["judge"] = v["judge"].upper()
            bound = deepcopy(one)
            for i, vote in enumerate(bound["ballots"], 1):
                vote.update(poll="new", seat=i, receipt=ref(i))
            for stale in (dict(first, available_at=clock("12:30")), one, edited, bound):
                data = base + checked(stale)
                self.assertFalse(flag(data, "12:31")["major"])
                now = run(data, at=clock("12:31"), previous=previous)
                self.assertEqual(now["event_versions"], previous["event_versions"])
                self.assertEqual(now["quality"]["errors"]["STALE_EVENT_ASSESSMENT"], 1)
            # The three fresh votes are authentic. Recycling only old sources
            # records the review but supplies no new shock. A new body does.
            reused = base + checked(fresh)
            self.assertFalse(flag(reused, "12:31")["major"])
            self.assertEqual(len(run(reused, at=clock("12:31"))["event_versions"]), 3)
            update = article(
                article_id="update",
                body_sha256=ref("new disclosure"),
                source_url="https://example.invalid/update",
                **timed(21),
            )
            valid = base + checked(update) + checked(voted([*sources, update], "12:29", "12:30"))
            self.assertTrue(flag(valid, "12:31")["major"])
            self.assertEqual(len(run(valid, at=clock("12:31"))["event_versions"]), 3)
