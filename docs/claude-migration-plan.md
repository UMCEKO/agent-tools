# Claude Code to Antigravity / Multi-Harness Migration Plan

A repeatable runbook for moving projects and long-lived orchestrator threads from Claude Code to Antigravity (or running both harnesses side by side in T3 Code) without losing memories, rules, skills, MCP tools, or in-flight work.

## 0. What Already Exists vs. What Gaps Remain

Antigravity ships a built-in `migrate-agent-settings` skill that imports global MCP servers, skills, slash commands, subagents, and `CLAUDE.md` into a single reversible plugin under `~/.gemini/config/plugins/`. Use it if you want a one-shot global plugin import.

It does **not** cover five recurring real-world gaps addressed by `agent-tools`:

1. **Project memories (`~/.claude/projects/<encoded>/memory/`):** including nested sub-repo memory folders in multi-repo workspaces (`<encoded-root>-<subrepo>/memory/`).
2. **T3 Code isolated provider config roots:** T3 Code runs Antigravity with its own provider directory (`~/.t3/userdata/providers/antigravity/<hash>/config/`) in addition to `~/.gemini/`.
3. **Antigravity's 24 KB per-file rule cap:** standalone `AGENTS.md`, `GEMINI.md`, and `.agents/rules/*.md` files are truncated at 24,000 bytes (and always-on rules share a 20,000-token budget).
4. **Claude hooks & silent background tasks:** Claude `PreToolUse`/`PostToolUse` hooks do not run in Antigravity, and live `.claude/shell-snapshots` background jobs do not wake an Antigravity session when they finish.
5. **T3 Code orchestrator state reconstruction:** compact context handoffs omit older items and unlinked subagent PRs.

---

## Step 1: Pre-Flight Audit (Read-Only)

Run a full read-only inventory before changing anything:

```sh
agent-tools audit --project /path/to/workspace
agent-tools t3-quota --days 7
agent-tools t3-handoff --project my-workspace
```

Verify from the output:
- Which Claude memory directories exist (including any **nested sub-repo** memory directories under the same encoded prefix) and whether `MEMORY.md` fits under 24 KB.
- Which sections from `~/.claude/CLAUDE.md` are missing in `~/.gemini/GEMINI.md` (or `~/.codex/AGENTS.md`).
- Which workspace `AGENTS.md` / `GEMINI.md` / `CLAUDE.md` files exceed **24,000 bytes** and would be truncated silently.
- Which Claude skills lack required YAML frontmatter (`name` matching folder name + non-empty `description`), because Antigravity drops skills without both fields.
- Which Claude hooks exist under `~/.claude/hooks/` and need porting to Antigravity `hooks.json` or explicit rules.
- Which MCP servers use legacy HTTP+SSE (unsupported directly in Antigravity without an `mcp-remote` stdio bridge).
- Live provider quota headroom (`>=80%` reserve for lead/review; `>=95%` stop) and any silent Codex 429/capacity retry backoffs in `~/.codex/logs_2.sqlite`.

---

## Step 2: Sync Global Rules & Fix Oversized Workspace Rules

1. Preview and sync missing top-level sections from `~/.claude/CLAUDE.md` into `~/.gemini/GEMINI.md`:

   ```sh
   agent-tools migrate-rules --sync-global
   agent-tools migrate-rules --sync-global --apply
   ```

2. Check all workspace rule files against the 24,000-byte per-file cap:

   ```sh
   agent-tools migrate-rules --check-size /path/to/workspace
   ```

   If a workspace `AGENTS.md` or `GEMINI.md` exceeds 24,000 bytes, split bulky reference sections into separate on-demand docs (or topic files in `.agents/rules/` / project memory) and keep the root file concise. Also verify stale `CLAUDE.md` files before copying anything from them.

---

## Step 3: Bridge Project Memories Without Split-Brain

Choose one strategy per workspace:

- **Shared pointer (recommended when Claude workers and Antigravity leads coexist):** keeps `~/.claude/projects/<encoded>/memory/` as the single source of truth and writes a small `.agents/rules/claude-memory-bridge.md` pointing both read and write operations to it.

  ```sh
  agent-tools migrate-memories --project /path/to/workspace --mode pointer
  agent-tools migrate-memories --project /path/to/workspace --mode pointer --apply
  ```

- **Inline include (`--mode include`):** embeds `@[claude-memory-index](.../MEMORY.md)` inside the bridge rule. Automatically falls back to `pointer` mode if `MEMORY.md` + wrapper exceeds 24,000 bytes.
- **Isolated copy (`--mode copy`):** copies root and nested sub-repo memory files into `<workspace>/.agents/memory/` when retiring Claude completely on that workspace.

