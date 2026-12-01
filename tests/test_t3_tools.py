import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from agent_tools.paths import AgentPaths
from agent_tools.t3_handoff import find_orphaned_claude_processes, render_handoff_prompt
from agent_tools.t3_quota import classify_failure_message, collect_quota_report


class TestT3Tools(unittest.TestCase):
    def test_failure_classification(self) -> None:
        self.assertEqual(classify_failure_message("Claude API rate limit reached api_error_429"), "quota_429")
        self.assertEqual(classify_failure_message("API Error: 503 auth_unavailable"), "proxy_auth_503")
        self.assertEqual(classify_failure_message("flagged for possible cybersecurity risk"), "safety_refusal")
        self.assertEqual(classify_failure_message("Killed: out of memory oom_kill"), "local_resource")
        self.assertEqual(classify_failure_message("sent nothing for 15 minutes"), "silent_stall")
        self.assertEqual(classify_failure_message("event stream closed unexpectedly"), "harness_or_stream")

    def test_live_limits_and_codex_retry_scan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            paths = AgentPaths.discover(home=home)
            paths.t3_caches_dir.mkdir(parents=True)
            paths.codex_dir.mkdir(parents=True)

            (paths.t3_caches_dir / "codex.json").write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "status": "ready",
                        "instanceId": "codex",
                        "reportsContextWindow": True,
                        "usageLimits": {
                            "checkedAt": "2026-12-01T14:00:00Z",
                            "windows": [{"id": "primary", "usedPercent": 91, "resetsAt": "2026-12-07T14:00:00Z"}],
                        },
                    }
                ),
                encoding="utf-8",
            )

            con = sqlite3.connect(paths.codex_logs_db)
            con.execute(
                "CREATE TABLE logs (id INTEGER PRIMARY KEY, ts INTEGER, target TEXT, thread_id TEXT, feedback_log_body TEXT)"
            )
            con.execute(
                "INSERT INTO logs (ts, target, thread_id, feedback_log_body) VALUES (1796135000, 'codex_core::responses_retry', 't1', '429 Too Many Requests')"
            )
            con.commit()
            con.close()

            report = collect_quota_report(paths, days=7)
            self.assertEqual(report["liveLimits"][0]["windows"][0]["state"], "reserve")
            self.assertEqual(report["codexSilentRetries"]["count"], 1)

    def test_orphan_process_scan_on_synthetic_proc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = Path(td) / "proc"
            p1 = proc / "424242"
            p1.mkdir(parents=True)
            (p1 / "cmdline").write_bytes(b"bash\x00-c\x00source /home/user/.claude/shell-snapshots/snap.sh && pytest\x00")
            (p1 / "stat").write_text("424242 (bash) S 1 424242 424242 0 -1\n", encoding="utf-8")

            p2 = proc / "424243"
            p2.mkdir(parents=True)
            (p2 / "cmdline").write_bytes(b"python3\x00app.py\x00")

            orphans = find_orphaned_claude_processes(proc_root=proc)
            self.assertEqual(len(orphans), 1)
            self.assertEqual(orphans[0].pid, 424242)
            self.assertEqual(orphans[0].attach_cmd, "pidwait -e -p 424242")
            prompt = render_handoff_prompt("gemini-4-neon", "/tmp/mem")
            self.assertIn("gemini-4-neon", prompt)
            self.assertIn("/tmp/mem", prompt)


if __name__ == "__main__":
    unittest.main()
