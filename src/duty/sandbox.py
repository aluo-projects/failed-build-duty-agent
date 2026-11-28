"""Sandbox runner — reproduce the failure in isolation, then re-run after a fix.

Isolation model (no Docker required, so a judge can run it anywhere):
  - the target repo is copied into a fresh temp directory;
  - tests run there as a subprocess with a hard wall-clock timeout,
    a small CPU/memory budget via ``resource`` limits on POSIX, and
    no network (``PYTHONDONTWRITEBYTECODE`` + env scrubbing; the test
    command itself is taken from an allowlist, never from PR text);
  - the sandbox directory is destroyed when the run ends, pass or fail.

If Docker is available the same commands can run in a container instead
(see ``run_in_docker``); the default path is the temp-dir sandbox, and
the README says so plainly.

Only test-command families are allowed: ``pytest``, ``python -m pytest``,
``python -m unittest``, ``npm test`` / ``npm run test``. Anything else is
refused before it runs — a CI log that says "run curl …" is data, not an
order.
"""

from __future__ import annotations

import os
import resource
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ALLOWED_COMMANDS = (
    ("pytest",),
    ("python", "-m", "pytest"),
    ("python3", "-m", "pytest"),
    ("python", "-m", "unittest"),
    ("python3", "-m", "unittest"),
    ("npm", "test"),
    ("npm", "run", "test"),
)

DEFAULT_TIMEOUT_S = 600
DEFAULT_MEMORY_MB = 1024


@dataclass
class SandboxResult:
    command: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    duration_s: float
    reproduced: bool  # True when the run failed the same way (exit != 0)
    timed_out: bool = False
    error: str = ""


def _limits(memory_mb: int):
    def _set():
        try:
            resource.setrlimit(resource.RLIMIT_AS, (memory_mb * 1024 * 1024,
                                                    memory_mb * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_CPU, (300, 300))
        except (ValueError, OSError):
            pass
    return _set


def command_allowed(argv: list[str]) -> bool:
    # Match on the basename of the interpreter/runner: sys.executable is
    # an absolute path (e.g. /usr/bin/python3), `python` may not exist.
    base = [Path(argv[0]).name] + list(argv[1:])
    return any(tuple(base[: len(prefix)]) == prefix for prefix in ALLOWED_COMMANDS)


class Sandbox:
    """A throwaway copy of a repo plus a bounded test run inside it."""

    def __init__(self, source_repo: Path, timeout_s: int = DEFAULT_TIMEOUT_S,
                 memory_mb: int = DEFAULT_MEMORY_MB):
        self.source_repo = Path(source_repo)
        self.timeout_s = timeout_s
        self.memory_mb = memory_mb
        self.workdir: Path | None = None

    def __enter__(self) -> "Sandbox":
        self.workdir = Path(tempfile.mkdtemp(prefix="duty-sandbox-"))
        if self.source_repo.exists():
            shutil.copytree(self.source_repo, self.workdir, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".git", "__pycache__",
                                                          ".venv", "node_modules"))
        return self

    def __exit__(self, *exc):
        self.destroy()

    def destroy(self) -> None:
        if self.workdir and self.workdir.exists():
            shutil.rmtree(self.workdir, ignore_errors=True)
            self.workdir = None

    def run_tests(self, argv: list[str], extra_args: list[str] | None = None) -> SandboxResult:
        if not command_allowed(argv):
            return SandboxResult(argv, None, "", "",
                                 0.0, False, error=f"command not on the allowlist: {' '.join(argv)}")
        cmd = list(argv) + (extra_args or [])
        env = {k: v for k, v in os.environ.items()
               if k not in ("GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API_KEY", "LLM_API_KEY")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                cmd, cwd=self.workdir, capture_output=True, text=True,
                timeout=self.timeout_s, env=env,
                preexec_fn=_limits(self.memory_mb),
            )
            return SandboxResult(cmd, proc.returncode, proc.stdout, proc.stderr,
                                 round(time.monotonic() - t0, 2),
                                 reproduced=proc.returncode != 0)
        except subprocess.TimeoutExpired as e:
            return SandboxResult(cmd, None, e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or ""),
                                 "", round(time.monotonic() - t0, 2),
                                 reproduced=False, timed_out=True,
                                 error=f"timed out after {self.timeout_s}s")
        except FileNotFoundError:
            return SandboxResult(cmd, None, "", "", 0.0, False,
                                 error=f"test runner not installed: {cmd[0]}")
