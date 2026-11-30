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
    "GCM_INTERACTIVE": "never",  # Git Credential Manager: never open a login window
    "GIT_LFS_SKIP_SMUDGE": "1",  # don't download LFS objects from a cloned repo
}

# Repos the agent may clone: public https links on well-known hosts only.
# No ssh, file://, ext:: or other transports, and no credentials in the link.
REPO_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")
_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
REPO_URL_RE = re.compile(
    r"^https://(?P<host>" + "|".join(re.escape(h) for h in REPO_HOSTS) + r")"
    r"/(?P<path>" + _SEGMENT + r"(?:/" + _SEGMENT + r"){1,3})/?$"
)
REF_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]{0,99}$")
CLONE_PREFIX = ["clone", "--depth", "2", "--no-tags", "--single-branch"]
CLONE_CONFIG = ["--config", "core.symlinks=false", "--config", "credential.helper="]


def check_repo_url(url: str) -> str:
    """The repo link, cleaned up, or GuardRefused if the agent may not clone it."""
    url = (url or "").strip()
    m = REPO_URL_RE.match(url)
    if not m:
        raise GuardRefused(
            "only https links to a repo on " + ", ".join(REPO_HOSTS) + " are allowed, "
            "like https://github.com/owner/repo (put a branch in --ref, not in the link)"
        )
    parts = m.group("path").split("/")
    if m.group("host") != "gitlab.com" and len(parts) != 2:
        raise GuardRefused("the link must be the repo itself, like https://github.com/owner/repo")
    if any(part in (".", "..") or part.endswith(".lock") for part in parts) or ".." in url:
        raise GuardRefused("the repo link contains a path that isn't allowed")
    return url.rstrip("/")


def check_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if ref and (not REF_RE.match(ref) or ".." in ref or ref.endswith((".lock", "/"))):
        raise GuardRefused(f"'{ref}' is not an allowed branch name")
    return ref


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

    if sub == "clone":
        # Exactly: clone --depth 2 --no-tags --single-branch [--branch REF] --config ... -- URL DEST
        if rest[: len(CLONE_PREFIX) - 1] != CLONE_PREFIX[1:]:
            raise GuardRefused("git clone must be a shallow clone with the agent's fixed options")
        tail = rest[len(CLONE_PREFIX) - 1 :]
        if tail[:1] == ["--branch"]:
            if len(tail) < 2:
                raise GuardRefused("git clone --branch needs a branch name")
            check_ref(tail[1])
            tail = tail[2:]
        if tail[: len(CLONE_CONFIG)] != CLONE_CONFIG or len(tail) != len(CLONE_CONFIG) + 3 or tail[len(CLONE_CONFIG)] != "--":
            raise GuardRefused("git clone options are not allowed beyond the agent's fixed set")
        url, dest = tail[-2], tail[-1]
        if check_repo_url(url) != url:
            raise GuardRefused("the clone link must already be cleaned up by check_repo_url")
        if not _inside(dest, workspace) or Path(dest).exists():
            raise GuardRefused("git clone may only create a new folder inside the workspace folder")
        return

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

    def run(self, args: list[str], *, cwd: Path, check: bool = True, cancellable: bool = True,
            timeout: int | None = None) -> GitResult:
        try:
            check_git(args, workspace=self.workspace)
        except GuardRefused as e:
            self.audit.event("guard.refused", f"git guard refused: {e.reason}", args=args)
            raise
        return self._exec(args, cwd=cwd, check=check, cancellable=cancellable, timeout=timeout)

    def clone(self, url: str, dest: Path, ref: str = "", timeout: int = 300) -> None:
        """Shallow clone of a public repo into a new folder inside the workspace."""
        try:
            url, ref = check_repo_url(url), check_ref(ref)
        except GuardRefused as e:
            self.audit.event("guard.refused", f"git guard refused: {e.reason}", url=url, ref=ref)
            raise
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        branch = ["--branch", ref] if ref else []
        self.run([*CLONE_PREFIX, *branch, *CLONE_CONFIG, "--", url, str(dest)], cwd=Path(dest).parent, timeout=timeout)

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

    def _exec(self, args, *, cwd, check, cancellable, timeout=None) -> GitResult:
        self.audit.event("tool.call", tool="git", args=args, cwd=rel(cwd))
        code, out, err = execute(
            ["git", *args],
            cwd=cwd,
            timeout=timeout or self.timeout,
            control=self.control if cancellable else None,
            env=GIT_ENV,
        )
        self.audit.event("tool.result", tool="git", exit_code=code, stdout_tail=out[-1500:], stderr_tail=err[-800:])
        if check and code != 0:
            raise GitError(f"git {args[0]} failed: {err.strip()[:300]}")
        return GitResult(code, out, err)
