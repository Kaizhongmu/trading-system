"""Prevent drift between the standing role prompts and deterministic model boundaries."""
import ast
from pathlib import Path
import unittest

from trading_system.live_policy import live_settings


ROOT = Path(__file__).resolve().parents[2]


class RuntimePolicy(unittest.TestCase):
    def test_each_developer_prompt_contains_current_policy(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf8")
        start = text.index("LIVE-01（2026-12-22）")
        end = text.index("只收尾并通知 Mu。", start) + len("只收尾并通知 Mu。")
        rules = text[start:end].replace("\n\n", "\n")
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

    def test_core_has_no_provider_client_or_model_dispatch(self):
        denied = {"openai", "anthropic", "ollama", "requests", "http", "socket",
                  "subprocess", "urllib", "httpx", "aiohttp", "subscription_log",
                  "langchain", "litellm", "transformers", "importlib", "ctypes"}
        deterministic = ("part1", "baseline", "cohort", "hierarchical", "segment_baseline",
                         "prior", "shadow_prior", "prior_check", "seasonality", "realtime",
                         "factor_delivery", "intraday", "delivery", "kernel", "training",
                         "estimation", "event_curve", "shadow", "live_streak")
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
