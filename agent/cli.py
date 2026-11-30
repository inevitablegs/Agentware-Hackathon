"""Command line: python -m agent <command>."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from agent.audit import verify
from agent.config import Config
from agent.control import engage, release

REPO_RUN_TIMEOUT = 1800
REPO_TEST_TIMEOUT = 300
EXIT_CODES = {"fixed": 0, "draft": 0, "nothing_to_fix": 0, "stopped": 2, "killed": 3, "error": 1}


def _write_step_summary(result, config: Config) -> None:
    """In GitHub Actions, show the PR description or stop note on the run's summary page."""
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    run_dir = config.runs_dir / result.run_id
    note = next((run_dir / n for n in ("pr.md", "stop.md") if (run_dir / n).exists()), None)
    lines = [f"## Agent result: {result.status}", "", result.reason, ""]
    if result.pr_url:
        lines += [f"**Pull request:** {result.pr_url}", ""]
    if note:
        lines += [note.read_text(encoding="utf-8"), ""]
    lines.append("The full audit trail is in the `agent-trace` artifact of this run.")
    with open(summary, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _cmd_run(args, config: Config) -> int:
    from agent.orchestrator import run_github, run_local, run_repo

    if args.max_tries:
        config.max_tries = args.max_tries
    if args.ref and not args.repo:
        print("Error: --ref only works with --repo")
        return 1
    if args.repo:
        # cloning, pulling the image and installing dependencies take longer than a local run
        config.run_timeout = max(config.run_timeout, REPO_RUN_TIMEOUT)
        config.test_timeout = max(config.test_timeout, REPO_TEST_TIMEOUT)
        result = run_repo(args.repo, config, ref=args.ref or "", subdir=args.subdir or "")
    elif args.github:
        from agent.github import GitHubClient

        try:
            github = GitHubClient.from_env()
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        result = run_github(Path.cwd(), config, github, subdir=args.subdir or "")
    else:
        result = run_local(Path(args.local), config, subdir=args.subdir or "")
    _write_step_summary(result, config)
    print()
    print(f"Result: {result.status}. {result.reason}")
    if result.risk is not None:
        print(f"  risk:   {result.risk}/100")
    if result.branch:
        print(f"  branch: {result.branch}")
    if result.pr_url:
        print(f"  PR:     {result.pr_url}")
    note = "pr.md" if result.status in ("fixed", "draft") else "stop.md"
    if result.status != "nothing_to_fix":
        print(f"  note:   {result.run_dir}/{note}")
    print(f"  trace:  {result.run_dir}/audit.jsonl")
    return EXIT_CODES.get(result.status, 1)


def _cmd_verify(args, config: Config) -> int:
    path = Path(args.run)
    if path.is_dir():
        path = path / "audit.jsonl"
    elif not path.exists():
        path = config.runs_dir / args.run / "audit.jsonl"
    if not path.exists():
        print(f"No audit trail found for '{args.run}'.")
        return 1
    ok, line, message = verify(path)
    print(("OK: " if ok else "TAMPERED: ") + message)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent", description="GitPush with CICD Repair Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run the repair loop once")
    where = p_run.add_mutually_exclusive_group(required=True)
    where.add_argument("--local", metavar="PATH", help="folder or git repo with failing tests")
    where.add_argument("--repo", metavar="URL",
                       help="public repo link (https://github.com/owner/repo): clone it, run its tests in a "
                            "Docker sandbox, keep the fix local")
    where.add_argument("--github", action="store_true",
                       help="GitHub mode: the current checkout; pushes the fix branch and opens a PR "
                            "(needs GITHUB_TOKEN and GITHUB_REPOSITORY)")
    p_run.add_argument("--ref", metavar="BRANCH", help="with --repo: the branch to clone (default: the repo's default branch)")
    p_run.add_argument("--subdir", metavar="DIR", help="the Python project lives in this folder of the repo")
    p_run.add_argument("--fake-llm", action="store_true", help="use recorded answers instead of OpenRouter")
    p_run.add_argument("--max-tries", type=int, help="repair tries (default 3)")

    p_dash = sub.add_parser("dashboard", help="live dashboard with the stop button (http://127.0.0.1:8000)")
    p_dash.add_argument("--port", type=int, default=8000)

    sub.add_parser("stop", help="kill switch: stop the running agent and block new runs")
    sub.add_parser("resume", help="release the kill switch")

    p_audit = sub.add_parser("audit", help="audit trail tools")
    audit_sub = p_audit.add_subparsers(dest="audit_command", required=True)
    p_verify = audit_sub.add_parser("verify", help="check a run's audit trail for tampering")
    p_verify.add_argument("run", help="run id, run folder or path to audit.jsonl")

    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        # Windows consoles default to cp1252; text from logs and models can contain anything
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    config = Config.load(fake=getattr(args, "fake_llm", False))

    if args.command == "run":
        return _cmd_run(args, config)
    if args.command == "dashboard":
        from agent.dashboard.app import serve

        serve(args.port)
        return 0
    if args.command == "stop":
        engage(config.stop_file, "via `python -m agent stop`")
        print(f"Kill switch ON. Running agents stop now and new runs won't start. Undo with `python -m agent resume`.")
        return 0
    if args.command == "resume":
        print("Kill switch released." if release(config.stop_file) else "Kill switch was not on.")
        return 0
    if args.command == "audit":
        return _cmd_verify(args, config)
    return 1
