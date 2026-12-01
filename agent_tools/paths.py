from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


ANTIGRAVITY_RULE_MAX_BYTES = 24_000


@dataclass(frozen=True)
class AgentPaths:
    home: Path
    claude_dir: Path
    claude_json: Path
    codex_dir: Path
    gemini_dir: Path
    t3_dir: Path

    @classmethod
    def discover(
        cls,
        home: Path | None = None,
        claude_dir: Path | None = None,
        claude_json: Path | None = None,
        codex_dir: Path | None = None,
        gemini_dir: Path | None = None,
        t3_dir: Path | None = None,
    ) -> "AgentPaths":
        h = (home or Path.home()).expanduser().resolve()
        return cls(
            home=h,
            claude_dir=(claude_dir or h / ".claude").expanduser(),
            claude_json=(claude_json or h / ".claude.json").expanduser(),
            codex_dir=(codex_dir or h / ".codex").expanduser(),
            gemini_dir=(gemini_dir or h / ".gemini").expanduser(),
            t3_dir=(t3_dir or h / ".t3").expanduser(),
        )

    @property
    def claude_projects_dir(self) -> Path:
        return self.claude_dir / "projects"

    @property
    def claude_skills_dir(self) -> Path:
        return self.claude_dir / "skills"

    @property
    def claude_global_rules(self) -> Path:
        return self.claude_dir / "CLAUDE.md"

    @property
    def gemini_global_rules(self) -> Path:
        return self.gemini_dir / "GEMINI.md"

    @property
    def gemini_config_dir(self) -> Path:
        return self.gemini_dir / "config"

    @property
    def codex_global_rules(self) -> Path:
        return self.codex_dir / "AGENTS.md"

    @property
    def codex_config_toml(self) -> Path:
        return self.codex_dir / "config.toml"

    @property
    def codex_logs_db(self) -> Path:
        return self.codex_dir / "logs_2.sqlite"

    @property
    def t3_caches_dir(self) -> Path:
        return self.t3_dir / "caches"

    @property
    def t3_state_db(self) -> Path:
        return self.t3_dir / "userdata" / "statev2.sqlite"

    def t3_antigravity_config_dirs(self) -> list[Path]:
        base = self.t3_dir / "userdata" / "providers" / "antigravity"
        if not base.is_dir():
            return []
        found: list[Path] = []
        for entry in sorted(base.iterdir()):
            cfg = entry / "config"
            if entry.is_dir() and cfg.is_dir():
                found.append(cfg)
        return found

    def antigravity_target_dirs(self, target: str) -> list[Path]:
        if target == "gemini":
            return [self.gemini_config_dir]
        if target == "t3":
            return self.t3_antigravity_config_dirs()
        if target == "all":
            dirs = [self.gemini_config_dir, *self.t3_antigravity_config_dirs()]
            return _dedupe_paths(dirs)
        if target == "auto":
            t3_dirs = self.t3_antigravity_config_dirs()
            return _dedupe_paths([self.gemini_config_dir, *t3_dirs]) if t3_dirs else [self.gemini_config_dir]
        return [Path(target).expanduser()]


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for p in paths:
        rp = p.resolve() if p.exists() else p
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def encode_claude_project_path(project_path: Path) -> str:
    raw = str(project_path.expanduser().resolve())
    return re.sub(r"[^A-Za-z0-9-]", "-", raw)


def find_claude_memory_dir(paths: AgentPaths, project_path: Path) -> Path | None:
    if not paths.claude_projects_dir.is_dir():
        return None
    resolved = project_path.expanduser().resolve()
    candidates = [
        encode_claude_project_path(resolved),
        str(resolved).replace("/", "-"),
    ]
    for name in candidates:
        mem = paths.claude_projects_dir / name / "memory"
        if mem.is_dir():
            return mem
    return None


def find_claude_memory_dirs_prefix(paths: AgentPaths, project_path: Path) -> list[tuple[str, Path, int, int]]:
    if not paths.claude_projects_dir.is_dir():
        return []
    resolved = project_path.expanduser().resolve()
    prefixes = {encode_claude_project_path(resolved), str(resolved).replace("/", "-")}
    matches: list[tuple[str, Path, int, int]] = []
    for entry in sorted(paths.claude_projects_dir.iterdir()):
        if not any(entry.name == p or entry.name.startswith(p + "-") for p in prefixes):
            continue
        mem = entry / "memory"
        if not mem.is_dir():
            continue
        files = [f for f in mem.iterdir() if f.is_file()]
        if not files:
            continue
        idx = mem / "MEMORY.md"
        idx_bytes = idx.stat().st_size if idx.is_file() else 0
        matches.append((entry.name, mem, len(files), idx_bytes))
    return matches


def list_claude_hooks(paths: AgentPaths) -> list[str]:
    hooks_dir = paths.claude_dir / "hooks"
    if not hooks_dir.is_dir():
        return []
    return sorted(p.name for p in hooks_dir.iterdir() if p.is_file() and not p.name.startswith("."))


def list_claude_memory_dirs(paths: AgentPaths) -> list[tuple[str, Path, int, int]]:
    if not paths.claude_projects_dir.is_dir():
        return []
    results: list[tuple[str, Path, int, int]] = []
    for entry in sorted(paths.claude_projects_dir.iterdir()):
        mem = entry / "memory"
        if not mem.is_dir():
            continue
        files = [f for f in mem.iterdir() if f.is_file()]
        if not files:
            continue
        idx = mem / "MEMORY.md"
        idx_bytes = idx.stat().st_size if idx.is_file() else 0
        results.append((entry.name, mem, len(files), idx_bytes))
    return results


def find_git_dir(start: Path) -> Path | None:
    cur = start.expanduser().resolve()
    for p in (cur, *cur.parents):
        dot_git = p / ".git"
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            # Worktree .git files point to the real gitdir via "gitdir: <path>".
            line = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
            if line.startswith("gitdir:"):
                raw = line.split(":", 1)[1].strip()
                resolved = Path(raw) if Path(raw).is_absolute() else (p / raw).resolve()
                return resolved
    return None
