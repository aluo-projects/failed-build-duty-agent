"""Graphify integration — genuine use of the hosted code graph.

When a build fails, the duty agent asks Graphify's code graph (over
its MCP server) what a suspect file is connected to: what imports it,
what it imports, and which tests are linked to it. That impact section
lands in the case packet, the trace and the PR comment, so a human
reviewer sees the blast radius before deciding anything.

Auth is OAuth 2.0 + PKCE against https://api.graphify.com/mcp — there
is no API key. The one interactive sign-in is done once by a human in
a browser (`python -m duty.main graphify-auth`); tokens are cached
OUTSIDE the repository in ~/.duty-agent/graphify.json (mode 0600) and
refreshed automatically. Nothing about this integration is required:
with no cached token every call returns None and the agent runs its
normal offline path — the judge path never touches the network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import urllib.request
import urllib.error
from pathlib import Path

ISSUER = "https://api.graphify.com"
MCP_URL = "https://api.graphify.com/mcp"
REDIRECT_URI = "http://127.0.0.1:8765/callback"
SCOPES = "graphify:query offline_access"
CACHE = Path.home() / ".duty-agent" / "graphify.json"


# ---------------------------------------------------------------- OAuth

def _post_json(url: str, payload: dict, headers: dict | None = None) -> dict:
    req = urllib.request.Request(
        url, method="POST", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def _post_form(url: str, fields: dict) -> dict:
    """OAuth token endpoints speak form-encoding, not JSON (RFC 6749)."""
    from urllib.parse import urlencode
    req = urllib.request.Request(
        url, method="POST", data=urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def _load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text())
    except Exception:
        return {}


def _save_cache(data: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(data, indent=2))
    CACHE.chmod(0o600)


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def begin_auth() -> str:
    """Register the client (once) and return the URL a human opens."""
    cache = _load_cache()
    if "client_id" not in cache:
        reg = _post_json(f"{ISSUER}/oauth/register", {
            "client_name": "failed-build-duty-agent",
            "redirect_uris": [REDIRECT_URI],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": SCOPES,
        })
        cache["client_id"] = reg["client_id"]
    verifier, challenge = _pkce()
    cache["pkce_verifier"] = verifier
    cache["state"] = secrets.token_urlsafe(16)
    _save_cache(cache)
    from urllib.parse import urlencode
    return f"{ISSUER}/oauth/authorize?" + urlencode({
        "response_type": "code",
        "client_id": cache["client_id"],
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": cache["state"],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def complete_auth(callback_url: str) -> None:
    """Exchange the code from the browser's callback URL for tokens."""
    from urllib.parse import parse_qs, urlparse
    qs = parse_qs(urlparse(callback_url).query)
    cache = _load_cache()
    if qs.get("state", [""])[0] != cache.get("state"):
        raise RuntimeError("OAuth state mismatch — start graphify-auth again")
    tokens = _post_form(f"{ISSUER}/oauth/token", {
        "grant_type": "authorization_code",
        "code": qs["code"][0],
        "redirect_uri": REDIRECT_URI,
        "client_id": cache["client_id"],
        "code_verifier": cache["pkce_verifier"],
    })
    cache.update({
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token", ""),
        "expires_at": time.time() + tokens.get("expires_in", 3600) - 60,
    })
    cache.pop("pkce_verifier", None)
    _save_cache(cache)


def _access_token() -> str | None:
    cache = _load_cache()
    if "access_token" not in cache:
        return None
    if time.time() < cache.get("expires_at", 0):
        return cache["access_token"]
    try:
        tokens = _post_form(f"{ISSUER}/oauth/token", {
            "grant_type": "refresh_token",
            "refresh_token": cache["refresh_token"],
            "client_id": cache["client_id"],
        })
    except Exception:
        return None
    cache.update({
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token", cache["refresh_token"]),
        "expires_at": time.time() + tokens.get("expires_in", 3600) - 60,
    })
    _save_cache(cache)
    return cache["access_token"]


def is_configured() -> bool:
    return "access_token" in _load_cache()


# ------------------------------------------------------------------ MCP

class McpClient:
    """Minimal MCP streamable-HTTP client (JSON-RPC over POST)."""

    def __init__(self, token: str):
        self.token = token
        self.session: str | None = None
        self._id = 0

    def _send(self, payload: dict, is_notification: bool = False) -> dict | None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(MCP_URL, method="POST",
                                     data=json.dumps(payload).encode(),
                                     headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session = sid
            if is_notification:
                return None
            body = resp.read().decode()
            if "text/event-stream" in (resp.headers.get("Content-Type") or ""):
                for line in body.splitlines():
                    if line.startswith("data:"):
                        return json.loads(line[5:])
                return None
            return json.loads(body) if body.strip() else None

    def call(self, tool: str, arguments: dict) -> dict | None:
        self._id += 1
        if self.session is None:
            self._send({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26",
                                   "capabilities": {},
                                   "clientInfo": {"name": "failed-build-duty-agent",
                                                  "version": "1.0"}}})
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"},
                       is_notification=True)
        resp = self._send({"jsonrpc": "2.0", "id": self._id,
                           "method": "tools/call",
                           "params": {"name": tool, "arguments": arguments}})
        if not resp or "result" not in resp:
            return None
        content = resp["result"].get("content") or []
        for block in content:
            if block.get("type") == "text":
                try:
                    return json.loads(block["text"])
                except Exception:
                    return {"text": block["text"]}
        return resp["result"]


def _client() -> McpClient | None:
    token = _access_token()
    return McpClient(token) if token else None


# ------------------------------------------------------------- use case

def list_repositories() -> list | None:
    client = _client()
    if client is None:
        return None
    res = client.call("list_repositories", {})
    if isinstance(res, dict):
        return res.get("repositories") or res.get("items") or []
    return res


def impact_summary(repository: str, suspect_path: str) -> str | None:
    """Blast-radius summary for one suspect file, or None if unavailable."""
    client = _client()
    if client is None:
        return None
    try:
        neighbours = client.call("graphify_file_neighbors",
                                 {"repository_id": repository, "path": suspect_path})
        tests = client.call("graphify_tests_for",
                            {"repository_id": repository, "path": suspect_path})
    except Exception:
        return None
    if not neighbours and not tests:
        return None

    def _result(payload):
        if isinstance(payload, dict) and "result" in payload:
            return payload["result"]
        return payload

    return json.dumps({"file": suspect_path,
                       "neighbours": _result(neighbours),
                       "linked_tests": _result(tests)}, indent=2)[:1500]
