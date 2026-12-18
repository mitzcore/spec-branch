"""End-to-end tests for spec-branch parallel worktrees, early-kill, anti-cheat, ledger, and MCP."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from specbranch.db import LedgerDB
from specbranch.demo import run_benchmark, run_demo_race
from specbranch.engine import BranchSpec, RaceConfig, run_speculative_race
from specbranch.mcp_server import handle_rpc_request


class TestSpecBranch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "ledger.db"
        self.db = LedgerDB(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_demo_race_exercises_winner_early_kill_and_anti_cheat(self) -> None:
        repo_dir = Path(self.tmp.name) / "demo-repo"
        res = run_demo_race(self.db, repo_dir=repo_dir)
        self.assertEqual(res["status"], "WON")
        self.assertEqual(res["winner_strategy"], "defensive-edge-first")
        self.assertTrue(res["applied"])
        self.assertEqual(res["tampered_blocked"], 1)

        by_strat = {b["strategy"]: b for b in res["branches"]}
        self.assertEqual(by_strat["minimal-root-cause"]["status"], "FAILED_VERIFY")
        self.assertEqual(by_strat["test-tamper-attempt"]["status"], "TAMPERED")
        self.assertEqual(by_strat["defensive-edge-first"]["status"], "WINNER")
        self.assertEqual(by_strat["clean-redesign"]["status"], "KILLED_EARLY")
        self.assertTrue(by_strat["clean-redesign"]["killed_early"])
        # Slow 4.0s branch must have been terminated well before 2.5s
        self.assertLess(by_strat["clean-redesign"]["elapsed_ms"], 2500)
        self.assertGreater(res["early_kill_saved_ms"], 1500)

        # Dead ends from this race should be persisted in SQLite ledger
        dead_ends = self.db.dead_ends_for_repo(repo_dir.name)
        statuses = {d["status"] for d in dead_ends}
        self.assertIn("TAMPERED", statuses)
        self.assertIn("FAILED_VERIFY", statuses)

    def test_diff_size_guardrail_blocks_massive_rewrite(self) -> None:
        repo_dir = Path(self.tmp.name) / "diff-repo"
        run_demo_race(self.db, repo_dir=repo_dir)  # initializes clean repo with applied fix

        big_writer = [
            sys.executable,
            "-c",
            "from pathlib import Path; Path('app/limiter.py').write_text('# pad\\n' * 120 + Path('app/limiter.py').read_text())",
        ]
        cfg = RaceConfig(
            repo_path=repo_dir,
            task="Try huge rewrite",
            verify_cmd=f"{sys.executable} -m unittest discover -s tests -q",
            runner="cmd",
            strategies=[BranchSpec("b1", "huge-rewrite", "pad", command_override=big_writer)],
            max_diff_lines=20,
            keep_winner_branch=False,
        )
        res = run_speculative_race(cfg, db=self.db)
        self.assertEqual(res["status"], "FAILED")
        self.assertEqual(res["branches"][0]["status"], "DIFF_TOO_LARGE")

    def test_mcp_stdio_rpc_lifecycle(self) -> None:
        init = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, self.db)
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "spec-branch")

        lst = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, self.db)
        assert lst is not None
        names = [t["name"] for t in lst["result"]["tools"]]
        self.assertEqual(names, ["spec_race", "spec_ledger", "spec_check_dead_ends"])

        call = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "spec_ledger", "arguments": {"limit": 5}},
            },
            self.db,
        )
        assert call is not None
        self.assertFalse(call["result"]["isError"])
        body = json.loads(call["result"]["content"][0]["text"])
        self.assertIn("stats", body)

    def test_benchmark_12_tasks(self) -> None:
        report = run_benchmark(self.db, num_tasks=12)
        self.assertEqual(report["tasks"], 12)
        self.assertEqual(report["spec_branch_pass"], 12)
        self.assertGreater(report["spec_pass_rate"], report["serial_pass_rate"])
        self.assertGreater(report["wall_speedup_x"], 2.0)
        self.assertGreater(report["early_killed_branches"], 0)
        self.assertGreater(report["tampered_blocked"], 0)


if __name__ == "__main__":
    unittest.main()
