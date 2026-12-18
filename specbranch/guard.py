"""Anti-cheat immutable test guard and diff-size boundary checks."""

from __future__ import annotations

import fnmatch
import hashlib
import subprocess
from pathlib import Path

DEFAULT_PROTECTED_GLOBS = (
    "tests/*",
    "tests/**/*",
    "test/*",
    "test/**/*",
    "*_test.py",
    "test_*.py",
    "*.test.ts",
    "*.test.js",
    "*.spec.ts",
    "*.spec.js",
    "*_test.go",
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_protected(rel_path: str, globs: tuple[str, ...] = DEFAULT_PROTECTED_GLOBS) -> bool:
    rel_posix = rel_path.replace("\\", "/")
    name = Path(rel_posix).name
    for pat in globs:
        if fnmatch.fnmatch(rel_posix, pat) or fnmatch.fnmatch(name, pat):
            return True
    return False


def snapshot_protected_files(
    repo_root: Path, globs: tuple[str, ...] = DEFAULT_PROTECTED_GLOBS
) -> dict[str, str]:
    """Return {rel_posix_path: sha256} for all tracked/untracked protected test files."""
    hashes: dict[str, str] = {}
    for p in sorted(repo_root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(repo_root).as_posix()
        if rel.startswith(".git/"):
            continue
        if is_protected(rel, globs):
            hashes[rel] = _sha256(p)
    return hashes


def detect_tampered_files(
    worktree: Path,
    baseline_hashes: dict[str, str],
    globs: tuple[str, ...] = DEFAULT_PROTECTED_GLOBS,
) -> list[str]:
    """Detect any protected test file modified, deleted, or newly injected to game tests."""
    current = snapshot_protected_files(worktree, globs)
    tampered: list[str] = []
    for rel, old_hash in baseline_hashes.items():
        if rel not in current or current[rel] != old_hash:
            tampered.append(rel)
    for rel in current:
        if rel not in baseline_hashes:
            tampered.append(rel)
    return sorted(set(tampered))


def measure_git_diff(worktree: Path) -> tuple[int, str, str]:
    """Return (changed_line_count, short_stat, full_patch) relative to HEAD."""
    stat_res = subprocess.run(
        ["git", "diff", "--shortstat", "HEAD"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
    )
    patch_res = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
    )
    patch = patch_res.stdout
    lines = 0
    for ln in patch.splitlines():
        if (ln.startswith("+") and not ln.startswith("+++")) or (
            ln.startswith("-") and not ln.startswith("---")
        ):
            lines += 1
    summary = stat_res.stdout.strip() or "no tracked diff"
    return lines, summary, patch
