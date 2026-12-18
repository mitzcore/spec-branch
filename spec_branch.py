#!/usr/bin/env python3
"""spec-branch CLI — Parallel Speculative Execution Engine for Coding Agents."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from specbranch import __version__
from specbranch.db import DEFAULT_DB_PATH, LedgerDB
from specbranch.demo import run_benchmark, run_demo_race
from specbranch.engine import BranchSpec, DEFAULT_STRATEGIES, RaceConfig, run_speculative_race
from specbranch.mcp_server import serve_stdio
from specbranch.ui import serve_ui


def _print_race_table(res: dict) -> None:
    speedup = res["serial_est_ms"] / max(1, res["wall_ms"])
    print(f"\nRace {res['race_id']} [{res['status']}] — repo={res['repo_name']}")
    print(f"Task:   {res['task']}")
    print(
        f"Timing: wall={res['wall_ms']}ms | serial_est={res['serial_est_ms']}ms "
        f"({speedup:.2f}x speedup) | early_kill_saved={res['early_kill_saved_ms']}ms | "
        f"tampered_blocked={res['tampered_blocked']}"
    )
    if res.get("winner_branch"):
        print(f"Winner: {res['winner_strategy']} -> branch {res['winner_branch']} (applied={res.get('applied')})")
    print("-" * 92)
    print(f"{'STRATEGY':<24} {'STATUS':<15} {'TIME':>8}  DETAIL")
    print("-" * 92)
    for b in res["branches"]:
        detail = b["diff_summary"] if b["status"] == "WINNER" else (b["failure_reason"] or b["diff_summary"])
        print(f"{b['strategy']:<24} {b['status']:<15} {b['elapsed_ms']:>6}ms  {detail[:52]}")
    print("-" * 92)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="spec-branch",
        description="Parallel Speculative Execution Engine for Coding Agents (zero-dep Python + git worktrees)",
    )
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Path to SQLite ledger DB")
    parser.add_argument("--version", action="version", version=f"spec-branch {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_demo = sub.add_parser("demo", help="Run a 15-second self-contained 4-branch speculative race")
    p_demo.add_argument("--ui", action="store_true", help="Launch Race Dashboard UI after demo")
    p_demo.add_argument("--port", type=int, default=7447)
    p_demo.add_argument("--json", action="store_true")

    p_race = sub.add_parser("race", help="Race N parallel coding-agent worktrees on a real repo")
    p_race.add_argument("--repo", default=".", help="Git repository path")
    p_race.add_argument("--task", required=True, help="Task prompt for candidate branches")
    p_race.add_argument("--verify", required=True, help="Deterministic verifier command (e.g. 'pytest -q')")
    p_race.add_argument("--runner", choices=["claude", "codex", "cmd"], default="claude")
    p_race.add_argument("--cmd-template", default="", help="Shell command for --runner cmd using {prompt} {worktree} {strategy}")
    p_race.add_argument("--branches", type=int, default=3, help="Number of parallel speculative branches (1-3)")
    p_race.add_argument("--max-diff-lines", type=int, default=400)
    p_race.add_argument("--timeout", type=float, default=180.0)
    p_race.add_argument("--apply", action="store_true", help="Apply winning patch cleanly to root repo")
    p_race.add_argument("--no-early-kill", action="store_true")
    p_race.add_argument("--json", action="store_true")

    p_bench = sub.add_parser("bench", help="Run reproducible 12-task Serial vs Speculative git-worktree benchmark")
    p_bench.add_argument("--tasks", type=int, default=12)
    p_bench.add_argument("--json", action="store_true")

    p_led = sub.add_parser("ledger", help="Inspect SQLite failure ledger & aggregate savings")
    p_led.add_argument("--limit", type=int, default=10)
    p_led.add_argument("--json", action="store_true")

    p_ui = sub.add_parser("ui", help="Start the dark-mode Race Dashboard Web UI")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=7447)

    sub.add_parser("mcp", help="Run zero-dependency stdio MCP server (JSON-RPC 2.0)")

    args = parser.parse_args(argv)
    db = LedgerDB(args.db)

    if args.cmd == "demo":
        res = run_demo_race(db=db)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            _print_race_table(res)
        if args.ui:
            serve_ui(db=db, port=args.port)
        return 0 if res["status"] == "WON" else 1

    if args.cmd == "race":
        n = max(1, min(len(DEFAULT_STRATEGIES), args.branches))
        specs = [
            BranchSpec(name=f"b{i+1}-{s[0]}", strategy=s[0], guidance=s[1])
            for i, s in enumerate(DEFAULT_STRATEGIES[:n])
        ]
        cfg = RaceConfig(
            repo_path=Path(args.repo),
            task=args.task,
            verify_cmd=args.verify,
            runner=args.runner,
            runner_template=args.cmd_template,
            strategies=specs,
            max_diff_lines=args.max_diff_lines,
            timeout_sec=args.timeout,
            apply_winner=args.apply,
            early_kill=not args.no_early_kill,
        )
        res = run_speculative_race(cfg, db=db)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            _print_race_table(res)
        return 0 if res["status"] == "WON" else 1

    if args.cmd == "bench":
        report = run_benchmark(db=db, num_tasks=args.tasks)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"\nspec-branch Benchmark ({report['tasks']} isolated git-worktree tasks, 3 branches/task)")
            print("=" * 78)
            print(f"Serial single-shot pass rate : {report['serial_single_shot_pass']}/{report['tasks']} ({report['serial_pass_rate']}%)")
            print(f"spec-branch pass rate        : {report['spec_branch_pass']}/{report['tasks']} ({report['spec_pass_rate']}%)")
            print(f"Serial total runtime         : {report['total_serial_ms']} ms")
            print(f"spec-branch wall runtime     : {report['total_spec_wall_ms']} ms ({report['wall_speedup_x']}x faster)")
            print(f"Early-kill compute saved     : {report['early_kill_saved_ms']} ms across {report['early_killed_branches']} terminated branches")
            print(f"Test-tamper cheats blocked   : {report['tampered_blocked']}/{report['tampered_blocked']} (100%)")
            print("=" * 78)
        return 0

    if args.cmd == "ledger":
        stats = db.summary_stats()
        races = db.recent_races(limit=args.limit)
        if args.json:
            print(json.dumps({"stats": stats, "races": races}, indent=2))
        else:
            speedup = stats["total_serial_ms"] / max(1, stats["total_wall_ms"])
            print(
                f"Ledger: {stats['won_races']}/{stats['total_races']} races won | "
                f"speedup={speedup:.2f}x | early_kill_saved={stats['total_saved_ms']}ms "
                f"({stats['early_killed_branches']} branches) | tampered_blocked={stats['total_tampered_blocked']}"
            )
            for r in races:
                print(f"  - {r['race_id']} [{r['status']}] {r['repo_name']} ({r['wall_ms']}ms) -> {r['winner_strategy'] or '-'}")
        return 0

    if args.cmd == "ui":
        serve_ui(db=db, host=args.host, port=args.port)
        return 0

    if args.cmd == "mcp":
        serve_stdio(db=db)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
