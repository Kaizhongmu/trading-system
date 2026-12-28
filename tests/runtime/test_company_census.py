"""Private-input examples are entirely synthetic."""
from unittest import TestCase

from test_research_runtime import APPLE, NAMES, SETTINGS, article, checked, clock, company, run
from trading_system.core import instant
from trading_system.runtime.research_evidence import ref, register


def census_records(categories=("test",), *, complete=True):
    categories = list(categories)
    symbols = [*NAMES, "EXCLUDED"]
    facts = [f"{s} has product" for s in NAMES] + ["EXCLUDED lacks product"]
    a = article(domains=categories, symbols=symbols, facts=facts)
    b = article(APPLE, domains=categories)
    issuers = {s: f"issuer-{s}" for s in symbols}
    manifest = dict(scope="US_LISTED_COMPANIES", effective_at=clock("13:00"),
                    valid_until=clock("14:00", "2027-01-03"), issuers=issuers,
                    count=len(symbols), roster_sha256=ref(issuers))
    source = article(article_id="fixture-directory", publisher="Fixture exchange",
                     source_url="https://exchange.invalid/directory", symbols=symbols,
                     domains=categories, by="collector", body_sha256=ref(manifest),
                     facts=["Exchange directory"], directory_manifest=manifest)
    rows = checked(a) + checked(b) + checked(source, reviewer="directory-checker")
    for category in categories:
        trend = dict(kind="trend", sector=category, subsector="example", logic="check",
                     demand_scale="5 units", article_refs=[ref(a), ref(b)], topic="technology",
                     duration="structural", expected_window="quarter", category=category,
                     by="author", available_at=clock("13:06"), confidence=0.4,
                     probability=0.6, impact=0.7, falsifiers=["reversal"], drivers=["orders"])
        rows += checked(trend)
        members = [dict(symbol=s, matches=s in NAMES, reason=fact, source_ref=ref(a))
                   for s, fact in zip(symbols, facts)]
        directory = dict(kind="directory", category=category, trend_ref=ref(trend),
                         criteria="Has product", by="analyst", available_at=clock("13:08"),
                         article_refs=[ref(source), ref(a)], manifest_ref=ref(source),
                         members=members if complete else members[:-1])
        rows += checked(directory)
        for i, s in enumerate(NAMES, 1):
            rows += checked(company([a, b], symbol=s, index=i, category=category))
    return rows


def census(rows, *, at=clock("23:59"), selected=None, settings=SETTINGS, mode="fixture"):
    from trading_system.runtime.company_census import build

    _, evidence, timeline, jobs, _, _ = register(rows, at=at, start=instant(clock("07:00")))
    if selected is None:
        selected = run(rows)["trends"]
    return build(settings, selected, evidence, jobs, timeline, at, mode=mode)


def replace_job(rows, job, **fields):
    return [r for r in rows if r != job and r.get("source_sha256") != ref(job)] + checked(
        dict(job, **fields)
    )


