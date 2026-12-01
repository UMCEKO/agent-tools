from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from .paths import AgentPaths, find_claude_memory_dir


@dataclass
class OrphanProcess:
    pid: int
    ppid: int
    cmdline: str
    attach_cmd: str


def find_orphaned_claude_processes(
    proc_root: Path = Path("/proc"),
    pattern: str = ".claude/shell-snapshots",
) -> list[OrphanProcess]:
    if not proc_root.is_dir():
        return []
    my_pid = os.getpid()
    found: list[OrphanProcess] = []
    for entry in sorted(proc_root.iterdir()):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw_cmd:
            continue
        cmdline = " ".join(p.decode("utf-8", errors="ignore") for p in raw_cmd.split(b"\x00") if p)
        if pattern not in cmdline:
            continue
        ppid = 0
        try:
            stat_txt = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat_txt.rfind(")")
            if rparen != -1:
                parts = stat_txt[rparen + 2 :].split()
                if len(parts) >= 2:
                    ppid = int(parts[1])
        except (OSError, ValueError):
            pass
        display_cmd = cmdline
        for marker in ("&& eval '", "&& eval \"", "&& { "):
            idx = cmdline.find(marker)
            if idx != -1:
                display_cmd = cmdline[idx + len(marker) :].strip()
                break
        found.append(
            OrphanProcess(
                pid=pid,
                ppid=ppid,
                cmdline=display_cmd[:240],
                attach_cmd=f"pidwait -e -p {pid}",
            )
        )
    return found


@dataclass
class OrchestratorThread:
    thread_id: str
    title: str
    project_id: str
    project_title: str
    workspace_root: str
    provider: str
    model: str
    status: str
    settled: bool
    open_prs: int
    updated_at: str
    claude_memory_dir: str | None


def list_orchestrator_threads(
    paths: AgentPaths,
    unsettled_only: bool = True,
    project_filter: str | None = None,
) -> list[OrchestratorThread]:
    if not paths.t3_state_db.is_file():
        return []
    con = sqlite3.connect(f"file:{paths.t3_state_db}?mode=ro", uri=True)
    con.execute("PRAGMA query_only = ON;")
    try:
        proj_map: dict[str, tuple[str, str]] = {}
        for pid, title, ws in con.execute(
            "SELECT project_id, title, workspace_root FROM projection_projects WHERE deleted_at IS NULL"
        ):
            proj_map[pid] = (title or pid, ws or "")

        pr_counts: dict[str, int] = {}
        for tid, snap in con.execute("SELECT thread_id, snapshot_json FROM projection_thread_pull_requests"):
            state = ""
            if snap:
                try:
                    state = str(json.loads(snap).get("state", "")).lower()
                except json.JSONDecodeError:
                    pass
            if state in {"", "open"}:
                pr_counts[tid] = pr_counts.get(tid, 0) + 1

        # Latest run status per thread comes from highest ordinal in projection_runs.
        latest_status: dict[str, str] = {}
        for tid, st in con.execute(
            """
            SELECT r.thread_id, r.status
            FROM orchestration_v2_projection_runs r
            JOIN (
              SELECT thread_id, MAX(ordinal) AS max_ord
              FROM orchestration_v2_projection_runs
              GROUP BY thread_id
            ) m ON m.thread_id = r.thread_id AND m.max_ord = r.ordinal
            """
        ):
            latest_status[tid] = st

        threads: list[OrchestratorThread] = []
        for tid, pid, title, prov, updated_at, pj in con.execute(
            """
            SELECT thread_id, project_id, title, COALESCE(provider_instance_id, default_provider),
                   updated_at, payload_json
            FROM orchestration_v2_projection_threads
            WHERE archived_at IS NULL AND deleted_at IS NULL
              AND thread_id NOT LIKE 'thread:delegated-task:%'
            ORDER BY updated_at DESC
            """
        ):
            data = json.loads(pj) if pj else {}
            lineage = data.get("lineage") or {}
            if lineage.get("parentThreadId"):
                continue
            settled = bool(data.get("settledAt")) or data.get("settledOverride") == "settled"
            if unsettled_only and settled:
                continue
            ptitle, ws_root = proj_map.get(pid, (pid, ""))
            if project_filter and project_filter.lower() not in ptitle.lower() and project_filter.lower() not in ws_root.lower():
                continue
            model = str((data.get("modelSelection") or {}).get("model") or "?")
            mem_dir = find_claude_memory_dir(paths, Path(ws_root)) if ws_root else None
            v2_prs = data.get("pullRequests")
            if isinstance(v2_prs, list):
                open_prs = sum(
                    1
                    for pr in v2_prs
                    if isinstance(pr, dict)
                    and str(
                        ((pr.get("snapshot") or {}).get("state") if isinstance(pr.get("snapshot"), dict) else None)
                        or pr.get("state")
                        or "open"
                    ).lower()
                    in {"", "open"}
                )
            else:
                open_prs = pr_counts.get(tid, 0)
            threads.append(
                OrchestratorThread(
                    thread_id=tid,
                    title=title or tid,
                    project_id=pid,
                    project_title=ptitle,
                    workspace_root=ws_root,
                    provider=prov or "?",
                    model=model,
                    status=latest_status.get(tid, "idle"),
                    settled=settled,
                    open_prs=open_prs,
                    updated_at=updated_at or "",
                    claude_memory_dir=str(mem_dir) if mem_dir else None,
                )
            )
    finally:
        con.close()
    return threads


def render_handoff_prompt(target_model: str, memory_dir: str | None = None) -> str:
    mem_target = f"`{memory_dir}`" if memory_dir else "the project's shared memory directory"
    return (
        f"Prepare to hand off this orchestrator lane to `{target_model}`.\n\n"
        "1. Do not start any new subagents, PRs, or implementation waves.\n"
        "2. Drain or cleanly report any in-flight subagents (state each child thread status).\n"
        f"3. Flush all unwritten decisions, active targets, invariants, and gotchas into {mem_target} "
        "and update `MEMORY.md` so no state stays trapped only in this conversation.\n"
        "4. Reply with a compact handoff brief covering:\n"
        "   - Count and list of open fronts (blocked vs ready).\n"
        "   - Active branches, worktrees, and open PR numbers/states.\n"
        "   - Any pending owner questions or unreviewed targets.\n"
        "   - Exact next step the incoming lead should verify first.\n"
        "5. Park idle once flushed."
    )


def thread_to_dict(t: OrchestratorThread) -> dict[str, Any]:
    return {
        "threadId": t.thread_id,
        "title": t.title,
        "project": t.project_title,
        "workspaceRoot": t.workspace_root,
        "provider": t.provider,
        "model": t.model,
        "status": t.status,
        "settled": t.settled,
        "openPRs": t.open_prs,
        "updatedAt": t.updated_at,
        "claudeMemoryDir": t.claude_memory_dir,
    }
