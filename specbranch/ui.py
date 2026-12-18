"""Zero-build dark-mode Speculative Race & Failure-Ledger Web UI."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .db import LedgerDB
from .demo import run_demo_race

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>spec-branch — Speculative Execution Engine</title>
<style>
  :root {
    --bg: #0b0e14;
    --panel: #121722;
    --panel2: #171e2c;
    --border: #242e42;
    --text: #e6edf7;
    --muted: #8b9bb4;
    --green: #22c55e;
    --green-dim: rgba(34,197,94,.16);
    --amber: #f59e0b;
    --amber-dim: rgba(245,158,11,.15);
    --red: #ef4444;
    --red-dim: rgba(239,68,68,.16);
    --blue: #38bdf8;
    --blue-dim: rgba(56,189,248,.15);
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font-family: var(--sans); line-height: 1.45;
  }
  .wrap { max-width: 1180px; margin: 0 auto; padding: 24px; }
  header {
    display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 20px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .badge {
    font-family: var(--mono); font-size: 11px; padding: 3px 8px;
    border-radius: 999px; background: var(--blue-dim); color: var(--blue);
    border: 1px solid rgba(56,189,248,.35);
  }
  h1 { margin: 0; font-size: 20px; letter-spacing: -0.02em; font-family: var(--mono); }
  .sub { color: var(--muted); font-size: 13px; margin-top: 2px; }
  button.primary {
    background: var(--green); color: #052e16; border: none; font-weight: 700;
    padding: 9px 15px; border-radius: 8px; cursor: pointer; font-size: 13px;
  }
  button.primary:disabled { opacity: .6; cursor: wait; }
  .stats {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 22px;
  }
  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 16px;
  }
  .card .k { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
  .card .v { font-family: var(--mono); font-size: 24px; font-weight: 700; margin-top: 4px; }
  .card .v.green { color: var(--green); }
  .card .v.amber { color: var(--amber); }
  .card .v.red { color: var(--red); }
  .card .v.blue { color: var(--blue); }
  .race {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 12px; padding: 18px; margin-bottom: 18px;
  }
  .race-head {
    display: flex; justify-content: space-between; align-items: flex-start;
    gap: 12px; margin-bottom: 14px;
  }
  .race-title { font-size: 15px; font-weight: 600; }
  .race-meta { font-family: var(--mono); font-size: 12px; color: var(--muted); margin-top: 4px; }
  .tracks { display: flex; flex-direction: column; gap: 10px; }
  .track {
    display: grid; grid-template-columns: 210px 1fr 145px; align-items: center; gap: 12px;
    background: var(--panel2); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
  }
  .strat { font-family: var(--mono); font-size: 13px; font-weight: 600; }
  .reason { font-size: 11px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .bar-wrap { position: relative; height: 22px; background: #0c1018; border-radius: 5px; overflow: hidden; border: 1px solid #1e2738; }
  .bar { height: 100%; border-radius: 4px; display: flex; align-items: center; padding-left: 8px; font-family: var(--mono); font-size: 11px; font-weight: 600; white-space: nowrap; }
  .bar.WINNER { background: linear-gradient(90deg, #16a34a, #22c55e); color: #052e16; }
  .bar.KILLED_EARLY { background: repeating-linear-gradient(45deg, #b45309, #b45309 8px, #d97706 8px, #d97706 16px); color: #fff; }
  .bar.TAMPERED { background: #dc2626; color: #fff; }
  .bar.FAILED_VERIFY, .bar.AGENT_ERROR, .bar.DIFF_TOO_LARGE { background: #475569; color: #e2e8f0; }
  .pill {
    font-family: var(--mono); font-size: 11px; font-weight: 700; text-align: center;
    padding: 4px 8px; border-radius: 6px;
  }
  .pill.WINNER { background: var(--green-dim); color: var(--green); border: 1px solid rgba(34,197,94,.4); }
  .pill.KILLED_EARLY { background: var(--amber-dim); color: var(--amber); border: 1px solid rgba(245,158,11,.4); }
  .pill.TAMPERED { background: var(--red-dim); color: var(--red); border: 1px solid rgba(239,68,68,.45); }
  .pill.FAILED_VERIFY, .pill.AGENT_ERROR { background: rgba(148,163,184,.12); color: #cbd5e1; border: 1px solid #334155; }
  pre.patch {
    margin: 12px 0 0; padding: 12px; background: #090c12; border: 1px solid var(--border);
    border-radius: 8px; font-family: var(--mono); font-size: 11.5px; color: #cbd5e1;
    overflow-x: auto; max-height: 220px;
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div>
        <h1>spec-branch <span class="badge">PARALLEL WORKTREE ENGINE</span></h1>
        <div class="sub">Speculative execution for coding agents · SHA-256 anti-cheat test lock · instant early-kill · SQLite failure ledger</div>
      </div>
    </div>
    <button id="runBtn" class="primary" onclick="runDemo()">Run Live 4-Branch Race</button>
  </header>

  <div class="stats" id="stats"></div>
  <div id="races"></div>
</div>

<script>
function esc(s) {
  return String(s || "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
}
async function load() {
  const res = await fetch("/api/state");
  const data = await res.json();
  const s = data.stats;
  const speedup = s.total_wall_ms > 0 ? (s.total_serial_ms / s.total_wall_ms).toFixed(2) + "x" : "—";
  document.getElementById("stats").innerHTML = `
    <div class="card"><div class="k">Races Won</div><div class="v green">${s.won_races}/${s.total_races}</div></div>
    <div class="card"><div class="k">Wall Speedup</div><div class="v blue">${speedup}</div></div>
    <div class="card"><div class="k">Early-Kill Saved</div><div class="v amber">${(s.total_saved_ms/1000).toFixed(2)}s (${s.early_killed_branches} killed)</div></div>
    <div class="card"><div class="k">Test Tampers Blocked</div><div class="v red">${s.total_tampered_blocked}</div></div>
  `;
  const container = document.getElementById("races");
  if (!data.races.length) {
    container.innerHTML = `<div class="card">No races recorded yet. Click "Run Live 4-Branch Race" above.</div>`;
    return;
  }
  container.innerHTML = data.races.slice(0, 6).map(r => {
    const maxMs = Math.max(r.wall_ms, ...r.branches.map(b => b.elapsed_ms), 1);
    const winner = r.branches.find(b => b.status === "WINNER");
    const tracks = r.branches.map(b => {
      const pct = Math.max(8, Math.round((b.elapsed_ms / maxMs) * 100));
      const detail = b.status === "WINNER"
        ? `PASSED · ${b.diff_summary}`
        : (b.failure_reason || b.diff_summary);
      return `
        <div class="track">
          <div>
            <div class="strat">${esc(b.strategy)}</div>
            <div class="reason" title="${esc(detail)}">${esc(detail)}</div>
          </div>
          <div class="bar-wrap">
            <div class="bar ${esc(b.status)}" style="width:${pct}%">${b.elapsed_ms} ms</div>
          </div>
          <div class="pill ${esc(b.status)}">${esc(b.status.replace("_"," "))}</div>
        </div>
      `;
    }).join("");
    const patchHtml = winner && winner.patch_text
      ? `<pre class="patch">${esc(winner.patch_text.slice(0, 1400))}</pre>`
      : "";
    return `
      <div class="race">
        <div class="race-head">
          <div>
            <div class="race-title">${esc(r.task)}</div>
            <div class="race-meta">${esc(r.race_id)} · repo=${esc(r.repo_name)} · wall=${r.wall_ms}ms vs serial=${r.serial_est_ms}ms · saved=${r.early_kill_saved_ms}ms</div>
          </div>
          <div class="pill ${r.status === 'WON' ? 'WINNER' : 'FAILED_VERIFY'}">${r.status === 'WON' ? 'WINNER: ' + esc(r.winner_strategy) : esc(r.status)}</div>
        </div>
        <div class="tracks">${tracks}</div>
        ${patchHtml}
      </div>
    `;
  }).join("");
}

async function runDemo() {
  const btn = document.getElementById("runBtn");
  btn.disabled = true;
  btn.textContent = "Racing 4 git worktrees...";
  try {
    await fetch("/api/demo", { method: "POST" });
    await load();
  } finally {
    btn.disabled = false;
    btn.textContent = "Run Live 4-Branch Race";
  }
}
load();
</script>
</body>
</html>
"""


def serve_ui(db: LedgerDB, host: str = "127.0.0.1", port: int = 7447) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, obj: Any, code: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/state":
                self._send_json(
                    {"stats": db.summary_stats(), "races": db.recent_races(limit=15)}
                )
                return
            self.send_error(404)

        def do_POST(self) -> None:
            if self.path == "/api/demo":
                res = run_demo_race(db=db)
                self._send_json(res)
                return
            self.send_error(404)

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"spec-branch UI running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