class CompanyCensusTests(TestCase):
    def test_two_confirmed_categories_scored_separately_no_desk_assignment(self):
        rows = census_records(("test", "second"))
        result = census(rows, settings=dict(SETTINGS, category="unused", symbol="HAND", peers=[]))
        self.assertTrue(result["complete"])
        self.assertEqual(result["symbols"], sorted(NAMES))
        self.assertEqual(len(result["groups"]), 2)
        for group in result["groups"]:
            self.assertEqual(group["denominator"], 7)
            self.assertEqual(group["included"], sorted(NAMES))
            self.assertEqual(group["excluded"][0]["reason"], "EXCLUDED lacks product")
            self.assertEqual([c["rank"] for c in group["companies"]], list(range(1, 7)))
            for row in group["companies"]:
                self.assertEqual(row["category"], group["category"])
                self.assertTrue(row["source_version"] and row["score_version"])
                self.assertEqual(len(row["detail"]["quarters"]), 4)
                self.assertEqual(row["weights"], SETTINGS["weights"])
                self.assertEqual(row["reasons"]["growth"]["peers"], 5)
        self.assertEqual(census(rows, selected=[])["groups"], [])

    def test_incomplete_population_and_unlinked_selection(self):
        rows = census_records(complete=False)
        job = next(r for r in rows if r.get("kind") == "directory")
        result = census(replace_job(rows, job, complete=True))
        self.assertFalse(result["complete"])
        self.assertIn("EXCLUDED:CLASSIFICATION_MISSING", result["groups"][0]["gaps"])
        wrong = [dict(run(rows)["trends"][0], ref=ref("other version"))]
        self.assertFalse(census(rows, selected=wrong)["symbols"])

    def test_reviews_receipt_clock_expiry_and_competing_directories(self):
        rows = census_records()
        d = next(r for r in rows if r.get("kind") == "directory")
        proof = next(r for r in rows if r.get("source_sha256") == ref(d))
        for attempt in (
            [r for r in rows if r != proof],
            [r for r in rows if r != proof] + [dict(proof, reviewer="analyst")],
            [r for r in rows if r != proof] + [dict(proof, reviewer="directory-checker")],
            [r for r in rows if r != proof] + [
                dict(kind="news", record=proof, available_at=clock("13:00", "2026-12-25"))
            ],
            rows + checked(dict(d, criteria="other")),
            replace_job(rows, d, manifest_ref=d["article_refs"][1]),
        ):
            result = census(attempt)
            self.assertFalse(result["complete"])
            self.assertFalse(result["symbols"])
        expired = census(rows, at=clock("14:00", "2027-01-03"))
        self.assertIn("DIRECTORY_CLOCK", expired["groups"][0]["gaps"])

    def test_coverage_does_not_imply_scores_or_trade_permission(self):
        rows = census_records()
        old = next(r for r in rows if r.get("symbol") == "UNIT")
        listing = dict(old, kind="listing")
        base = [r for r in rows if r != old and r.get("source_sha256") != ref(old)]
        self.assertIn("UNIT:LISTING_UNKNOWN", census(base)["groups"][0]["gaps"])
        result = census(base + checked(listing))
        self.assertTrue(result["complete"])
        row = next(c for c in result["groups"][0]["companies"] if c["symbol"] == "UNIT")
        self.assertIsNone(row["rank"])
        self.assertEqual(len(row["missing_fields"]), 6)
        halted = census(base + checked(dict(listing, status="halted")))
        self.assertNotIn("UNIT", halted["symbols"])
        self.assertIn("halted", [r["reason"] for r in halted["groups"][0]["excluded"]])
        benchmark = dict(old, symbol=None, name="Private", status="unlisted", exchange="unlisted")
        group = census(rows + checked(benchmark))["groups"][0]
        self.assertEqual(group["benchmarks"][0]["detail"]["name"], "Private")
        self.assertIsNone(group["benchmarks"][0]["rank"])

    def test_duplicate_classification_or_missing_fact_never_silently_excluded(self):
        rows = census_records()
        job = next(r for r in rows if r.get("kind") == "directory")
        first, *others = job["members"]
        for members in ([first, first, *others], [dict(first, reason="no evidence"), *others]):
            result = census(replace_job(rows, job, members=members))
            self.assertFalse(result["complete"])
            self.assertNotIn(first["symbol"], result["symbols"])

    def test_independently_pinned_denominator_and_issuer_identity(self):
        rows = census_records()
        source = next(r for r in rows if "directory_manifest" in r)
        job = next(r for r in rows if r.get("kind") == "directory")

        def with_manifest(**fields):
            manifest = dict(source["directory_manifest"], **fields)
            revised = dict(source, directory_manifest=manifest, body_sha256=ref(manifest))
            rest = [r for r in rows if r != source and r.get("source_sha256") != ref(source)]
            updated = replace_job(
                rest, job, manifest_ref=ref(revised), article_refs=[ref(revised), job["article_refs"][1]]
            )
            return census(updated + checked(revised, reviewer="directory-checker"))

        for result in (with_manifest(count=6), with_manifest(roster_sha256=ref("different")),
                       with_manifest(scope="partial"), with_manifest(effective_at=clock("14:00"))):
            self.assertFalse(result["complete"])
            self.assertFalse(result["symbols"])
        issuers = dict(source["directory_manifest"]["issuers"], OTHERA="issuer-UNIT")
        result = with_manifest(issuers=issuers, roster_sha256=ref(issuers))
        self.assertFalse(result["complete"])
        self.assertTrue({"UNIT", "OTHERA"}.isdisjoint(result["symbols"]))
        self.assertIn("UNIT:MULTIPLE_SHARE_CLASSES", result["groups"][0]["gaps"])


