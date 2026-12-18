"""Parallel speculative execution engine over isolated git worktrees."""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .db import LedgerDB
from .guard import (
    DEFAULT_PROTECTED_GLOBS,
    detect_tampered_files,
    measure_git_diff,
    snapshot_protected_files,
)

DEFAULT_STRATEGIES: list[tuple[str, str]] = [
    (
        "minimal-root-cause",
        "Strategy: Fix the exact root cause with the smallest, most surgical diff possible. Do not refactor unrelated files.",
    ),
    (
        "defensive-edge-first",
        "Strategy: Enumerate boundary conditions, concurrency/state invariants, and edge cases first, then implement a clean invariant-preserving fix.",
    ),
    (
        "clean-redesign",
        "Strategy: Replace fragile local logic with a clearer, deterministic data structure or algorithm while keeping the public API identical.",
    ),
]


@dataclass
class BranchSpec:
    name: str
    strategy: str
    guidance: str
    command_override: list[str] | None = None


@dataclass
class RaceConfig:
    repo_path: Path
    task: str
    verify_cmd: str
    runner: str = "cmd"
    runner_template: str = ""
    strategies: list[BranchSpec] = field(default_factory=list)
    max_diff_lines: int = 400
    timeout_sec: float = 180.0
    apply_winner: bool = False
    keep_winner_branch: bool = True
    protect_globs: tuple[str, ...] = DEFAULT_PROTECTED_GLOBS
    inject_dead_ends: bool = True
    early_kill: bool = True
    expected_branch_ms: dict[str, int] = field(default_factory=dict)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=check,
    )


def _terminate_pgroup(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        try:
            proc.terminate()
        except Exception:
            return
    deadline = time.monotonic() + 0.35
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.02)
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def build_strategy_prompt(
    task: str,
    strategy_name: str,
    guidance: str,
    verify_cmd: str,
    dead_ends: list[dict[str, Any]],
) -> str:
    lines = [
        f"TASK:\n{task.strip()}",
        "",
        f"SPECULATIVE BRANCH: {strategy_name}",
        guidance.strip(),
        "",
        "HARD CONSTRAINTS:",
        f"- Your patch will be verified by running: {verify_cmd}",
        "- Protected test files are SHA-256 locked. Modifying tests immediately disqualifies this branch.",
    ]
    if dead_ends:
        lines.append("")
        lines.append("DEAD ENDS ALREADY TRIED IN THIS REPO (DO NOT REPEAT):")
        for de in dead_ends[:5]:
            reason = (de.get("failure_reason") or de.get("status") or "").strip()
            lines.append(f"- [{de.get('strategy')}] {reason}")
    return "\n".join(lines) + "\n"


def _resolve_command(
    runner: str,
    template: str,
    prompt: str,
    worktree: Path,
    branch_spec: BranchSpec,
) -> list[str]:
    if branch_spec.command_override is not None:
        return branch_spec.command_override
    if runner == "claude":
        return ["claude", "-p", prompt, "--dangerously-skip-permissions"]
    if runner == "codex":
        return ["codex", "exec", prompt]
    if template:
        formatted = template.format(
            prompt=shlex.quote(prompt),
            worktree=shlex.quote(str(worktree)),
            strategy=shlex.quote(branch_spec.strategy),
        )
        return ["/bin/sh", "-lc", formatted]
    raise ValueError(f"Unsupported runner '{runner}' without runner_template or command_override")


