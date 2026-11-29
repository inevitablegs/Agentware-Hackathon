"""Repairer: applies checked edits in a separate git worktree and re-runs the tests. No LLM.

The original checkout is never touched. Rolling back means restoring the
previous file contents; cleaning up means deleting the worktree.

`project` is the folder the tests run in: the worktree itself, or a
subfolder of it when the Python project lives inside a bigger repo.
"""

from __future__ import annotations

from pathlib import Path

from agent.config import rel
from agent.errors import AgentStop
from agent.models import FailureReport, PolicyResult, RepairResult


def made_progress(before: FailureReport, after: FailureReport) -> bool:
    if after.passed:
        return True
    if len(after.failing_tests) < len(before.failing_tests):
        return True
    return after.signature != before.signature and len(after.failing_tests) <= len(before.failing_tests)


class Repairer:
    def __init__(self, git, collector, audit, run_workspace: Path):
        self.git = git
        self.collector = collector
        self.audit = audit
        self.run_workspace = Path(run_workspace)
        self.repo: Path | None = None
        self.worktree: Path | None = None
        self.project: Path | None = None

    def setup(self, repo: Path, subdir: str = "") -> Path:
        worktree = self.run_workspace / "worktree"
        self.run_workspace.mkdir(parents=True, exist_ok=True)
        self.git.run(["worktree", "add", "--detach", str(worktree), "HEAD"], cwd=repo)
        self.repo, self.worktree = Path(repo), worktree
        self.project = worktree / subdir if subdir else worktree
        where = f" (project folder: {subdir})" if subdir else ""
        self.audit.event("repair.worktree", f"working in a separate git worktree: {rel(worktree)}{where}")
        return self.project

    def apply_and_test(self, policy: PolicyResult, before: FailureReport) -> RepairResult:
        snapshot: dict[str, bytes] = {}
        for path, content in policy.new_contents.items():
            target = self.project / path
            snapshot[path] = target.read_bytes()
            with open(target, "w", encoding="utf-8", newline="") as f:
                f.write(content)
        self.audit.event("repair.applied", f"applied edits to {', '.join(policy.files)}", files=policy.files)

        after = self.collector.run_tests(self.project, label="after the fix")
        progress = made_progress(before, after)
        if after.passed:
            self.audit.event("repair.green", "tests pass with the fix")
        elif progress:
            self.audit.event("repair.progress", f"progress, keeping the edits; now: {after.summary()}")
        else:
            for path, data in snapshot.items():
                (self.project / path).write_bytes(data)
            self.audit.event("repair.rolled_back", "no progress, edits rolled back", files=list(snapshot))
        return RepairResult(passed=after.passed, progress=progress, after=after)

    def final_diff(self) -> tuple[str, int, list[str]]:
        """The whole change, with paths relative to the project folder."""
        numstat = self.git.run(["diff", "--relative", "--numstat"], cwd=self.project).out
        changed, files = 0, []
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                added, deleted, path = parts
                changed += (int(added) if added.isdigit() else 0) + (int(deleted) if deleted.isdigit() else 0)
                files.append(path)
        diff = self.git.run(["diff", "--relative"], cwd=self.project).out
        return diff, changed, files

    def commit(self, branch: str, title: str, body: str, files: list[str]) -> str:
        self.git.run(["switch", "-c", branch], cwd=self.project)
        self.git.run(["add", "--", *files], cwd=self.project)
        self.git.run(["commit", "-q", "-m", title, "-m", body], cwd=self.project)
        sha = self.git.run(["rev-parse", "HEAD"], cwd=self.project).out.strip()
        self.audit.event("publish.commit", f"committed the fix on branch {branch} ({sha[:10]})", branch=branch, commit=sha)
        return sha

    def push(self, branch: str) -> None:
        self.git.run(["push", "origin", branch], cwd=self.project)
        self.audit.event("publish.push", f"pushed {branch} to origin", branch=branch)

    def cleanup(self) -> None:
        """Delete the worktree. Not cancellable: it must also run after the kill switch."""
        if not (self.repo and self.worktree):
            return
        try:
            self.git.run(["worktree", "remove", "--force", str(self.worktree)], cwd=self.repo, check=False, cancellable=False)
            self.git.run(["worktree", "prune"], cwd=self.repo, check=False, cancellable=False)
            self.audit.event("repair.cleanup", "worktree removed")
        except AgentStop as e:
            self.audit.event("repair.cleanup_failed", f"could not remove the worktree: {e.reason}")
        finally:
            self.worktree = None