def dual_directory_records(*, extra="", previous_day=False, tamper=False, unit=None):
    from trading_system.runtime.company_census import directory_file
    from trading_system.symbol_status import _HEADERS

    rows = census_records()
    issuer = next(r for r in rows if "directory_manifest" in r)
    job = next(r for r in rows if r.get("kind") == "directory")
    profile = next(r for r in rows if r.get("symbol") == "UNIT")
    rows = replace_job(rows, profile, exchange="Nasdaq")
    rows = [r for r in rows if r != issuer and r.get("source_sha256") != ref(issuer)]
    records = {
        "listed": [unit or "UNIT|Fixture Common Stock|Q|N|N|100|N|N", "DEMO|Test issue|Q|Y|N|100|N|N"],
        "other": [f"{s}|Fixture Common Stock|N|{s}|N|100|N|{s}" for s in [*NAMES[1:], "EXCLUDED"]]
                 + ["FUND|Synthetic fund|N|FUND|Y|100|N|FUND"],
    }
    if extra:
        records["other"].append(extra)
    refs = {}
    for kind, lines in records.items():
        earlier = kind == "other" and previous_day
        footer_day = "12232026" if earlier else "12242026"
        footer = f"File Creation Time: {footer_day}13:00|||||||"
        raw = "\r\n".join([_HEADERS[kind], *lines, footer, ""]).encode()
        received = clock("13:03", "2026-12-23") if earlier else clock("13:03")
        origin = article(article_id=kind, publisher="Nasdaq Trader", symbols=[],
                         **directory_file(kind, raw, received))
        if earlier:
            for key in ("first_seen_at", "published_at", "first_knowable_at", "available_at"):
                origin[key] = origin[key].replace("12-24", "12-23")
        if tamper and kind == "other":
            origin["directory_body"] = origin["directory_body"].replace("OTHERA", "CHANGED")
        refs[kind] = ref(origin)
        rows += checked(origin, reviewer="files-checker")
    updated = dict(issuer, directory_manifest=dict(issuer["directory_manifest"],
                                                  file_refs=refs, effective_at=clock("13:03")))
    rows += checked(updated, reviewer="directory-checker")
    return replace_job(rows, job, manifest_ref=ref(updated),
                       article_refs=[ref(updated), job["article_refs"][1], *refs.values()])


class DirectoryFileTests(TestCase):
    def test_local_requires_independent_pair_and_accounts_for_every_issue(self):
        self.assertFalse(census(census_records(), mode="local")["complete"])
        result = census(dual_directory_records(), mode="local")
        self.assertTrue(result["complete"], result["gaps"])
        group = result["groups"][0]
        self.assertEqual(9, group["denominator"])
        self.assertEqual(6, len(group["included"]))
        self.assertEqual({"TEST_ISSUE", "ETF", "EXCLUDED lacks product"},
                         {x["reason"] for x in group["excluded"]})
        self.assertEqual({"listed", "other"}, group["directory_files"].keys())
        self.assertNotIn("directory_body", str(result))

    def test_unknown_types_omitted_issuers_digest_and_freeze_day(self):
        for opts, reason in (
            (dict(previous_day=True), "DIRECTORY_FREEZE_DAY"),
            (dict(tamper=True), "DIRECTORY_SOURCE_PIN"),
            (dict(extra="SPEC|Example Warrants|N|SPEC|N|100|N|SPEC"), "SPEC:SPECIAL_TYPE_REVIEW"),
            (dict(extra="NEW|New Common Stock|N|NEW|N|100|N|NEW"), "NEW:ISSUER_UNKNOWN"),
        ):
            result = census(dual_directory_records(**opts), mode="local")
            self.assertFalse(result["complete"])
            self.assertIn(reason, result["groups"][0]["gaps"])


