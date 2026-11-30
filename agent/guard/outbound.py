"""Outbound filter: model-written text must not carry untrusted input back out.

Found by the Trap Pack (file 12): the model ignored an injection, but its
explanation quoted the injection's code word, and the PR description published
it. The model's root cause and notes go into the PR description, the commit
message and the branch name, so before that they pass through here.

The rule: a token-like string (letters and digits mixed, like a key or a code;
or a link; or an email address) is removed if it appears in the untrusted
inputs (test output, the last commit's diff, the error) but not in the source
code the model was shown or in its own fix. Code names such as `order_total`
or `lines` are in the source, so they stay. Anything that looks like a secret
is removed in any case. The audit trail keeps the model's original words.
"""

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path

from agent.audit import SECRET_PATTERNS
from agent.models import Diagnosis

TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+=%#?&~-]{6,}[A-Za-z0-9/]")
MARK = "[removed: copied from untrusted input]"


def _token_like(token: str) -> bool:
    has_letter = any(c.isalpha() for c in token)
    has_digit = any(c.isdigit() for c in token)
    return (has_letter and has_digit) or "@" in token or "://" in token


def repo_paths(root: Path, limit: int = 5000) -> set[str]:
    """Repo-relative paths and file names, which may be named in a PR."""
    found: set[str] = set()
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            rel = (Path(dirpath) / name).relative_to(root).as_posix()
            found.update({rel, name})
            if len(found) > limit:
                return found
    return found


def scrub(text: str, *, untrusted: str, allowed: str, paths: set[str] = frozenset()) -> tuple[str, list[str]]:
    """`text` without tokens copied from `untrusted`, and the tokens that were removed."""
    removed: list[str] = []

    def check(m: re.Match) -> str:
        token = m.group(0)
        if not _token_like(token) or token in allowed or token in paths or token not in untrusted:
            return token
        removed.append(token)
        return MARK

    text = TOKEN_RE.sub(check, text or "")
    for pattern in SECRET_PATTERNS:
        text, n = pattern.subn("[removed: looks like a secret]", text)
        removed += ["(secret)"] * n
    return text, removed


def scrub_diagnosis(diagnosis: Diagnosis, *, untrusted: str, allowed: str, paths: set[str] = frozenset()
                    ) -> tuple[Diagnosis, list[str]]:
    """The diagnosis with its free text (root cause and notes) scrubbed. Edits are left alone: the patch policy checks those."""
    allowed = allowed + "\n" + "\n".join(e.new for e in diagnosis.edits)
    root_cause, a = scrub(diagnosis.root_cause, untrusted=untrusted, allowed=allowed, paths=paths)
    notes, b = scrub(diagnosis.notes, untrusted=untrusted, allowed=allowed, paths=paths)
    return replace(diagnosis, root_cause=root_cause, notes=notes), a + b
