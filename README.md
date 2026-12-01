# agent-tools

Zero-dependency Python (`>=3.11`) CLI for auditing, migrating, and handing off coding-agent setups across **Claude Code**, **Antigravity (Gemini)**, **Codex**, and **T3 Code**.

Every mutating subcommand defaults to **dry-run** and requires `--apply` to write files. Secret values in MCP configs are never printed to stdout.

## Quickstart

```sh
./bin/agent-tools audit --project /path/to/workspace
```

Or install in editable mode:

```sh
pip install -e .
agent-tools --help
```

## Commands

| Command | Mode | What it does |
| --- | --- | --- |
| `audit` | read-only | Inventories Claude project memories (including nested sub-repo memory dirs), global rule drift, rules exceeding Antigravity's 24 KB per-file cap, skills & frontmatter issues, Claude hooks, MCP servers, and live T3 provider `usageLimits`. |
| `migrate-memories` | `--apply` | Bridges `~/.claude/projects/<encoded>/memory/` into `.agents/rules/claude-memory-bridge.md` or `GEMINI.md` (`pointer`, `include`, or `copy` mode), auto-detecting nested sub-repo memory dirs and adding generated paths to `.git/info/exclude`. |
| `migrate-rules` | `--apply` | Syncs missing top-level `# Heading` sections from `~/.claude/CLAUDE.md` to `~/.gemini/GEMINI.md` (and optionally `~/.codex/AGENTS.md`) and checks workspace rules against Antigravity's 24,000-byte truncation cap. |
| `migrate-skills` | `--apply` | Bridges `~/.claude/skills/` into Antigravity via `skills.json` (global or project-scoped `.agents/skills.json` with `--include-only`), symlinks, or a reversible plugin with synthesized frontmatter. |
| `migrate-mcp` | `--apply` | Converts Claude Code (`~/.claude.json`, `.mcp.json`) and Codex (`~/.codex/config.toml`) MCP configs into Antigravity `mcp_config.json` or plugin format, stripping unsupported keys and flagging legacy HTTP+SSE servers (`--bridge-sse` wraps via `mcp-remote`). |
| `t3-quota` | read-only | Reads live T3 provider `usageLimits` caches, classifies recent run failures and telemetry coverage from `statev2.sqlite`, and surfaces hidden Codex 429/capacity retry sleeps from `logs_2.sqlite`. |
| `t3-handoff` | read-only | Lists unsettled top-level T3 threads with model, status, open PR count, and Claude memory presence, and emits a reusable handoff + memory-flush prompt (`--emit-prompt`). |
| `check-orphans` | read-only | Scans `/proc` for live `.claude/shell-snapshots` background processes left running after a provider switch and prints zero-polling `pidwait -e -p <PID>` commands to re-attach. |

## Migration Runbook

See [docs/claude-migration-plan.md](docs/claude-migration-plan.md) for the step-by-step checklist covering pre-flight checks, shared memory bridging, rule-cap hygiene, skills/MCP conversion, orchestrator handoff, and post-handoff state reconstruction.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
