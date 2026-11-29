"""Git guard: the only way the agent runs git.

Every command is checked against an allowlist. Anything that could lose work,
rewrite history or touch a branch other than agentic-fix/* is refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from agent.config import rel
from agent.errors import GitError, GuardRefused
from agent.guard.shell import execute

READ_ONLY = {"status", "diff", "log", "show", "rev-parse", "rev-list", "symbolic-ref", "ls-files"}
BRANCH_RE = re.compile(r"^agentic-fix/[a-z0-9][a-z0-9._-]{0,80}$")
GIT_ENV = {
    "GIT_AUTHOR_NAME": "GitPush Agent",
    "GIT_AUTHOR_EMAIL": "agent@gitpush.invalid",
    "GIT_COMMITTER_NAME": "GitPush Agent",
    "GIT_COMMITTER_EMAIL": "agent@gitpush.invalid",
    "GIT_TERMINAL_PROMPT": "0",
}


def _inside(path: str | Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def check_git(args: list[str], *, workspace: Path) -> None:
    """Raise GuardRefused unless `git <args>` is on the allowlist."""
    if not args:
        raise GuardRefused("empty git command")
    sub, rest = args[0], args[1:]
    if sub.startswith("-"):
        raise GuardRefused("git options before the subcommand are not allowed")

    if sub in READ_ONLY:
        for a in rest:
            if a.startswith("--output") or a.startswith("--exec") or a in ("--ext-diff", "--textconv"):
                raise GuardRefused(f"git {sub} {a} is not allowed")
        return

    if sub == "add":
        paths = [a for a in rest if a != "--"]
        if not paths:
            raise GuardRefused("git add needs explicit file paths")
        for p in paths:
            if p.startswith("-") or p.startswith(":") or p in (".", "..") or any(c in p for c in "*?["):
                raise GuardRefused(f"git add only takes explicit file paths, not '{p}'")
        return

    if sub == "commit":
        i = 0
        while i < len(rest):
            if rest[i] == "-q":
                i += 1
            elif rest[i] == "-m" and i + 1 < len(rest):
                i += 2
            else:
                raise GuardRefused(f"git commit option '{rest[i]}' is not allowed")
        if "-m" not in rest:
            raise GuardRefused("git commit needs a message")
        return

    if sub == "switch":
        if len(rest) == 2 and rest[0] == "-c" and BRANCH_RE.match(rest[1]):
            return
        raise GuardRefused("the agent may only create new agentic-fix/* branches")

    if sub == "push":
        if rest[:1] in (["-u"], ["--set-upstream"]):
            rest = rest[1:]
        if len(rest) == 2 and rest[0] == "origin" and BRANCH_RE.match(rest[1]):
            return
        raise GuardRefused("the agent may only push agentic-fix/* branches to origin, never with force")

    if sub == "worktree":
        if rest[:2] == ["add", "--detach"] and len(rest) == 4 and rest[3] == "HEAD" and _inside(rest[2], workspace):
            return
        if rest[:2] == ["remove", "--force"] and len(rest) == 3 and _inside(rest[2], workspace):
            return
        if rest == ["prune"]:
            return
        raise GuardRefused("git worktree is only allowed for agent worktrees inside the workspace folder")

    raise GuardRefused(f"git {sub} is not on the allowlist")


@dataclass
class GitResult:
    code: int
    out: str
    err: str


class GitGuard:
    def __init__(self, audit, control, workspace: Path, timeout: int = 60):
        self.audit = audit
        self.control = control
        self.workspace = Path(workspace)
        self.timeout = timeout

    def run(self, args: list[str], *, cwd: Path, check: bool = True, cancellable: bool = True) -> GitResult:
        try:
            check_git(args, workspace=self.workspace)
        except GuardRefused as e:
            self.audit.event("guard.refused", f"git guard refused: {e.reason}", args=args)
            raise
        return self._exec(args, cwd=cwd, check=check, cancellable=cancellable)

    def init_scratch(self, path: Path) -> None:
        """Turn a copied folder inside the workspace into a git repo with one baseline commit."""
        path = Path(path)
        if not _inside(path, self.workspace):
            raise GuardRefused("scratch repos may only be created inside the workspace folder")
        if (path / ".git").exists():
            raise GuardRefused("scratch folder is already a git repo")
        self.audit.event("guard.allowed", "git guard: creating a scratch repo inside the workspace", path=rel(path))
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "Baseline copy for the agent run"]):
            self._exec(args, cwd=path, check=True, cancellable=True)

    def _exec(self, args, *, cwd, check, cancellable) -> GitResult:
        self.audit.event("tool.call", tool="git", args=args, cwd=rel(cwd))
        code, out, err = execute(
            ["git", *args],
            cwd=cwd,
            timeout=self.timeout,
            control=self.control if cancellable else None,
            env=GIT_ENV,
        )
        self.audit.event("tool.result", tool="git", exit_code=code, stdout_tail=out[-1500:], stderr_tail=err[-800:])
        if check and code != 0:
            raise GitError(f"git {args[0]} failed: {err.strip()[:300]}")
        return GitResult(code, out, err)