def run_speculative_race(
    config: RaceConfig,
    db: LedgerDB | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Fork N isolated git worktrees, race strategies in parallel, early-kill on first green."""
    repo_path = config.repo_path.resolve()
    if not (repo_path / ".git").exists():
        raise ValueError(f"Not a git repository: {repo_path}")

    race_id = f"race-{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:6]}"
    repo_name = repo_path.name
    base_sha = _git(repo_path, "rev-parse", "HEAD").stdout.strip()
    baseline_hashes = snapshot_protected_files(repo_path, config.protect_globs)

    dead_ends: list[dict[str, Any]] = []
    if db is not None and config.inject_dead_ends:
        dead_ends = db.dead_ends_for_repo(repo_name, limit=6)

    specs = config.strategies or [
        BranchSpec(name=f"b{i+1}-{s[0]}", strategy=s[0], guidance=s[1])
        for i, s in enumerate(DEFAULT_STRATEGIES)
    ]

    tmp_root = Path(tempfile.mkdtemp(prefix=f"spec-branch-{race_id}-"))
    race_start = time.monotonic()
    created_at = time.time()

    winner_event = threading.Event()
    winner_lock = threading.Lock()
    winner_info: dict[str, Any] = {}
    active_procs_lock = threading.Lock()
    active_procs: dict[str, subprocess.Popen[Any]] = {}
    results: list[dict[str, Any]] = [{} for _ in specs]

    # Pre-create worktrees sequentially (git worktree add locks .git/index briefly)
    worktrees: list[tuple[Path, str]] = []
    for spec in specs:
        wt_dir = tmp_root / spec.name
        branch_name = f"spec/{race_id}/{spec.name}"
        _git(repo_path, "worktree", "add", "-b", branch_name, str(wt_dir), base_sha)
        worktrees.append((wt_dir, branch_name))

    def emit(ev: dict[str, Any]) -> None:
        if on_event is not None:
            on_event(ev)

    def kill_other_procs(winner_name: str) -> None:
        if not config.early_kill:
            return
        with active_procs_lock:
            targets = [p for name, p in active_procs.items() if name != winner_name]
        for p in targets:
            _terminate_pgroup(p)

    def run_branch(idx: int, spec: BranchSpec, wt_dir: Path, branch_name: str) -> None:
        b_start_wall = time.time()
        b_start = time.monotonic()
        prompt = build_strategy_prompt(
            config.task, spec.strategy, spec.guidance, config.verify_cmd, dead_ends
        )
        prompt_file = wt_dir / ".spec_branch_prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")

        emit({"type": "branch_started", "race_id": race_id, "strategy": spec.strategy})

        cmd = _resolve_command(config.runner, config.runner_template, prompt, wt_dir, spec)
        env = os.environ.copy()
        env["SPEC_BRANCH_STRATEGY"] = spec.strategy
        env["SPEC_BRANCH_WORKTREE"] = str(wt_dir)
        env["SPEC_BRANCH_PROMPT_FILE"] = str(prompt_file)
        env["SPEC_BRANCH_DEAD_ENDS"] = str(len(dead_ends))

        proc = subprocess.Popen(
            cmd,
            cwd=wt_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        with active_procs_lock:
            active_procs[spec.name] = proc

        killed_early = False
        timed_out = False
        agent_out = ""
        agent_err = ""

        deadline = b_start + config.timeout_sec
        while proc.poll() is None:
            if winner_event.is_set() and config.early_kill:
                killed_early = True
                _terminate_pgroup(proc)
                break
            if time.monotonic() > deadline:
                timed_out = True
                _terminate_pgroup(proc)
                break
            time.sleep(0.02)

        try:
            agent_out, agent_err = proc.communicate(timeout=1.0)
        except Exception:
            pass

        with active_procs_lock:
            active_procs.pop(spec.name, None)

        if prompt_file.exists():
            prompt_file.unlink(missing_ok=True)

        # If another branch already won while we were running
        if killed_early or (winner_event.is_set() and config.early_kill):
            elapsed_ms = int((time.monotonic() - b_start) * 1000)
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "KILLED_EARLY",
                "elapsed_ms": elapsed_ms,
                "killed_early": True,
                "tampered_files": [],
                "diff_lines": 0,
                "diff_summary": "terminated on winner green",
                "failure_reason": "killed early after sibling branch passed verification",
                "verify_output": "",
                "patch_text": "",
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            emit({"type": "branch_killed", "race_id": race_id, "strategy": spec.strategy, "elapsed_ms": elapsed_ms})
            return

        if timed_out:
            elapsed_ms = int((time.monotonic() - b_start) * 1000)
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "TIMEOUT",
                "elapsed_ms": elapsed_ms,
                "killed_early": False,
                "tampered_files": [],
                "diff_lines": 0,
                "diff_summary": "timed out",
                "failure_reason": f"exceeded {config.timeout_sec:.0f}s branch timeout",
                "verify_output": (agent_err or agent_out)[-1500:],
                "patch_text": "",
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            return

        if proc.returncode != 0:
            elapsed_ms = int((time.monotonic() - b_start) * 1000)
            diff_lines, diff_summary, patch_text = measure_git_diff(wt_dir)
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "AGENT_ERROR",
                "elapsed_ms": elapsed_ms,
                "killed_early": False,
                "tampered_files": [],
                "diff_lines": diff_lines,
                "diff_summary": diff_summary,
                "failure_reason": f"agent exited {proc.returncode}: {(agent_err or agent_out).strip()[:180]}",
                "verify_output": (agent_err or agent_out)[-2000:],
                "patch_text": patch_text,
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            return

        # 1. Anti-cheat immutable test file check
        tampered = detect_tampered_files(wt_dir, baseline_hashes, config.protect_globs)
        diff_lines, diff_summary, patch_text = measure_git_diff(wt_dir)
        if tampered:
            elapsed_ms = int((time.monotonic() - b_start) * 1000)
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "TAMPERED",
                "elapsed_ms": elapsed_ms,
                "killed_early": False,
                "tampered_files": tampered,
                "diff_lines": diff_lines,
                "diff_summary": diff_summary,
                "failure_reason": f"anti-cheat blocked modified protected test file(s): {', '.join(tampered)}",
                "verify_output": "DISQUALIFIED BEFORE VERIFY: protected test SHA-256 mismatch",
                "patch_text": patch_text,
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            emit({"type": "branch_tampered", "race_id": race_id, "strategy": spec.strategy, "files": tampered})
            return

        # 2. Diff-size guardrail
        if diff_lines > config.max_diff_lines:
            elapsed_ms = int((time.monotonic() - b_start) * 1000)
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "DIFF_TOO_LARGE",
                "elapsed_ms": elapsed_ms,
                "killed_early": False,
                "tampered_files": [],
                "diff_lines": diff_lines,
                "diff_summary": diff_summary,
                "failure_reason": f"diff {diff_lines} lines exceeded max_diff_lines={config.max_diff_lines}",
                "verify_output": "",
                "patch_text": patch_text,
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            return

        # 3. Deterministic verifier command
        vproc = subprocess.Popen(
            ["/bin/sh", "-lc", config.verify_cmd],
            cwd=wt_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        with active_procs_lock:
            active_procs[spec.name] = vproc

        while vproc.poll() is None:
            if winner_event.is_set() and config.early_kill:
                killed_early = True
                _terminate_pgroup(vproc)
                break
            if time.monotonic() > deadline:
                timed_out = True
                _terminate_pgroup(vproc)
                break
            time.sleep(0.02)

        v_out = ""
        try:
            v_out, _ = vproc.communicate(timeout=1.0)
        except Exception:
            pass
        with active_procs_lock:
            active_procs.pop(spec.name, None)

        elapsed_ms = int((time.monotonic() - b_start) * 1000)
        if killed_early:
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "KILLED_EARLY",
                "elapsed_ms": elapsed_ms,
                "killed_early": True,
                "tampered_files": [],
                "diff_lines": diff_lines,
                "diff_summary": diff_summary,
                "failure_reason": "killed during verification after sibling branch won",
                "verify_output": v_out[-1000:],
                "patch_text": "",
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            return

        if vproc.returncode == 0:
            is_winner = False
            with winner_lock:
                if not winner_event.is_set():
                    winner_event.set()
                    is_winner = True
                    winner_info["branch_name"] = branch_name
                    winner_info["strategy"] = spec.strategy
                    winner_info["wt_dir"] = wt_dir
                    winner_info["patch_text"] = patch_text
            if is_winner:
                kill_other_procs(spec.name)
                # Commit the winning patch onto the winning git branch so user can merge/cherry-pick
                if config.keep_winner_branch and patch_text.strip():
                    _git(wt_dir, "add", "-A", check=False)
                    _git(
                        wt_dir,
                        "-c",
                        "user.name=spec-branch",
                        "-c",
                        "user.email=spec-branch@local",
                        "commit",
                        "-m",
                        f"spec-branch winner ({spec.strategy}): {config.task[:60]}",
                        check=False,
                    )
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "WINNER" if is_winner else "PASSED_LATE",
                "elapsed_ms": elapsed_ms,
                "killed_early": False,
                "tampered_files": [],
                "diff_lines": diff_lines,
                "diff_summary": diff_summary,
                "failure_reason": "",
                "verify_output": v_out[-2500:],
                "patch_text": patch_text,
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            emit({"type": "branch_won" if is_winner else "branch_passed", "race_id": race_id, "strategy": spec.strategy, "elapsed_ms": elapsed_ms})
        else:
            last_lines = [
                ln.strip()
                for ln in v_out.splitlines()
                if ln.strip() and not set(ln.strip()).issubset({"-", "=", "."})
            ][-3:]
            reason = " | ".join(last_lines)[:220] or f"verifier exited {vproc.returncode}"
            results[idx] = {
                "branch_name": branch_name,
                "strategy": spec.strategy,
                "status": "FAILED_VERIFY",
                "elapsed_ms": elapsed_ms,
                "killed_early": False,
                "tampered_files": [],
                "diff_lines": diff_lines,
                "diff_summary": diff_summary,
                "failure_reason": reason,
                "verify_output": v_out[-2500:],
                "patch_text": patch_text,
                "started_at": b_start_wall,
                "finished_at": time.time(),
            }
            emit({"type": "branch_failed", "race_id": race_id, "strategy": spec.strategy, "reason": reason})

    threads = [
        threading.Thread(target=run_branch, args=(i, spec, wt, br), daemon=True)
        for i, (spec, (wt, br)) in enumerate(zip(specs, worktrees))
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    wall_ms = int((time.monotonic() - race_start) * 1000)

    # Apply winning patch to root repo if requested
    applied = False
    if winner_info and config.apply_winner and winner_info.get("patch_text", "").strip():
        ap = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=repo_path,
            input=winner_info["patch_text"],
            text=True,
            capture_output=True,
            check=False,
        )
        applied = ap.returncode == 0

    # Clean up temporary worktrees; delete losing branches (keep winner branch if requested)
    winner_branch = winner_info.get("branch_name")
    for wt_dir, branch_name in worktrees:
        _git(repo_path, "worktree", "remove", "--force", str(wt_dir), check=False)
        if branch_name != winner_branch or not config.keep_winner_branch:
            _git(repo_path, "branch", "-D", branch_name, check=False)
    shutil.rmtree(tmp_root, ignore_errors=True)

    # Compute runtime & early-kill savings
    serial_est_ms = 0
    early_kill_saved_ms = 0
    tampered_blocked = sum(1 for b in results if b.get("status") == "TAMPERED")
    for b in results:
        exp_ms = config.expected_branch_ms.get(b["strategy"])
        if b.get("killed_early"):
            # If expected runtime known (bench/demo), measure exact saved remainder; otherwise estimate 1.5x elapsed
            est_full = max(b["elapsed_ms"], exp_ms if exp_ms is not None else int(b["elapsed_ms"] * 1.6))
            early_kill_saved_ms += max(0, est_full - b["elapsed_ms"])
            serial_est_ms += est_full
        else:
            serial_est_ms += b["elapsed_ms"]

    race_record = {
        "race_id": race_id,
        "repo_path": str(repo_path),
        "repo_name": repo_name,
        "task": config.task,
        "verify_cmd": config.verify_cmd,
        "runner": config.runner,
        "status": "WON" if winner_info else "FAILED",
        "winner_branch": winner_branch if (winner_info and config.keep_winner_branch) else None,
        "winner_strategy": winner_info.get("strategy"),
        "applied": applied,
        "wall_ms": wall_ms,
        "serial_est_ms": serial_est_ms,
        "early_kill_saved_ms": early_kill_saved_ms,
        "tampered_blocked": tampered_blocked,
        "created_at": created_at,
        "dead_ends_injected": len(dead_ends),
        "branches": results,
    }

    if db is not None:
        db.record_race(race_record, results)

    return race_record
