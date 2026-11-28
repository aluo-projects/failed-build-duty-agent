"""Trigger layer — webhook / polling / CLI.

All three paths feed the same ``run_once`` pipeline:

- **CLI** is the judge path (`duty.main run`) — fully offline.
- **Webhook**: ``webhook_server`` accepts POSTs. An operator/delivery
  payload of the form ``{"repo": <local path>, "log": ..., "diff":
  ..., "pr_body": ...}`` is processed synchronously and the run
  result is returned as JSON. A bare GitHub ``workflow_run`` event
  carries no log text, so it is acked and logged (fetching its logs
  needs ``GITHUB_TOKEN`` — see polling). If ``WEBHOOK_SECRET`` is set,
  ``X-Hub-Signature-256`` is verified and bad signatures get a 401.
- **Polling**: ``poll_failed_runs`` lists recent failed workflow runs
  via the REST API. It needs ``GITHUB_TOKEN``; without one it says so
  and does nothing — it never guesses.
"""

from __future__ import annotations

import hashlib
import hmac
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


def _signature_ok(body: bytes, header: str | None) -> bool:
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if not secret:
        return True
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


class _Handler(BaseHTTPRequestHandler):
    out_dir = Path("out")
    trace_dir = Path("traces")

    def do_POST(self):  # noqa: N802 - stdlib name
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        if not _signature_ok(body, self.headers.get("X-Hub-Signature-256")):
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b"bad signature")
            return
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"invalid json")
            return

        # Operator payload with the actual inputs → run the pipeline.
        if "log" in payload and "repo" in payload:
            from duty.main import run_once
            result = run_once(Path(payload["repo"]), payload.get("log", ""),
                              payload.get("diff", ""), payload.get("pr_body", ""),
                              self.out_dir, self.trace_dir)
            result.pop("fixed_files", None)
            self._reply(200, json.dumps(result).encode())
            return

        # Bare GitHub event: no log text in the payload. Ack honestly.
        event = self.headers.get("X-GitHub-Event", "?")
        print(f"webhook: event={event} action={payload.get('action', '?')} "
              f"run={payload.get('workflow_run', {}).get('id')} "
              "(no log payload — acked, not processed)")
        self._reply(200, b'{"status": "acked", "processed": false}')

    def _reply(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep the console clean
        pass


def webhook_server(port: int = 8765, out_dir: Path = Path("out"),
                   trace_dir: Path = Path("traces")) -> None:
    _Handler.out_dir = out_dir
    _Handler.trace_dir = trace_dir
    print(f"Listening for webhooks on :{port} "
          f"(POST a JSON payload with repo+log to run the pipeline)")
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
