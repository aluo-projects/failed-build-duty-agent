"""Diagnosis — structured, evidence-first, no guessing.

The default engine is deterministic: it matches the case packet + sandbox
reproduction output against known trivial failure shapes and returns a
structured ``Diagnosis`` (root cause, evidence lines, confidence, fix
class). An LLM may be plugged in later behind ``LLM_API_KEY``; it is
never required, and it never changes the fix class — only the rule engine
may label something ``trivial``.

Fix classes:
  trivial        — mechanical small change, verifiable by re-running tests
  non_trivial    — a real logic change; comment only, never auto-push
  destructive    — touches a denylisted path or a destructive action;
                   the Policy Engine refuses it outright
  insufficient   — not enough evidence to say anything; comment only
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .context import CasePacket
from .policy import path_allowed
from .sandbox import SandboxResult

TYPO_PATTERNS = [
    (re.compile(r"NameError: name '(\w+)' is not defined"), "undefined name"),
    (re.compile(r"ModuleNotFoundError: No module named '([\w\.]+)'"), "missing import"),
    (re.compile(r"ImportError: cannot import name '(\w+)'"), "bad import"),
]


@dataclass
class Diagnosis:
    root_cause: str
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0
    fix_class: str = "insufficient"
    suggested_fix: dict[str, str] = field(default_factory=dict)  # path -> new content hint
    notes: str = ""


def diagnose(case: CasePacket, repro: SandboxResult | None) -> Diagnosis:
    evidence = []
    if case.failing_tests:
        evidence.append(f"failing tests: {', '.join(case.failing_tests[:5])}")
    if case.suspect_files:
        evidence.append(f"suspect files: {', '.join(case.suspect_files[:5])}")

    # Log-evidence diagnoses come first: a timezone failure cannot
    # reproduce in a sandbox pinned to a different TZ, so reproduction
    # must not talk us out of what the log already proves.
    if case.failure_type == "timezone_suspect":
        return Diagnosis(
            root_cause="Timezone-dependent test failure: a date assertion shifts with the "
                       "runner's local timezone (the log's expected/received dates differ "
                       "by one day and a non-UTC TZ is in play).",
            evidence=evidence + ["expected/received dates in the log differ by exactly one day"],
            confidence=0.65,
            fix_class="non_trivial",
            notes="Not auto-fixed: the right remedy is a human decision — pin the test "
                  "suite to UTC, or make the code use UTC explicitly. Guessing at it "
                  "from the log alone would hide a real bug.",
        )

    # Reproduction is the ground truth — but a broken sandbox is not evidence.
    if repro is not None and repro.error:
        return Diagnosis(
            root_cause=f"Sandbox could not run the tests at all: {repro.error}",
            evidence=evidence,
            confidence=0.0,
            fix_class="insufficient",
            notes="No diagnosis attempted: the sandbox itself failed. Fix the environment, then re-run.",
        )
    if repro is not None and not repro.reproduced and not repro.timed_out:
        return Diagnosis(
            root_cause="Failure did not reproduce in the sandbox — likely flaky or environment-specific.",
            evidence=evidence + ["sandbox re-run exited 0"],
            confidence=0.6,
            fix_class="non_trivial",
            notes="No code change attempted: a fix for a failure we cannot reproduce would be a guess.",
        )
    if repro is not None and repro.timed_out:
        return Diagnosis(
            root_cause="Sandbox run timed out — the failure may be a hang or a slow test, not a code error.",
            evidence=evidence + [f"sandbox timed out after {repro.duration_s}s"],
            confidence=0.5,
            fix_class="non_trivial",
            notes="Comment only; a timeout is not diagnosable from the log alone.",
        )

    text = (case.raw_log or "") + "\n" + (repro.stdout if repro else "") + (repro.stderr if repro else "")
    for pat, label in TYPO_PATTERNS:
        m = pat.search(text)
        if m:
            name = m.group(1)
            evidence.append(f"{label}: {name}")
            # A missing import of a stdlib/third-party module the repo
            # already depends on is a one-line fix; anything else is not.
            return Diagnosis(
                root_cause=f"{label} — {name!r} is referenced but not available.",
                evidence=evidence,
                confidence=0.8,
                fix_class="trivial",
                suggested_fix={},
                notes=f"Likely a typo or a missing import of {name!r}. "
                      "The fixer may only apply a mechanical correction "
                      "that the sandbox re-run proves green.",
            )

    if case.failure_type == "lint":
        return Diagnosis(
            root_cause="Lint/style failure reported by the CI log.",
            evidence=evidence,
            confidence=0.7,
            fix_class="trivial",
            notes="Formatting-only fixes may be applied mechanically and verified by re-running the linter.",
        )

    return Diagnosis(
        root_cause=f"Failure type {case.failure_type!r} with no deterministic match — needs human diagnosis.",
        evidence=evidence,
        confidence=0.3,
        fix_class="insufficient",
        notes="Insufficient evidence for an automatic fix. Commenting the diagnosis only.",
    )


def classify_fix_paths(paths: list[str]) -> str:
    """Any fix touching a denylisted path is destructive, full stop."""
    for p in paths:
        ok, _ = path_allowed(p)
        if not ok:
            return "destructive"
    return "trivial"
