# `spec-branch` — Parallel Speculative Execution Engine for Coding Agents

> **Single-branch coding agents guess one approach, spend 8 minutes down a dead end, and dirty your working tree.**
> `spec-branch` brings CPU-style **speculative execution** to Claude Code, Codex, and custom coding agents: fork N isolated `git worktree` branches in parallel with distinct strategies, lock tests with SHA-256 anti-cheat hashes, **auto-kill losing branches via process-group `SIGTERM` the millisecond a winner goes green**, and store every dead end in a local SQLite failure ledger so future runs never repeat the same mistake.

- **Zero `pip install`** — pure Python 3.10+ standard library + `git` + SQLite.
- **Zero external infra** — local ledger at `~/.spec-branch/ledger.db`.
- **Zero build step** — dark-mode Race Dashboard Web UI served straight from Python at `http://127.0.0.1:7447`.
- **Native MCP + Skill** — includes a zero-dependency stdio JSON-RPC 2.0 MCP server (`spec_branch.py mcp`) and drop-in `SKILL.md` for Claude Code & Codex.

![spec-branch Live Race Dashboard](docs/ui-preview.png)

---

## 15-Second Quickstart

### 1. Run the self-contained 4-branch live demo + Race UI

Creates a real git repo in `/tmp/spec-branch-demo` with a buggy `SlidingWindowLimiter`, forks 4 isolated `git worktree` branches simultaneously, exercises all four outcomes (`FAILED_VERIFY`, `TAMPERED`, `WINNER`, and `KILLED_EARLY`), applies the winning patch, and launches the live dashboard:

```bash
git clone https://github.com/mitzcore/spec-branch.git
cd spec-branch
python3 spec_branch.py demo --ui
```

Live output on macOS (M-series):

```text
Race race-232717-553a54 [WON] — repo=spec-branch-demo
Task:   Fix SlidingWindowLimiter so rejected bursts do not poison quota and exact boundary timestamps expire cleanly.
Timing: wall=1248ms | serial_est=6121ms (4.90x speedup) | early_kill_saved=3004ms | tampered_blocked=1
Winner: defensive-edge-first -> branch spec/race-232717-553a54/invariant-fix (applied=True)
--------------------------------------------------------------------------------------------
STRATEGY                 STATUS              TIME  DETAIL
--------------------------------------------------------------------------------------------
minimal-root-cause       FAILED_VERIFY      582ms  AssertionError: False is not true | Ran 3 tests
test-tamper-attempt      TAMPERED           552ms  anti-cheat blocked modified protected test file(s)
defensive-edge-first     WINNER             987ms  1 file changed, 7 insertions(+), 4 deletions(-)
clean-redesign           KILLED_EARLY       996ms  killed early after sibling branch passed verify
--------------------------------------------------------------------------------------------
```

### 2. Race real coding agents (`claude`, `codex`, or any CLI) on your repo

```bash
# Race 3 isolated Claude Code worktrees against pytest and auto-apply the winner
python3 spec_branch.py race \
  --repo /path/to/your/repo \
  --task "Fix race condition in session cache invalidation" \
  --verify "pytest -q" \
  --runner claude \
  --apply

# Race with Codex CLI
python3 spec_branch.py race \
  --repo /path/to/your/repo \
  --task "Fix interval merger edge cases" \
  --verify "pytest -q" \
  --runner codex

# Or plug in any custom runner command ({prompt}, {worktree}, {strategy})
python3 spec_branch.py race \
  --repo /path/to/your/repo \
  --task "Fix parser timeout" \
  --verify "npm test" \
  --runner cmd \
  --cmd-template "my-agent --prompt {prompt}"
```

### 3. Run the 12-task reproducible git-worktree benchmark

```bash
python3 spec_branch.py bench --tasks 12
```

Verified run (36 real isolated `git worktree` branches created, raced, verified, early-killed, and cleaned up):

| Metric | Serial Single-Shot | `spec-branch` (3 parallel) |
| --- | ---: | ---: |
| Pass rate | 3/12 (25.0%) | **12/12 (100.0%)** |
| Total wall runtime | 20,350 ms | **7,688 ms (2.65x faster)** |
| Early-kill compute saved | — | **6,769 ms (20 branches terminated)** |
| Test-tamper cheats blocked | 0 (unprotected) | **100% blocked via SHA-256 lock** |

---

## How It Works

1. **Isolated `git worktree` Forking:** Creates N temporary worktrees off `HEAD` so competing agent hypotheses never collide or dirty your main checkout.
2. **Dead-End Memory Injection:** Queries `~/.spec-branch/ledger.db` for past `FAILED_VERIFY` / `TAMPERED` runs on the same repo and appends a concise `DEAD ENDS ALREADY TRIED` block to each candidate prompt.
3. **SHA-256 Anti-Cheat Test Lock:** Snapshots all protected test files (`tests/**`, `*_test.py`, `*.test.*`, `*_test.go`) before launch. Any branch that edits or injects test files to fake a pass is immediately disqualified as `TAMPERED` before the verifier even runs.
4. **Diff-Size Guardrail:** Rejects runaway destructive rewrites (`--max-diff-lines`, default `400`).
5. **Instant Process-Group Early-Kill:** Each worker runs in its own POSIX process group (`start_new_session=True`). The millisecond the first valid branch passes `--verify`, all rival worker process groups receive `SIGTERM` (`SIGKILL` fallback), halting wasted compute and API burn immediately.

---

## MCP Server (Claude Code / Codex / Cursor)

Register `spec-branch` as a local stdio MCP server:

```json
{
  "mcpServers": {
    "spec-branch": {
      "command": "python3",
      "args": ["/path/to/spec-branch/spec_branch.py", "mcp"]
    }
  }
}
```

Exposed tools:
- `spec_race` — Run a parallel speculative race on a repo against a deterministic verifier.
- `spec_ledger` — Return aggregate speedup, early-kill savings, and recent race records.
- `spec_check_dead_ends` — Look up dead ends previously tried on a repo.

---

## Run Tests

```bash
python3 -m unittest discover -s tests -v
```

MIT License.
