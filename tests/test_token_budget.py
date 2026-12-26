import json
import unittest
from pathlib import Path

from server import turnout_mcp

ROOT = Path(__file__).resolve().parent.parent


def _estimate_tokens(text: str) -> int:
    # Conservative approximation (~3.5 chars per token for compact English + JSON schema)
    return max(1, int((len(text) / 3.5) + 0.99))


class TestTokenBudget(unittest.TestCase):
    def test_frontloaded_context_budget_under_485_tokens(self) -> None:
        rule_text = (ROOT / "rules" / "AGENTS.md").read_text(encoding="utf-8").strip()
        skill_text = (ROOT / "skills" / "turnout" / "SKILL.md").read_text(encoding="utf-8")
        frontmatter = skill_text.split("---")[1].strip()

        model_tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in turnout_mcp.TOOLS
            if t.get("_meta", {}).get("ui", {}).get("visibility") != ["app"]
        ]
        schema_text = json.dumps(model_tools, separators=(",", ":"))

        skill_tok = _estimate_tokens(frontmatter)
        schema_tok = _estimate_tokens(schema_text)
        total = skill_tok + schema_tok

        self.assertTrue(rule_text, "rules/AGENTS.md must not be empty")
        self.assertLessEqual(skill_tok, 55, f"skill frontmatter tokens too high: {skill_tok}")
        self.assertLessEqual(schema_tok, 430, f"tool schema tokens too high: {schema_tok}")
        self.assertLessEqual(total, 485, f"skill + tool schema tokens too high: {total}")


if __name__ == "__main__":
    unittest.main()
