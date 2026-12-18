---
name: spec-branch
description: Parallel speculative execution for coding agents — fork N isolated git worktrees, race competing strategies against a SHA-256 locked verifier, early-kill losing branches on first green, and learn from a SQLite failure ledger.
---

# Skill: `spec-branch` (Parallel Speculative Execution)

Use `spec-branch` whenever a coding task has multiple plausible fixes, tricky edge cases, or a high risk of a single serial agent burning 10 minutes down a dead end.

## When to Invoke
- A bug fix or optimization has a deterministic test/benchmark command (`pytest`, `go test`, `npm test`, `cargo test`).
- You want to race 3 distinct strategies (`minimal-root-cause`, `defensive-edge-first`, `clean-redesign`) in isolated `git worktree` checkouts and immediately cancel the slower branches once one passes cleanly.

## Commands
```bash
# Instant 15-second self-contained 4-branch demo + live dark-mode Race UI
python3 spec_branch.py demo --ui

# Race 3 isolated Claude Code worktrees on your repo (auto-kills losers on first green)
python3 spec_branch.py race \
  --repo /path/to/repo \
  --task "Fix sliding-window rate limiter boundary bugs" \
  --verify "pytest -q" \
  --runner claude \
  --apply

# Race with Codex CLI or any custom shell runner
python3 spec_branch.py race \
  --repo /path/to/repo \
  --task "Optimize query planner without breaking API" \
  --verify "pytest -q" \
  --runner codex

# Inspect SQLite failure ledger & early-kill savings
python3 spec_branch.py ledger

# Run as a zero-dependency stdio MCP server
python3 spec_branch.py mcp
```

## Safety Guarantees
- **Zero working-tree pollution:** every candidate runs inside a disposable `git worktree`.
- **Anti-cheat SHA-256 test lock:** protected test files are hashed before launch; any branch that edits tests to fake a pass is immediately marked `TAMPERED` and rejected.
- **Process-group early-kill:** the millisecond a valid winner passes verification, all rival worker process groups receive `SIGTERM` (`SIGKILL` fallback), halting wasted compute and token spend.
- **Failure-ledger memory:** failed branches and anti-cheat violations are stored in `~/.spec-branch/ledger.db` and injected into future runs so dead ends are never repeated.
