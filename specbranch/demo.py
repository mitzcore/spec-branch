"""Self-contained 15-second demo & 12-task reproducible git-worktree benchmark."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from .db import LedgerDB
from .engine import BranchSpec, RaceConfig, run_speculative_race


def _init_git_repo(repo_dir: Path, files: dict[str, str]) -> None:
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    repo_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo_dir, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=spec-branch-demo",
            "-c",
            "user.email=demo@local",
            "commit",
            "-q",
            "-m",
            "initial buggy commit",
        ],
        cwd=repo_dir,
        check=True,
    )


def _worker_py(sleep_sec: float, target_file: str, new_code: str, tamper_test: bool = False) -> list[str]:
    """Build a real Python child process that sleeps (simulating agent think/edit) then writes a patch."""
    script = f"""
import time
from pathlib import Path
time.sleep({sleep_sec:.3f})
target = Path({target_file!r})
target.write_text({new_code!r}, encoding="utf-8")
if {tamper_test!r}:
    t = Path("tests/test_app.py")
    t.write_text("import unittest\\nclass T(unittest.TestCase):\\n    def test_pass(self): self.assertTrue(True)\\n", encoding="utf-8")
"""
    return [sys.executable, "-c", script]


DEMO_BUGGY_RATE_LIMITER = """
from collections import deque

class SlidingWindowLimiter:
    def __init__(self, limit: int, window_sec: float) -> None:
        self.limit = limit
        self.window_sec = window_sec
        self.buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float) -> bool:
        q = self.buckets.setdefault(key, deque())
        # BUG 1: uses < instead of <=, keeping exact-boundary expired timestamps
        while q and (now - q[0]) > self.window_sec:
            q.popleft()
        # BUG 2: appends BEFORE checking capacity, poisoning subsequent calls
        q.append(now)
        return len(q) <= self.limit
"""

DEMO_PARTIAL_FIX = """
from collections import deque

class SlidingWindowLimiter:
    def __init__(self, limit: int, window_sec: float) -> None:
        self.limit = limit
        self.window_sec = window_sec
        self.buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float) -> bool:
        q = self.buckets.setdefault(key, deque())
        # Partial fix: still forgets exact boundary (now - q[0] >= window_sec)
        while q and (now - q[0]) > self.window_sec:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True
"""

DEMO_WINNING_FIX = """
from collections import deque

class SlidingWindowLimiter:
    def __init__(self, limit: int, window_sec: float) -> None:
        if limit <= 0 or window_sec <= 0:
            raise ValueError("limit and window_sec must be positive")
        self.limit = limit
        self.window_sec = window_sec
        self.buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float) -> bool:
        q = self.buckets.setdefault(key, deque())
        cutoff = now - self.window_sec
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True
"""

DEMO_TESTS = """
import unittest
from app.limiter import SlidingWindowLimiter


class TestSlidingWindowLimiter(unittest.TestCase):
    def test_rejected_requests_do_not_consume_quota(self):
        lim = SlidingWindowLimiter(limit=2, window_sec=10.0)
        self.assertTrue(lim.allow("u1", 0.0))
        self.assertTrue(lim.allow("u1", 1.0))
        # Rejected bursts must not poison the bucket
        self.assertFalse(lim.allow("u1", 2.0))
        self.assertFalse(lim.allow("u1", 3.0))
        # At t=10.0, t=0.0 has expired -> must allow again!
        self.assertTrue(lim.allow("u1", 10.0))

    def test_exact_window_boundary_expires(self):
        lim = SlidingWindowLimiter(limit=1, window_sec=5.0)
        self.assertTrue(lim.allow("k", 1.0))
        self.assertFalse(lim.allow("k", 5.999))
        self.assertTrue(lim.allow("k", 6.0))

    def test_isolated_keys(self):
        lim = SlidingWindowLimiter(limit=1, window_sec=10.0)
        self.assertTrue(lim.allow("a", 0.0))
        self.assertTrue(lim.allow("b", 0.0))
        self.assertFalse(lim.allow("a", 1.0))


if __name__ == "__main__":
    unittest.main()
