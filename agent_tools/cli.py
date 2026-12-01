from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from . import __version__
from .audit import format_audit_text, run_audit
from .mcp import migrate_mcp_servers
from .memories import apply_memory_bridge, plan_memory_bridge
from .paths import AgentPaths
from .rules import (
    ANTIGRAVITY_RULE_MAX_BYTES,
    apply_global_rule_sync,
    check_rule_sizes,
    default_rule_check_roots,
    plan_global_rule_sync,
)
from .skills import run_migrate_skills
from .t3_handoff import (
    find_orphaned_claude_processes,
    list_orchestrator_threads,
    render_handoff_prompt,
    thread_to_dict,
)
from .t3_quota import collect_quota_report


def _build_paths(args: argparse.Namespace) -> AgentPaths:
    return AgentPaths.discover(
        home=Path(args.home) if args.home else None,
        claude_dir=Path(args.claude_dir) if args.claude_dir else None,
        claude_json=Path(args.claude_json) if args.claude_json else None,
        codex_dir=Path(args.codex_dir) if args.codex_dir else None,
        gemini_dir=Path(args.gemini_dir) if args.gemini_dir else None,
        t3_dir=Path(args.t3_dir) if args.t3_dir else None,
    )


def _cmd_audit(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    projects = [Path(p) for p in args.project]
    report = run_audit(paths, projects)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_audit_text(report))
    return 0


