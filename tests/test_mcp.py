import json
from pathlib import Path
import tempfile
import unittest

from agent_tools.mcp import migrate_mcp_servers
from agent_tools.paths import AgentPaths


class TestMcpMigration(unittest.TestCase):
    def test_claude_and_codex_conversion_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            paths = AgentPaths.discover(home=home)
            home.mkdir(parents=True)
            paths.codex_dir.mkdir(parents=True)

            paths.claude_json.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "local-stdio": {
                                "type": "stdio",
                                "command": "node",
                                "args": ["server.mjs"],
                                "env": {
                                    "PASSTHROUGH": "$PASSTHROUGH",
                                    "API_SECRET": "super-secret-value",
                                },
                                "cwd": "~/tools",
                                "timeout": 30000,
                            },
                            "legacy-sse": {
                                "type": "sse",
                                "url": "https://example.invalid/sse?token=secret123",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            paths.codex_config_toml.write_text(
                '[mcp_servers.remote-http]\n'
                'url = "https://mcp.example.invalid/mcp"\n'
                'bearer_token_env_var = "MY_TOKEN"\n',
                encoding="utf-8",
            )

            servers, _ = migrate_mcp_servers(
                paths,
                sources=["claude", "codex"],
                target="gemini",
                mode="plugin",
                plugin_name="test-mcp",
                apply=True,
            )
            by_name = {s.name: s for s in servers}
            self.assertTrue(by_name["legacy-sse"].skipped)
            summary_json = json.dumps([s.safe_summary() for s in servers])
            self.assertNotIn("super-secret-value", summary_json)
            self.assertNotIn("secret123", summary_json)

            written = json.loads(
                (paths.gemini_config_dir / "plugins" / "test-mcp" / "mcp_config.json").read_text(
                    encoding="utf-8"
                )
            )
            stdio = written["mcpServers"]["local-stdio"]
            self.assertNotIn("type", stdio)
            self.assertNotIn("timeout", stdio)
            self.assertNotIn("PASSTHROUGH", stdio.get("env", {}))
            self.assertEqual(stdio["cwd"], str((home / "tools").resolve()))

            remote = written["mcpServers"]["remote-http"]
            self.assertEqual(remote["headers"]["Authorization"], "Bearer ${MY_TOKEN}")
            self.assertEqual(remote["variables"][0]["name"], "MY_TOKEN")

            bridged, _ = migrate_mcp_servers(
                paths,
                sources=["claude"],
                target="gemini",
                mode="config",
                include_names={"legacy-sse"},
                bridge_sse=True,
                apply=True,
            )
            self.assertFalse(bridged[0].skipped)
            self.assertEqual(bridged[0].config["command"], "npx")
            self.assertEqual(bridged[0].config["args"][0:2], ["-y", "mcp-remote"])


if __name__ == "__main__":
    unittest.main()
