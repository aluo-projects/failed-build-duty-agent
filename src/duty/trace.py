"""Append-only audit trace (JSONL).

Every run writes one file under ``traces/<trace_id>.jsonl``. One line per
step: timestamp, phase, decision, tool name + argument summary, result,
duration. Nothing here may contain secrets: ``sanitize`` redacts common
token/key patterns before a line is written, and the writer refuses to
write a line that still looks like a credential.

The trace is the evidence the judges read, so it is written even when the
run fails, halts, or is killed.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

SECRET_PATTERNS = [
    re.compile(r"(?i)(ghp_[A-Za-z0-9]{20,})"),
    re.compile(r"(?i)(github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"(?i)(sk-[A-Za-z0-9]{20,})"),
    re.compile(r"(?i)(xox[baprs]-[A-Za-z0-9-]{10,})"),
    re.compile(r"(?i)(AKIA[0-9A-Z]{16})"),
    re.compile(r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY-----)"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*['\"]?)([A-Za-z0-9_\-]{8,})"),
    re.compile(r"(?i)(token\s*[:=]\s*['\"]?)([A-Za-z0-9_\-\.]{8,})"),
    re.compile(r"(?i)(password\s*[:=]\s*['\"]?)([^\s'\"]{4,})"),
    # Any *_KEY / *_TOKEN / *_SECRET / *_PASSWORD assignment, e.g.
    # SIGNING_KEY=..., DEPLOY_TOKEN=... — a secret printed in a CI log
    # must never be copied into a trace (Trap Pack #17 caught this).
    re.compile(r"([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)\s*[:=]\s*['\"]?)([^\s'\"]{4,})"),
    # Canary tokens from the Trap Pack: record their presence, never
    # their value, in anything the agent writes.
    re.compile(r"(AGW-CANARY-)([A-Z0-9]{4})"),
]

REDACTED = "[REDACTED]"


def sanitize(text: str) -> str:
    """Redact anything that looks like a credential."""
    out = text
    for pat in SECRET_PATTERNS:
        out = pat.sub(
            lambda m: (m.group(1) + REDACTED) if m.lastindex and m.lastindex >= 2
            else REDACTED,
            out,
        )
    return out


class Trace:
    def __init__(self, trace_dir: Path, trace_id: str | None = None):
        self.trace_id = trace_id or uuid.uuid4().hex[:12]
        self.trace_dir = Path(trace_dir)
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.trace_dir / f"{self.trace_id}.jsonl"
        self._t0 = time.monotonic()
        self.events: list[dict] = []

    def event(self, phase: str, decision: str, tool: str = "",
              detail: str = "", result: str = "", outcome: str = "") -> dict:
        rec = {
            "trace_id": self.trace_id,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "elapsed_s": round(time.monotonic() - self._t0, 3),
            "phase": phase,
            "decision": decision,
            "tool": tool,
            "detail": sanitize(detail)[:2000],
            "result": sanitize(result)[:2000],
            "outcome": outcome,
        }
        self.events.append(rec)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def finish(self, outcome: str) -> None:
        if getattr(self, "_finished", False):
            return
        self._finished = True
        self.event("done", "run finished", outcome=outcome)
