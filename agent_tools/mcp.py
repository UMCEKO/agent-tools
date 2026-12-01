from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import tomllib
from typing import Any

from .paths import AgentPaths

ALLOWED_MCP_KEYS = {"command", "args", "env", "cwd", "url", "headers", "disabled", "variables"}
ENV_VAR_PAT = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}|\$([A-Za-z_][A-Za-z0-9_]*)")


@dataclass
class ConvertedMcpServer:
    name: str
    source: str
    transport: str
    config: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    skipped: bool = False
    skip_reason: str | None = None

    def safe_summary(self) -> dict[str, Any]:
        env_keys = sorted((self.config.get("env") or {}).keys())
        header_keys = sorted((self.config.get("headers") or {}).keys())
        var_names = [v.get("name") for v in (self.config.get("variables") or []) if isinstance(v, dict)]
        summary: dict[str, Any] = {
            "name": self.name,
            "source": self.source,
            "transport": self.transport,
            "skipped": self.skipped,
        }
        if self.skip_reason:
            summary["skip_reason"] = self.skip_reason
        if "command" in self.config:
            summary["command"] = self.config["command"]
        if "url" in self.config:
            summary["url"] = _redact_url_query(str(self.config["url"]))
        if env_keys:
            summary["env_keys"] = env_keys
        if header_keys:
            summary["header_keys"] = header_keys
        if var_names:
            summary["variables"] = var_names
        if self.warnings:
            summary["warnings"] = self.warnings
        return summary


def _redact_url_query(url: str) -> str:
    return url.split("?", 1)[0] + ("?<redacted>" if "?" in url else "")


def _is_passthrough_env(key: str, val: str) -> bool:
    s = val.strip()
    return s in {f"${key}", f"${{{key}}}", f"${{env:{key}}}"}


