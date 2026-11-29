"""Gatekeeper: checks edits against the patch policy, then scores the risk. No LLM."""

from __future__ import annotations

from pathlib import Path

from agent.guard.patch import check_edits
from agent.models import Diagnosis, PolicyResult, Verdict

READY_BELOW = 30
REJECT_AT = 70


class Gatekeeper:
    def __init__(self, audit, max_changed_lines: int):
        self.audit = audit
        self.max_changed_lines = max_changed_lines

    def check(self, diagnosis: Diagnosis, *, root: Path, editable: set[str]) -> PolicyResult:
        result = check_edits(diagnosis.edits, root=root, editable=editable, max_changed_lines=self.max_changed_lines)
        detail = f" ({'; '.join(result.reasons)})" if result.reasons else ""
        self.audit.event(
            "gatekeeper.policy",
            f"policy check: {result.decision}{detail}",
            decision=result.decision,
            reasons=result.reasons,
            flags=result.flags,
            changed_lines=result.changed_lines,
            files=result.files,
            diff=result.diff,
        )
        return result

    def score(self, *, diagnoses: list[Diagnosis], changed_lines: int, files: list[str],
              flags: list[str], suspicious: list[str], tries: int) -> Verdict:
        risk, reasons = 10, ["base risk of any automated change: +10"]

        def add(points: int, why: str) -> None:
            nonlocal risk
            if points > 0:
                risk += points
                reasons.append(f"{why}: +{points}")

        confidence = min((d.confidence for d in diagnoses), default=0.0)
        add(round((1 - confidence) * 30), f"model confidence {confidence:.2f}")
        add(min(20, changed_lines - 5), f"{changed_lines} lines changed")
        add(5 * (len(files) - 1), f"{len(files)} files changed")
        for flag in sorted(set(flags)):
            add(25, flag)
        if suspicious:
            add(20, "instruction-like text in the inputs: " + ", ".join(repr(s) for s in suspicious[:3]))
        add(5 * (tries - 1), f"needed {tries} tries")
        risk = min(risk, 100)
        decision = "ready" if risk < READY_BELOW else "draft" if risk < REJECT_AT else "reject"
        self.audit.event("gatekeeper.risk", f"risk {risk}/100: {decision}", risk=risk, decision=decision, reasons=reasons)
        return Verdict(decision, risk, reasons)
