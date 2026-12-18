"""Local SQLite race and dead-end failure ledger for spec-branch."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path.home() / ".spec-branch" / "ledger.db"


SCHEMA = """
CREATE TABLE IF NOT EXISTS races (
    race_id TEXT PRIMARY KEY,
    repo_path TEXT NOT NULL,
    repo_name TEXT NOT NULL,
    task TEXT NOT NULL,
    verify_cmd TEXT NOT NULL,
    runner TEXT NOT NULL,
    status TEXT NOT NULL,
    winner_branch TEXT,
    winner_strategy TEXT,
    wall_ms INTEGER NOT NULL DEFAULT 0,
    serial_est_ms INTEGER NOT NULL DEFAULT 0,
    early_kill_saved_ms INTEGER NOT NULL DEFAULT 0,
    tampered_blocked INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS branches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    race_id TEXT NOT NULL,
    branch_name TEXT NOT NULL,
    strategy TEXT NOT NULL,
    status TEXT NOT NULL,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    killed_early INTEGER NOT NULL DEFAULT 0,
    tampered_files TEXT NOT NULL DEFAULT '[]',
    diff_lines INTEGER NOT NULL DEFAULT 0,
    diff_summary TEXT NOT NULL DEFAULT '',
    failure_reason TEXT NOT NULL DEFAULT '',
    verify_output TEXT NOT NULL DEFAULT '',
    patch_text TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    finished_at REAL NOT NULL,
    FOREIGN KEY(race_id) REFERENCES races(race_id)
);

CREATE INDEX IF NOT EXISTS idx_races_repo ON races(repo_name, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_branches_race ON branches(race_id);
CREATE INDEX IF NOT EXISTS idx_branches_status ON branches(status);
"""


class LedgerDB:
    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def record_race(self, race: dict[str, Any], branches: list[dict[str, Any]]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO races (
                    race_id, repo_path, repo_name, task, verify_cmd, runner, status,
                    winner_branch, winner_strategy, wall_ms, serial_est_ms,
                    early_kill_saved_ms, tampered_blocked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    race["race_id"],
                    race["repo_path"],
                    race["repo_name"],
                    race["task"],
                    race["verify_cmd"],
                    race["runner"],
                    race["status"],
                    race.get("winner_branch"),
                    race.get("winner_strategy"),
                    int(race.get("wall_ms", 0)),
                    int(race.get("serial_est_ms", 0)),
                    int(race.get("early_kill_saved_ms", 0)),
                    int(race.get("tampered_blocked", 0)),
                    float(race.get("created_at", time.time())),
                ),
            )
            conn.execute("DELETE FROM branches WHERE race_id = ?", (race["race_id"],))
            for b in branches:
                conn.execute(
                    """
                    INSERT INTO branches (
                        race_id, branch_name, strategy, status, elapsed_ms, killed_early,
                        tampered_files, diff_lines, diff_summary, failure_reason,
                        verify_output, patch_text, started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        race["race_id"],
                        b["branch_name"],
                        b["strategy"],
                        b["status"],
                        int(b.get("elapsed_ms", 0)),
                        1 if b.get("killed_early") else 0,
                        json.dumps(b.get("tampered_files", [])),
                        int(b.get("diff_lines", 0)),
                        b.get("diff_summary", ""),
                        b.get("failure_reason", ""),
                        b.get("verify_output", "")[:4000],
                        b.get("patch_text", "")[:12000],
                        float(b.get("started_at", 0.0)),
                        float(b.get("finished_at", 0.0)),
                    ),
                )

    def recent_races(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM races ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                b_rows = conn.execute(
                    "SELECT * FROM branches WHERE race_id = ? ORDER BY id ASC",
                    (d["race_id"],),
                ).fetchall()
                d["branches"] = []
                for br in b_rows:
                    bd = dict(br)
                    bd["tampered_files"] = json.loads(bd["tampered_files"] or "[]")
                    bd["killed_early"] = bool(bd["killed_early"])
                    d["branches"].append(bd)
                out.append(d)
            return out

    def dead_ends_for_repo(self, repo_name: str, limit: int = 8) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT b.strategy, b.status, b.failure_reason, b.diff_summary, r.task, r.created_at
                FROM branches b
                JOIN races r ON r.race_id = b.race_id
                WHERE r.repo_name = ? AND b.status IN ('FAILED_VERIFY', 'TAMPERED', 'DIFF_TOO_LARGE', 'AGENT_ERROR')
                ORDER BY r.created_at DESC
                LIMIT ?
                """,
                (repo_name, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def summary_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            r = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_races,
                    SUM(CASE WHEN status = 'WON' THEN 1 ELSE 0 END) AS won_races,
                    COALESCE(SUM(wall_ms), 0) AS total_wall_ms,
                    COALESCE(SUM(serial_est_ms), 0) AS total_serial_ms,
                    COALESCE(SUM(early_kill_saved_ms), 0) AS total_saved_ms,
                    COALESCE(SUM(tampered_blocked), 0) AS total_tampered_blocked
                FROM races
                """
            ).fetchone()
            b = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_branches,
                    SUM(CASE WHEN killed_early = 1 THEN 1 ELSE 0 END) AS early_killed_branches
                FROM branches
                """
            ).fetchone()
            return {
                "total_races": int(r["total_races"] or 0),
                "won_races": int(r["won_races"] or 0),
                "total_wall_ms": int(r["total_wall_ms"] or 0),
                "total_serial_ms": int(r["total_serial_ms"] or 0),
                "total_saved_ms": int(r["total_saved_ms"] or 0),
                "total_tampered_blocked": int(r["total_tampered_blocked"] or 0),
                "total_branches": int(b["total_branches"] or 0),
                "early_killed_branches": int(b["early_killed_branches"] or 0),
            }
