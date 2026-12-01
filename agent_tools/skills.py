from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil

from .paths import AgentPaths


@dataclass
class SkillInfo:
    name: str
    path: Path
    skill_md: Path | None
    frontmatter_name: str | None
    description: str | None
    issues: list[str]

    @property
    def valid_for_antigravity(self) -> bool:
        return not self.issues


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text
    lines = text.splitlines(keepends=True)
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text
    fm_lines = lines[1:end_idx]
    body = "".join(lines[end_idx + 1 :])
    meta: dict[str, str] = {}
    cur_key: str | None = None
    buf: list[str] = []
    for raw in fm_lines:
        stripped = raw.rstrip("\r\n")
        if cur_key is not None and (stripped.startswith("  ") or stripped.startswith("\t") or stripped == ""):
            buf.append(stripped.strip())
            continue
        if cur_key is not None:
            meta[cur_key] = " ".join(x for x in buf if x).strip()
            cur_key = None
            buf = []
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", stripped)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if v in {">", ">-", "|", "|-", ""}:
            cur_key = k
            buf = []
        else:
            meta[k] = v.strip("\"'")
    if cur_key is not None:
        meta[cur_key] = " ".join(x for x in buf if x).strip()
    return meta, body


def discover_skills(skills_dir: Path) -> list[SkillInfo]:
    if not skills_dir.is_dir():
        return []
    found: list[SkillInfo] = []
    for entry in sorted(skills_dir.iterdir()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        skill_md = entry / "SKILL.md"
        issues: list[str] = []
        fm_name: str | None = None
        desc: str | None = None
        if not skill_md.is_file():
            issues.append("missing SKILL.md")
        else:
            meta, _ = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="ignore"))
            fm_name = meta.get("name") or None
            desc = meta.get("description") or None
            if not fm_name:
                issues.append("missing frontmatter 'name'")
            elif fm_name != entry.name:
                issues.append(f"frontmatter name '{fm_name}' != folder '{entry.name}'")
            if not desc:
                issues.append("missing frontmatter 'description'")
        found.append(
            SkillInfo(
                name=entry.name,
                path=entry,
                skill_md=skill_md if skill_md.is_file() else None,
                frontmatter_name=fm_name,
                description=desc,
                issues=issues,
            )
        )
    return found


def synthesize_skill_md(skill: SkillInfo) -> str:
    raw = skill.skill_md.read_text(encoding="utf-8") if skill.skill_md else ""
    meta, body = parse_frontmatter(raw)
    desc = meta.get("description") or _first_paragraph(body) or f"Migrated skill: {skill.name}"
    safe_desc = desc.replace('"', "'")
    return f'---\nname: {skill.name}\ndescription: "{safe_desc}"\n---\n\n{body.lstrip()}'


def _first_paragraph(body: str) -> str:
    lines: list[str] = []
    for ln in body.splitlines():
        s = ln.strip()
        if not s:
            if lines:
                break
            continue
        if s.startswith("#"):
            continue
        lines.append(s)
    return " ".join(lines)[:240]


def bridge_skills_json(
    source_dir: Path,
    target_config_dir: Path,
    skills: list[SkillInfo],
    apply: bool,
    include_only: list[str] | None = None,
) -> list[str]:
    actions: list[str] = []
    manifest_path = target_config_dir / "skills.json"
    existing = {}
    if manifest_path.is_file() and manifest_path.stat().st_size > 0:
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = list(existing.get("entries") or [])
    src_str = str(source_dir.resolve())
    invalid_names = sorted(s.name for s in skills if not s.valid_for_antigravity)
    new_entry: dict[str, object] = {"path": src_str}
    if include_only:
        new_entry["include_only"] = sorted(include_only)
    elif invalid_names:
        new_entry["exclude"] = invalid_names

    replaced = False
    for idx, item in enumerate(entries):
        if isinstance(item, dict) and Path(str(item.get("path", ""))).expanduser().resolve() == source_dir.resolve():
            entries[idx] = new_entry
            replaced = True
            break
    if not replaced:
        entries.append(new_entry)

    existing["entries"] = entries
    verb = "Update" if replaced else "Add"
    detail = f"include_only={sorted(include_only)}" if include_only else f"exclude={invalid_names}"
    actions.append(f"{verb} entry in {manifest_path} -> {src_str} ({detail})")
    if apply:
        target_config_dir.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return actions


def bridge_skills_symlinks(
    target_config_dir: Path,
    skills: list[SkillInfo],
    apply: bool,
) -> list[str]:
    actions: list[str] = []
    dst_root = target_config_dir / "skills"
    for sk in skills:
        if not sk.valid_for_antigravity:
            actions.append(f"Skip invalid skill {sk.name}: {', '.join(sk.issues)}")
            continue
        link_path = dst_root / sk.name
        if link_path.exists() or link_path.is_symlink():
            actions.append(f"Keep existing {link_path}")
            continue
        actions.append(f"Symlink {link_path} -> {sk.path}")
        if apply:
            dst_root.mkdir(parents=True, exist_ok=True)
            link_path.symlink_to(sk.path)
    return actions


def bridge_skills_plugin(
    target_config_dir: Path,
    plugin_name: str,
    skills: list[SkillInfo],
    apply: bool,
) -> list[str]:
    actions: list[str] = []
    plugin_dir = target_config_dir / "plugins" / plugin_name
    plugin_json = {
        "name": plugin_name,
        "displayName": "Migrated Claude Skills",
        "version": "1.0.0",
        "description": "Skills bridged from Claude Code with Antigravity-compatible frontmatter.",
    }
    actions.append(f"Write plugin manifest {plugin_dir / 'plugin.json'}")
    if apply:
        (plugin_dir / "skills").mkdir(parents=True, exist_ok=True)
        (plugin_dir / "plugin.json").write_text(json.dumps(plugin_json, indent=2) + "\n", encoding="utf-8")

    for sk in skills:
        if sk.skill_md is None:
            actions.append(f"Skip {sk.name}: missing SKILL.md")
            continue
        dst = plugin_dir / "skills" / sk.name
        note = "with synthesized frontmatter" if not sk.valid_for_antigravity else "as-is"
        actions.append(f"Copy skill {sk.name} -> {dst} ({note})")
        if apply:
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(sk.path, dst, symlinks=True)
            if not sk.valid_for_antigravity:
                (dst / "SKILL.md").write_text(synthesize_skill_md(sk), encoding="utf-8")
    return actions


def run_migrate_skills(
    paths: AgentPaths,
    target: str = "auto",
    mode: str = "skills-json",
    plugin_name: str = "migrated-claude-skills",
    project_path: Path | None = None,
    include_only: list[str] | None = None,
    apply: bool = False,
) -> tuple[list[SkillInfo], list[str]]:
    skills = discover_skills(paths.claude_skills_dir)
    selected = [s for s in skills if not include_only or s.name in include_only]
    if project_path is not None:
        target_dirs = [project_path.expanduser().resolve() / ".agents"]
    else:
        target_dirs = paths.antigravity_target_dirs(target)
    actions: list[str] = []
    for tdir in target_dirs:
        if mode == "skills-json":
            actions.extend(
                bridge_skills_json(
                    paths.claude_skills_dir,
                    tdir,
                    skills,
                    apply=apply,
                    include_only=include_only,
                )
            )
        elif mode == "symlink":
            actions.extend(bridge_skills_symlinks(tdir, selected, apply=apply))
        elif mode == "plugin":
            actions.extend(bridge_skills_plugin(tdir, plugin_name, selected, apply=apply))
        else:
            raise ValueError(f"Unsupported skills mode: {mode}")
    return skills, actions
