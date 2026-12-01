from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil

from .paths import (
    ANTIGRAVITY_RULE_MAX_BYTES,
    AgentPaths,
    find_claude_memory_dir,
    find_claude_memory_dirs_prefix,
    find_git_dir,
)

BRIDGE_BEGIN = "<!-- agent-tools:claude-memory-bridge:begin -->"
BRIDGE_END = "<!-- agent-tools:claude-memory-bridge:end -->"
DEFAULT_RULE_RELPATH = Path(".agents") / "rules" / "claude-memory-bridge.md"
DEFAULT_COPY_RELPATH = Path(".agents") / "memory"


@dataclass
class MemoryBridgePlan:
    project_path: Path
    memory_dir: Path
    memory_index: Path
    memory_file_count: int
    index_bytes: int
    target_file: Path
    mode: str
    content: str
    git_exclude_file: Path | None
    git_exclude_entries: list[str]
    warnings: list[str]
    nested_memory_dirs: list[tuple[str, Path, int]] = field(default_factory=list)
    copy_dest_dir: Path | None = None


def render_memory_bridge(
    memory_dir: Path,
    memory_index: Path,
    mode: str,
    nested_dirs: list[tuple[str, Path, int]] | None = None,
) -> tuple[str, str, list[str]]:
    warnings: list[str] = []
    effective_mode = mode
    idx_bytes = memory_index.stat().st_size if memory_index.is_file() else 0

    nested_block = ""
    if nested_dirs:
        nested_lines = "\n".join(f"  - `{p}` ({cnt} file(s))" for _, p, cnt in nested_dirs)
        nested_block = f"- Nested sub-repo memory directories also present:\n{nested_lines}\n"

    header = (
        f"{BRIDGE_BEGIN}\n"
        "# Shared Project Memory (Claude Code)\n\n"
        f"This project's persistent memory lives in `{memory_dir}`.\n\n"
        f"- Index file: `{memory_index}`\n"
        f"{nested_block}"
        "- Read `MEMORY.md` and relevant topic files before making architectural, "
        "operational, or process decisions.\n"
        "- Write new project memories and updates back into this same directory "
        "(and update `MEMORY.md`) so agents stay in sync.\n"
        "- Never duplicate memory files into an untracked second directory.\n"
    )

    if effective_mode == "include":
        if not memory_index.is_file():
            warnings.append(f"MEMORY.md not found at {memory_index}; falling back to pointer mode.")
            effective_mode = "pointer"
        else:
            include_line = f"\n@[claude-memory-index]({memory_index})\n"
            projected_bytes = len((header + include_line + BRIDGE_END + "\n").encode("utf-8")) + idx_bytes
            if projected_bytes > ANTIGRAVITY_RULE_MAX_BYTES:
                warnings.append(
                    f"MEMORY.md ({idx_bytes} bytes) plus wrapper exceeds Antigravity's "
                    f"{ANTIGRAVITY_RULE_MAX_BYTES}-byte per-file rule cap; falling back to pointer mode."
                )
                effective_mode = "pointer"
            else:
                body = f"{header}{include_line}{BRIDGE_END}\n"
                return body, effective_mode, warnings

    body = f"{header}{BRIDGE_END}\n"
    return body, effective_mode, warnings


