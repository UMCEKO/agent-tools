from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .mcp import discover_mcp_servers
from .memories import DEFAULT_RULE_RELPATH
from .paths import (
    ANTIGRAVITY_RULE_MAX_BYTES,
    AgentPaths,
    find_claude_memory_dir,
    find_claude_memory_dirs_prefix,
    list_claude_hooks,
    list_claude_memory_dirs,
)
from .rules import check_rule_sizes, default_rule_check_roots, plan_global_rule_sync
from .skills import discover_skills
from .t3_quota import read_live_usage_limits


def run_audit(paths: AgentPaths, project_paths: list[Path]) -> dict[str, Any]:
    mem_entries = list_claude_memory_dirs(paths)
    project_memory_status: list[dict[str, Any]] = []
    for proj in project_paths:
        rp = proj.expanduser().resolve()
        mdir = find_claude_memory_dir(paths, rp)
        prefix_matches = find_claude_memory_dirs_prefix(paths, rp)
        nested = [
            {"encoded": name, "path": str(p), "files": cnt, "indexBytes": ib}
            for name, p, cnt, ib in prefix_matches
            if mdir is None or p.resolve() != mdir.resolve()
        ]
        bridge_rule = rp / DEFAULT_RULE_RELPATH
        gemini_md = rp / "GEMINI.md"
        bridged = bridge_rule.is_file() or (
            gemini_md.is_file() and "claude-memory-bridge" in gemini_md.read_text(encoding="utf-8", errors="ignore")
        )
        idx = (mdir / "MEMORY.md") if mdir else None
        idx_bytes = idx.stat().st_size if (idx and idx.is_file()) else 0
        project_memory_status.append(
            {
                "project": str(rp),
                "memoryDir": str(mdir) if mdir else None,
                "files": len([f for f in mdir.iterdir() if f.is_file()]) if mdir else 0,
                "indexBytes": idx_bytes,
                "fitsAntigravityIncludeCap": idx_bytes < (ANTIGRAVITY_RULE_MAX_BYTES - 512),
                "bridged": bridged,
                "nestedMemoryDirs": nested,
            }
        )

    global_rule_sync: dict[str, Any] = {"claudeGlobalExists": paths.claude_global_rules.is_file()}
    if paths.claude_global_rules.is_file():
        g_plan = plan_global_rule_sync(paths.claude_global_rules, paths.gemini_global_rules)
        global_rule_sync["geminiTarget"] = str(paths.gemini_global_rules)
        global_rule_sync["missingInGemini"] = g_plan.missing_headings
        if paths.codex_global_rules.is_file():
            c_plan = plan_global_rule_sync(paths.claude_global_rules, paths.codex_global_rules)
            global_rule_sync["missingInCodex"] = c_plan.missing_headings

    oversized_rules = [
        {"path": str(f.path), "sizeBytes": f.size_bytes, "overflowBytes": f.overflow_bytes}
        for f in check_rule_sizes(default_rule_check_roots(paths, project_paths))
    ]

    claude_skills = discover_skills(paths.claude_skills_dir)
    ag_skill_targets = []
    for tdir in paths.antigravity_target_dirs("all"):
        skills_json = tdir / "skills.json"
        skills_dir = tdir / "skills"
        direct_count = len([p for p in skills_dir.iterdir() if p.is_dir()]) if skills_dir.is_dir() else 0
        ag_skill_targets.append(
            {
                "configDir": str(tdir),
                "skillsDirCount": direct_count,
                "hasSkillsJson": skills_json.is_file(),
                "mcpConfigBytes": (tdir / "mcp_config.json").stat().st_size if (tdir / "mcp_config.json").is_file() else 0,
            }
        )

    mcp_servers = [
        s.safe_summary()
        for s in discover_mcp_servers(paths, sources=["claude", "codex"], bridge_sse=False, plugin_mode=False)
    ]

    claude_hooks = list_claude_hooks(paths)

    return {
        "memories": {
            "totalClaudeProjectsWithMemory": len(mem_entries),
            "totalMemoryFiles": sum(c for _, _, c, _ in mem_entries),
            "checkedProjects": project_memory_status,
        },
        "rules": {
            "antigravityPerFileCapBytes": ANTIGRAVITY_RULE_MAX_BYTES,
            "globalSync": global_rule_sync,
            "oversized": oversized_rules,
        },
        "skills": {
            "claudeCount": len(claude_skills),
            "validForAntigravity": sum(1 for s in claude_skills if s.valid_for_antigravity),
            "invalid": [{"name": s.name, "issues": s.issues} for s in claude_skills if not s.valid_for_antigravity],
            "antigravityTargets": ag_skill_targets,
        },
        "hooks": {
            "claudeHookFiles": claude_hooks,
            "note": "Claude hooks do not auto-run under Antigravity; port needed guards to hooks.json or rules.",
        },
        "mcp": {
            "discoveredCount": len(mcp_servers),
            "servers": mcp_servers,
        },
        "liveLimits": read_live_usage_limits(paths),
    }


