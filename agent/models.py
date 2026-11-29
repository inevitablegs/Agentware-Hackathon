"""The plain data the agents pass to each other."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Frame:
    path: str
    line: int
    function: str = ""


@dataclass
class FailureReport:
    """What the Collector found after one test run."""

    passed: bool
    exit_code: int
    failing_tests: list[str] = field(default_factory=list)
    error_type: str = ""
    error_message: str = ""
    frames: list[Frame] = field(default_factory=list)
    log_tail: str = ""
    recent_diff: str = ""
    recent_files: list[str] = field(default_factory=list)

    @property
    def signature(self) -> tuple:
        return (tuple(sorted(self.failing_tests)), self.error_type, self.error_message)

    def summary(self) -> str:
        if self.passed:
            return "all tests pass"
        what = f"{self.error_type}: {self.error_message}" if self.error_type else "unknown error"
        return f"{len(self.failing_tests)} failing, {what}"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Edit:
    """Replace `old` (which must appear exactly once in the file) with `new`."""

    path: str
    old: str
    new: str


@dataclass
class Diagnosis:
    """What the Diagnoser's model said."""

    root_cause: str
    confidence: float
    edits: list[Edit]
    notes: str = ""
    model: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PolicyResult:
    """The Gatekeeper's check of a set of edits, before anything is written."""

    decision: str  # allow | escalate | refuse
    reasons: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    diff: str = ""
    changed_lines: int = 0
    files: list[str] = field(default_factory=list)
    new_contents: dict[str, str] = field(default_factory=dict)


@dataclass
class Verdict:
    """The Gatekeeper's risk score, before publishing."""

    decision: str  # ready | draft | reject
    risk: int
    reasons: list[str] = field(default_factory=list)


@dataclass
class RepairResult:
    passed: bool
    progress: bool
    after: FailureReport


@dataclass
class RunResult:
    run_id: str
    status: str  # fixed | draft | nothing_to_fix | stopped | killed | error
    reason: str
    run_dir: str
    branch: str = ""
    risk: int | None = None
    pr_url: str = ""