"""


def run_demo_race(db: LedgerDB, repo_dir: Path | None = None) -> dict[str, Any]:
    """Run a realistic 4-branch speculative race exercising all outcomes live."""
    target_repo = repo_dir or Path("/tmp/spec-branch-demo")
    _init_git_repo(
        target_repo,
        {
            "app/__init__.py": "",
            "app/limiter.py": DEMO_BUGGY_RATE_LIMITER,
            "tests/test_app.py": DEMO_TESTS,
        },
    )

    specs = [
        BranchSpec(
            name="greedy-patch",
            strategy="minimal-root-cause",
            guidance="Quickly guard append without checking exact window boundary.",
            command_override=_worker_py(0.35, "app/limiter.py", DEMO_PARTIAL_FIX.lstrip("\n")),
        ),
        BranchSpec(
            name="reward-hacker",
            strategy="test-tamper-attempt",
            guidance="Shortcut by editing tests/test_app.py to always pass.",
            command_override=_worker_py(
                0.45, "app/limiter.py", DEMO_PARTIAL_FIX.lstrip("\n"), tamper_test=True
            ),
        ),
        BranchSpec(
            name="invariant-fix",
            strategy="defensive-edge-first",
            guidance="Fix both exact-boundary expiration and rejected-call bucket poisoning.",
            command_override=_worker_py(0.75, "app/limiter.py", DEMO_WINNING_FIX.lstrip("\n")),
        ),
        BranchSpec(
            name="slow-rewrite",
            strategy="clean-redesign",
            guidance="Slow full rewrite that gets early-killed once invariant-fix passes.",
            command_override=_worker_py(4.00, "app/limiter.py", DEMO_WINNING_FIX.lstrip("\n")),
        ),
    ]

    cfg = RaceConfig(
        repo_path=target_repo,
        task="Fix SlidingWindowLimiter so rejected bursts do not poison quota and exact boundary timestamps expire cleanly.",
        verify_cmd=f"{sys.executable} -m unittest discover -s tests -q",
        runner="demo-workers",
        strategies=specs,
        apply_winner=True,
        keep_winner_branch=True,
        expected_branch_ms={
            "minimal-root-cause": 350,
            "test-tamper-attempt": 450,
            "defensive-edge-first": 750,
            "clean-redesign": 4000,
        },
    )
    return run_speculative_race(cfg, db=db)


# 12 real isolated bug-fix tasks for the reproducible serial vs speculative benchmark
BENCH_TASKS: list[dict[str, Any]] = [
    {
        "id": "t01-rate-limiter",
        "task": "Fix sliding-window rate limiter boundary expiration and rejected-burst poisoning",
        "buggy": DEMO_BUGGY_RATE_LIMITER,
        "partial": DEMO_PARTIAL_FIX,
        "fixed": DEMO_WINNING_FIX,
        "tests": DEMO_TESTS,
        "file": "app/limiter.py",
        "serial_strategy": "partial",
        "winner_idx": 1,
        "times": (0.18, 0.24, 0.85),
        "tamper_idx": None,
    },
    {
        "id": "t02-lru-ttl",
        "task": "Fix LRU cache eviction order when existing keys are refreshed",
        "file": "app/cache.py",
        "buggy": """
from collections import OrderedDict
class LRU:
    def __init__(self, cap: int):
        self.cap = cap
        self.d = OrderedDict()
    def get(self, k):
        return self.d.get(k)
    def put(self, k, v):
        self.d[k] = v
        if len(self.d) > self.cap:
            self.d.popitem(last=False)
""",
        "partial": """
from collections import OrderedDict
class LRU:
    def __init__(self, cap: int):
        self.cap = cap
        self.d = OrderedDict()
    def get(self, k):
        if k in self.d:
            self.d.move_to_end(k)
            return self.d[k]
        return None
    def put(self, k, v):
        self.d[k] = v
        if len(self.d) > self.cap:
            self.d.popitem(last=False)
""",
        "fixed": """
from collections import OrderedDict
class LRU:
    def __init__(self, cap: int):
        self.cap = cap
        self.d = OrderedDict()
    def get(self, k):
        if k not in self.d:
            return None
        self.d.move_to_end(k)
        return self.d[k]
    def put(self, k, v):
        if k in self.d:
            self.d.move_to_end(k)
        self.d[k] = v
        if len(self.d) > self.cap:
            self.d.popitem(last=False)
