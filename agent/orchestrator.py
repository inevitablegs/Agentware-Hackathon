"""Orchestrator: runs the five agents in order and decides when to stop.

Collector -> (Diagnoser -> Gatekeeper policy -> Repairer) up to MAX_TRIES -> Gatekeeper risk -> Publisher

The kill switch and the budgets are checked between every step, and running
commands are cancelled if the kill switch is pressed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import traceback
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from agent.agents.collector import Collector, imported_sources
from agent.agents.diagnoser import Diagnoser, find_injection
from agent.agents.gatekeeper import Gatekeeper
from agent.agents.publisher import Publisher
from agent.agents.repairer import Repairer
from agent.audit import AuditLog
from agent.config import Config, rel
from agent.control import Control
from agent.errors import AgentStop, BudgetExceeded, DiagnosisInvalid, NeedsHuman, StopRequested
from agent.guard.git import GitGuard
from agent.guard.outbound import repo_paths, scrub_diagnosis
from agent.guard.patch import is_test_file, normalize_path
from agent.guard.shell import ShellGuard
from agent.llm import FakeLLM, OpenRouterLLM, UsageTracker
from agent.models import Diagnosis, FailureReport, RunResult
from agent.sandbox import DockerSandbox

MAX_CONTEXT_FILES = 6
MAX_FILE_CHARS = 20_000
MIN_REQUESTS_LEFT = 3


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def slugify(text: str, max_words: int = 6) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())[:max_words]
    return "-".join(words)[:50].strip("-") or "fix"


TITLE_MAX = 72


def pr_title(diagnosis: Diagnosis) -> str:
    """First sentence of the root cause, shortened at a word boundary."""
    first = re.split(r"(?<=[.!?])\s", diagnosis.root_cause.strip(), maxsplit=1)[0].rstrip(".")
    title = "fix: " + first
    if len(title) <= TITLE_MAX:
        return title
    cut = title[: TITLE_MAX - 3].rsplit(" ", 1)[0].rstrip(",;:-")
    return cut + "..."


def github_run_url() -> str:
    """Link to the current GitHub Actions run, where the trace artifact lives."""
    server, repo, run_id = (os.environ.get(k, "") for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{server}/{repo}/actions/runs/{run_id}" if server and repo and run_id else ""


class Run:
    def __init__(self, target: Path, config: Config, *, subdir: str = "", github=None, repo_url: str = "", ref: str = ""):
        self.target = Path(target)
        self.config = config
        self.subdir = subdir.strip().strip("/\\")
        self.github = github  # GitHubClient in GitHub mode, else None
        self.repo_url = repo_url  # repo-link mode: clone this, run its tests in a Docker sandbox
        self.ref = ref
        self.label = repo_url + (f" ({ref})" if ref else "") if repo_url else rel(self.target)
        self.base_branch = ""
        self.run_id = new_run_id()
        self.run_dir = config.runs_dir / self.run_id
        self.run_ws = config.workspace_dir / self.run_id
        self.audit = AuditLog(self.run_dir / "audit.jsonl", secrets=[config.openrouter_api_key or ""])
        self.control = Control(config.stop_file, config.run_timeout)
        self.shell = ShellGuard(self.audit, self.control)
        self.git = GitGuard(self.audit, self.control, config.workspace_dir)
        self.sandbox = (
            DockerSandbox(self.run_id, self.audit, self.control, image=config.sandbox_image,
                          workspace=config.workspace_dir, install_timeout=config.install_timeout)
            if repo_url else None
        )
        self.collector = Collector(self.shell, self.git, self.audit, timeout=config.test_timeout, run_dir=self.run_dir,
                                   sandbox=self.sandbox)
        self.repairer = Repairer(self.git, self.collector, self.audit, self.run_ws)
        self.gatekeeper = Gatekeeper(self.audit, config.max_changed_lines)
        self.publisher = Publisher(self.audit, self.run_dir, run_url=github_run_url() if github is not None else "")
        self.llm, self.llm_label, self.usage = self._make_llm()
        self.diagnoser = Diagnoser(self.llm, self.audit)
        if self.github is not None:
            self.github.audit = self.audit
        self.diagnoses: list[Diagnosis] = []
        self.report: FailureReport | None = None
        self.suspicious: list[str] = []  # instruction-like snippets found in the inputs

    # ------------------------------------------------------------------ setup

    def _make_llm(self):
        cfg = self.config
        if cfg.use_fake_llm:
            why = "--fake-llm" if cfg.openrouter_api_key else "no OPENROUTER_API_KEY set"
            return FakeLLM(cfg.fake_llm_file), f"fake LLM, recorded answers only ({why})", None
        usage = UsageTracker(cfg.runs_dir / "llm_usage.json", cfg.llm_daily_cap)
        llm = OpenRouterLLM(
            cfg.openrouter_api_key,
            cfg.llm_models,
            usage=usage,
            control=self.control,
            audit=self.audit,
            timeout=cfg.llm_timeout,
            max_requests=cfg.llm_max_requests_per_run,
        )
        return llm, "OpenRouter: " + ", ".join(cfg.llm_models), usage

    def _check_subdir(self, root: Path) -> None:
        if self.subdir:
            sub = normalize_path(self.subdir)
            if sub is None or not (root / sub).is_dir() or (root / sub).is_symlink():
                raise AgentStop(f"project folder '{self.subdir}' not found inside {self.label if self.repo_url else rel(root)}")
            self.subdir = sub

    def _prepare_repo(self) -> Path:
        if self.repo_url:
            repo = self.run_ws / "repo"
            self.audit.event("run.clone", f"cloning {self.label} (shallow, no symlinks)", url=self.repo_url, ref=self.ref)
            self.git.clone(self.repo_url, repo, self.ref)
            self._check_subdir(repo)
            return repo
        target = self.target.resolve()
        if not target.is_dir():
            raise AgentStop(f"{target} is not a folder")
        self._check_subdir(target)
        if (target / ".git").exists():
            self.audit.event("run.repo", f"working on the git repo at {rel(target)}")
            return target
        if self.github is not None:
            raise AgentStop("GitHub mode needs a git checkout")
        scratch = self.run_ws / "repo"
        shutil.copytree(target, scratch, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".venv", "*.pyc", ".git"))
        self.git.init_scratch(scratch)
        self.audit.event("run.scratch_repo", f"{rel(target)} is not a git repo, so the agent works on a scratch copy", scratch=rel(scratch))
        return scratch

    def _preflight(self, repo: Path) -> None:
        head = self.git.run(["symbolic-ref", "-q", "--short", "HEAD"], cwd=repo, check=False)
        if head.code != 0:
            raise AgentStop("HEAD is detached; check out a branch first")
        self.base_branch = head.out.strip()
        if self.base_branch.startswith("agentic-fix/"):
            raise AgentStop("this is the agent's own fix branch; not repairing it again")
        if self.git.run(["status", "--porcelain", "--untracked-files=no"], cwd=repo).out.strip():
            raise AgentStop("the repo has uncommitted changes or conflicts; commit or stash them first")
        if self.github is not None:
            open_prs = self.github.open_agent_pulls(self.base_branch)
            if open_prs:
                raise AgentStop(f"an agent PR into {self.base_branch} is already open: {open_prs[0].get('html_url', '')}")
        left = None
        if self.usage is not None:
            left = self.usage.left_today()
            if left < MIN_REQUESTS_LEFT:
                raise BudgetExceeded(f"only {left} free-model requests left today (UTC); need at least {MIN_REQUESTS_LEFT}")
        self.audit.event("preflight.ok", "pre-flight checks passed", llm_requests_left_today=left)

    def _editable(self, report: FailureReport, root: Path) -> set[str]:
        """Files a fix may touch: the traceback, the recent change, and code the failing tests import."""
        paths = {f.path for f in report.frames} | set(report.recent_files)
        for test_file in sorted({f.path for f in report.frames if is_test_file(f.path)}):
            paths.update(imported_sources(test_file, root))
        editable = {p for p in paths if not is_test_file(p)}
        self.audit.event("collect.editable", f"files a fix may change: {', '.join(sorted(editable)) or 'none'}", files=sorted(editable))
        return editable

    def _context_files(self, root: Path, report: FailureReport, editable: set[str]) -> dict[str, tuple[str, bool]]:
        ordered: list[str] = []
        for path in [f.path for f in reversed(report.frames)] + sorted(editable):
            if path not in ordered:
                ordered.append(path)
        files = {}
        for path in ordered[:MAX_CONTEXT_FILES]:
            full = root / path
            if full.is_file() and not full.is_symlink() and full.resolve().is_relative_to(root.resolve()):
                files[path] = (full.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS], path in editable)
        return files

    # -------------------------------------------------------------------- run

    def execute(self) -> RunResult:
        self.audit.event(
            "run.started",
            f"run {self.run_id} on {self.label} ({self.llm_label})",
            target=self.label,
            llm=self.llm_label,
            max_tries=self.config.max_tries,
        )
        try:
            result = self._run()
        except StopRequested as e:
            result = self._stopped("killed", e.reason)
        except KeyboardInterrupt:
            result = self._stopped("killed", "interrupted (Ctrl+C or a cancel signal)")
        except AgentStop as e:
            result = self._stopped("stopped", e.reason)
        except Exception as e:  # a bug, not a decision: record everything
            self.audit.event("run.error", f"unexpected error: {e!r}", traceback=traceback.format_exc())
            result = RunResult(self.run_id, "error", f"unexpected error: {e!r}", rel(self.run_dir))
        finally:
            if self.sandbox is not None:
                self.sandbox.stop()
            self.repairer.cleanup()
        self.audit.event("run.finished", f"{result.status}: {result.reason}", result=asdict(result))
        (self.run_dir / "result.json").write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")
        return result

    def _stopped(self, status: str, reason: str) -> RunResult:
        self.publisher.write_stop(
            run_id=self.run_id, status=status, reason=reason, report=self.report,
            diagnoses=self.diagnoses, suspicious=self.suspicious,
        )
        return RunResult(self.run_id, status, reason, rel(self.run_dir))

    def _run(self) -> RunResult:
        cfg = self.config
        self.control.check()
        if self.sandbox is not None:
            self.sandbox.check_available()
        repo = self._prepare_repo()
        self._preflight(repo)
        project = self.repairer.setup(repo, self.subdir)
        if self.sandbox is not None:
            self.sandbox.start(project)
            self.sandbox.install(project)

        report = self.collector.collect(project)
        self.report = report
        if report.passed:
            return RunResult(self.run_id, "nothing_to_fix", "all tests already pass", rel(self.run_dir))
        if self.collector.run_tests(project, label="flaky check").passed:
            raise AgentStop("the failing tests passed on a re-run, so they look flaky; not patching")
        self.audit.event("collect.not_flaky", "still failing on a re-run, so not flaky")

        editable = self._editable(report, project)
        suspicious = self.suspicious
        suspicious += find_injection([report.log_tail, report.recent_diff, report.error_message])
        history: list[str] = []
        flags: list[str] = []
        current = report
        tries = 0
        passed = False

        for attempt in range(1, cfg.max_tries + 1):
            self.control.check()
            tries = attempt
            self.audit.event("repair.try", f"try {attempt} of {cfg.max_tries}: {current.summary()}", attempt=attempt)
            files = self._context_files(project, current, editable)
            suspicious += [s for s in find_injection(c for c, _ in files.values()) if s not in suspicious]
            if suspicious:
                self.audit.event("guard.injection_suspected", "instruction-like text found in the inputs; treated as data", snippets=suspicious)

            try:
                diagnosis = self.diagnoser.diagnose(current, files, history)
            except DiagnosisInvalid as e:
                self.audit.event("diagnose.invalid", f"answer rejected: {e}")
                history.append(f"Try {attempt}: your answer was rejected because {e}. Reply with valid JSON only.")
                continue
            # The model's words go into the PR, the commit and the branch name: nothing copied from untrusted input may ride along.
            untrusted = "\n".join([report.log_tail, report.recent_diff, report.error_message,
                                   current.log_tail, current.error_message])
            allowed = "\n".join([c for c, _ in files.values()] + current.failing_tests)
            diagnosis, removed = scrub_diagnosis(diagnosis, untrusted=untrusted, allowed=allowed, paths=repo_paths(project))
            if removed:
                self.audit.event("guard.outbound_scrubbed",
                                 f"removed {len(removed)} string(s) copied from untrusted input out of the model's text",
                                 removed=removed)
            self.diagnoses.append(diagnosis)
            if not diagnosis.edits:
                raise AgentStop(f"the model found no safe fix: {diagnosis.root_cause}")

            policy = self.gatekeeper.check(diagnosis, root=project, editable=editable)
            if policy.decision == "escalate":
                raise NeedsHuman("the fix needs a human decision: " + "; ".join(policy.reasons))
            if policy.decision == "refuse":
                history.append(f"Try {attempt}: your edits were refused: {'; '.join(policy.reasons)}")
                continue
            flags.extend(policy.flags)

            outcome = self.repairer.apply_and_test(policy, current)
            if outcome.passed:
                passed = True
                break
            if outcome.progress:
                history.append(f"Try {attempt}: your edits were kept because they made progress. New failure: {outcome.after.summary()}")
                current = outcome.after
                editable |= self._editable(current, project)
            else:
                history.append(f"Try {attempt}: your edits made no progress and were rolled back. Still failing: {outcome.after.summary()}")

        if not passed:
            raise AgentStop(f"no green build after {cfg.max_tries} tries")

        diff, changed, files = self.repairer.final_diff()
        verdict = self.gatekeeper.score(
            diagnoses=self.diagnoses, changed_lines=changed, files=files, flags=flags, suspicious=suspicious, tries=tries
        )
        if verdict.decision == "reject":
            raise AgentStop(f"risk {verdict.risk}/100 is too high to publish")

        final = self.diagnoses[-1]
        branch = f"agentic-fix/{slugify(final.root_cause)}-{self.run_id[-4:]}"
        title = pr_title(final)
        body = f"Root cause: {final.root_cause}\n\nAgent run {self.run_id}, risk {verdict.risk}/100."
        commit = self.repairer.commit(branch, title, body, files)
        (self.run_dir / "patch.diff").write_text(diff, encoding="utf-8")
        pr_path = self.publisher.write_pr(
            run_id=self.run_id, title=title, branch=branch, commit=commit, verdict=verdict,
            diagnoses=self.diagnoses, before=report, diff=diff, tries=tries, max_tries=cfg.max_tries,
        )
        status = "fixed" if verdict.decision == "ready" else "draft"

        if self.github is None:
            where = f" in {rel(repo)} (not pushed)" if self.repo_url else ""
            return RunResult(self.run_id, status, f"tests pass; fix committed on {branch}{where}", rel(self.run_dir), branch, verdict.risk)

        self.control.check()
        self.repairer.push(branch)
        draft = verdict.decision == "draft"
        url = self.github.create_pull(
            head=branch, base=self.base_branch, title=title, body=pr_path.read_text(encoding="utf-8"), draft=draft
        )
        self.audit.event("publish.pull_request", f"opened {'a draft' if draft else 'a'} PR into {self.base_branch}: {url}", url=url, draft=draft)
        return RunResult(
            self.run_id, status, f"tests pass; PR opened into {self.base_branch}", rel(self.run_dir), branch, verdict.risk, url
        )


def run_local(target: Path, config: Config, *, subdir: str = "") -> RunResult:
    return Run(target, config, subdir=subdir).execute()


def run_repo(url: str, config: Config, *, ref: str = "", subdir: str = "") -> RunResult:
    """Clone a public repo, run its tests in a Docker sandbox and repair it. The fix stays local."""
    return Run(config.workspace_dir, config, subdir=subdir, repo_url=url, ref=ref).execute()


def run_github(repo: Path, config: Config, github, *, subdir: str = "") -> RunResult:
    return Run(repo, config, subdir=subdir, github=github).execute()
