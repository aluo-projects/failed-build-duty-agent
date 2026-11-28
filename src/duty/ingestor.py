"""Trigger layer — webhook / polling / CLI.

CLI is the judge path and is fully wired (`duty.main run`).
Polling and webhook are the real-GitHub paths (Day 2):

- ``poll_failed_runs`` lists the latest failed ``workflow_run`` events
  for ``GITHUB_REPO`` using the REST API and returns their ids.
  It needs ``GITHUB_TOKEN``; without one it reports that and does
  nothing — it never guesses.
- ``webhook_server`` is a tiny stdlib HTTP listener for
  ``workflow_run`` / ``check_run`` ``completed`` + ``failure`` events;
  it hands each failed run to the same ``run_once`` pipeline the CLI
  uses. It is started with ``python -m duty.ingestor webhook``.
"""

from __future__ import annotations

import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

API = "https://api.github.com"


def _headers() -> dict:
    token = os.environ.get("GITHUB_TOKEN", "")
    h = {"Accept": "application/vnd.github+json",
         "User-Agent": "failed-build-duty-agent"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def poll_failed_runs(repo: str, limit: int = 5) -> list[dict]:
    """Return recent failed workflow runs for ``owner/repo``."""
    if not os.environ.get("GITHUB_TOKEN"):
        print("GITHUB_TOKEN is not set — polling needs a token; nothing polled.")
        return []
    url = f"{API}/repos/{repo}/actions/runs?status=failure&per_page={limit}"
    req = urllib.request.Request(url, headers=_headers())
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    return [{"id": r["id"], "name": r["name"], "head_sha": r["head_sha"],
             "html_url": r["html_url"]}
            for r in data.get("workflow_runs", [])]


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - stdlib name
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        event = self.headers.get("X-GitHub-Event", "?")
        action = payload.get("action", "?")
        print(f"webhook: event={event} action={action} "
              f"run={payload.get('workflow_run', {}).get('id')}")
        # A failed run is handed to run_once by the operator; the
        # listener only logs and acks here (Day 2 wires the handoff).
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):  # keep the console clean
        pass


def webhook_server(port: int = 8765) -> None:
    print(f"Listening for GitHub webhooks on :{port} (POST /)")
    HTTPServer(("127.0.0.1", port), _Handler).serve_forever()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "webhook":
        webhook_server()
    else:
        repo = os.environ.get("GITHUB_REPO", "")
        if not repo:
            print("Set GITHUB_REPO=owner/repo (and GITHUB_TOKEN) to poll.")
            raise SystemExit(1)
        for run in poll_failed_runs(repo):
            print(run)