def format_audit_text(report: dict[str, Any]) -> str:
    lines: list[str] = []
    mem = report["memories"]
    lines.append(
        f"Memories: {mem['totalClaudeProjectsWithMemory']} Claude project(s), "
        f"{mem['totalMemoryFiles']} total file(s)"
    )
    for item in mem["checkedProjects"]:
        status = "bridged" if item["bridged"] else "NOT bridged"
        lines.append(
            f"  - {item['project']}: {item['files']} files, MEMORY.md={item['indexBytes']}B ({status})"
        )
        for nest in item.get("nestedMemoryDirs") or []:
            lines.append(f"    * nested sub-repo memory: {nest['encoded']} ({nest['files']} files)")

    rules = report["rules"]
    gs = rules["globalSync"]
    missing_g = gs.get("missingInGemini") or []
    lines.append(
        f"Global rules: missing in GEMINI.md={missing_g or 'none'}"
        + (f", missing in Codex AGENTS.md={gs['missingInCodex']}" if gs.get("missingInCodex") else "")
    )
    if rules["oversized"]:
        lines.append(f"Oversized rules (>{rules['antigravityPerFileCapBytes']}B Antigravity cap):")
        for o in rules["oversized"]:
            lines.append(f"  - {o['path']}: {o['sizeBytes']}B (+{o['overflowBytes']}B truncated)")
    else:
        lines.append(f"Oversized rules: none (all <= {rules['antigravityPerFileCapBytes']}B)")

    sk = report["skills"]
    lines.append(
        f"Skills: {sk['claudeCount']} in Claude ({sk['validForAntigravity']} valid for Antigravity, "
        f"{len(sk['invalid'])} need frontmatter)"
    )
    for inv in sk["invalid"]:
        lines.append(f"  - {inv['name']}: {', '.join(inv['issues'])}")
    for t in sk["antigravityTargets"]:
        lines.append(
            f"  - Target {t['configDir']}: skills/={t['skillsDirCount']}, "
            f"skills.json={t['hasSkillsJson']}, mcp_config.json={t['mcpConfigBytes']}B"
        )

    hooks = report.get("hooks", {}).get("claudeHookFiles") or []
    if hooks:
        lines.append(f"Claude hooks (not auto-ported to Antigravity): {', '.join(hooks)}")

    mcp = report["mcp"]
    lines.append(f"MCP servers discovered (Claude + Codex): {mcp['discoveredCount']}")
    for s in mcp["servers"]:
        extra = f" [SKIPPED: {s['skip_reason']}]" if s["skipped"] else ""
        lines.append(f"  - {s['name']} ({s['source']}, {s['transport']}){extra}")

    if report["liveLimits"]:
        lines.append("Live provider usageLimits (T3 caches):")
        for prov in report["liveLimits"]:
            if prov["unavailable"]:
                lines.append(f"  - {prov['instance']}: unavailable ({prov['unavailable']})")
                continue
            wparts = [
                f"{w['id']}={w['usedPercent']}%[{w['state']}]"
                for w in prov["windows"]
            ]
            lines.append(f"  - {prov['instance']}: {', '.join(wparts) or 'no windows'}")

    return "\n".join(lines)
