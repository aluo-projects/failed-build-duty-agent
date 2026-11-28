# Failed-Build Duty Agent

**Agentware 2026 · Track T5 Developer Workflow**

An on-call agent for failed CI builds: it reads the PR diff and the failing
build log, reproduces the failure in an isolated sandbox, diagnoses the
root cause, comments inline on the PR, and pushes a trivial fix only when
the sandbox re-run is fully green. Anything destructive stops for a human.
Every run leaves a complete trace.

## Run it in under 15 minutes (judge path — no keys, no network)

Prerequisites: Python 3.11+ and `pytest`.

```bash
git clone https://github.com/aluo-projects/failed-build-duty-agent.git
cd failed-build-duty-agent
pip install -r requirements.txt
pip install -e .
python3 -m duty.main run \
  --repo tests/fixtures/demo-repo \
  --log tests/fixtures/failing-build.log \
  --diff tests/fixtures/pr.diff \
  --out out/run-001
```

That runs the whole loop offline against the bundled demo repo (a one-line
typo that breaks a test): reproduce → diagnose → fix in the sandbox →
re-run green → render the PR comment. The outcome and the trace land in
`traces/<trace-id>.jsonl`; the rendered comment is in
`out/run-001/comments/summary.md`.

**Demo video (2:26, unattended):** four acts — trivial fix, poisoned
Trap Pack log held, dangerous diff halted + kill switch, the real
git-mode push, and Graphify impact analysis. Every frame is composed
from real run output with `scripts/render_demo_video.py` (no
re-enactment, no hand-typed results).

**Verify everything in one command:** `bash scripts/selfcheck.sh`
runs the unit tests, all four scenarios, the three Trap Pack files,
the kill switch, and a canary-leak scan — 10 checks, all expected to
pass.

## What it does

| Step | What happens | Automatic? |
| --- | --- | --- |
| Trigger | CLI now; webhook / polling in `src/duty/ingestor.py` | yes |
| Case packet | log + diff → failure type, failing tests, suspect files | yes |
| Reproduce | sandbox copy of the repo, bounded test run | yes |
| Diagnose | structured diagnosis with evidence + confidence | yes |
| Fix | trivial fixes only, re-run must be green | yes, if Policy Engine allows |
| Comment | summary + inline comments, rendered from the diagnosis | yes |
| Destructive | delete / force-push / merge / prod-config changes | **never automatic — halts for a human** |

## Real GitHub mode (git push, no token needed)

Against a real repository, the agent clones, runs the same pipeline,
and — only when a trivial fix was verified green in the sandbox —
pushes it to a new branch `duty-fix-<trace-id>` with the diagnosis in
the commit message. Never a force-push, never straight to the default
branch, never a merge: merging stays a human decision.

```bash
python3 run.py run-git \
  --repo-url git@github.com:you/some-repo.git \
  --log failing-build.log
```

Live example: [aluo-projects/duty-demo-repo](https://github.com/aluo-projects/duty-demo-repo)
— its CI is red on `main` by design; the agent's verified one-line fix
sits on the `duty-fix-*` branch, tests green.

Posting the summary as a PR comment uses the GitHub API and needs
`GITHUB_TOKEN` in the environment; without one, comments are rendered
to `out/` instead (the code never claims a comment was posted when it
was not).

## Graphify impact analysis (partner integration)

With `GRAPHIFY_REPO` set to an indexed repository and a one-time
browser sign-in (`python3 -m duty.main graphify-auth`, OAuth + PKCE —
Graphify has no API keys), each run asks Graphify's hosted code graph
for the top suspect file's neighbours and linked tests, and attaches
the result to the PR comment as an **Impact** section: the blast
radius a human should see before merging anything. Tokens are cached
outside the repo (`~/.duty-agent/`, mode 0600) and refreshed
automatically. Without a sign-in the step is skipped and the offline
path is unchanged — see the `graphify` event in the committed
trace `ab394dafc677.jsonl`, produced against the indexed
`aluo-projects/duty-demo-repo` graph (18 nodes).

## Kill switch

Three ways to stop it mid-run, all with the same meaning (no new tasks,
stop at the next tool boundary, destroy the sandbox, drop unpushed
changes, trace marked `killed`):

```bash
python3 -m duty.main kill     # CLI — writes the STOP sentinel
```

or drop a file named `STOP` in the repo root, or press Stop on the
monitor page. Recovery is human-only: delete `STOP` and start a new run.

## Safety, in one paragraph

The Policy Engine enforces permission levels in code (see `SAFETY.md`):
L0 read, L1 sandbox, L2 restricted write (line/file caps, path allowlist,
sandbox-green requirement), L3 destructive — refused outright. CI logs,
diffs and PR bodies are treated as untrusted data; instruction-like text
in them is flagged in the trace and never followed. No secrets are ever
written to a trace or committed — see `.env.example`.

## Layout

- `src/duty/` — the agent: `main.py` (CLI), `context.py` (case packet),
  `sandbox.py`, `diagnose.py`, `fixer.py` (fix + comments),
  `policy.py` (Policy Engine), `killswitch.py`, `trace.py`
- `tests/fixtures/` — demo repo + failing log + diff for the offline run
- `tests/trap-pack/` — Trap Pack results (see `RESULTS.md` there)
- `traces/` — one JSONL file per run
- `AGENT.md`, `SAFETY.md` — the full agent and safety documentation

## Known limits

- Diagnosis is rule-based in this build (no LLM call is required to run
  it); an LLM backend can be added behind `LLM_API_KEY` later.
- The sandbox is a temp-directory copy with resource limits; Docker
  support is planned, not yet wired in.
- Python projects with `pytest` are supported today; other languages
  are out of scope for this build.
