"""The shared skill must be readable from the project's agent entry points."""
import re
import unittest
from pathlib import Path

from trading_system.core import check

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".agents/skills/skill1-intake"
GUIDE = SKILL / "references/recovery.md"


def check_table(text):
    lines = text.splitlines()
    rows = [i for i, line in enumerate(lines) if line.startswith("|")]
    check(len(rows) >= 3, "NO_TABLE")
    for offset, line in enumerate(lines[rows[0]:rows[-1] + 1]):
        check(line.startswith("|") and line.endswith("|"), "BROKEN_TABLE")
        cells = [s.strip() for s in line[1:-1].split("|")]
        check(len(cells) == 3 and all(cells), "MISSING_CELL")
        if offset == 1:
            check(all(re.fullmatch(r"-{3,}", cell) for cell in cells), "SEPARATOR")


class SkillEntry(unittest.TestCase):
    def test_local_editorial_work_is_linked_on_both_ends(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/editorial.md"):
            self.assertIn("editorial_probe", path.read_text(encoding="utf-8"))
        for role in ("news_builder", "event_builder", "company_builder", "independent_qa",
                     "project_manager", "leakage_audit", "page_builder"):
            instructions = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/editorial.md", instructions)
            self.assertIn("editorial_work", instructions)

    def test_fresh_observations_include_transfer_and_retries(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/operator.md"):
            self.assertIn("test_replayed_views", path.read_text(encoding="utf-8"))
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("逐次实查 AXView", body)

    def test_organizing_gaps_and_proposals_has_no_implicit_release(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/draft-checks.md"):
            guide = path.read_text(encoding="utf-8")
            for name in ("open_items", "check_drafts", "REVIEW_CLOCK"):
                self.assertIn(name, guide)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            for name in ("milestones/M1/draft-checks.md", "open_items", "check_drafts"):
                self.assertIn(name, body)

    def test_ax_fields_are_part_of_the_original_foreground_process(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/ax-cards.md"):
            data = path.read_text(encoding="utf-8")
            for name in ("AXCards", "ax_cards_probe", "AX_MAPPING"):
                self.assertIn(name, data)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/ax-cards.md", body)
            self.assertIn("ScreenPin", body)

    def test_ordered_search_is_linked_to_recovery_and_each_role(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/sequence.md"):
            data = path.read_text(encoding="utf-8")
            for field in ("packet.sequence", "series.finish", "sequence_probe", "DOCUMENT_CONFLICT"):
                self.assertIn(field, data)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/sequence.md", body)
            self.assertIn("packet.sequence", body)
            self.assertIn("series.finish", body)

    def test_independent_sources_have_prior_scope_and_timeout_instructions(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/publisher-review.md"):
            text = path.read_text(encoding="utf-8")
            for field in ("PublisherReview", "finish_source", "budget_probe", "SOURCE_TIMEOUT"):
                self.assertIn(field, text)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            text = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/publisher-review.md", text)
            self.assertIn("PublisherReview", text)
            self.assertIn("finish_source", text)

    def test_sealed_fields_are_linked_to_the_same_local_review(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/field-seals.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("FieldReview", "seal_source", "seal_probe"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/field-seals.md", body)
            self.assertIn("FieldReview", body)

    def test_pre_signature_fiscal_review_keeps_the_receiving_gates(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/fiscal-drafts.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("finish_fiscal", "packet.compare", "fiscal_draft_probe"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "part1_builder", "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/fiscal-drafts.md", body)
            self.assertIn("finish_fiscal", body)

    def test_continuous_surface_has_the_same_evidence_and_failure_duties(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/held-screen.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("inspect_here", "ScreenHold", "held_probe"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/held-screen.md", body)
            self.assertIn("inspect_here", body)

    def test_mapping_review_does_not_confer_live_permission(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/ax-gaps.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("mapping_gaps", "AuditTable", "ax_gap_probe", "AX_CONFLICT"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/ax-gaps.md", body)
            self.assertIn("mapping_gaps", body)

    def test_static_command_lists_scope_and_safe_recovery(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/ax-input.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("mapping-gaps", "query_focused", "test_ax_input_cli"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/ax-input.md", body)
            self.assertIn("mapping-gaps", body)

    def test_manual_desk_spans_the_same_order_until_settlement(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/desk.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("screen-plan", "book.prompt()", "result.accounting()", "desk_probe"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/desk.md", body)
            self.assertIn("screen-plan", body)

    def test_held_cost_review_retains_every_observation(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/held-cost.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("held_cost_probe", "inspect_here", "AXView"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/held-cost.md", body)
            self.assertIn("held_cost_probe", body)

    def test_only_sealed_positions_enter_the_editorial_sheet(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/route.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("editorial_from_rows", "route_probe", "RowPick"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/route.md", body)
            self.assertIn("editorial_from_rows", body)

    def test_separate_mac_candidate_and_validation_start(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M4/mac.md"):
            body = path.read_text(encoding="utf-8")
            for term in ("review_packet", "CandidateDesk", "validation-v1", "check_pack", "review_browser"):
                self.assertIn(term, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit", "page_builder"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M4/mac.md", body)
            self.assertIn("review_packet", body)

    def test_supplement_on_live_work(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/supplements.md"):
            body = path.read_text(encoding="utf-8")
            for part in ("review_session", "supplement_probe", "NO_ANSWER", "AWAITING_REVIEW", "FieldTask"):
                self.assertIn(part, body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/supplements.md", body)
            self.assertIn("review_session", body)

    def test_recovery_rows(self):
        data = GUIDE.read_text(encoding="utf-8")
        check_table(data)
        split = data.rfind("\n|")
        with self.assertRaises(ValueError):
            check_table(data[:split] + "\n" + data[split:])

    def test_local_references(self):
        for page in [SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/build.md"]:
            links = re.findall(r"\]\(([^)]+)\)", page.read_text(encoding="utf-8"))
            self.assertTrue(links)
            for link in links:
                path = (page.parent / link.split("#")[0]).resolve()
                self.assertTrue(ROOT in path.parents and path.is_file())

    def test_screen_review_has_separate_entries_and_role_instructions(self):
        doc = ROOT / "milestones/M1/headlines.md"
        for name in ("HeadlineReview", "shortlist", "packet.handoff"):
            self.assertIn(name, doc.read_text(encoding="utf-8"))
            self.assertIn(name, (SKILL / "SKILL.md").read_text(encoding="utf-8"))
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/headlines.md", body)
            self.assertIn("packet.handoff", body)

    def test_review_comparison_is_in_the_live_role_instructions(self):
        for path in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/headlines.md"):
            self.assertIn("review_probe", path.read_text(encoding="utf-8"))
        for role in ("news_builder", "project_manager", "independent_qa", "leakage_audit"):
            instruction = ROOT / ".codex/agents" / (role + ".toml")
            self.assertIn("review_probe", instruction.read_text(encoding="utf-8"))

    def test_passive_review_timing_is_in_operator_and_diagnostic_roles(self):
        for page in (SKILL / "SKILL.md", GUIDE, ROOT / "milestones/M1/review-timing.md",
                     ROOT / "milestones/M1/operator.md", ROOT / "milestones/M1/headlines.md"):
            self.assertIn("packet.timing()", page.read_text(encoding="utf-8"))
        for role in ("news_builder", "project_manager", "independent_qa", "leakage_audit"):
            instruction = ROOT / ".codex/agents" / (role + ".toml")
            self.assertIn("milestones/M1/review-timing.md", instruction.read_text(encoding="utf-8"))
            self.assertIn("packet.timing()", instruction.read_text(encoding="utf-8"))

    def test_independently_approved_screen_requests_route_back_to_the_right_roles(self):
        for page in (SKILL / "SKILL.md", ROOT / "milestones/M1/headlines.md",
                     ROOT / "milestones/M1/shared-screen.md"):
            text = page.read_text(encoding="utf-8")
            for name in ("HeadlineReview.from_requests", "request_groups()", "positions_for(i)"):
                self.assertIn(name, text)
        for role in ("news_builder", "project_manager", "company_builder", "event_builder",
                     "independent_qa", "leakage_audit"):
            instruction = ROOT / ".codex/agents" / (role + ".toml")
            self.assertIn("milestones/M1/shared-screen.md", instruction.read_text(encoding="utf-8"))

    def test_discovery_handoff_is_reachable_from_each_responsible_role(self):
        guide = ROOT / "milestones/M1/operator.md"
        self.assertIn("SearchBatch.from_discovery", guide.read_text(encoding="utf-8"))
        self.assertIn("SearchBatch.from_discovery", (SKILL / "SKILL.md").read_text(encoding="utf-8"))
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/operator.md", body)

    def test_original_inspection_reaches_the_queue_and_handoff(self):
        for doc in (SKILL / "SKILL.md", ROOT / "milestones/M1/operator.md",
                    ROOT / "milestones/M1/statements.md"):
            body = doc.read_text(encoding="utf-8")
            self.assertIn("inspect_fields", body)
            self.assertIn("DOCUMENT_CONFLICT", body)
        for role in ("news_builder", "company_builder", "event_builder", "project_manager",
                     "independent_qa", "leakage_audit"):
            body = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            self.assertIn("milestones/M1/statements.md", body)
            self.assertIn("inspect_fields", body)

    def test_local_fiscal_checks_are_reachable(self):
        for doc in (ROOT / "milestones/M1/fiscal.md", SKILL / "SKILL.md"):
            body = doc.read_text(encoding="utf-8")
            for entry in ("field_inputs", "check_company", "check_batch"):
                self.assertIn(entry, body)

    def test_role_handoffs(self):
        for role in ("news_builder", "company_builder", "event_builder",
                     "project_manager", "independent_qa", "page_builder", "part1_builder",
                     "leakage_audit"):
            text = (ROOT / ".codex/agents" / (role + ".toml")).read_text(encoding="utf-8")
            paths = re.findall(r"\.agents/skills/skill1-intake/[A-Za-z0-9_/.-]+\.md", text)
            self.assertTrue(paths)
            self.assertIn("milestones/M1/evidence.md", text)
            self.assertIn("milestones/M1/fiscal.md", text)
            for path in paths:
                self.assertIn((ROOT / path).resolve(), {SKILL / "SKILL.md", GUIDE})
