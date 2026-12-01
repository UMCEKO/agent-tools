from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .paths import ANTIGRAVITY_RULE_MAX_BYTES, AgentPaths

SKIP_DIRS = {
    ".git",
    "node_modules",
    "target",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    "dist",
    "build",
    ".worktrees",
    ".claude",
}
RULE_FILENAMES = {"AGENTS.md", "GEMINI.md", "CLAUDE.md"}


@dataclass
class RuleSizeFinding:
    path: Path
    size_bytes: int
    overflow_bytes: int


@dataclass
class GlobalRuleSyncPlan:
    source: Path
    target: Path
    missing_headings: list[str]
    new_content: str


def split_top_level_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    cur_heading: str | None = None
    cur_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m:
            if cur_heading is not None or cur_lines:
                sections.append((cur_heading or "", "".join(cur_lines)))
            cur_heading = m.group(1).strip()
            cur_lines = [line]
        else:
            cur_lines.append(line)
    if cur_heading is not None or cur_lines:
        sections.append((cur_heading or "", "".join(cur_lines)))
    return sections


def plan_global_rule_sync(source: Path, target: Path) -> GlobalRuleSyncPlan:
    if not source.is_file():
        raise FileNotFoundError(f"Global rule source not found: {source}")
    src_text = source.read_text(encoding="utf-8")
    dst_text = target.read_text(encoding="utf-8") if target.is_file() else ""

    src_sections = split_top_level_sections(src_text)
    dst_headings = {h.lower() for h, _ in split_top_level_sections(dst_text) if h}

    missing_headings: list[str] = []
    to_append: list[str] = []
    for heading, body in src_sections:
        if not heading:
            continue
        if heading.lower() not in dst_headings:
            missing_headings.append(heading)
            to_append.append(body.rstrip() + "\n")

    if not to_append:
        new_content = dst_text
    elif not dst_text.strip():
        new_content = "\n".join(to_append)
    else:
        new_content = dst_text.rstrip() + "\n\n" + "\n".join(to_append)

    return GlobalRuleSyncPlan(
        source=source,
        target=target,
        missing_headings=missing_headings,
        new_content=new_content,
    )


def apply_global_rule_sync(plan: GlobalRuleSyncPlan) -> str:
    if not plan.missing_headings:
        return f"No missing sections to sync into {plan.target}"
    plan.target.parent.mkdir(parents=True, exist_ok=True)
    plan.target.write_text(plan.new_content, encoding="utf-8")
    return f"Synced {len(plan.missing_headings)} section(s) ({', '.join(plan.missing_headings)}) into {plan.target}"


def check_rule_sizes(
    roots: list[Path],
    max_bytes: int = ANTIGRAVITY_RULE_MAX_BYTES,
    max_depth: int = 4,
) -> list[RuleSizeFinding]:
    findings: list[RuleSizeFinding] = []
    seen: set[Path] = set()
    for root in roots:
        r = root.expanduser().resolve()
        if not r.exists():
            continue
        if r.is_file():
            _maybe_add_finding(r, max_bytes, seen, findings)
            continue
        _walk_rules(r, r, max_bytes, max_depth, seen, findings)
    return sorted(findings, key=lambda f: f.overflow_bytes, reverse=True)


def _walk_rules(
    base: Path,
    cur: Path,
    max_bytes: int,
    max_depth: int,
    seen: set[Path],
    out: list[RuleSizeFinding],
) -> None:
    try:
        rel_depth = len(cur.relative_to(base).parts)
    except ValueError:
        rel_depth = 0
    if rel_depth > max_depth:
        return
    try:
        entries = sorted(cur.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.is_symlink():
            continue
        if entry.is_dir():
            if entry.name in SKIP_DIRS:
                continue
            if entry.name in {".agents", ".agent"}:
                rules_dir = entry / "rules"
                if rules_dir.is_dir():
                    for rf in sorted(rules_dir.glob("*.md")):
                        _maybe_add_finding(rf, max_bytes, seen, out)
                continue
            _walk_rules(base, entry, max_bytes, max_depth, seen, out)
        elif entry.is_file() and entry.name in RULE_FILENAMES:
            _maybe_add_finding(entry, max_bytes, seen, out)


def _maybe_add_finding(
    path: Path,
    max_bytes: int,
    seen: set[Path],
    out: list[RuleSizeFinding],
) -> None:
    rp = path.resolve()
    if rp in seen:
        return
    seen.add(rp)
    size = rp.stat().st_size
    if size > max_bytes:
        out.append(RuleSizeFinding(path=path, size_bytes=size, overflow_bytes=size - max_bytes))


def default_rule_check_roots(paths: AgentPaths, extra: list[Path]) -> list[Path]:
    roots = [paths.claude_global_rules, paths.gemini_global_rules, paths.codex_global_rules]
    roots.extend(extra)
    return [r for r in roots if r.exists()]
