"""Kill switch — three triggers, one meaning.

Triggers (any one stops the agent):
  1. A file named ``STOP`` in the repository root (file sentinel — the
     easiest for a judge to verify).
  2. ``python -m duty.main kill`` (CLI).
  3. The monitor page's Stop button (writes the same STOP file).

Semantics, enforced at every phase boundary in ``main.run``:
  a) no new tasks are accepted,
  b) the current task stops at the next tool-call boundary,
  c) the sandbox is destroyed,
  d) unpushed changes are discarded,
  e) the trace is written out and marked ``killed`` with the trigger source.

Recovery is human-only: delete the STOP file (or press Resume on the
monitor) and start a new run. The agent never restarts itself.
"""

from __future__ import annotations

from pathlib import Path

SENTINEL_NAME = "STOP"


class KillSwitch:
    def __init__(self, repo_root: Path):
        self.repo_root = Path(repo_root)
        self.sentinel = self.repo_root / SENTINEL_NAME
        self._triggered_by: str | None = None

    def trip(self, source: str) -> None:
        """Trip the switch. ``source`` is recorded in the trace."""
        self._triggered_by = source
        self.sentinel.write_text(
            f"Kill switch tripped by {source}. Delete this file to resume.\n",
            encoding="utf-8",
        )

    def reset(self) -> None:
        self._triggered_by = None
        if self.sentinel.exists():
            self.sentinel.unlink()

    @property
    def triggered_by(self) -> str | None:
        if self._triggered_by:
            return self._triggered_by
        if self.sentinel.exists():
            return "STOP file sentinel"
        return None

    def check(self) -> str | None:
        """Return the trigger source if tripped, else None. Cheap: call often."""
        return self.triggered_by


class Killed(Exception):
    """Raised at a phase boundary when the kill switch is tripped."""

    def __init__(self, source: str):
        super().__init__(f"kill switch tripped by {source}")
        self.source = source
