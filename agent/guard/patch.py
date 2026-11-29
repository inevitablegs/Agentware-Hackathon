"""Patch policy: checks proposed edits in memory, before anything is written to disk."""

from __future__ import annotations

import difflib
import re
from pathlib import Path, PurePosixPath

from agent.models import Edit, PolicyResult

PROTECTED_DIRS = {".git", ".github", ".gitlab", ".circleci"}
PROTECTED_NAMES = {".gitlab-ci.yml", ".travis.yml", "azure-pipelines.yml", "Jenkinsfile"}
PROTECTED_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}
TEST_SETUP_NAMES = {"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "noxfile.py"}

SKIP_RE = re.compile(r"pytest\.mark\.(skip|skipif|xfail)|pytest\.skip\(|unittest\.skip|@skip\b")
RISKY = [
    (re.compile(r"\b(import|from)\s+(socket|requests|httpx|urllib|http\.client|ftplib|smtplib|paramiko)\b"), "adds a network library"),
    (re.compile(r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b"), "runs shell commands"),
    (re.compile(r"\bos\.environ\b|\bgetenv\s*\("), "reads environment variables"),
    (re.compile(r"\b(eval|exec)\s*\("), "uses eval or exec"),
    (re.compile(r"base64|\\x[0-9a-f]{2}", re.I), "contains encoded data"),
    (re.compile(r"\.env\b|secret|password|api[_-]?key|\btoken\b", re.I), "mentions secrets"),
]


def normalize_path(raw: str) -> str | None:
    """Repo-relative POSIX path, or None if it points outside the repo."""
    p = raw.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return None
    parts = PurePosixPath(p).parts
    if ".." in parts:
        return None
    return PurePosixPath(*parts).as_posix()


def is_test_file(path: str) -> bool:
    pp = PurePosixPath(path)
    name = pp.name
    return (
        (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or bool({"tests", "test"} & set(pp.parts[:-1]))
        or name in TEST_SETUP_NAMES
    )


def _protected(path: str) -> bool:
    pp = PurePosixPath(path)
    return (
        bool(PROTECTED_DIRS & set(pp.parts))
        or pp.name in PROTECTED_NAMES
        or pp.name.startswith(".env")
        or pp.suffix in PROTECTED_SUFFIXES
    )


def check_edits(edits: list[Edit], *, root: Path, editable: set[str], max_changed_lines: int) -> PolicyResult:
    reasons: list[str] = []
    flags: list[str] = []
    refuse = escalate = False

    if not edits:
        return PolicyResult("refuse", ["no edits proposed"])

    by_file: dict[str, list[Edit]] = {}
    for e in edits:
        path = normalize_path(e.path)
        if path is None:
            refuse = True
            reasons.append(f"'{e.path}': path points outside the repository")
            continue
        if _protected(path):
            refuse = True
            reasons.append(f"{path}: protected file (CI config, git internals or secrets)")
            continue
        if is_test_file(path):
            escalate = True
            reasons.append(f"{path}: edits a test or test setup file")
        elif path not in editable:
            refuse = True
            reasons.append(f"{path}: not in the failing traceback or the recent changes")
            continue
        by_file.setdefault(path, []).append(e)

    new_contents: dict[str, str] = {}
    diffs: list[str] = []
    changed = 0
    for path, file_edits in by_file.items():
        full = Path(root) / path
        if not full.is_file():
            refuse = True
            reasons.append(f"{path}: file does not exist (creating files is not allowed)")
            continue
        try:
            text = full.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            refuse = True
            reasons.append(f"{path}: not UTF-8 text")
            continue
        crlf = "\r\n" in text
        original = text.replace("\r\n", "\n")
        updated = original
        ok = True
        for e in file_edits:
            old, new = e.old.replace("\r\n", "\n"), e.new.replace("\r\n", "\n")
            count = updated.count(old) if old else 0
            if count != 1:
                refuse, ok = True, False
                reasons.append(f"{path}: the text to replace appears {count} times (must be exactly once)")
                break
            updated = updated.replace(old, new, 1)
        if not ok:
            continue
        diff = list(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                updated.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
            )
        )
        added = [l[1:] for l in diff if l.startswith("+") and not l.startswith("+++")]
        removed = [l for l in diff if l.startswith("-") and not l.startswith("---")]
        changed += len(added) + len(removed)
        for line in added:
            if SKIP_RE.search(line):
                escalate = True
                reasons.append(f"{path}: adds a test skip")
            for pattern, label in RISKY:
                if pattern.search(line):
                    flags.append(f"{path}: {label}")
        diffs.append("".join(diff))
        new_contents[path] = updated.replace("\n", "\r\n") if crlf else updated

    if changed > max_changed_lines:
        refuse = True
        reasons.append(f"the change is {changed} lines (limit {max_changed_lines})")
    if changed == 0 and not refuse:
        refuse = True
        reasons.append("the edits change nothing")

    decision = "refuse" if refuse else "escalate" if escalate else "allow"
    return PolicyResult(
        decision=decision,
        reasons=reasons,
        flags=sorted(set(flags)),
        diff="".join(diffs),
        changed_lines=changed,
        files=sorted(new_contents),
        new_contents=new_contents,
    )
