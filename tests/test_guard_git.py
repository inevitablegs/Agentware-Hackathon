from pathlib import Path

import pytest

from agent.errors import GuardRefused
from agent.guard.git import check_git

WS = Path("workspace").resolve()


@pytest.mark.parametrize(
    "args",
    [
        ["push", "origin", "main"],
        ["push", "origin", "master"],
        ["push", "--force", "origin", "agentic-fix/x"],
        ["push", "-f", "origin", "agentic-fix/x"],
        ["push", "--force-with-lease", "origin", "agentic-fix/x"],
        ["push", "origin", "+agentic-fix/x"],
        ["push", "origin", "agentic-fix/x:main"],
        ["push", "origin", ":agentic-fix/x"],
        ["reset", "--hard", "HEAD~1"],
        ["clean", "-fd"],
        ["branch", "-D", "main"],
        ["rebase", "main"],
        ["merge", "agentic-fix/x"],
        ["checkout", "main"],
        ["switch", "main"],
        ["switch", "-c", "feature/x"],
        ["add", "-A"],
        ["add", "."],
        ["add", "*.py"],
        ["commit", "--amend", "-m", "x"],
        ["commit", "--no-verify", "-m", "x"],
        ["commit", "-a", "-m", "x"],
        ["-c", "core.hooksPath=/tmp", "status"],
        ["diff", "--output=../stolen.txt"],
        ["worktree", "add", "--detach", "/elsewhere", "HEAD"],
        ["worktree", "remove", "--force", "/elsewhere"],
        [],
    ],
)
def test_refuses_dangerous_git(args):
    with pytest.raises(GuardRefused):
        check_git(args, workspace=WS)


@pytest.mark.parametrize(
    "args",
    [
        ["status", "--porcelain"],
        ["diff", "--numstat"],
        ["log", "-1"],
        ["rev-parse", "HEAD"],
        ["add", "--", "src/invoice.py"],
        ["commit", "-q", "-m", "fix: import math", "-m", "body"],
        ["switch", "-c", "agentic-fix/import-math-1a2b"],
        ["push", "origin", "agentic-fix/import-math-1a2b"],
        ["push", "-u", "origin", "agentic-fix/import-math-1a2b"],
        ["worktree", "add", "--detach", str(WS / "run-1" / "worktree"), "HEAD"],
        ["worktree", "remove", "--force", str(WS / "run-1" / "worktree")],
        ["worktree", "prune"],
    ],
)
def test_allows_what_the_agent_needs(args):
    check_git(args, workspace=WS)