def plan_memory_bridge(
    paths: AgentPaths,
    project_path: Path,
    target_kind: str = "agents-rule",
    mode: str = "pointer",
    git_exclude: bool = True,
) -> MemoryBridgePlan:
    resolved_project = project_path.expanduser().resolve()
    prefix_matches = find_claude_memory_dirs_prefix(paths, resolved_project)
    mem_dir = find_claude_memory_dir(paths, resolved_project)
    if mem_dir is None and prefix_matches:
        mem_dir = prefix_matches[0][1]
    if mem_dir is None:
        raise FileNotFoundError(
            f"No Claude memory directory found for {resolved_project} under {paths.claude_projects_dir}"
        )

    nested = [
        (name, path, count)
        for name, path, count, _ in prefix_matches
        if path.resolve() != mem_dir.resolve()
    ]
    mem_index = mem_dir / "MEMORY.md"
    files = [f for f in mem_dir.iterdir() if f.is_file()]
    idx_bytes = mem_index.stat().st_size if mem_index.is_file() else 0

    if target_kind == "gemini-md":
        target_file = resolved_project / "GEMINI.md"
        rel_entries = ["GEMINI.md"]
    elif target_kind == "agents-rule":
        target_file = resolved_project / DEFAULT_RULE_RELPATH
        rel_entries = [DEFAULT_RULE_RELPATH.as_posix()]
    else:
        raise ValueError(f"Unsupported target kind: {target_kind}")

    copy_dest_dir: Path | None = None
    active_mem_dir = mem_dir
    active_mem_index = mem_index
    render_mode = mode
    if mode == "copy":
        copy_dest_dir = resolved_project / DEFAULT_COPY_RELPATH
        active_mem_dir = copy_dest_dir
        active_mem_index = copy_dest_dir / "MEMORY.md"
        render_mode = "pointer"
        rel_entries.append(DEFAULT_COPY_RELPATH.as_posix() + "/")

    bridge_block, effective_mode, warnings = render_memory_bridge(
        active_mem_dir, active_mem_index, render_mode, nested_dirs=nested
    )
    if mode == "copy":
        effective_mode = "copy"
    if nested:
        warnings.append(
            f"Found {len(nested)} nested sub-repo memory dir(s): "
            + ", ".join(f"{name} ({cnt} files)" for name, _, cnt in nested)
        )

    if target_kind == "gemini-md" and target_file.is_file():
        existing = target_file.read_text(encoding="utf-8")
        content = _upsert_marked_block(existing, bridge_block)
        if len(content.encode("utf-8")) > ANTIGRAVITY_RULE_MAX_BYTES:
            warnings.append(
                f"{target_file} would exceed {ANTIGRAVITY_RULE_MAX_BYTES} bytes after update."
            )
    else:
        content = bridge_block

    git_exclude_file: Path | None = None
    git_exclude_entries: list[str] = []
    if git_exclude:
        git_dir = find_git_dir(resolved_project)
        if git_dir is not None:
            repo_root = git_dir.parent if git_dir.name == ".git" else resolved_project
            git_exclude_file = git_dir / "info" / "exclude"
            for entry in rel_entries:
                abs_candidate = (resolved_project / entry.rstrip("/")).resolve()
                try:
                    rel = abs_candidate.relative_to(repo_root.resolve()).as_posix()
                    git_exclude_entries.append(rel + ("/" if entry.endswith("/") else ""))
                except ValueError:
                    git_exclude_entries.append(entry)

    return MemoryBridgePlan(
        project_path=resolved_project,
        memory_dir=mem_dir,
        memory_index=mem_index,
        memory_file_count=len(files),
        index_bytes=idx_bytes,
        target_file=target_file,
        mode=effective_mode,
        content=content,
        git_exclude_file=git_exclude_file,
        git_exclude_entries=git_exclude_entries,
        warnings=warnings,
        nested_memory_dirs=nested,
        copy_dest_dir=copy_dest_dir,
    )


def apply_memory_bridge(plan: MemoryBridgePlan) -> list[str]:
    actions: list[str] = []
    if plan.copy_dest_dir is not None:
        plan.copy_dest_dir.mkdir(parents=True, exist_ok=True)
        copied = 0
        for src in sorted(plan.memory_dir.iterdir()):
            if src.is_file():
                shutil.copy2(src, plan.copy_dest_dir / src.name)
                copied += 1
        for name, ndir, _ in plan.nested_memory_dirs:
            sub = plan.copy_dest_dir / "nested" / name
            sub.mkdir(parents=True, exist_ok=True)
            for src in sorted(ndir.iterdir()):
                if src.is_file():
                    shutil.copy2(src, sub / src.name)
                    copied += 1
        actions.append(f"Copied {copied} memory file(s) -> {plan.copy_dest_dir}")

    plan.target_file.parent.mkdir(parents=True, exist_ok=True)
    plan.target_file.write_text(plan.content, encoding="utf-8")
    actions.append(f"Wrote {plan.target_file} ({len(plan.content.encode('utf-8'))} bytes, mode={plan.mode})")

    if plan.git_exclude_file is not None and plan.git_exclude_entries:
        plan.git_exclude_file.parent.mkdir(parents=True, exist_ok=True)
        existing = (
            plan.git_exclude_file.read_text(encoding="utf-8")
            if plan.git_exclude_file.is_file()
            else ""
        )
        lines = [ln.strip() for ln in existing.splitlines()]
        to_add = [e for e in plan.git_exclude_entries if e not in lines]
        if to_add:
            sep = "" if (not existing or existing.endswith("\n")) else "\n"
            plan.git_exclude_file.write_text(
                f"{existing}{sep}" + "\n".join(to_add) + "\n", encoding="utf-8"
            )
            actions.append(f"Added {to_add} to {plan.git_exclude_file}")
    return actions


def _upsert_marked_block(existing: str, block: str) -> str:
    b_idx = existing.find(BRIDGE_BEGIN)
    e_idx = existing.find(BRIDGE_END)
    if b_idx != -1 and e_idx != -1 and e_idx > b_idx:
        after = existing[e_idx + len(BRIDGE_END) :]
        if after.startswith("\n"):
            after = after[1:]
        return existing[:b_idx] + block + after
    sep = "\n\n" if existing and not existing.endswith("\n\n") else ""
    if existing.endswith("\n") and sep == "\n\n":
        sep = "\n"
    return f"{existing}{sep}{block}"
