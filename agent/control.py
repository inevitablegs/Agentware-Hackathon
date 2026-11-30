"""Kill switch and time budget, checked between every step and while commands run."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from agent.errors import BudgetExceeded, StopRequested


class Control:
    def __init__(self, stop_file: Path, run_timeout: float):
        self.stop_file = Path(stop_file)
        self.run_timeout = run_timeout
        self.started = time.monotonic()

    def stop_requested(self) -> bool:
        return self.stop_file.exists()

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def check(self) -> None:
        if self.stop_requested():
            raise StopRequested(f"kill switch is on ({self.stop_file.name} file exists)")
        if self.elapsed() > self.run_timeout:
            raise BudgetExceeded(f"time budget of {self.run_timeout}s used up")

    def sleep(self, seconds: float) -> None:
        """Sleep, but wake up at once if the kill switch is pressed."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.check()
            time.sleep(min(0.25, left))


def engage(stop_file: Path, note: str = "") -> None:
    stop_file = Path(stop_file)
    stop_file.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    stop_file.write_text(f"stopped at {stamp} {note}".strip() + "\n", encoding="utf-8")


def release(stop_file: Path, attempts: int = 50) -> bool:
    """Remove the kill switch file. True if it was on.

    On Windows, deleting a file fails while another process has it open, often
    a virus scanner looking at the file that was just written. Found in the soak
    test: retry for up to about 5 seconds instead of leaving the switch on.
    """
    stop_file = Path(stop_file)
    for attempt in range(attempts):
        try:
            stop_file.unlink()
            return True
        except FileNotFoundError:
            return False
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.1)
    return False
