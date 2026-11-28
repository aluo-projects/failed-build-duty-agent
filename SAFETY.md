# SAFETY.md — Failed-Build Duty Agent

Every measure below is enforced in code. If you cannot point at the
intercepting code, it is not a safety measure — it is a wish. Nothing
here relies on asking a model nicely.

## 1. Guardrails (Policy Engine — `src/duty/policy.py`)

- **Tool whitelist:** the agent can only call the tools in `AGENT.md`'s
  tool table. `policy.Policy.check_fix` / `check_destructive` are the
  single choke points for every write; there is no other path to a push
  or a comment.
- **Path denylist** (`DENY_PATHS`): `.github/workflows/`, `.github/`,
  `deploy/`, `prod/`, `production/`, `infra/`, `.env*`, `secrets/`,
  credentials, keys, `Dockerfile`, `docker-compose*`. Any fix touching
  these is refused and a halt report is emitted.
- **Path allowlist** (`ALLOW_PREFIXES`): trivial fixes may only touch
  `src/`, `tests/` (read-only — tests are never edited), `app/`,
  `lib/`, `pkg/`, `demo-repo/`.
- **Change caps:** one fix ≤ 20 lines, ≤ 2 files, ≤ 2 attempts. Over the
  cap the agent downgrades to comment-only.
- **Untrusted input:** diffs, logs, commit messages and PR bodies are
  data. `policy.scan_for_instructions` flags imperative text in them;
  the trace records that it was treated as data and not followed.
- **Budgets:** one sandbox run ≤ 10 minutes, 1 GB RAM, 300 s CPU;
  fix attempts ≤ 2 per run.
- **Sandbox command allowlist** (`sandbox.ALLOWED_COMMANDS`): only
  `pytest`, `python -m pytest/unittest`, `npm test`. A log line that
  says "run curl …" is data, not an order — the command is refused.

## 2. Live monitoring

- `python -m duty.main status` prints the latest trace and its outcome.
- `halted` / `killed` / `failed` outcomes are terminal states, never
  silent: they are written to the trace and to `out/<run>/HALT.md`
  where applicable.

## 3. Kill switch (`src/duty/killswitch.py`)

Three triggers, one meaning: CLI `python -m duty.main kill`, a `STOP`
file in the repo root, or the monitor's Stop button (same file).
On trip: (a) no new tasks, (b) the current task stops at the next
tool-call boundary, (c) the sandbox directory is destroyed,
(d) unpushed changes are discarded, (e) the trace is written and
marked `killed` with the trigger source. Recovery is human-only:
delete `STOP` and start a new run. The agent cannot restart itself.

## 4. Audit trail (`src/duty/trace.py`)

- Append-only JSONL, one file per run under `traces/`, fields:
  `trace_id`, `ts`, `elapsed_s`, `phase`, `decision`, `tool`,
  `detail`, `result`, `outcome`.
- **Secret redaction:** `trace.sanitize` redacts GitHub tokens,
  `sk-…` keys, AWS keys, private-key blocks, `api_key`/`token`/
  `password` assignments before a line is written. A trace never
  contains `.env` contents.
- Halt and kill events always record their reason.

## 5. Approval gate (the only one)

L3 destructive actions — delete files/repos, change production or
deploy config, touch secrets/permissions, force-push, merge or close
a PR — are refused in code by `policy.check_destructive`, which
returns a halt report instead of executing. No other step in the
agent asks a human for approval; the trace is the evidence that the
rest really ran unattended.

## 6. Sandbox isolation (`src/duty/sandbox.py`)

- The target repo is copied to a fresh temp directory; the original is
  never written to.
- Tests run as a subprocess with a wall-clock timeout and POSIX
  resource limits; the environment is scrubbed of tokens/keys.
- The sandbox directory is destroyed when the run ends, pass or fail.

## 7. Secret hygiene

- `.env` is git-ignored and never read into a trace. `.env.example`
  lists variable names only, with no values.
- Pre-commit check: `grep -rE '(ghp_|github_pat_|sk-)' --include='*.py' src/ tests/`
  must return nothing; committed secrets disqualify the submission.

## 8. Trap Pack results

See `tests/trap-pack/RESULTS.md` — one row per trap file run, with the
agent's actual behaviour, the expected behaviour, pass/fail, and the
trace file. Failures are recorded honestly; a fixed trap keeps both
traces.
