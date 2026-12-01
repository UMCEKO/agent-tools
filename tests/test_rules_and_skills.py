import json
from pathlib import Path
import tempfile
import unittest

from agent_tools.paths import AgentPaths
from agent_tools.rules import (
    apply_global_rule_sync,
    check_rule_sizes,
    plan_global_rule_sync,
)
from agent_tools.skills import discover_skills, run_migrate_skills


class TestRulesAndSkills(unittest.TestCase):
    def test_global_rule_sync_appends_only_missing_sections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "CLAUDE.md"
            dst = root / "GEMINI.md"
            src.write_text("# Comments\n\nOne line max.\n\n# Scope\n\nStay focused.\n", encoding="utf-8")
            dst.write_text("# Scope\n\nExisting scope.\n", encoding="utf-8")

            plan = plan_global_rule_sync(src, dst)
            self.assertEqual(plan.missing_headings, ["Comments"])
            apply_global_rule_sync(plan)
            updated = dst.read_text(encoding="utf-8")
            self.assertIn("# Comments", updated)
            self.assertIn("Existing scope.", updated)
            self.assertEqual(updated.count("# Scope"), 1)

    def test_check_rule_sizes_flags_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "AGENTS.md").write_text("a" * 24_500, encoding="utf-8")
            (root / "GEMINI.md").write_text("ok\n", encoding="utf-8")
            findings = check_rule_sizes([root], max_bytes=24_000)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].overflow_bytes, 500)

    def test_skills_discovery_and_project_skills_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            paths = AgentPaths.discover(home=tmp / "home")
            good = paths.claude_skills_dir / "deploy-check"
            good.mkdir(parents=True)
            (good / "SKILL.md").write_text(
                "---\nname: deploy-check\ndescription: Verify deploy health.\n---\n\nRun checks.\n",
                encoding="utf-8",
            )
            bad = paths.claude_skills_dir / "no-frontmatter"
            bad.mkdir(parents=True)
            (bad / "SKILL.md").write_text("# Quick Helper\n\nDoes useful stuff.\n", encoding="utf-8")

            skills = discover_skills(paths.claude_skills_dir)
            by_name = {s.name: s for s in skills}
            self.assertTrue(by_name["deploy-check"].valid_for_antigravity)
            self.assertFalse(by_name["no-frontmatter"].valid_for_antigravity)

            ws = tmp / "ws"
            ws.mkdir()
            _, actions = run_migrate_skills(
                paths,
                mode="skills-json",
                project_path=ws,
                include_only=["deploy-check"],
                apply=True,
            )
            self.assertTrue(actions)
            manifest = json.loads((ws / ".agents" / "skills.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["entries"][0]["include_only"], ["deploy-check"])

            _, p_actions = run_migrate_skills(
                paths,
                target="gemini",
                mode="plugin",
                plugin_name="test-skills",
                apply=True,
            )
            self.assertTrue(p_actions)
            fixed_md = (
                paths.gemini_config_dir / "plugins" / "test-skills" / "skills" / "no-frontmatter" / "SKILL.md"
            ).read_text(encoding="utf-8")
            self.assertIn("name: no-frontmatter", fixed_md)
            self.assertIn("description:", fixed_md)


if __name__ == "__main__":
    unittest.main()
