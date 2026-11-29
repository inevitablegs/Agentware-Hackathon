"""Shell guard: only the test command may run, always with a timeout, always cancellable."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from agent.config import rel
from agent.errors import CommandTimeout, GuardRefused, StopRequested


def _same_exe(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def check_command(argv: list[str]) -> None:
    """Raise GuardRefused unless argv is `<this python> -m pytest ...`."""
    if len(argv) >= 3 and _same_exe(argv[0], sys.executable) and argv[1:3] == ["-m", "pytest"]:
        return
    shown = " ".join(argv[:3]) if argv else "(empty)"
    raise GuardRefused(f"command not on the allowlist: {shown}")


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.communicate(timeout=5)
    except Exception:
        proc.kill()


def execute(argv, *, cwd, timeout, control=None, env=None) -> tuple[int, str, str]:
    """Run a command a guard has already approved.

    Polls so that the kill switch cancels the command instead of letting it finish.
    """
    full_env = os.environ.copy()
    full_env["PYTHONDONTWRITEBYTECODE"] = "1"
    full_env.update(env or {})
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=full_env,
        **kwargs,
    )
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.25)
                return proc.returncode, out or "", err or ""
            except subprocess.TimeoutExpired:
                if control is not None and control.stop_requested():
                    _kill_tree(proc)
                    raise StopRequested("kill switch pressed while a command was running; the command was cancelled")
                if time.monotonic() > deadline:
                    _kill_tree(proc)
                    raise CommandTimeout(f"command timed out after {timeout}s and was killed")
    except KeyboardInterrupt:
        _kill_tree(proc)
        raise


class ShellGuard:
    def __init__(self, audit, control):
        self.audit = audit
        self.control = control

    def run(self, argv: list[str], *, cwd: Path, timeout: int) -> tuple[int, str, str]:
        shown = ["python", *argv[1:]] if argv else []
        try:
            check_command(argv)
        except GuardRefused as e:
            self.audit.event("guard.refused", f"shell guard refused: {e.reason}", argv=shown)
            raise
        self.audit.event("tool.call", tool="shell", argv=shown, cwd=rel(cwd))
        code, out, err = execute(argv, cwd=cwd, timeout=timeout, control=self.control)
        self.audit.event("tool.result", tool="shell", exit_code=code, stdout_tail=out[-2000:], stderr_tail=err[-1000:])
        return code, out, err