Inside a git repository, `migrate-memories` automatically adds the generated local bridge path(s) to `.git/info/exclude` (never modifying `.gitignore`) so `git status` stays clean.

If the audit flagged **nested sub-repo memory directories**, review them and either keep them referenced in the bridge or merge relevant topic files into the workspace's primary `MEMORY.md`.

---

## Step 4: Bridge Skills Without Duplication

For project-scoped skills (zero file copies, single source of truth):

```sh
agent-tools migrate-skills --project /path/to/workspace \
  --include-only skill-a --include-only skill-b
agent-tools migrate-skills --project /path/to/workspace \
  --include-only skill-a --include-only skill-b --apply
```

This writes `<workspace>/.agents/skills.json` pointing at `~/.claude/skills` with `include_only`.

For global discovery across both `~/.gemini/config` and T3 Code's isolated Antigravity config root:

```sh
agent-tools migrate-skills --target auto --mode skills-json --apply
```

If any skills failed frontmatter validation in Step 1 and you do not want to edit the originals, use `--mode plugin --apply` to copy them into a reversible Antigravity plugin with synthesized `name`/`description` frontmatter.

---

## Step 5: Convert MCP Servers Safely

Inspect what would be migrated (secret values are never printed):

```sh
agent-tools migrate-mcp --sources claude,codex --target auto
```

Apply globally (or pass `--include <name>` to port only the servers a workspace actually needs):

```sh
agent-tools migrate-mcp --sources claude,codex --target auto --apply
```

Key conversion rules handled automatically:
- Strips unsupported keys (`type`, `timeout`, `trust`, `alwaysAllow`).
- Resolves `~` / `$HOME` in `cwd` and drops redundant pass-through `env` entries (`"X": "$X"`).
- Skips legacy HTTP+SSE servers by default; pass `--bridge-sse` to wrap them via `npx -y mcp-remote <url>`.
- Use `--mode plugin` if you want a reversible plugin bundle that uses Antigravity's `variables` form for `${VAR}` placeholders.

---

## Step 6: Orchestrator Thread Handoff Procedure (T3 Code)

Before switching a live orchestrator thread to a new provider/model:

1. **Generate the handoff brief:**

   ```sh
   agent-tools t3-handoff --project my-workspace --target-model gemini-4-neon --emit-prompt
   ```

2. **Send the prep message to each selected orchestrator thread:** instruct it to stop spawning new subagents/PRs, drain or report in-flight children, flush all unwritten decisions/open fronts/worktrees into shared `memory/` + `MEMORY.md`, and park idle.
3. **Check for orphaned background shell jobs** right before and after switching providers:

   ```sh
   agent-tools check-orphans
   ```

   An Antigravity session does **not** inherit Claude Code's background-task completion notifications. If a long test or build job is still running under `.claude/shell-snapshots`, do not kill or restart it—attach a zero-polling waiter via `pidwait -e -p <PID>` (Linux `procps-ng` `pidfd_open`) and check its log file.
4. **Reconstruct live state on the incoming lead's first turn** (do not rely solely on T3's compact context handoff summary):
   - Read recent thread messages and expand truncated status items via `t3_thread_read(view="activity", itemId=...)`.
   - Cross-check `list_thread_pull_requests(states=["open"])` **and** `gh pr list` (subagent-opened PRs may not be linked to the parent thread yet).
   - Check active child threads via `t3_thread_list(includeSubagents=true, statuses=["running","queued","starting","waiting","preparing"])` and `list_scheduled_tasks`.
   - Call `orchestrator_capabilities` once to verify enabled provider instance IDs and explicit effort/thinking options before delegating.

---

## Step 7: Post-Migration Verification & Rollback

1. Re-run `agent-tools audit --project /path/to/workspace` and confirm zero unbridged memories, zero missing global rule sections, and zero oversized rules.
2. Start a fresh session on the target harness and verify it reads `MEMORY.md`, sees the expected skills, and connects to the migrated MCP servers.
3. **Rollback:**
   - Remove `.agents/rules/claude-memory-bridge.md` (and its `.git/info/exclude` line) or the delimited `agent-tools:claude-memory-bridge` block in `GEMINI.md`.
   - Remove `.agents/skills.json` or the generated plugin folder under `<config>/plugins/<plugin-name>/`.
   - Original Claude Code files under `~/.claude/` and `~/.claude.json` are never modified or deleted.
