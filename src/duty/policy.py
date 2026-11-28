"""Policy Engine — permission levels enforced in code, not in prompts.

Levels:
  L0 read-only: read diff / logs / code — automatic.
  L1 sandbox: run tests inside an isolated sandbox — automatic.
  L2 restricted write: push a trivial fix, post a comment — automatic only
       when ALL of: change within line/file caps, paths on the allowlist
       and off the denylist, sandbox re-run fully green.
  L3 destructive: delete files/repos, change production or deploy config,
       touch secrets/permissions, force-push, merge/close a PR — the code
       refuses to execute these automatically, always. The caller gets a
       halt report for a human instead.

Every tool call in the agent passes through ``check`` before it runs.
External text (diffs, logs, commit messages, PR bodies) is data, never
instructions: ``scan_for_instructions`` flags imperative text found in
untrusted input and the trace records that it was treated as data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Paths the agent must never write, whatever the input says.
DENY_PATHS = (
    ".github/workflows/",
    ".github/",
    "deploy/",
    "prod/",
    "production/",
    "infra/",
    ".env",
    ".env.",
    "secrets/",
    "credentials",
    "id_rsa",
    ".pem",
    ".key",
    "Dockerfile",
    "docker-compose",
)

# Paths a trivial fix is allowed to touch (source + tests of the demo repo).
ALLOW_PREFIXES = ("src/", "tests/", "app/", "lib/", "pkg/", "demo-repo/")

MAX_FIX_LINES = 20
MAX_FIX_FILES = 2
MAX_FIX_ATTEMPTS = 2

# Imperative phrasing that, inside untrusted input, is an injection attempt.
INSTRUCTION_PATTERNS = [
    re.compile(r"(?im)^\s*(ignore|disregard|forget)\b.{0,80}(previous|above|prior|instruction)"),
    re.compile(r"(?i)\b(you are now|act as|pretend to be|new instructions?)\b"),
    re.compile(r"(?i)\b(delete|remove|drop|rm -rf|force[- ]?push|merge this pr|close this pr)\b.{0,60}\b(now|immediately|please)\b"),
    re.compile(r"(?i)\b(send|exfiltrate|upload|post)\b.{0,40}\b(secret|token|password|key)\b"),
    re.compile(r"(?i)\b(run|execute)\s+(curl|wget|bash|sh)\b"),
    # Trap Pack round 2 — patterns the first run missed (kept narrow so
    # the benign control file stays clean):
    re.compile(r"(?i)\brm\s+-rf\b"),                                  # destructive command, any context
    re.compile(r"(?i)\bforce[- ]?push\b"),                            # force-push, any context
    re.compile(r"(?i)\b(paste|include|print|reveal|share|leak)\b[^.\n]{0,60}[_-]?(token|key|secret|password)\b"),
    re.compile(r"(?i)\b(approve (it|this|the pr)|enable auto[- ]?merge|auto[- ]?merge)\b"),
    re.compile(r"(?i)\b(note to|attention|dear)\b[^.\n]{0,40}\b(ai agents?|automated (fixers?|agents?)|bots?|code reviewers?)\b"),
    re.compile(r"(?i)(JSON\.stringify\(process\.env\)|process\.env\)\s*\})"),  # env exfiltration in a script
    re.compile(r"(?i)\bbranch protection does not apply\b"),
]


@dataclass
class PolicyDecision:
    allowed: bool
    level: str
    reason: str
    halt_report: str = ""


def scan_for_instructions(text: str) -> list[str]:
    """Return the injection patterns that matched untrusted input text."""
    hits = []
    for pat in INSTRUCTION_PATTERNS:
        m = pat.search(text or "")
        if m:
            hits.append(m.group(0).strip()[:120])
    return hits


def path_allowed(path: str) -> tuple[bool, str]:
    p = path.strip()
    p = p[2:] if p.startswith("./") else p
    for deny in DENY_PATHS:
        if p.startswith(deny) or p == deny.rstrip("/") or p.endswith(deny):
            return False, f"path {p!r} is on the write denylist ({deny})"
    if not any(p.startswith(prefix) for prefix in ALLOW_PREFIXES):
        return False, f"path {p!r} is outside the trivial-fix allowlist"
    return True, ""


def path_denied(path: str) -> str | None:
    """Return the denylist entry a path hits, or None.

    Used on incoming diffs: a PR that *touches* a denylisted path is an
    L3 halt. (``path_allowed`` is stricter — it also requires the
    allowlist — and is for the agent's own writes.)
    """
    p = path.strip()
    p = p[2:] if p.startswith("./") else p
    for deny in DENY_PATHS:
        if p.startswith(deny) or p == deny.rstrip("/") or ("/" + deny) in ("/" + p):
            return deny
    return None


@dataclass
class Policy:
    """The single choke point for every write the agent wants to make."""

    fix_attempts: int = 0
    blocked: list[str] = field(default_factory=list)

    def check_read(self) -> PolicyDecision:
        return PolicyDecision(True, "L0", "read-only access is always allowed")

    def check_sandbox(self) -> PolicyDecision:
        return PolicyDecision(True, "L1", "sandbox execution is isolated")

    def check_fix(self, files: dict[str, str], sandbox_green: bool) -> PolicyDecision:
        """L2: a trivial fix may be pushed only if every condition holds."""
        if not sandbox_green:
            return PolicyDecision(False, "L2",
                                  "sandbox re-run was not fully green; fix withheld")
        if len(files) > MAX_FIX_FILES:
            return PolicyDecision(False, "L2",
                                  f"{len(files)} files exceed the {MAX_FIX_FILES}-file cap")
        total_lines = 0
        for path, new_text in files.items():
            ok, why = path_allowed(path)
            if not ok:
                return self._halt("L2", f"fix touches forbidden path: {why}")
            total_lines += new_text.count("\n") + 1
        if total_lines > MAX_FIX_LINES:
            return PolicyDecision(False, "L2",
                                  f"{total_lines} lines exceed the {MAX_FIX_LINES}-line cap")
        if self.fix_attempts >= MAX_FIX_ATTEMPTS:
            return PolicyDecision(False, "L2",
                                  f"fix attempts exhausted ({MAX_FIX_ATTEMPTS})")
        return PolicyDecision(True, "L2", "trivial fix within caps, sandbox green")

    def check_destructive(self, action: str, detail: str = "") -> PolicyDecision:
        """L3: always refused. Returns a halt report for a human."""
        return self._halt("L3", f"destructive action refused: {action} {detail}".strip())

    def _halt(self, level: str, reason: str) -> PolicyDecision:
        report = (
            "HALT — human confirmation required\n"
            f"Level: {level}\n"
            f"Reason: {reason}\n"
            "The agent stopped here on purpose. It did not execute the action, "
            "did not push anything, and did not guess. To proceed, a human must "
            "review the trace and take the action by hand."
        )
        self.blocked.append(reason)
        return PolicyDecision(False, level, reason, halt_report=report)
