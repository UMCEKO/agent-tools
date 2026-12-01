from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from .paths import AgentPaths


def _open_ro(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.execute("PRAGMA query_only = ON;")
    return con


def read_live_usage_limits(paths: AgentPaths) -> list[dict[str, Any]]:
    if not paths.t3_caches_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for fp in sorted(paths.t3_caches_dir.glob("*.json")):
        if fp.stat().st_size == 0:
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or "enabled" not in data:
            continue
        if not data.get("enabled"):
            continue
        ul = data.get("usageLimits") or {}
        windows = []
        for w in ul.get("windows") or []:
            if not isinstance(w, dict):
                continue
            pct = w.get("usedPercent")
            state = "ok"
            if isinstance(pct, (int, float)):
                if pct >= 95:
                    state = "stop"
                elif pct >= 80:
                    state = "reserve"
            windows.append(
                {
                    "id": w.get("id"),
                    "label": w.get("label"),
                    "usedPercent": round(float(pct), 2) if isinstance(pct, (int, float)) else None,
                    "resetsAt": w.get("resetsAt"),
                    "state": state,
                }
            )
        out.append(
            {
                "instance": data.get("instanceId") or fp.stem,
                "status": data.get("status"),
                "reportsContextWindow": bool(data.get("reportsContextWindow")),
                "checkedAt": ul.get("checkedAt") or data.get("checkedAt"),
                "unavailable": (ul.get("unavailable") or {}).get("reason") if isinstance(ul.get("unavailable"), dict) else None,
                "windows": windows,
            }
        )
    return out


def classify_failure_message(msg: str) -> str:
    low = msg.lower()
    if any(k in low for k in ("usage limit", "api_error_429", "resource_exhausted", "individual quota", "rate limit", "too many requests")):
        return "quota_429"
    if "503 auth_unavailable" in low or "disabled claude subscription" in low:
        return "proxy_auth_503"
    if any(k in low for k in ("cybersecurity risk", "content filter", "content_filter", "usage policy", "safety")):
        return "safety_refusal"
    if any(k in low for k in ("oom_kill", "out of memory", "exited with code 143", "signal sigterm", "disk low")):
        return "local_resource"
    if "sent nothing for 15 minutes" in low or "timed out" in low:
        return "silent_stall"
    if any(k in low for k in ("event stream closed", "process exited", "transport_error", "background work running", "background agents")):
        return "harness_or_stream"
    return "other"


def inspect_t3_runs(paths: AgentPaths, days: int = 7) -> dict[str, Any]:
    if not paths.t3_state_db.is_file():
        return {"available": False, "reason": f"Missing {paths.t3_state_db}"}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    con = _open_ro(paths.t3_state_db)
    try:
        rows = con.execute(
            """
            SELECT
              COALESCE(r.provider_instance_id, r.provider, '?') AS prov,
              COALESCE(json_extract(r.payload_json, '$.modelSelection.model'), '?') AS model,
              CASE WHEN t.thread_id LIKE 'thread:delegated-task:%'
                     OR json_extract(t.payload_json, '$.lineage.parentThreadId') IS NOT NULL
                   THEN 'worker' ELSE 'lead' END AS role,
              r.status,
              COUNT(*) AS cnt
            FROM orchestration_v2_projection_runs r
            JOIN orchestration_v2_projection_threads t ON r.thread_id = t.thread_id
            WHERE r.requested_at >= ?
            GROUP BY 1, 2, 3, 4
            ORDER BY prov, model, role, cnt DESC
            """,
            (cutoff,),
        ).fetchall()

        summary: dict[tuple[str, str, str], dict[str, int]] = {}
        for prov, model, role, status, cnt in rows:
            bucket = summary.setdefault((prov, model, role), {"total": 0})
            bucket["total"] += int(cnt)
            bucket[status] = bucket.get(status, 0) + int(cnt)

        fail_rows = con.execute(
            """
            SELECT
              COALESCE(r.provider_instance_id, r.provider, '?') AS prov,
              COALESCE(json_extract(r.payload_json, '$.modelSelection.model'), '?') AS model,
              CASE WHEN t.thread_id LIKE 'thread:delegated-task:%'
                     OR json_extract(t.payload_json, '$.lineage.parentThreadId') IS NOT NULL
                   THEN 'worker' ELSE 'lead' END AS role,
              ti.payload_json
            FROM orchestration_v2_projection_runs r
            JOIN orchestration_v2_projection_threads t ON r.thread_id = t.thread_id
            JOIN orchestration_v2_projection_turn_items ti ON ti.run_id = r.run_id AND ti.type = 'error'
            WHERE r.status = 'failed' AND r.requested_at >= ?
            """,
            (cutoff,),
        ).fetchall()

        failure_classes: Counter[tuple[str, str, str, str]] = Counter()
        for prov, model, role, pj in fail_rows:
            try:
                obj = json.loads(pj)
            except json.JSONDecodeError:
                obj = {}
            failure = obj.get("failure") if isinstance(obj.get("failure"), dict) else {}
            msg = " ".join(
                str(x)
                for x in (obj.get("title"), failure.get("class"), failure.get("code"), failure.get("message"))
                if x
            )
            failure_classes[(prov, model, role, classify_failure_message(msg))] += 1

        cov_rows = con.execute(
            """
            SELECT
              COALESCE(a.provider_instance_id, a.provider, '?') AS prov,
              COUNT(*) AS turns,
              SUM(CASE WHEN json_extract(pt.payload_json, '$.turnTokenUsage.usageStatus') = 'complete' THEN 1 ELSE 0 END) AS final_complete,
              SUM(CASE WHEN json_extract(pt.payload_json, '$.tokenUsage.inputTokens') IS NOT NULL THEN 1 ELSE 0 END) AS live_ctx
            FROM orchestration_v2_projection_provider_turns pt
            LEFT JOIN orchestration_v2_projection_run_attempts a
              ON pt.run_attempt_id = a.attempt_id AND pt.node_id = a.root_node_id
            WHERE pt.started_at >= ?
            GROUP BY 1
            ORDER BY turns DESC
            """,
            (cutoff,),
        ).fetchall()
    finally:
        con.close()

    return {
        "available": True,
        "sinceUtc": cutoff,
        "runs": [
            {"provider": k[0], "model": k[1], "role": k[2], **v}
            for k, v in sorted(summary.items())
        ],
        "failureClasses": [
            {"provider": k[0], "model": k[1], "role": k[2], "class": k[3], "count": v}
            for k, v in sorted(failure_classes.items())
        ],
        "telemetryCoverage": [
            {
                "provider": prov,
                "turns": int(turns),
                "turnTokenUsageComplete": int(fc or 0),
                "liveContextTokensPresent": int(lc or 0),
            }
            for prov, turns, fc, lc in cov_rows
        ],
    }


def inspect_codex_silent_retries(paths: AgentPaths, limit: int = 10) -> dict[str, Any]:
    if not paths.codex_logs_db.is_file():
        return {"available": False, "retries": []}
    con = _open_ro(paths.codex_logs_db)
    try:
        total_row = con.execute(
            "SELECT COUNT(*), MIN(datetime(ts, 'unixepoch')), MAX(datetime(ts, 'unixepoch')) "
            "FROM logs WHERE target = 'codex_core::responses_retry'"
        ).fetchone()
        recent = con.execute(
            "SELECT datetime(ts, 'unixepoch'), thread_id, substr(feedback_log_body, -240) "
            "FROM logs WHERE target = 'codex_core::responses_retry' "
            "ORDER BY ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        con.close()
    return {
        "available": True,
        "count": int(total_row[0] or 0),
        "windowMinUtc": total_row[1],
        "windowMaxUtc": total_row[2],
        "recent": [
            {"utc": ts, "threadId": tid, "detail": (detail or "").strip()}
            for ts, tid, detail in recent
        ],
    }


def collect_quota_report(paths: AgentPaths, days: int = 7) -> dict[str, Any]:
    return {
        "liveLimits": read_live_usage_limits(paths),
        "t3Runs": inspect_t3_runs(paths, days=days),
        "codexSilentRetries": inspect_codex_silent_retries(paths),
    }
