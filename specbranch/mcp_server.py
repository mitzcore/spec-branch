"""Zero-dependency stdio MCP server (JSON-RPC 2.0) for spec-branch."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .db import LedgerDB
from .engine import RaceConfig, run_speculative_race

TOOLS = [
    {
        "name": "spec_race",
        "description": (
            "Fork isolated git worktrees and race multiple coding-agent strategies in parallel "
            "against a deterministic verifier with SHA-256 immutable test protection and instant "
            "early-kill cancellation on first green."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "Absolute path to git repo"},
                "task": {"type": "string", "description": "Task description"},
                "verify_cmd": {"type": "string", "description": "Shell verification command (e.g. pytest -q)"},
                "runner": {
                    "type": "string",
                    "enum": ["claude", "codex", "cmd"],
                    "default": "claude",
                },
                "runner_template": {
                    "type": "string",
                    "description": "Required when runner='cmd'; supports {prompt}, {worktree}, {strategy}",
                },
                "apply_winner": {"type": "boolean", "default": False},
                "max_diff_lines": {"type": "integer", "default": 400},
                "timeout_sec": {"type": "number", "default": 180},
            },
            "required": ["repo_path", "task", "verify_cmd"],
        },
    },
    {
        "name": "spec_ledger",
        "description": "Return recent speculative branch races and aggregate speedup/early-kill/anti-cheat stats.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "spec_check_dead_ends",
        "description": "Look up previously failed strategies and anti-cheat blocks for a repo before starting a new fix.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Repository directory name"},
                "limit": {"type": "integer", "default": 8},
            },
            "required": ["repo_name"],
        },
    },
]


def handle_rpc_request(req: dict[str, Any], db: LedgerDB) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "spec-branch", "version": __version__},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "spec_ledger":
                payload = {
                    "stats": db.summary_stats(),
                    "races": db.recent_races(limit=int(args.get("limit", 10))),
                }
            elif name == "spec_check_dead_ends":
                payload = {
                    "repo_name": args["repo_name"],
                    "dead_ends": db.dead_ends_for_repo(
                        args["repo_name"], limit=int(args.get("limit", 8))
                    ),
                }
            elif name == "spec_race":
                cfg = RaceConfig(
                    repo_path=Path(args["repo_path"]),
                    task=args["task"],
                    verify_cmd=args["verify_cmd"],
                    runner=args.get("runner", "claude"),
                    runner_template=args.get("runner_template", ""),
                    apply_winner=bool(args.get("apply_winner", False)),
                    max_diff_lines=int(args.get("max_diff_lines", 400)),
                    timeout_sec=float(args.get("timeout_sec", 180.0)),
                )
                payload = run_speculative_race(cfg, db=db)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Unsupported method: {method}"},
    }


def serve_stdio(db: LedgerDB) -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_rpc_request(req, db)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
