"""The kill switch cancels work in progress instead of waiting for it to finish."""

import sys
import threading
import time

import pytest

from agent.audit import AuditLog
from agent.control import Control, engage
from agent.errors import StopRequested
from agent.guard.shell import execute
from agent.llm import OpenRouterLLM, UsageTracker


class SlowClient:
    def post(self, *args, **kwargs):
        time.sleep(10)  # a model that takes far too long


def _press_stop_after(stop_file, seconds):
    threading.Timer(seconds, engage, args=(stop_file,)).start()


def test_cancels_a_slow_llm_request(tmp_path):
    stop_file = tmp_path / "STOP"
    control = Control(stop_file, run_timeout=60)
    llm = OpenRouterLLM(
        "key", ["model:free"], usage=UsageTracker(tmp_path / "usage.json", 50), control=control,
        audit=AuditLog(tmp_path / "audit.jsonl", echo=False), client=SlowClient(),
    )
    _press_stop_after(stop_file, 0.5)
    started = time.monotonic()
    with pytest.raises(StopRequested):
        llm.complete([{"role": "user", "content": "hi"}])
    assert time.monotonic() - started < 2.0


def test_cancels_a_running_command(tmp_path):
    stop_file = tmp_path / "STOP"
    control = Control(stop_file, run_timeout=60)
    _press_stop_after(stop_file, 0.5)
    started = time.monotonic()
    with pytest.raises(StopRequested):
        execute([sys.executable, "-c", "import time; time.sleep(10)"], cwd=tmp_path, timeout=30, control=control)
    assert time.monotonic() - started < 3.0


def test_resume_retries_while_windows_holds_the_file(tmp_path, monkeypatch):
    """Found in the soak test: on Windows, deleting STOP can fail for a moment (a scanner has it open)."""
    from pathlib import Path

    from agent.control import release

    stop_file = tmp_path / "STOP"
    engage(stop_file)
    real_unlink, calls = Path.unlink, []

    def flaky_unlink(self, *args, **kwargs):
        calls.append(self)
        if len(calls) < 3:
            raise PermissionError("The process cannot access the file because it is being used by another process")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    assert release(stop_file) is True
    assert not stop_file.exists() and len(calls) == 3
    assert release(stop_file) is False  # already off