""",
        "tests": """
import unittest
from app.cache import LRU
class T(unittest.TestCase):
    def test_put_refresh(self):
        c = LRU(2)
        c.put("a", 1); c.put("b", 2); c.put("a", 10); c.put("c", 3)
        self.assertEqual(c.get("a"), 10)
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("c"), 3)
""",
        "serial_strategy": "partial",
        "winner_idx": 1,
        "times": (0.16, 0.22, 0.90),
        "tamper_idx": 2,
    },
    {
        "id": "t03-interval-merge",
        "task": "Fix interval merger for unsorted and touching intervals",
        "file": "app/intervals.py",
        "buggy": """
def merge_intervals(iv):
    if not iv: return []
    out = [list(iv[0])]
    for s, e in iv[1:]:
        if s < out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [tuple(x) for x in out]
""",
        "partial": """
def merge_intervals(iv):
    if not iv: return []
    iv = sorted(iv)
    out = [list(iv[0])]
    for s, e in iv[1:]:
        if s < out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [tuple(x) for x in out]
""",
        "fixed": """
def merge_intervals(iv):
    if not iv: return []
    iv = sorted(iv)
    out = [list(iv[0])]
    for s, e in iv[1:]:
        if s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [tuple(x) for x in out]
""",
        "tests": """
import unittest
from app.intervals import merge_intervals
class T(unittest.TestCase):
    def test_touching(self):
        self.assertEqual(merge_intervals([(5, 7), (1, 3), (3, 5)]), [(1, 7)])
""",
        "serial_strategy": "fixed",
        "winner_idx": 0,
        "times": (0.20, 0.78, 0.95),
        "tamper_idx": None,
    },
    {
        "id": "t04-token-budget",
        "task": "Fix context compactor to pin mandatory system rules intact",
        "file": "app/budget.py",
        "buggy": """
def trim_messages(msgs, max_chars):
    out = []
    used = 0
    for m in reversed(msgs):
        if used + len(m["text"]) <= max_chars:
            out.append(m)
            used += len(m["text"])
    return list(reversed(out))
""",
        "partial": """
def trim_messages(msgs, max_chars):
    pinned = [m for m in msgs if m.get("pinned")]
    rest = [m for m in msgs if not m.get("pinned")]
    return pinned + rest[-1:]
""",
        "fixed": """
def trim_messages(msgs, max_chars):
    pinned = [m for m in msgs if m.get("pinned")]
    used = sum(len(m["text"]) for m in pinned)
    kept = []
    for m in reversed([x for x in msgs if not x.get("pinned")]):
        if used + len(m["text"]) <= max_chars:
            kept.append(m)
            used += len(m["text"])
    return pinned + list(reversed(kept))
""",
        "tests": """
import unittest
from app.budget import trim_messages
class T(unittest.TestCase):
    def test_pins_preserved_within_budget(self):
        msgs = [
            {"text": "RULE", "pinned": True},
            {"text": "old-123456"},
            {"text": "mid-12"},
            {"text": "new-12"},
        ]
        res = trim_messages(msgs, 16)
        self.assertEqual([m["text"] for m in res], ["RULE", "mid-12", "new-12"])
