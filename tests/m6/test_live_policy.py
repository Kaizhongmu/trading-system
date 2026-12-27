"""Prevent drift between the standing role prompts and deterministic model boundaries."""
import ast
from pathlib import Path
import unittest

from trading_system.live_policy import live_settings


ROOT = Path(__file__).resolve().parents[2]


class RuntimePolicy(unittest.TestCase):
    def test_receipts_require_full_source_and_actual_day_coverage(self):
        expected={"data_builder","page_builder","shadow_builder","professional_supervisor"}
        marker="LIVE-01.40 · "
        for path in (ROOT/".codex"/"agents").glob("*.toml"):
            rules=path.read_text(encoding="utf8").split('developer_instructions = """\n')[1].split('"""')[0]
            shared,_,role=rules.partition("只收尾并通知 Mu。")
            self.assertNotIn(marker,shared)
            self.assertEqual(role.count(marker),int(path.stem in expected),path.stem)
        for path in (ROOT/"AGENTS.md",ROOT/".agents"/"skills"/"skill1-intake"/"SKILL.md"):
            body=path.read_text(encoding="utf8")
            self.assertIn(marker,body)
            self.assertIn("milestones/M6/session-receipts.md",body)

    def test_private_storage_and_recovery_are_required_before_cleanup(self):
        for path in [ROOT/"AGENTS.md", *(ROOT/".codex"/"agents").glob("*.toml")]:
            body=path.read_text(encoding="utf8").split("只收尾并通知 Mu。", 1)[0]
            for phrase in ("不入公开仓", "先本机加密", "本人私有发行件",
                           "受限原文不上传", "运行目录与账本同刻冻结", "逐件核权",
                           "远端取回复核后才清理已授权", "历史按需恢复"):
                self.assertEqual(body.count(phrase), 1, (path.stem,phrase))

    def test_phase_notes_follow_the_common_rule(self):
        found = set()
        for path in (ROOT / ".codex" / "agents").glob("*.toml"):
            text = path.read_text(encoding="utf8").split('developer_instructions = """\n')[1].split('"""')[0]
            if "LIVE-01.35 · " in text:
                self.assertEqual(text.count("LIVE-01.35 · "),1,path.stem)
                self.assertLess(text.index("只收尾并通知 Mu。"),text.index("LIVE-01.35 · "),path.stem)
                found.add(path.stem)
        self.assertEqual(found,{"professional_supervisor","learning_agent","training_agent","leakage_audit","part2_builder","page_builder"})

    def test_validation_addendum_is_local_to_the_responsible_roles(self):
        found = set()
        for path in (ROOT / ".codex" / "agents").glob("*.toml"):
            text = path.read_text(encoding="utf8").split('developer_instructions = """\n')[1].split('"""')[0]
            if "LIVE-01.34 · " in text:
                self.assertEqual(text.count("LIVE-01.34 · "),1,path.stem)
                self.assertLess(text.index("只收尾并通知 Mu。"),text.index("LIVE-01.34 · "),path.stem)
                found.add(path.stem)
        self.assertEqual(found,{"professional_supervisor","data_builder","shadow_builder","page_builder"})

    def test_preopen_responsibilities_follow_shared_prefix_once(self):
        for role in ("training_agent","learning_agent","page_builder","part1_daily",
                     "leakage_audit","professional_supervisor"):
            text = (ROOT / ".codex" / "agents" / (role+".toml")).read_text(encoding="utf8")
            body = text.split('developer_instructions = """\n')[1].split('"""')[0]
            self.assertEqual(body.count("LIVE-01.33 · "),1,role)
            self.assertLess(body.index("只收尾并通知 Mu。"),body.index("LIVE-01.33 · "),role)

    def test_each_developer_prompt_contains_current_policy(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf8")
        start = text.index("BUILD-FIRST-01（2026-12-26 ET）")
        end = text.index("只收尾并通知 Mu。", start) + len("只收尾并通知 Mu。")
        rules = text[start:end].replace("\n\n", "\n")
        self.assertIn("LIVE-01（2026-12-22）约束正式验收", rules)
        self.assertIn("不阻塞开发", rules)
        self.assertNotIn("唯一主线", rules)
        self.assertTrue(all(k in rules for k in ("Web Search", "Apple News", "DIGITIMES",
                            "硅谷101", "标题", "≥15", "≥30", "≥10", "w=n/(n+30)",
                            "半衰期 10 日", "Fourier", "独立双副本", "分层收缩", "08:30 ET",
                            "待 Mu 追认", "确定性代码", "token", "≤5%")))
        roles = list((ROOT / ".codex" / "agents").glob("*.toml"))
        self.assertGreaterEqual(len(roles), 24)
        for f in roles:
            body = f.read_text(encoding="utf8").split('developer_instructions = """\n')
            self.assertEqual(len(body), 2, f.stem)
            self.assertTrue(body[1].startswith(rules + "\n"), f.stem)

    def test_schedule_addendum_is_unique_and_follows_the_shared_rules(self):
        for role in ("agent3","professional_supervisor","training_agent","learning_agent","leakage_audit"):
            body = (ROOT / ".codex" / "agents" / (role+".toml")).read_text(encoding="utf8")
            lines = body.split('developer_instructions = """\n')[1].split('"""')[0].splitlines()
            positions = [i for i,v in enumerate(lines) if "milestones/M6/scheduled-risk.md" in v]
            self.assertEqual(len(positions),1,role)
            self.assertTrue(lines[positions[0]].startswith("LIVE-01.13。"),role)
            self.assertTrue(any(v.endswith("只收尾并通知 Mu。") for v in lines[:positions[0]]),role)

    def test_scope_notes_do_not_displace_the_common_policy(self):
        expected = {"data_builder","learning_agent","training_agent","leakage_audit","professional_supervisor"}
        seen = set()
        for f in (ROOT / ".codex" / "agents").glob("*.toml"):
            body = f.read_text(encoding="utf8").split('developer_instructions = """\n')[1].split('"""')[0]
            common, boundary, addendum = body.partition("只收尾并通知 Mu。")
            self.assertTrue(boundary,f.stem)
            self.assertNotIn("milestones/M6/early-market.md",common)
            if f.stem in expected:
                notes = [line for line in addendum.splitlines() if "milestones/M6/early-market.md" in line]
                self.assertEqual(len(notes),1,f.stem)
                self.assertTrue(notes[0].startswith("LIVE-01.14。"),f.stem)
                seen.add(f.stem)
        self.assertEqual(seen,expected)

    def test_core_has_no_provider_client_or_model_dispatch(self):
        denied = {"openai", "anthropic", "ollama", "requests", "http", "socket",
                  "subprocess", "urllib", "httpx", "aiohttp", "subscription_log",
                  "langchain", "litellm", "transformers", "importlib", "ctypes"}
        deterministic = ("part1", "baseline", "cohort", "hierarchical", "segment_baseline",
                         "prior", "shadow_prior", "prior_check", "seasonality", "realtime",
                         "factor_delivery", "intraday", "delivery", "kernel", "training",
                         "estimation", "event_curve", "shadow", "live_streak", "scheduled_risk", "schedule_replay",
                         "schedule_notes", "early_replay", "early_archive", "archive_axis")
        for mod in deterministic:
            code = ast.parse((ROOT / "src" / "trading_system" / (mod + ".py")).read_bytes())
            for node in ast.walk(code):
                if isinstance(node, (ast.ImportFrom, ast.Import)):
                    names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                    for name in names:
                        self.assertFalse(set(name.split(".")).intersection(denied), (mod, name))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"__import__", "eval", "exec"}, mod)
        live = live_settings()
        self.assertEqual(live["mode"], "shadow")
        self.assertFalse(live["orders"] or live["production_signals"])
