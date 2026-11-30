"""Collector: runs the tests and gathers the facts of the failure. No LLM."""

from __future__ import annotations

import ast
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict
from pathlib import Path

from agent.models import FailureReport, Frame

FRAME_RE = re.compile(r"^(?P<path>(?:[A-Za-z]:)?[^:\n<>\"]*?\.py):(?P<line>\d+):(?: in (?P<func>\S+))?", re.M)
NATIVE_RE = re.compile(r'File "(?P<path>[^"\n]+?\.py)", line (?P<line>\d+)(?:, in (?P<func>\S+))?')
E_LINE_RE = re.compile(r"^E\s+(.+)$", re.M)
TYPE_MSG_RE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Warning|Interrupt)):\s*(.*)$")


def imported_sources(test_path: str, repo: Path) -> list[str]:
    """Repo files a test module imports, e.g. `from src.invoice import total` -> src/invoice.py.

    A wrong-value failure only shows the test in its traceback, but the bug is
    usually in the code the test imports, so that code must be editable too.
    """
    try:
        tree = ast.parse((repo / test_path).read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError, ValueError):
        return []
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append(node.module)
            modules += [f"{node.module}.{a.name}" for a in node.names]  # `from pkg import module`
        elif isinstance(node, ast.Import):
            modules += [a.name for a in node.names]
    found = []
    for module in modules:
        base = module.replace(".", "/")
        for candidate in (f"{base}.py", f"{base}/__init__.py", f"src/{base}.py", f"src/{base}/__init__.py"):
            if (repo / candidate).is_file() and candidate not in found:
                found.append(candidate)
                break
    return found


def _relative(raw: str, repo: Path, container_root: str = "") -> str | None:
    raw = raw.strip()
    if container_root and raw.startswith(container_root + "/"):
        raw = raw[len(container_root) + 1 :]  # a path inside the sandbox container
    p = Path(raw)
    if not p.is_absolute():
        p = repo / p
    try:
        relp = p.resolve().relative_to(repo.resolve())
    except (ValueError, OSError):
        return None
    return relp.as_posix() if (repo / relp).is_file() else None


def _frames(text: str, repo: Path, container_root: str = "") -> list[Frame]:
    frames, seen = [], set()
    for regex in (FRAME_RE, NATIVE_RE):
        for m in regex.finditer(text):
            path = _relative(m.group("path"), repo, container_root)
            if not path:
                continue
            key = (path, int(m.group("line")))
            if key in seen:
                continue
            seen.add(key)
            frames.append(Frame(path, int(m.group("line")), m.group("func") or ""))
    return frames[:20]


def _error(text: str, junit_message: str, exit_code: int) -> tuple[str, str]:
    for line in E_LINE_RE.findall(text):
        line = line.strip()
        m = TYPE_MSG_RE.match(line)
        if m:
            return m.group(1), m.group(2)[:500]
        if line.startswith("assert"):
            return "AssertionError", line[:500]
    m = TYPE_MSG_RE.match(junit_message.strip())
    if m:
        return m.group(1), m.group(2)[:500]
    if exit_code == 5:
        return "NoTestsCollected", "pytest found no tests"
    return ("TestFailure", junit_message[:500]) if junit_message else ("", "")


def parse_pytest(exit_code: int, output: str, junit_path: Path, repo: Path, container_root: str = "") -> FailureReport:
    if exit_code == 0:
        return FailureReport(passed=True, exit_code=0, log_tail=output[-3000:])
    failing, texts, junit_message = [], [], ""
    if junit_path.exists():
        try:
            for case in ET.parse(junit_path).getroot().iter("testcase"):
                for tag in ("failure", "error"):
                    el = case.find(tag)
                    if el is None:
                        continue
                    cls, name = case.get("classname", ""), case.get("name", "")
                    failing.append(f"{cls}::{name}" if cls else name)
                    texts.append(el.text or "")
                    junit_message = junit_message or (el.get("message") or "")
                    break
        except ET.ParseError:
            pass  # broken report: fall back to the console output
    text = "\n".join(texts) + "\n" + output
    error_type, error_message = _error(text, junit_message, exit_code)
    return FailureReport(
        passed=False,
        exit_code=exit_code,
        failing_tests=failing or ["<test session>"],
        error_type=error_type,
        error_message=error_message,
        frames=_frames(text, repo, container_root),
        log_tail=output[-3000:],
    )


class Collector:
    def __init__(self, shell, git, audit, *, timeout: int, run_dir: Path, sandbox=None):
        self.shell = shell
        self.sandbox = sandbox  # DockerSandbox for repo links: tests run in a container, not on the host
        self.git = git
        self.audit = audit
        self.timeout = timeout
        self.run_dir = Path(run_dir)
        self._count = 0

    def run_tests(self, repo: Path, label: str = "tests") -> FailureReport:
        self._count += 1
        self.run_dir.mkdir(parents=True, exist_ok=True)
        junit = self.run_dir / f"junit-{self._count}.xml"
        if self.sandbox is not None:
            code, out, err, junit_text = self.sandbox.run_tests(repo, self._count, self.timeout)
            if junit_text:
                junit.write_text(junit_text, encoding="utf-8")
            report = parse_pytest(code, out + "\n" + err, junit, Path(repo), self.sandbox.root)
        else:
            argv = [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", f"--junitxml={junit}"]
            code, out, err = self.shell.run(argv, cwd=repo, timeout=self.timeout)
            report = parse_pytest(code, out + "\n" + err, junit, Path(repo))
        self.audit.event(
            "collect.tests",
            f"{label}: {report.summary()}",
            exit_code=code,
            failing_tests=report.failing_tests,
            error_type=report.error_type,
            error_message=report.error_message,
            frames=[asdict(f) for f in report.frames],
        )
        return report

    def collect(self, repo: Path) -> FailureReport:
        """First test run, plus the most recent change if the repo has history."""
        report = self.run_tests(repo)
        if report.passed:
            return report
        count = self.git.run(["rev-list", "--count", "HEAD"], cwd=repo).out.strip()
        if count.isdigit() and int(count) > 1:
            # --relative: paths relative to (and limited to) the project folder
            names = self.git.run(["diff", "--relative", "--name-only", "HEAD~1", "HEAD"], cwd=repo).out
            report.recent_files = [n.strip() for n in names.splitlines() if n.strip().endswith(".py")]
            report.recent_diff = self.git.run(["diff", "--relative", "HEAD~1", "HEAD"], cwd=repo).out[:4000]
            self.audit.event("collect.context", f"last commit changed {len(report.recent_files)} Python file(s)", files=report.recent_files)
        return report
