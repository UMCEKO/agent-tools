from pathlib import Path
import tempfile
import unittest

from agent_tools.memories import (
    BRIDGE_BEGIN,
    BRIDGE_END,
    apply_memory_bridge,
    plan_memory_bridge,
)
from agent_tools.paths import AgentPaths, encode_claude_project_path


class TestMemories(unittest.TestCase):
    def _setup_workspace(self, tmp: Path) -> tuple[AgentPaths, Path, Path]:
        home = tmp / "home"
        proj = tmp / "workspace" / "demo-app"
        proj.mkdir(parents=True)
        (proj / ".git" / "info").mkdir(parents=True)
        paths = AgentPaths.discover(home=home)
        enc = encode_claude_project_path(proj)
        mem = paths.claude_projects_dir / enc / "memory"
        mem.mkdir(parents=True)
        (mem / "MEMORY.md").write_text("# Memory\n- item 1\n", encoding="utf-8")
        (mem / "topic.md").write_text("details\n", encoding="utf-8")
        return paths, proj, mem

    def test_pointer_bridge_and_git_exclude(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, proj, mem = self._setup_workspace(Path(td))
            plan = plan_memory_bridge(paths, proj, target_kind="agents-rule", mode="pointer")
            self.assertEqual(plan.mode, "pointer")
            self.assertEqual(plan.memory_file_count, 2)
            self.assertEqual(plan.git_exclude_entries, [".agents/rules/claude-memory-bridge.md"])

            actions = apply_memory_bridge(plan)
            self.assertTrue(actions)
            self.assertTrue(plan.target_file.is_file())
            text = plan.target_file.read_text(encoding="utf-8")
            self.assertIn(str(mem), text)
            excl = (proj / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            self.assertIn(".agents/rules/claude-memory-bridge.md", excl)

            # Applying twice must not duplicate the git exclude entry.
            apply_memory_bridge(plan)
            excl2 = (proj / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            self.assertEqual(excl2.count(".agents/rules/claude-memory-bridge.md"), 1)

    def test_include_mode_falls_back_when_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, proj, mem = self._setup_workspace(Path(td))
            (mem / "MEMORY.md").write_text("x" * 25_000, encoding="utf-8")
            plan = plan_memory_bridge(paths, proj, mode="include")
            self.assertEqual(plan.mode, "pointer")
            self.assertTrue(any("24000-byte" in w for w in plan.warnings))

    def test_nested_subrepo_memory_and_copy_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, proj, _ = self._setup_workspace(Path(td))
            sub_enc = encode_claude_project_path(proj / "sub-api")
            sub_mem = paths.claude_projects_dir / sub_enc / "memory"
            sub_mem.mkdir(parents=True)
            (sub_mem / "sub-note.md").write_text("sub note\n", encoding="utf-8")

            plan = plan_memory_bridge(paths, proj, mode="copy")
            self.assertEqual(len(plan.nested_memory_dirs), 1)
            apply_memory_bridge(plan)
            self.assertTrue((proj / ".agents" / "memory" / "MEMORY.md").is_file())
            self.assertTrue((proj / ".agents" / "memory" / "nested" / sub_enc / "sub-note.md").is_file())

    def test_gemini_md_upsert_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, proj, _ = self._setup_workspace(Path(td))
            gem = proj / "GEMINI.md"
            gem.write_text("# Project\n\nExisting notes.\n", encoding="utf-8")
            p1 = plan_memory_bridge(paths, proj, target_kind="gemini-md", mode="pointer")
            apply_memory_bridge(p1)
            p2 = plan_memory_bridge(paths, proj, target_kind="gemini-md", mode="pointer")
            apply_memory_bridge(p2)
            final = gem.read_text(encoding="utf-8")
            self.assertEqual(final.count(BRIDGE_BEGIN), 1)
            self.assertEqual(final.count(BRIDGE_END), 1)
            self.assertIn("Existing notes.", final)


if __name__ == "__main__":
    unittest.main()