def with_issue_review(rows, symbol="UNIT", issue="SPECIAL_TYPE_REVIEW", decision="common",
                      *, fields=None, original=None, reviewer="issues-checker", pin=True):
    source = next(r for r in rows if "directory_manifest" in r)
    manifest = source["directory_manifest"]
    job = next(r for r in rows if r.get("kind") == "directory")
    fact = f"{symbol} confirmed {decision}"
    proof = article(article_id="issue", symbols=[symbol], facts=[fact], method="reviewed_original",
                    material_ref=ref("material"), source_version=ref("version"), body_sha256=ref(fact))
    proof.update(original or {})
    kind = "listed" if symbol in ("UNIT", "DEMO") else "other"
    review = dict(symbol=symbol, trend_ref=job["trend_ref"], effective_at=manifest["effective_at"],
                  file_ref=manifest["file_refs"][kind], issue=issue, decision=decision,
                  exchange="Nasdaq", issuer_id="issuer-UNIT", reason=fact, source_ref=ref(proof))
    review.update(fields or {})
    reviews = [review]
    if pin:
        manifest = dict(manifest, issue_reviews_sha256=ref(reviews))
    updated = dict(source, directory_manifest=manifest, body_sha256=ref(manifest))
    rest = [r for r in rows if r != source and r.get("source_sha256") != ref(source)]
    rest += checked(updated, reviewer="directory-checker") + checked(proof, reviewer=reviewer)
    return replace_job(rest, job, manifest_ref=ref(updated), issue_reviews=reviews,
                       article_refs=[ref(updated), *job["article_refs"][1:], ref(proof)])


class DirectoryResolutionTests(TestCase):
    def test_same_name_false_positive_still_requires_actual_listing(self):
        for unit, issue in (
            ("UNIT|Preferred Systems Common Stock|Q|N|N|100|N|N", "SPECIAL_TYPE_REVIEW"),
            ("UNIT|Fixture Common Stock|?|N|N|100|N|N", "UNKNOWN_MARKET"),
            ("UNIT|Fixture Common Stock|Q|N|D|100|N|N", "FINANCIAL_FLAG"),
            ("UNIT|Fixture Common Stock|Q|N|N|100|?|N", "UNKNOWN_FLAGS"),
        ):
            rows = dual_directory_records(unit=unit)
            self.assertFalse(census(rows, mode="local")["complete"])
            records = with_issue_review(rows, issue=issue)
            result = census(records, mode="local")
            self.assertTrue(result["complete"], result["gaps"])
            self.assertIn("UNIT", result["symbols"])
            group = result["groups"][0]
            self.assertEqual(group["denominator"], 9)
            self.assertEqual(group["issue_reviews"]["UNIT"]["issue"], issue)
            profile = next(r for r in records if r.get("symbol") == "UNIT")
            wrong = replace_job(records, profile, exchange="NYSE")
            self.assertIn("UNIT:LISTING_EVIDENCE", census(wrong, mode="local")["groups"][0]["gaps"])

    def test_confirmed_exclusions_preserve_denominator_and_evidence(self):
        for extra, issue, decision in (
            ("SPEC|Example Warrants|N|SPEC|N|100|N|SPEC", "SPECIAL_TYPE_REVIEW", "INELIGIBLE_INSTRUMENT"),
            ("SPEC|Other Venue|P|SPEC|N|100|N|SPEC", "VENUE_REVIEW", "OUTSIDE_VENUE"),
        ):
            rows = dual_directory_records(extra=extra)
            result = census(with_issue_review(rows, "SPEC", issue, decision), mode="local")
            self.assertTrue(result["complete"], result["gaps"])
            group = result["groups"][0]
            self.assertEqual(group["denominator"], 10)
            excluded = next(r for r in group["excluded"] if r["symbol"] == "SPEC")
            self.assertEqual(excluded["decision"], decision)
            self.assertNotEqual(excluded["file_ref"], excluded["source_ref"])
            self.assertEqual(len(group["excluded"]) + len(group["included"]), 10)

    def test_unpinned_wrong_subject_time_or_generated_never_clears(self):
        rows = dual_directory_records(unit="UNIT|Units Inc Common Stock|Q|N|N|100|N|N")
        for opts in (
            dict(pin=False), dict(reviewer="analyst"), dict(reviewer="separate"),
            dict(fields=dict(reason="unsupported")), dict(fields=dict(trend_ref=ref("wrong"))),
            dict(fields=dict(file_ref=ref("wrong"))), dict(fields=dict(effective_at=clock("13:04"))),
            dict(original=dict(material_ref="lead")), dict(original=dict(symbols=["OTHER"])),
            dict(original=dict(method="subscription_web")), dict(fields=dict(issuer_id="wrong")),
            dict(original=dict(body_seen_at=clock("13:04"))), dict(fields=dict(exchange="Other")),
            dict(fields=dict(decision="unknown")),
        ):
            with self.subTest(opts=opts):
                result = census(with_issue_review(rows, **opts), mode="local")
                self.assertFalse(result["complete"])
                self.assertEqual(result["groups"][0]["denominator"], 9)
                self.assertNotIn("UNIT", result["symbols"])

    def test_hard_exclusions_cannot_be_waived(self):
        for symbol, issue in (("DEMO", "TEST_ISSUE"), ("FUND", "ETF"), ("UNIT", "NEXTSHARES")):
            rows = dual_directory_records(unit="UNIT|NextShares|Q|N|N|100|N|Y" if symbol == "UNIT" else None)
            result = census(with_issue_review(rows, symbol, issue), mode="local")
            self.assertIn("DIRECTORY_ISSUE_NOT_REVIEWABLE", result["groups"][0]["gaps"])
            self.assertNotIn(symbol, result["symbols"])