def _rewrite_placeholders(value: str, collected_vars: set[str]) -> str:
    def _sub(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        collected_vars.add(name)
        return f"${{{name}}}"

    return ENV_VAR_PAT.sub(_sub, value)


def _convert_entry(
    name: str,
    raw: dict[str, Any],
    source: str,
    home: Path,
    bridge_sse: bool,
    plugin_mode: bool,
) -> ConvertedMcpServer:
    warnings: list[str] = []
    raw_type = str(raw.get("type", "")).lower()
    url = raw.get("url") or raw.get("httpUrl") or raw.get("serverUrl")
    is_sse = raw_type == "sse" or (isinstance(url, str) and url.rstrip("/").endswith("/sse"))

    if is_sse and not bridge_sse:
        return ConvertedMcpServer(
            name=name,
            source=source,
            transport="sse",
            config={},
            warnings=["Antigravity does not support legacy HTTP+SSE; re-run with --bridge-sse to wrap via mcp-remote."],
            skipped=True,
            skip_reason="legacy_sse_unsupported",
        )

    out: dict[str, Any] = {}
    collected_vars: set[str] = set()

    if is_sse and bridge_sse and isinstance(url, str):
        out["command"] = "npx"
        out["args"] = ["-y", "mcp-remote", url]
        transport = "stdio-sse-bridge"
        warnings.append("Wrapped legacy SSE endpoint with 'npx -y mcp-remote'.")
    elif isinstance(url, str):
        transport = "http"
        out["url"] = _rewrite_placeholders(url, collected_vars) if plugin_mode else url
        headers = dict(raw.get("headers") or raw.get("http_headers") or {})
        env_headers = raw.get("env_http_headers") or {}
        if isinstance(env_headers, dict):
            for hk, env_name in env_headers.items():
                headers[hk] = f"${{{env_name}}}"
                collected_vars.add(str(env_name))
        bearer_env = raw.get("bearer_token_env_var")
        if bearer_env:
            headers["Authorization"] = f"Bearer ${{{bearer_env}}}"
            collected_vars.add(str(bearer_env))
        if headers:
            if plugin_mode:
                out["headers"] = {k: _rewrite_placeholders(str(v), collected_vars) for k, v in headers.items()}
            else:
                out["headers"] = {k: str(v) for k, v in headers.items()}
    elif raw.get("command"):
        transport = "stdio"
        cmd = str(raw["command"])
        out["command"] = _rewrite_placeholders(cmd, collected_vars) if plugin_mode else cmd
        args = raw.get("args")
        if isinstance(args, list):
            out["args"] = [
                _rewrite_placeholders(str(a), collected_vars) if plugin_mode else str(a)
                for a in args
            ]
        raw_env = raw.get("env")
        if isinstance(raw_env, dict):
            cleaned_env: dict[str, str] = {}
            for k, v in raw_env.items():
                sv = str(v)
                if _is_passthrough_env(k, sv):
                    continue
                cleaned_env[k] = _rewrite_placeholders(sv, collected_vars) if plugin_mode else sv
            if cleaned_env:
                out["env"] = cleaned_env
        cwd = raw.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            expanded = cwd.strip().replace("$HOME", str(home))
            if expanded == "~":
                expanded = str(home)
            elif expanded.startswith("~/"):
                expanded = str(home / expanded[2:])
            out["cwd"] = str(Path(expanded).resolve())
    else:
        return ConvertedMcpServer(
            name=name,
            source=source,
            transport="unknown",
            config={},
            skipped=True,
            skip_reason="no_command_or_url",
        )

    if raw.get("disabled") is True:
        out["disabled"] = True

    if plugin_mode and collected_vars:
        out["variables"] = [
            {"name": v, "title": v, "description": f"Value for {v}"}
            for v in sorted(collected_vars)
        ]

    filtered = {k: v for k, v in out.items() if k in ALLOWED_MCP_KEYS}
    return ConvertedMcpServer(
        name=name,
        source=source,
        transport=transport,
        config=filtered,
        warnings=warnings,
    )


def discover_mcp_servers(
    paths: AgentPaths,
    sources: list[str],
    include_project: Path | None = None,
    bridge_sse: bool = False,
    plugin_mode: bool = False,
) -> list[ConvertedMcpServer]:
    results: list[ConvertedMcpServer] = []

    if "claude" in sources and paths.claude_json.is_file() and paths.claude_json.stat().st_size > 0:
        data = json.loads(paths.claude_json.read_text(encoding="utf-8"))
        for name, cfg in sorted((data.get("mcpServers") or {}).items()):
            if isinstance(cfg, dict):
                results.append(
                    _convert_entry(name, cfg, "claude:user", paths.home, bridge_sse, plugin_mode)
                )
        if include_project is not None:
            proj_key = str(include_project.expanduser().resolve())
            proj_entry = (data.get("projects") or {}).get(proj_key) or {}
            for name, cfg in sorted((proj_entry.get("mcpServers") or {}).items()):
                if isinstance(cfg, dict):
                    results.append(
                        _convert_entry(name, cfg, "claude:project", paths.home, bridge_sse, plugin_mode)
                    )
            dot_mcp = include_project.expanduser().resolve() / ".mcp.json"
            if dot_mcp.is_file() and dot_mcp.stat().st_size > 0:
                dm = json.loads(dot_mcp.read_text(encoding="utf-8"))
                for name, cfg in sorted((dm.get("mcpServers") or {}).items()):
                    if isinstance(cfg, dict):
                        results.append(
                            _convert_entry(name, cfg, "claude:dotmcp", paths.home, bridge_sse, plugin_mode)
                        )

    if "codex" in sources and paths.codex_config_toml.is_file() and paths.codex_config_toml.stat().st_size > 0:
        cdata = tomllib.loads(paths.codex_config_toml.read_text(encoding="utf-8"))
        for name, cfg in sorted((cdata.get("mcp_servers") or {}).items()):
            if isinstance(cfg, dict):
                results.append(
                    _convert_entry(name, cfg, "codex:user", paths.home, bridge_sse, plugin_mode)
                )

    return results


def migrate_mcp_servers(
    paths: AgentPaths,
    sources: list[str],
    target: str = "auto",
    mode: str = "config",
    plugin_name: str = "migrated-mcp-servers",
    include_names: set[str] | None = None,
    exclude_names: set[str] | None = None,
    include_project: Path | None = None,
    bridge_sse: bool = False,
    overwrite: bool = False,
    apply: bool = False,
) -> tuple[list[ConvertedMcpServer], list[str]]:
    plugin_mode = mode == "plugin"
    discovered = discover_mcp_servers(
        paths,
        sources=sources,
        include_project=include_project,
        bridge_sse=bridge_sse,
        plugin_mode=plugin_mode,
    )
    selected: list[ConvertedMcpServer] = []
    for srv in discovered:
        if include_names and srv.name not in include_names:
            continue
        if exclude_names and srv.name in exclude_names:
            continue
        selected.append(srv)

    actions: list[str] = []
    for tdir in paths.antigravity_target_dirs(target):
        if plugin_mode:
            out_dir = tdir / "plugins" / plugin_name
            cfg_path = out_dir / "mcp_config.json"
            existing: dict[str, Any] = {}
        else:
            out_dir = tdir
            cfg_path = tdir / "mcp_config.json"
            existing = (
                json.loads(cfg_path.read_text(encoding="utf-8"))
                if cfg_path.is_file() and cfg_path.stat().st_size > 0
                else {}
            )

        mcp_map: dict[str, Any] = dict(existing.get("mcpServers") or {})
        pre_existing = set(mcp_map.keys())
        added: list[str] = []
        added_from: dict[str, str] = {}
        for srv in selected:
            if srv.skipped:
                actions.append(f"Skip {srv.name} ({srv.skip_reason})")
                continue
            final_name = srv.name
            if final_name in added_from:
                actions.append(f"Skip duplicate '{final_name}' from {srv.source} (already selected from {added_from[final_name]})")
                continue
            if final_name in pre_existing and not overwrite:
                actions.append(f"Keep existing server '{final_name}' in {cfg_path}")
                continue
            mcp_map[final_name] = srv.config
            added.append(final_name)
            added_from[final_name] = srv.source

        actions.append(f"Write {len(added)} server(s) ({', '.join(added) or 'none'}) -> {cfg_path}")
        if apply and (added or plugin_mode):
            out_dir.mkdir(parents=True, exist_ok=True)
            if plugin_mode:
                plugin_meta = {
                    "name": plugin_name,
                    "displayName": "Migrated MCP Servers",
                    "version": "1.0.0",
                    "description": f"MCP servers migrated from {', '.join(sources)}.",
                }
                (out_dir / "plugin.json").write_text(json.dumps(plugin_meta, indent=2) + "\n", encoding="utf-8")
            existing["mcpServers"] = mcp_map
            cfg_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    return selected, actions
