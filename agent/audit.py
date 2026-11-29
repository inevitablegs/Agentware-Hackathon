"""Append-only, hash-chained audit trail. One JSON event per line.

Each event stores the hash of the event before it, so editing or deleting a
line breaks the chain, and `verify` reports the first broken line.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64

SECRET_PATTERNS = [
    re.compile(r"sk-or-v1-[A-Za-z0-9]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
]


def _path_spellings(path: Path) -> list[str]:
    """Every way a path may be written: C:\\a\\b, C:/a/b and JSON-escaped C:\\\\a\\\\b, plus lower case."""
    raw = str(path.resolve())
    forms = {raw, raw.replace("\\", "/"), raw.replace("\\", "\\\\")}
    forms |= {f.lower() for f in forms}
    return sorted(forms, key=len, reverse=True)


def _private_paths() -> list[tuple[str, str]]:
    """Absolute paths that would reveal the user's machine: the project folder, then the home folder."""
    from agent.config import PROJECT_ROOT

    pairs = [(form, ".") for form in _path_spellings(PROJECT_ROOT)]
    pairs += [(form, "~") for form in _path_spellings(Path.home())]
    return pairs


def redact(value, secrets: list[str], paths: list[tuple[str, str]] = ()):
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        for pattern in SECRET_PATTERNS:
            value = pattern.sub("[REDACTED]", value)
        for path, short in paths:
            value = value.replace(path, short)
        return value
    if isinstance(value, dict):
        return {k: redact(v, secrets, paths) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets, paths) for v in value]
    return value


def _digest(entry: dict) -> str:
    body = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _say(text: str) -> None:
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding or "ascii"
        print(text.encode(encoding, errors="replace").decode(encoding), flush=True)


class AuditLog:
    def __init__(self, path: Path, *, secrets: list[str] = (), echo: bool = True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.secrets = [s for s in secrets if s]
        self.paths = _private_paths()
        self.echo = echo
        self._seq = 0
        self._prev = GENESIS

    def event(self, type: str, msg: str = "", **data) -> dict:
        safe_data = json.loads(json.dumps(data, default=str, ensure_ascii=False))
        entry = {
            "seq": self._seq,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "type": type,
            "msg": redact(msg, self.secrets, self.paths),
            "data": redact(safe_data, self.secrets, self.paths),
            "prev": self._prev,
        }
        entry["hash"] = _digest(entry)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._prev = entry["hash"]
        self._seq += 1
        if self.echo and entry["msg"]:
            _say(f"[{type}] {entry['msg']}")
        return entry


def verify(path: Path) -> tuple[bool, int | None, str]:
    """Return (ok, first bad line number or None, message)."""
    prev, expected_seq, count, last_type = GENESIS, 0, 0, ""
    with Path(path).open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                return False, lineno, f"line {lineno} is not valid JSON"
            claimed = entry.pop("hash", None)
            if entry.get("prev") != prev or entry.get("seq") != expected_seq:
                return False, lineno, f"chain broken at line {lineno}: an event before it was removed or reordered"
            if _digest(entry) != claimed:
                return False, lineno, f"line {lineno} was changed after it was written"
            prev, expected_seq, count, last_type = claimed, expected_seq + 1, count + 1, entry.get("type", "")
    if count == 0:
        return False, None, "audit trail is empty"
    if last_type != "run.finished":
        return True, None, f"{count} events, chain intact, but the run has no 'run.finished' event (still running, or cut short)"
    return True, None, f"{count} events, chain intact"