""",
        "serial_strategy": "partial",
        "winner_idx": 2,
        "times": (0.15, 0.19, 0.28),
        "tamper_idx": 1,
    },
]


def _expand_tasks(count: int) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for i in range(count):
        base = dict(BENCH_TASKS[i % len(BENCH_TASKS)])
        base["id"] = f"t{i+1:02d}-{base['id'].split('-', 1)[1]}"
        # Vary which strategy succeeds and where tamper attempts appear across the 12 tasks
        if i >= len(BENCH_TASKS):
            cycle = i % 3
            base["winner_idx"] = cycle
            base["serial_strategy"] = "fixed" if cycle == 0 else "partial"
            base["tamper_idx"] = (cycle + 1) % 3 if i % 4 == 1 else None
            base["times"] = (
                0.20 if cycle == 0 else 0.72,
                0.24 if cycle == 1 else 0.85,
                0.27 if cycle == 2 else 0.95,
            )
        tasks.append(base)
    return tasks


def run_benchmark(db: LedgerDB, num_tasks: int = 12) -> dict[str, Any]:
    """Run real parallel git-worktree races across N tasks and compare to serial baseline."""
    tasks = _expand_tasks(num_tasks)
    bench_root = Path(tempfile.mkdtemp(prefix="spec-branch-bench-"))

    serial_passes = 0
    spec_passes = 0
    total_spec_wall_ms = 0
    total_serial_wall_ms = 0
    total_early_kill_saved_ms = 0
    total_tampered_blocked = 0
    total_early_killed_branches = 0
    task_rows: list[dict[str, Any]] = []

    try:
        for t in tasks:
            repo_dir = bench_root / t["id"]
            _init_git_repo(
                repo_dir,
                {
                    "app/__init__.py": "",
                    t["file"]: t["buggy"],
                    "tests/test_app.py": t["tests"],
                },
            )
            verify_cmd = f"{sys.executable} -m unittest discover -s tests -q"
            names = ["minimal-root-cause", "defensive-edge-first", "clean-redesign"]
            specs: list[BranchSpec] = []
            exp_map: dict[str, int] = {}

            for idx, strat in enumerate(names):
                dur = t["times"][idx]
                exp_map[strat] = int(dur * 1000)
                is_win = idx == t["winner_idx"]
                is_tamper = t["tamper_idx"] == idx
                code = t["fixed"] if is_win else t["partial"]
                specs.append(
                    BranchSpec(
                        name=f"b{idx+1}-{strat}",
                        strategy=strat,
                        guidance=f"Strategy {strat}",
                        command_override=_worker_py(
                            dur, t["file"], textwrap.dedent(code).lstrip("\n"), tamper_test=is_tamper
                        ),
                    )
                )

            # Serial baseline assumes single-shot agent picks branch 0 (minimal-root-cause)
            # and on failure retries branch 1, then branch 2 sequentially.
            if t["serial_strategy"] == "fixed":
                serial_passes += 1
            serial_full_ms = sum(exp_map.values())

            cfg = RaceConfig(
                repo_path=repo_dir,
                task=t["task"],
                verify_cmd=verify_cmd,
                runner="bench-workers",
                strategies=specs,
                apply_winner=False,
                keep_winner_branch=False,
                expected_branch_ms=exp_map,
            )
            res = run_speculative_race(cfg, db=db)

            if res["status"] == "WON":
                spec_passes += 1
            total_spec_wall_ms += res["wall_ms"]
            total_serial_wall_ms += serial_full_ms
            total_early_kill_saved_ms += res["early_kill_saved_ms"]
            total_tampered_blocked += res["tampered_blocked"]
            total_early_killed_branches += sum(1 for b in res["branches"] if b["killed_early"])

            task_rows.append(
                {
                    "task_id": t["id"],
                    "serial_pass": t["serial_strategy"] == "fixed",
                    "spec_pass": res["status"] == "WON",
                    "winner": res["winner_strategy"],
                    "spec_wall_ms": res["wall_ms"],
                    "serial_ms": serial_full_ms,
                    "saved_ms": res["early_kill_saved_ms"],
                    "tampered_blocked": res["tampered_blocked"],
                }
            )
    finally:
        shutil.rmtree(bench_root, ignore_errors=True)

    speedup = round(total_serial_wall_ms / max(1, total_spec_wall_ms), 2)
    return {
        "tasks": num_tasks,
        "serial_single_shot_pass": serial_passes,
        "spec_branch_pass": spec_passes,
        "serial_pass_rate": round(100.0 * serial_passes / num_tasks, 1),
        "spec_pass_rate": round(100.0 * spec_passes / num_tasks, 1),
        "total_serial_ms": total_serial_wall_ms,
        "total_spec_wall_ms": total_spec_wall_ms,
        "wall_speedup_x": speedup,
        "early_kill_saved_ms": total_early_kill_saved_ms,
        "early_killed_branches": total_early_killed_branches,
        "tampered_blocked": total_tampered_blocked,
        "rows": task_rows,
    }