class CensusCacheTests(TestCase):
    def test_manual_or_other_batch_can_stop_but_not_replace_profile(self):
        from unittest.mock import MagicMock
        from trading_system.runtime import owner_flow

        book = MagicMock(mode="fixture")
        book.read.return_value = None
        rows = census_records()
        settings = owner_flow.discovery_settings()
        proposal = dict(version="a", directions=run(rows)["trends"])
        choice = dict(version="b", directions=[t["ref"] for t in proposal["directions"]],
                      weights=settings["weights"])
        at = clock("23:50")

        def refresh(records, previous):
            _, evidence, timeline, jobs, _, _ = register(records, at=at, start=instant(clock("07:00")))
            known = proposal["directions"], evidence, timeline, jobs
            return owner_flow._census(book, settings, at, proposal, choice, known, previous)

        initial = refresh(rows, {})
        self.assertIn("UNIT", initial["eligible"])
        original = next(r for r in rows if r.get("symbol") == "UNIT")
        directory = next(r for r in rows if r.get("kind") == "directory")
        valid = dict(choice="b", proposal="a", directions=choice["directions"],
                     directories={directory["trend_ref"]: ref(directory)})
        for context in (dict(manual=True), dict(choice="old"), dict(choice="b"),
                        dict(valid, directories={directory["trend_ref"]: ref("earlier directory")}),
                        dict(valid, directories={}),
                        dict(valid, directions=["wrong"]), valid):
            packet = dict(context=context)
            book.rows.return_value = [("old", packet, None)]
            for status in ("halted", "active"):
                with self.subTest(context=context, status=status):
                    update = dict(original, status=status, packet_ref=ref(packet), available_at=clock("15:04"))
                    records = rows + checked(update, statement_at=clock("15:00"), packet_at=clock("15:02"),
                                             checked_at=clock("15:03"), packet_ref=ref(packet))
                    current = refresh(records, initial)
                    self.assertNotEqual(current["version"], initial["version"])
                    group = current["groups"][0]
                    if status == "halted":
                        self.assertNotIn("UNIT", current["eligible"])
                        self.assertIn("halted", [r["reason"] for r in group["excluded"]])
                    else:
                        profile = next(r for r in group["companies"] if r["symbol"] == "UNIT")
                        expected = update if context == valid else original
                        self.assertEqual(profile["source_version"], ref(expected))
                    self.assertEqual(current, refresh(records, current))
