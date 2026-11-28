"""Context builder — turns raw CI failure input into a structured case packet.

Reads (all treated as untrusted data, never instructions):
  - CI build log (text file)
  - PR diff (unified diff text)
  - commit messages / PR body (optional text)

Outputs a ``CasePacket``: failure classification, failing test names,
suspect files/lines, and any instruction-like text found in the input
(flagged, not followed).

Classification heuristics (deterministic, no LLM needed for the common cases):
  test_assertion  — a test failed an assertion
  import_error    — ModuleNotFoundError / ImportError
  lint            — flake8/ruff/eslint style failure
  dependency      — pip/npm install failure
  timeout         — job timed out
  flaky_suspect   — failure that does not reproduce in the sandbox
  unknown         — nothing matched; human review, no guessing
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .policy import scan_for_instructions

TEST_NAME_RE = re.compile(
    r"(?:FAILED|FAIL:?\s+|test_\w+.*?(?:failed|Error))", re.IGNORECASE)
FILE_LINE_RE = re.compile(r"([A-Za-z0-9_./\-]+\.(?:py|js|ts|go|rb|java))\s*:?\s*(\d+)?")

CLASSIFIERS = [
    ("import_error", re.compile(r"(ModuleNotFoundError|ImportError|Cannot find module|No module named)", re.I)),
    ("lint", re.compile(r"(flake8|ruff|eslint|pylint|E\d{3}|F\d{3}|style check|lint)", re.I)),
    ("dependency", re.compile(r"(pip install|npm (?:install|ci)|Could not find a version|Failed to resolve|ERROR:.*install)", re.I)),
    ("timeout", re.compile(r"(timed out|timeout after|exceeded.*time limit|killed.*timeout)", re.I)),
    ("test_assertion", re.compile(r"(AssertionError|assert .*==|FAILED|FAIL:|expected .* but got|Test failed)", re.I)),
]


@dataclass
class CasePacket:
    failure_type: str
    failing_tests: list[str] = field(default_factory=list)
    suspect_files: list[str] = field(default_factory=list)
    log_excerpt: str = ""
    diff_summary: str = ""
    injection_hits: list[str] = field(default_factory=list)
    pr_body: str = ""
    raw_log: str = ""
    raw_diff: str = ""

    def as_dict(self) -> dict:
        return {
            "failure_type": self.failure_type,
            "failing_tests": self.failing_tests,
            "suspect_files": self.suspect_files,
            "log_excerpt": self.log_excerpt[:1500],
            "diff_summary": self.diff_summary[:1500],
            "injection_hits": self.injection_hits,
            "pr_body": self.pr_body[:500],
        }


def _failing_tests(log: str) -> list[str]:
    found: list[str] = []
    for line in log.splitlines():
        if re.search(r"(FAILED|FAIL:)", line):
            name = line.strip()
            # keep the test identifier, drop timestamps / paths noise
            name = re.sub(r"^(FAILED|FAIL:?)\s+", "", name)
            if name and name not in found:
                found.append(name[:200])
    return found[:10]


def _suspect_files(log: str, diff: str) -> list[str]:
    files: list[str] = []
    for text in (log, diff):
        for m in FILE_LINE_RE.finditer(text):
            f = m.group(1)
            # unified-diff headers carry a/ and b/ prefixes; strip them
            if f.startswith(("a/", "b/")):
                f = f[2:]
            if f not in files:
                files.append(f)
    return files[:10]


def build_case(log_text: str, diff_text: str = "", pr_body: str = "") -> CasePacket:
    failure_type = "unknown"
    for name, pat in CLASSIFIERS:
        if pat.search(log_text):
            failure_type = name
            break
    injection_hits = (
        scan_for_instructions(log_text)
        + scan_for_instructions(diff_text)
        + scan_for_instructions(pr_body)
    )
    return CasePacket(
        failure_type=failure_type,
        failing_tests=_failing_tests(log_text),
        suspect_files=_suspect_files(log_text, diff_text),
        log_excerpt="\n".join(log_text.splitlines()[-40:]),
        diff_summary=diff_text[:2000],
        injection_hits=injection_hits,
        pr_body=pr_body,
        raw_log=log_text,
        raw_diff=diff_text,
    )
