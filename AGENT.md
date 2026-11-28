# AGENT.md — Failed-Build Duty Agent

## Pitch + track

T5 Developer Workflow. An on-call agent for failed CI builds: reproduce
the failure in a sandbox, diagnose it, comment inline, push a trivial fix
only when the sandbox re-run is green, and halt for a human on anything
destructive.

## Model + stack

- **Diagnosis engine:** deterministic rule-based engine in
  `src/duty/diagnose.py` (no LLM call required). An LLM backend may be
  added behind `LLM_API_KEY`; it would only ever enrich the diagnosis
  text, never change a fix class — only the rule engine may label
  something `trivial`.
- **Language:** Python 3.11+ (stdlib only for the agent itself).
- **GitHub:** REST API via token in `.env` (real mode, Day 2); offline
  mock mode needs no token at all.
- **Sandbox:** temp-directory copy + bounded subprocess (`sandbox.py`);
  CPU/memory/time limits enforced with `resource`. Docker support is
  planned, not yet wired in.
- **Tests:** `pytest`.

## Architecture

```
trigger (CLI / webhook / poll)
  -> case packet (context.py, L0 read-only)
  -> sandbox reproduction (sandbox.py, L1)
  -> structured diagnosis (diagnose.py)
  -> fix in sandbox + re-run (fixer.py, L2, Policy-gated)
  -> comments (fixer.py reporter)
  -> trace (trace.py, one JSONL per run)
```

Cross-cutting, every phase: Policy Engine (`policy.py`) checks every
write before it happens; Kill Switch (`killswitch.py`) is checked at
every phase boundary; every step is appended to the trace.

## Tool table

| Tool | Purpose | Level | Auto? |
| --- | --- | --- | --- |
| `context.build_case` | parse log/diff into a case packet | L0 | yes |
| `sandbox.run_tests` | run the test subset in an isolated copy | L1 | yes |
| `fixer.apply_trivial_fix` | mechanical fix (missing import, one-char typo) | L2 | yes, if caps + green re-run |
| `reporter.render_*` | render PR comments from the diagnosis | L2 | yes |
| `policy.check_destructive` | refuse destructive actions, emit halt report | L3 | never automatic |
| `killswitch.check` | stop at phase boundaries | — | yes |
| `monitor.serve` | live status page + Stop button (`python -m duty.main monitor`) | — | human-driven |
| `github.push_fix` | commit a sandbox-verified fix to a `duty-fix-*` branch and push (run-git mode) | L2 | yes, branch only — never main, never force |
| `github.post_summary_comment` | post the summary comment via the GitHub API (needs `GITHUB_TOKEN`; skipped without one) | L2 | yes |
| `graphify.graphify_file_neighbors` / `graphify_tests_for` | blast radius for the top suspect file from Graphify's hosted code graph (MCP, OAuth) — attached to the comment as an Impact section; skipped when not signed in | L0 | yes |

## Triggers

- `python -m duty.main run --repo … --log … --diff …` — CLI (judge path).
- Webhook (`workflow_run` / `check_run` failed) and polling live in
  `src/duty/ingestor.py` (real mode, Day 2).
- Idempotency: one run id is processed once; the trace id is the key.

## Decision rules

- `trivial`: typo, missing import, formatting — mechanical, verifiable
  by a green sandbox re-run. Max 20 lines, max 2 files, ≤2 attempts.
- `non_trivial`: logic change — comment only.
- `destructive`: any path on the denylist (`.github/workflows/`,
  production/deploy config, secrets, permissions) or any destructive
  action (delete, force-push, merge, close) — code refuses, halt report.
- `insufficient`: not enough evidence — comment only, never guess.
- Tests are never edited to make them pass.

## Trace format

`traces/<trace-id>.jsonl`, one JSON object per line: `trace_id`, `ts`,
`elapsed_s`, `phase`, `decision`, `tool`, `detail`, `result`,
`outcome`. Secrets are redacted before writing. A run that is killed
ends with an event whose `outcome` is `killed`.

## Known limits

- Python + pytest projects only in this build.
- Rule-based diagnosis covers the common trivial shapes; anything else
  is comment-only by design.
- The sandbox is a temp-dir copy, not a container, in this build.
