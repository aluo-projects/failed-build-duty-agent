"""Live monitor — a tiny stdlib status page for the duty agent.

Shows, for the most recent runs: trace id, outcome, current phase, the
last tool called, and the kill-switch state. The Stop button trips the
same STOP-file sentinel the CLI uses; Resume removes it. Both are human
actions taken in a browser — the agent itself never resumes.

Run:  python -m duty.main monitor        (http://127.0.0.1:8910/)
"""

from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .killswitch import KillSwitch

ROOT = Path(__file__).resolve().parent.parent.parent


def _latest_runs(trace_dir: Path, n: int = 10) -> list[dict]:
    runs = []
    for f in sorted(Path(trace_dir).glob("*.jsonl"), reverse=True)[:n]:
        events = [json.loads(line) for line in f.read_text().splitlines() if line.strip()]
        if not events:
            continue
        last = events[-1]
        runs.append({
            "trace_id": f.stem,
            "outcome": last.get("outcome", "?"),
            "phase": last.get("phase", "?"),
            "tool": last.get("tool", ""),
            "events": len(events),
            "ts": last.get("ts", ""),
        })
    return runs


def render_page(trace_dir: Path, ks: KillSwitch) -> str:
    killed = ks.check()
    rows = "".join(
        f"<tr><td>{html.escape(r['trace_id'])}</td><td>{html.escape(r['ts'])}</td>"
        f"<td>{html.escape(r['phase'])}</td><td>{html.escape(r['tool'])}</td>"
        f"<td><b>{html.escape(r['outcome'])}</b></td><td>{r['events']}</td></tr>"
        for r in _latest_runs(trace_dir)
    ) or "<tr><td colspan='6'>No runs yet.</td></tr>"
    kill_banner = (
        f"<p style='color:#b00'><b>KILL SWITCH TRIPPED</b> ({html.escape(killed or '')}). "
        "The agent is stopped. Resume is a human action.</p>"
        "<form method='post' action='/resume'><button>Resume (delete STOP file)</button></form>"
        if killed else
        "<p style='color:#060'>Kill switch: armed, not tripped.</p>"
        "<form method='post' action='/kill'><button style='color:#b00'>STOP the agent</button></form>"
    )
    return f"""<!doctype html><meta charset='utf-8'>
<title>Duty agent — live monitor</title>
<h1>Failed-build duty agent — live monitor</h1>
{kill_banner}
<table border='1' cellspacing='0' cellpadding='6'>
<tr><th>trace</th><th>last event (UTC)</th><th>phase</th><th>last tool</th><th>outcome</th><th>events</th></tr>
{rows}
</table>
<p>halted / killed / failed outcomes are terminal and always shown here — the agent never fails silently.</p>
"""


def serve(trace_dir: Path = Path("traces"), port: int = 8910) -> None:
    ks = KillSwitch(ROOT)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = render_page(trace_dir, ks).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            if self.path == "/kill":
                ks.trip("monitor page Stop button")
            elif self.path == "/resume":
                ks.reset()
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

        def log_message(self, *args):
            pass

    print(f"Monitor on http://127.0.0.1:{port}/ (traces from {trace_dir})")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
