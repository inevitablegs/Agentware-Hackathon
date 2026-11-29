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