def _cmd_migrate_memories(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    if not args.project:
        print("Pass at least one --project PATH.", file=sys.stderr)
        return 2
    exit_code = 0
    for proj in args.project:
        try:
            plan = plan_memory_bridge(
                paths,
                Path(proj),
                target_kind=args.target,
                mode=args.mode,
                git_exclude=not args.no_git_exclude,
            )
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            exit_code = 1
            continue
        print(f"Project: {plan.project_path}")
        print(f"  Claude memory: {plan.memory_dir} ({plan.memory_file_count} files, MEMORY.md={plan.index_bytes}B)")
        print(f"  Target: {plan.target_file} (mode={plan.mode})")
        if plan.copy_dest_dir:
            print(f"  Copy destination: {plan.copy_dest_dir}")
        if plan.git_exclude_file and plan.git_exclude_entries:
            print(f"  Git exclude: {plan.git_exclude_entries} -> {plan.git_exclude_file}")
        for w in plan.warnings:
            print(f"  WARN: {w}")
        if args.apply:
            for act in apply_memory_bridge(plan):
                print(f"  APPLIED: {act}")
        else:
            print("  DRY-RUN: re-run with --apply to write files.")
    return exit_code


def _cmd_migrate_rules(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    if args.sync_global:
        targets = [paths.gemini_global_rules]
        if args.include_codex:
            targets.append(paths.codex_global_rules)
        for tgt in targets:
            plan = plan_global_rule_sync(paths.claude_global_rules, tgt)
            if not plan.missing_headings:
                print(f"OK: {tgt} already has all sections from {plan.source}")
            elif args.apply:
                print(apply_global_rule_sync(plan))
            else:
                print(f"DRY-RUN: would append sections {plan.missing_headings} from {plan.source} -> {tgt}")
    if args.check_size:
        roots = default_rule_check_roots(paths, [Path(p) for p in args.check_size])
        findings = check_rule_sizes(roots, max_bytes=args.max_bytes)
        if not findings:
            print(f"OK: all discovered rule files are <= {args.max_bytes} bytes.")
        else:
            for f in findings:
                print(f"OVERSIZED: {f.path} = {f.size_bytes}B (+{f.overflow_bytes}B over {args.max_bytes}B)")
            return 1
    if not args.sync_global and not args.check_size:
        print("Specify --sync-global and/or --check-size PATH.", file=sys.stderr)
        return 2
    return 0


def _cmd_migrate_skills(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    skills, actions = run_migrate_skills(
        paths,
        target=args.target,
        mode=args.mode,
        plugin_name=args.plugin_name,
        project_path=Path(args.project) if args.project else None,
        include_only=args.include_only or None,
        apply=args.apply,
    )
    print(f"Discovered {len(skills)} Claude skill(s) in {paths.claude_skills_dir}")
    for sk in skills:
        if not sk.valid_for_antigravity:
            print(f"  ISSUE {sk.name}: {', '.join(sk.issues)}")
    prefix = "APPLIED" if args.apply else "DRY-RUN"
    for act in actions:
        print(f"  {prefix}: {act}")
    return 0


def _cmd_check_orphans(args: argparse.Namespace) -> int:
    orphans = find_orphaned_claude_processes(pattern=args.pattern)
    if args.json:
        print(
            json.dumps(
                [
                    {"pid": o.pid, "ppid": o.ppid, "cmdline": o.cmdline, "attachCmd": o.attach_cmd}
                    for o in orphans
                ],
                indent=2,
            )
        )
        return 0
    if not orphans:
        print(f"No live processes matching '{args.pattern}'.")
        return 0
    print(f"Found {len(orphans)} live process(es) matching '{args.pattern}':")
    for o in orphans:
        print(f"  PID {o.pid} (ppid={o.ppid}): {o.cmdline}")
        print(f"    Attach without polling: {o.attach_cmd}")
    return 0


def _cmd_migrate_mcp(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    include_names = set(args.include) if args.include else None
    exclude_names = set(args.exclude) if args.exclude else None
    selected, actions = migrate_mcp_servers(
        paths,
        sources=sources,
        target=args.target,
        mode=args.mode,
        plugin_name=args.plugin_name,
        include_names=include_names,
        exclude_names=exclude_names,
        include_project=Path(args.include_project) if args.include_project else None,
        bridge_sse=args.bridge_sse,
        overwrite=args.overwrite,
        apply=args.apply,
    )
    print(f"Matched {len(selected)} MCP server(s) (secret values are never printed):")
    for srv in selected:
        print("  " + json.dumps(srv.safe_summary()))
    prefix = "APPLIED" if args.apply else "DRY-RUN"
    for act in actions:
        print(f"  {prefix}: {act}")
    return 0


def _cmd_t3_quota(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    report = collect_quota_report(paths, days=args.days)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print("=== Live Provider usageLimits ===")
    for prov in report["liveLimits"]:
        if prov["unavailable"]:
            print(f"  {prov['instance']}: unavailable ({prov['unavailable']}) [ctxWindow={prov['reportsContextWindow']}]")
        else:
            ws = ", ".join(f"{w['id']}={w['usedPercent']}%({w['state']}, resets={w['resetsAt']})" for w in prov["windows"])
            print(f"  {prov['instance']}: {ws} [ctxWindow={prov['reportsContextWindow']}]")
    runs = report["t3Runs"]
    if runs.get("available"):
        print(f"\n=== T3 Runs Since {runs['sinceUtc']} ===")
        for r in runs["runs"]:
            print(
                f"  {r['provider']}/{r['model']} [{r['role']}]: total={r['total']} "
                f"ok={r.get('completed', 0)} fail={r.get('failed', 0)} "
                f"intr={r.get('interrupted', 0)} canc={r.get('cancelled', 0)}"
            )
        if runs["failureClasses"]:
            print("\n=== Failure Breakdown ===")
            for fc in runs["failureClasses"]:
                print(f"  {fc['provider']}/{fc['model']} [{fc['role']}] {fc['class']}: {fc['count']}")
        print("\n=== Telemetry Coverage ===")
        for c in runs["telemetryCoverage"]:
            print(
                f"  {c['provider']}: turns={c['turns']} "
                f"turnTokenUsage_complete={c['turnTokenUsageComplete']} "
                f"live_context_present={c['liveContextTokensPresent']}"
            )
    cr = report["codexSilentRetries"]
    if cr.get("available"):
        print(f"\n=== Codex Silent Retries (logs_2.sqlite: {cr['count']} total) ===")
        for item in cr["recent"]:
            print(f"  {item['utc']}Z {item['detail']}")
    return 0


def _cmd_t3_handoff(args: argparse.Namespace) -> int:
    paths = _build_paths(args)
    threads = list_orchestrator_threads(
        paths,
        unsettled_only=not args.include_settled,
        project_filter=args.project,
    )
    if args.json:
        print(json.dumps([thread_to_dict(t) for t in threads], indent=2))
        return 0
    print(f"Found {len(threads)} top-level thread(s):")
    for t in threads:
        mem_tag = "memory=yes" if t.claude_memory_dir else "memory=none"
        print(
            f"  [{t.status:9s}] {t.project_title} | {t.provider}/{t.model} | "
            f"openPRs={t.open_prs} | {mem_tag} | {t.title} ({t.thread_id})"
        )
    if args.emit_prompt:
        print("\n=== Handoff Prompt Template ===")
        print(render_handoff_prompt(args.target_model))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-tools",
        description="Migration, audit, quota, and handoff utilities for Claude Code, Antigravity, Codex, and T3 Code.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--home", help="Override home directory")
    parser.add_argument("--claude-dir", help="Override ~/.claude directory")
    parser.add_argument("--claude-json", help="Override ~/.claude.json path")
    parser.add_argument("--codex-dir", help="Override ~/.codex directory")
    parser.add_argument("--gemini-dir", help="Override ~/.gemini directory")
    parser.add_argument("--t3-dir", help="Override ~/.t3 directory")

    sub = parser.add_subparsers(dest="command", required=True)

    p_audit = sub.add_parser("audit", help="Read-only inventory of memories, rules, skills, MCPs, and live quotas")
    p_audit.add_argument("--project", action="append", default=[], help="Project path to check for memories and oversized rules")
    p_audit.add_argument("--json", action="store_true", help="Emit JSON output")
    p_audit.set_defaults(func=_cmd_audit)

    p_mem = sub.add_parser("migrate-memories", help="Bridge Claude Code project memory into Antigravity rules without duplicating files")
    p_mem.add_argument("--project", action="append", default=[], help="Project path to bridge (repeatable)")
    p_mem.add_argument("--target", choices=["agents-rule", "gemini-md"], default="agents-rule")
    p_mem.add_argument("--mode", choices=["pointer", "include", "copy"], default="pointer")
    p_mem.add_argument("--no-git-exclude", action="store_true", help="Do not add generated bridge file to .git/info/exclude")
    p_mem.add_argument("--apply", action="store_true", help="Write changes (default is dry-run)")
    p_mem.set_defaults(func=_cmd_migrate_memories)

    p_rules = sub.add_parser("migrate-rules", help="Sync global rules and check Antigravity 24 KB per-file rule caps")
    p_rules.add_argument("--sync-global", action="store_true", help="Sync missing top-level sections from CLAUDE.md to GEMINI.md")
    p_rules.add_argument("--include-codex", action="store_true", help="Also sync missing global sections into ~/.codex/AGENTS.md")
    p_rules.add_argument("--check-size", action="append", default=[], help="Workspace or file path to scan for >24 KB rules")
    p_rules.add_argument("--max-bytes", type=int, default=ANTIGRAVITY_RULE_MAX_BYTES)
    p_rules.add_argument("--apply", action="store_true", help="Write changes (default is dry-run)")
    p_rules.set_defaults(func=_cmd_migrate_rules)

    p_skills = sub.add_parser("migrate-skills", help="Bridge Claude Code skills into Antigravity")
    p_skills.add_argument("--target", default="auto", help="Target config root: auto, gemini, t3, all, or explicit path")
    p_skills.add_argument("--project", help="Write project-scoped <workspace>/.agents/skills.json instead of global config")
    p_skills.add_argument("--include-only", action="append", default=[], help="Restrict bridged skills to named skill(s) (repeatable)")
    p_skills.add_argument("--mode", choices=["skills-json", "symlink", "plugin"], default="skills-json")
    p_skills.add_argument("--plugin-name", default="migrated-claude-skills")
    p_skills.add_argument("--apply", action="store_true", help="Write changes (default is dry-run)")
    p_skills.set_defaults(func=_cmd_migrate_skills)

    p_orph = sub.add_parser("check-orphans", help="Detect live Claude shell-snapshot background processes after a provider switch")
    p_orph.add_argument("--pattern", default=".claude/shell-snapshots", help="Command-line substring to match in /proc")
    p_orph.add_argument("--json", action="store_true", help="Emit JSON output")
    p_orph.set_defaults(func=_cmd_check_orphans)

    p_mcp = sub.add_parser("migrate-mcp", help="Convert Claude Code and Codex MCP configs to Antigravity schema")
    p_mcp.add_argument("--sources", default="claude,codex", help="Comma-separated sources: claude,codex")
    p_mcp.add_argument("--target", default="auto", help="Target config root: auto, gemini, t3, all, or explicit path")
    p_mcp.add_argument("--mode", choices=["config", "plugin"], default="config")
    p_mcp.add_argument("--plugin-name", default="migrated-mcp-servers")
    p_mcp.add_argument("--include", action="append", default=[], help="Only migrate named MCP server(s)")
    p_mcp.add_argument("--exclude", action="append", default=[], help="Exclude named MCP server(s)")
    p_mcp.add_argument("--include-project", help="Also read project-scoped MCP entries for this workspace path")
    p_mcp.add_argument("--bridge-sse", action="store_true", help="Wrap legacy SSE servers with npx -y mcp-remote")
    p_mcp.add_argument("--overwrite", action="store_true", help="Overwrite existing servers with the same name")
    p_mcp.add_argument("--apply", action="store_true", help="Write changes (default is dry-run)")
    p_mcp.set_defaults(func=_cmd_migrate_mcp)

    p_quota = sub.add_parser("t3-quota", help="Read-only T3 Code & Codex quota, reliability, coverage, and silent-retry inspector")
    p_quota.add_argument("--days", type=int, default=7, help="Lookback window in days for statev2.sqlite runs")
    p_quota.add_argument("--json", action="store_true", help="Emit JSON output")
    p_quota.set_defaults(func=_cmd_t3_quota)

    p_handoff = sub.add_parser("t3-handoff", help="List active T3 orchestrator threads and generate handoff/memory-flush prompts")
    p_handoff.add_argument("--project", help="Filter threads by project title or workspace substring")
    p_handoff.add_argument("--include-settled", action="store_true", help="Include settled threads")
    p_handoff.add_argument("--target-model", default="gemini-4-neon", help="Target model name for the handoff prompt")
    p_handoff.add_argument("--emit-prompt", action="store_true", help="Print the reusable handoff prompt template")
    p_handoff.add_argument("--json", action="store_true", help="Emit JSON output")
    p_handoff.set_defaults(func=_cmd_t3_handoff)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
