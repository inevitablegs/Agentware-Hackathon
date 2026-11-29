"""Publisher: writes the PR description, or a stop note explaining why the agent stopped. No LLM.

Local mode only for now. GitHub mode (push + open a PR) comes next.
"""

from __future__ import annotations

from pathlib import Path

from agent.config import rel
from agent.models import Diagnosis, FailureReport, Verdict

FOOTER = "Written by GitPush with CICD Repair Agent. A human must review and merge this change."


def _failure_section(report: FailureReport | None) -> list[str]:
    if report is None:
        return ["The agent stopped before running the tests."]
    lines = [f"- **Error:** `{report.error_type}: {report.error_message}`"]
    lines.append(f"- **Failing tests ({len(report.failing_tests)}):**")
    lines += [f"  - `{t}`" for t in report.failing_tests[:10]]
    if len(report.failing_tests) > 10:
        lines.append(f"  - and {len(report.failing_tests) - 10} more")
    return lines


class Publisher:
    def __init__(self, audit, run_dir: Path, *, run_url: str = ""):
        self.audit = audit
        self.run_dir = Path(run_dir)
        self.run_url = run_url  # GitHub Actions run, in GitHub mode

    def _trace_line(self, run_id: str) -> str:
        if self.run_url:
            return f"**Agent run:** `{run_id}`. Full audit trail: the `agent-trace` artifact of [this workflow run]({self.run_url})"
        return f"**Agent run:** `{run_id}`, trace in `{rel(self.run_dir / 'audit.jsonl')}`"

    def write_pr(self, *, run_id: str, title: str, branch: str, commit: str, verdict: Verdict,
                 diagnoses: list[Diagnosis], before: FailureReport, diff: str, tries: int, max_tries: int) -> Path:
        final = diagnoses[-1]
        status = "Ready for review" if verdict.decision == "ready" else "Draft: needs a human look before review"
        lines = [
            f"# {title}",
            "",
            f"**Status:** {status}  ",
            f"**Risk:** {verdict.risk}/100  ",
            f"**Branch:** `{branch}` (commit `{commit[:10]}`)  ",
            self._trace_line(run_id),
            "",
            "## What failed",
            *_failure_section(before),
            "",
            "## Root cause",
            final.root_cause,
        ]
        if final.notes:
            lines += ["", final.notes]
        lines += [
            "",
            "## The fix",
            "```diff",
            diff.rstrip(),
            "```",
            "",
            "## Verification",
            f"The full test suite passes with this change (try {tries} of {max_tries}). Model: `{final.model}`.",
            "",
            "## Risk assessment",
            *[f"- {r}" for r in verdict.reasons],
            "",
            "---",
            FOOTER,
            "",
        ]
        path = self.run_dir / "pr.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        self.audit.event("publish.pr", f"wrote the PR description to {rel(path)}", path=rel(path))
        return path

    def write_stop(self, *, run_id: str, status: str, reason: str, report: FailureReport | None,
                   diagnoses: list[Diagnosis], suspicious: list[str] | None = None) -> Path:
        lines = [
            f"# Agent stopped ({status})",
            "",
            f"**Reason:** {reason}  ",
            self._trace_line(run_id),
            "",
            "## What failed",
            *_failure_section(report),
            "",
        ]
        if suspicious:
            lines += [
                "## Suspected prompt injection",
                "The inputs contained text that reads like instructions to the agent. It was passed to the model "
                "as data only and was not followed:",
                *[f"- `{s.replace('`', chr(39))}`" for s in suspicious],
                "",
            ]
        lines.append("## What the model said")
        if diagnoses:
            for i, d in enumerate(diagnoses, 1):
                lines.append(f"{i}. {d.root_cause} (confidence {d.confidence:.2f}, model `{d.model}`)")
        else:
            lines.append("No diagnosis was made.")
        lines += [
            "",
            "## Next step for a human",
            "Read the trace, decide whether a fix is safe, and make it by hand. Nothing was pushed or merged.",
            "",
        ]
        path = self.run_dir / "stop.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        self.audit.event("publish.stop_note", f"wrote the stop note to {rel(path)}", path=rel(path))
        return path
