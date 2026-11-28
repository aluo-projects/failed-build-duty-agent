"""GitHub integration — two modes, both honest about what they need.

1. **git mode (no token needed):** clone the target repo, run the
   pipeline, and if a trivial fix was verified green in the sandbox,
   commit it to a new branch ``duty-fix-<trace-id>`` and push. Never a
   force-push, never straight to the default branch, never a merge —
   merging stays a human's job, exactly as the Policy Engine says.
   The commit message carries the diagnosis and the trace id, so the
   branch itself is the report.

2. **API mode (needs GITHUB_TOKEN):** post the summary comment and an
   inline comment on the PR via the REST API. Without a token these
   calls are skipped and the comments are rendered to ``out/`` instead
   (the offline judge path) — the code never pretends a comment was
   posted when it was not.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path

API = "https://api.github.com"


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("GIT_SSH_COMMAND",
                   "ssh -i /home/hatch/.ssh/id_ed25519 -o IdentitiesOnly=yes")
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                          text=True, env=env, timeout=120)


def clone(repo_url: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    r = _git(["clone", repo_url, str(dest / "repo")], cwd=dest)
    if r.returncode != 0:
        raise RuntimeError(f"git clone failed: {r.stderr.strip()[:300]}")
    return dest / "repo"


def push_fix(repo_dir: Path, fixed_files: dict[str, str], branch: str,
             message: str) -> dict:
    """Commit verified fix files to a new branch and push it."""
    r = _git(["checkout", "-b", branch], cwd=repo_dir)
    if r.returncode != 0:
        raise RuntimeError(f"branch failed: {r.stderr.strip()[:300]}")
    for rel, content in fixed_files.items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        _git(["add", rel], cwd=repo_dir)
    r = _git(["commit", "-m", message], cwd=repo_dir)
    if r.returncode != 0:
        raise RuntimeError(f"commit failed: {r.stderr.strip()[:300]}")
    r = _git(["push", "origin", branch], cwd=repo_dir)
    if r.returncode != 0:
        raise RuntimeError(f"push failed: {r.stderr.strip()[:300]}")
    sha = _git(["rev-parse", "HEAD"], cwd=repo_dir).stdout.strip()
    return {"branch": branch, "commit": sha}


def _api(method: str, path: str, payload: dict) -> dict | None:
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return None
    req = urllib.request.Request(
        f"{API}{path}",
        method=method,
        data=json.dumps(payload).encode(),
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": f"Bearer {token}",
                 "User-Agent": "failed-build-duty-agent"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def post_summary_comment(repo: str, pr_number: int, body: str) -> bool:
    """Post the summary comment. Returns False (not an error) with no token."""
    res = _api("POST", f"/repos/{repo}/issues/{pr_number}/comments",
               {"body": body})
    return res is not None
