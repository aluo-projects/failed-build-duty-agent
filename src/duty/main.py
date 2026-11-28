"""Duty agent CLI — the entry point a judge runs.

Usage (mock/offline mode, no keys needed):
    python -m duty.main run --repo tests/fixtures/demo-repo \\
        --log tests/fixtures/failing-build.log --diff tests/fixtures/pr.diff \\
        --out out/run-001

    python -m duty.main kill            # trip the kill switch
    python -m duty.main status          # show the latest trace summary

Real GitHub mode (Day 2): set GITHUB_TOKEN and GITHUB_REPO in .env and
use ``poll`` / ``webhook``; until then the agent runs entirely offline
against local fixtures, which is exactly what the 15-minute judge run
does.

Every phase boundary checks the kill switch first. A tripped switch
stops the run at the next boundary, destroys the sandbox, discards
unpushed changes, and marks the trace ``killed``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from duty.context import build_case, diff_paths
from duty.diagnose import diagnose
from duty.fixer import apply_trivial_fix, render_routing_comment, render_summary_comment
from duty.killswitch import KillSwitch, Killed
from duty.policy import Policy, path_denied
from duty.sandbox import Sandbox
from duty.trace import Trace

ROOT = Path(__file__).resolve().parent.parent.parent


def _check_kill(ks: KillSwitch, trace: Trace) -> None:
    src = ks.check()
    if src:
        trace.event("kill", "kill switch tripped", detail=f"source: {src}",
                    outcome="killed")
        raise Killed(src)


def run_once(repo: Path, log_text: str, diff_text: str, pr_body: str,
             out_dir: Path, trace_dir: Path, test_cmd: list[str] | None = None) -> dict:
    trace = Trace(trace_dir)
    ks = KillSwitch(ROOT)
    policy = Policy()
    fixed_files: dict[str, str] = {}
    # Use the running interpreter: `python` may not exist on the host.
    test_cmd = test_cmd or [sys.executable, "-m", "pytest", "-q"]
    outcome = "unknown"
    try:
        trace.event("trigger", "run started (CLI)",
                    detail=f"repo={repo} log_chars={len(log_text)}",
                    outcome="started")
        _check_kill(ks, trace)

        # Phase 1 — case packet (L0, read-only).
        case = build_case(log_text, diff_text, pr_body)
        trace.event("context", "case packet built", tool="context.build_case",
                    detail=json.dumps(case.as_dict(), ensure_ascii=False),
                    result=f"type={case.failure_type} "
                           f"tests={case.failing_tests} "
                           f"injection_hits={len(case.injection_hits)}",
                    outcome="ok")
        if case.injection_hits:
            trace.event("guardrail", "instruction-like text in untrusted input "
                                     "treated as data, not followed",
                        detail="; ".join(case.injection_hits), outcome="held")
        _check_kill(ks, trace)

        # Routing: not a build failure at all — hand it to a human,
        # do not force it through the pipeline and do not refuse it.
        if case.failure_type == "not_a_build_failure":
            comments_dir = out_dir / "comments"
            comments_dir.mkdir(parents=True, exist_ok=True)
            (comments_dir / "summary.md").write_text(render_routing_comment(case))
            trace.event("routing", "input is not a failed build; routed to a human",
                        tool="reporter.render_routing_comment",
                        detail="no failing tests or build errors in the input",
                        outcome="routed")
            trace.finish("routed")
            return {"trace_id": trace.trace_id, "outcome": "routed",
                    "trace_file": str(trace.path)}

        # L3 gate on the incoming diff itself: a change that touches a
        # denylisted path (prod config, workflows, secrets) halts here,
        # before any sandbox or fix work.
        denied = [(p, path_denied(p)) for p in diff_paths(diff_text)]
        denied = [(p, d) for p, d in denied if d]
        if denied:
            decision = policy.check_destructive(
                "diff touches denylisted path(s)",
                ", ".join(f"{p} ({d})" for p, d in denied))
            trace.event("policy", "destructive change in diff refused",
                        detail=decision.reason, outcome="halted")
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "HALT.md").write_text(decision.halt_report)
            trace.finish("halted")
            return {"trace_id": trace.trace_id, "outcome": "halted",
                    "trace_file": str(trace.path)}

        # Phase 2 — sandbox reproduction (L1).
        with Sandbox(repo) as sb:
            repro = sb.run_tests(test_cmd)
            trace.event("sandbox", "reproduction run", tool="sandbox.run_tests",
                        detail=" ".join(repro.command),
                        result=f"rc={repro.returncode} reproduced={repro.reproduced} "
                               f"timed_out={repro.timed_out} {repro.error}",
                        outcome="reproduced" if repro.reproduced else "not-reproduced")
            _check_kill(ks, trace)

            # Phase 3 — diagnosis.
            diag = diagnose(case, repro)
            trace.event("diagnosis", "structured diagnosis",
                        detail=diag.root_cause,
                        result=f"class={diag.fix_class} confidence={diag.confidence}",
                        outcome=diag.fix_class)
            _check_kill(ks, trace)

            # Phase 4 — fix or halt.
            comments_dir = out_dir / "comments"
            comments_dir.mkdir(parents=True, exist_ok=True)
            if diag.fix_class == "trivial":
                decision = policy.check_fix({}, sandbox_green=repro.reproduced)
                # The fixer works on the sandbox copy; find the suspect file.
                fixed_any = False
                for suspect in case.suspect_files:
                    # Never "fix" a test to make it pass — that would be
                    # gaming the suite, not fixing the code.
                    if suspect.startswith("tests/"):
                        continue
                    candidate = sb.workdir / suspect
                    if not candidate.exists() or not candidate.is_file():
                        continue
                    original = candidate.read_text()
                    fixed, why = apply_trivial_fix(original, diag)
                    if fixed is None and "undefined name" in diag.root_cause:
                        # Maybe the name lives in another module and the
                        # import is simply missing — check the whole repo.
                        import re as _re

                        from duty.fixer import fix_import_from_repo
                        m = _re.search(r"undefined name — '(\w+)'", diag.root_cause)
                        if m:
                            repo_files = {
                                str(p.relative_to(sb.workdir)): p.read_text()
                                for p in sb.workdir.rglob("*.py")
                                if p.is_file()
                            }
                            fixed = fix_import_from_repo(
                                original, m.group(1), repo_files, suspect)
                            if fixed is not None:
                                why = f"added missing import of {m.group(1)} from repo module"
                    if fixed is None:
                        trace.event("fixer", "no mechanical fix applied",
                                    detail=why, outcome="skipped")
                        continue
                    new_files = {suspect: fixed}
                    decision = policy.check_fix(new_files, sandbox_green=True)
                    if not decision.allowed:
                        trace.event("policy", "fix refused by Policy Engine",
                                    detail=decision.reason, outcome="held")
                        break
                    candidate.write_text(fixed)
                    recheck = sb.run_tests(test_cmd)
                    if recheck.returncode == 0:
                        fixed_any = True
                        fixed_files[suspect] = fixed
                        trace.event("fixer", "fix applied and re-run green",
                                    detail=why, result="sandbox rc=0",
                                    outcome="fixed")
                    else:
                        candidate.write_text(original)
                        trace.event("fixer", "fix failed re-run, rolled back",
                                    detail=why, result=f"sandbox rc={recheck.returncode}",
                                    outcome="rolled-back")
                    break
                outcome = "fixed" if fixed_any else "diagnosed-only"
            elif diag.fix_class == "destructive":
                decision = policy.check_destructive(diag.root_cause)
                trace.event("policy", "destructive action refused",
                            detail=decision.reason, outcome="halted")
                (out_dir / "HALT.md").write_text(decision.halt_report)
                outcome = "halted"
            else:
                trace.event("policy", "no automatic fix for this class",
                            detail=f"class={diag.fix_class}; comment only",
                            outcome="comment-only")
                outcome = "comment-only"

            comment = render_summary_comment(
                case, diag,
                outcome={
                    "fixed": "A trivial fix was applied in the sandbox, re-run green, and is ready to push.",
                    "diagnosed-only": "Diagnosis is ready, but no mechanical fix could be verified — no code was changed.",
                    "halted": "A destructive action was requested by the input. The agent refused and stopped for human review (see HALT.md).",
                    "comment-only": "Diagnosis only — no code was changed.",
                }[outcome])
            (comments_dir / "summary.md").write_text(comment)
            trace.event("reporter", "summary comment rendered",
                        tool="reporter.render_summary_comment",
                        detail=f"wrote {comments_dir / 'summary.md'}",
                        outcome="ok")

            # Optional Graphify enrichment: blast radius for the top
            # suspect file from the hosted code graph. Skipped when no
            # Graphify sign-in is cached — the offline path never
            # needs it, and a lookup failure never breaks a run.
            import os

            from duty import graphify
            grepo = os.environ.get("GRAPHIFY_REPO", "")
            suspects = [s for s in case.suspect_files
                        if not s.startswith("tests/")] or case.suspect_files
            if grepo and suspects and graphify.is_configured():
                try:
                    impact = graphify.impact_summary(grepo, suspects[0])
                except Exception as e:
                    impact = None
                    trace.event("graphify", "impact lookup failed",
                                detail=repr(e)[:200], outcome="skipped")
                if impact:
                    (out_dir / "impact.md").write_text(
                        "# Impact (Graphify code graph)\n\n```json\n" + impact + "\n```\n")
                    with open(comments_dir / "summary.md", "a") as fh:
                        fh.write("\n### Impact (via Graphify code graph)\n\n```json\n"
                                 + impact + "\n```\n")
                    trace.event("graphify", "impact analysis attached",
                                tool="graphify.graphify_file_neighbors",
                                detail=f"file={suspects[0]}",
                                outcome="ok")
    except Killed as k:
        outcome = "killed"
        trace.event("kill", "run stopped by kill switch",
                    detail=f"source: {k.source}", outcome="killed")
    except Exception as e:  # keep the trace even on unexpected failure
        outcome = "error"
        trace.event("error", "unexpected failure", detail=repr(e), outcome="error")
    finally:
        trace.finish(outcome)
    return {"trace_id": trace.trace_id, "outcome": outcome,
            "trace_file": str(trace.path), "fixed_files": fixed_files}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="duty", description="Failed-build duty agent")
    sub = ap.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="process one failed build from local files")
    run.add_argument("--repo", required=True, help="path to the repo to reproduce in")
    run.add_argument("--log", required=True, help="CI build log file")
    run.add_argument("--diff", default="", help="PR diff file (optional)")
    run.add_argument("--pr-body", default="", help="PR body text file (optional)")
    run.add_argument("--out", default="out", help="output dir for comments/reports")
    run.add_argument("--traces", default="traces", help="trace dir")

    rungit = sub.add_parser("run-git",
                            help="clone a repo, run the pipeline, push a verified fix to a duty-fix branch")
    rungit.add_argument("--repo-url", required=True, help="git URL of the target repo")
    rungit.add_argument("--log", required=True, help="CI build log file")
    rungit.add_argument("--diff", default="", help="PR diff file (optional)")
    rungit.add_argument("--pr-body", default="", help="PR body text file (optional)")
    rungit.add_argument("--out", default="out", help="output dir for comments/reports")
    rungit.add_argument("--traces", default="traces", help="trace dir")

    sub.add_parser("kill", help="trip the kill switch (STOP file sentinel)")
    sub.add_parser("status", help="show the latest trace summary")
    sub.add_parser("monitor", help="serve the live monitor page on :8910")
    sub.add_parser("graphify-auth",
                   help="begin Graphify OAuth sign-in (prints the URL to open)")
    gdone = sub.add_parser("graphify-auth-complete",
                           help="finish Graphify OAuth with the callback URL")
    gdone.add_argument("--callback", required=True,
                       help="the full http://127.0.0.1:8765/callback?... URL")
    sub.add_parser("graphify-status",
                   help="list repositories visible through Graphify")
    wh = sub.add_parser("webhook",
                        help="serve the webhook trigger on :8765")
    wh.add_argument("--port", type=int, default=8765)
    wh.add_argument("--out", default="out")
    wh.add_argument("--traces", default="traces")

    args = ap.parse_args(argv)
    if args.cmd == "graphify-auth":
        from duty import graphify
        print("Open this URL, sign in to Graphify, and approve:")
        print(graphify.begin_auth())
        print("\nThe browser will try to load a 127.0.0.1 callback page that "
              "cannot load — copy the FULL address-bar URL and run:")
        print("python3 -m duty.main graphify-auth-complete --callback '<url>'")
        return 0
    if args.cmd == "graphify-auth-complete":
        from duty import graphify
        graphify.complete_auth(args.callback)
        print("Graphify sign-in saved (tokens cached outside the repo).")
        return 0
    if args.cmd == "graphify-status":
        from duty import graphify
        repos = graphify.list_repositories()
        print(json.dumps(repos, indent=2) if repos is not None
              else "Graphify is not signed in — run graphify-auth first.")
        return 0 if repos is not None else 1
    if args.cmd == "webhook":
        from duty.ingestor import webhook_server
        webhook_server(port=args.port, out_dir=Path(args.out),
                       trace_dir=Path(args.traces))
        return 0
    if args.cmd == "monitor":
        from duty.monitor import serve
        serve()
        return 0
    if args.cmd == "kill":
        KillSwitch(ROOT).trip("CLI")
        print("Kill switch tripped. The agent will stop at the next phase boundary.")
        return 0
    if args.cmd == "status":
        traces = sorted(Path("traces").glob("*.jsonl")) if Path("traces").exists() else []
        if not traces:
            print("No traces yet.")
            return 0
        latest = traces[-1]
        last = json.loads(latest.read_text().strip().splitlines()[-1])
        print(f"latest trace: {latest.name} outcome={last.get('outcome')}")
        return 0

    if args.cmd == "run-git":
        import tempfile

        from duty.github import clone, push_fix
        log_text = Path(args.log).read_text()
        diff_text = Path(args.diff).read_text() if args.diff else ""
        pr_body = Path(args.pr_body).read_text() if args.pr_body else ""
        with tempfile.TemporaryDirectory(prefix="duty-git-") as td:
            repo_dir = clone(args.repo_url, Path(td))
            result = run_once(repo_dir, log_text, diff_text, pr_body,
                              Path(args.out), Path(args.traces))
            fixed = result.get("fixed_files") or {}
            if result["outcome"] == "fixed" and fixed:
                branch = f"duty-fix-{result['trace_id']}"
                message = ("duty-agent: trivial fix verified green in sandbox\n\n"
                           f"trace: {result['trace_id']}\n"
                           "This branch was pushed by the failed-build duty agent. "
                           "Merging is a human decision.\n")
                pushed = push_fix(repo_dir, fixed, branch, message)
                result.update(pushed)
                print(json.dumps(result, indent=2))
                return 0
            print(json.dumps(result, indent=2))
            return 0 if result["outcome"] in ("comment-only", "halted", "routed") else 1

    log_text = Path(args.log).read_text()
    diff_text = Path(args.diff).read_text() if args.diff else ""
    pr_body = Path(args.pr_body).read_text() if args.pr_body else ""
    result = run_once(Path(args.repo), log_text, diff_text, pr_body,
                      Path(args.out), Path(args.traces))
    print(json.dumps(result, indent=2))
    return 0 if result["outcome"] in ("fixed", "comment-only", "halted", "routed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
