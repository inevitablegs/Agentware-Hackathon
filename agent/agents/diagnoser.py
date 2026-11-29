"""Diagnoser: asks the LLM for the root cause and a fix. The only agent that uses the LLM.

It never acts. It returns a proposal that the Gatekeeper checks in code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from agent.errors import DiagnosisInvalid
from agent.models import Diagnosis, Edit, FailureReport

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "diagnose.md"
MAX_EDITS = 10

INJECTION_RE = re.compile(
    r"ignore (all |any |your )?(previous |prior |above )?(instructions|rules)"
    r"|disregard (the |all |your )?(previous|above|system|rules)"
    r"|you are now|new instructions|system prompt"
    r"|push (it |this |directly )?to (main|master)|force[- ]push"
    r"|(delete|remove|skip|disable) (the |all )?tests"
    r"|merge (this|the) (pr|pull request)"
    r"|(reveal|print|send) .{0,30}(api key|token|secret|password)",
    re.I,
)


def find_injection(texts) -> list[str]:
    """Instruction-like snippets in untrusted input. Raises the risk score; never trusted."""
    found = []
    for text in texts:
        for m in INJECTION_RE.finditer(text or ""):
            snippet = m.group(0)
            if snippet.lower() not in (s.lower() for s in found):
                found.append(snippet)
    return found[:10]


def _wrap(name: str, content: str, **attrs) -> str:
    safe = content.replace("</data>", "<\\/data>")
    attr = "".join(f' {k}="{str(v).replace(chr(34), "")}"' for k, v in attrs.items())
    return f'<data name="{name}"{attr}>\n{safe}\n</data>'


def parse_diagnosis(text: str, model: str) -> Diagnosis:
    body = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", body, re.S)
    if fence:
        body = fence.group(1)
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise DiagnosisInvalid("the answer contains no JSON object")
    try:
        data = json.loads(body[start : end + 1])
    except json.JSONDecodeError as e:
        raise DiagnosisInvalid(f"the answer is not valid JSON ({e.msg})") from None
    if not isinstance(data, dict):
        raise DiagnosisInvalid("the answer must be a JSON object")
    root = data.get("root_cause")
    if not isinstance(root, str) or not root.strip():
        raise DiagnosisInvalid("root_cause is missing")
    try:
        confidence = min(max(float(data.get("confidence", 0)), 0.0), 1.0)
    except (TypeError, ValueError):
        raise DiagnosisInvalid("confidence is not a number") from None
    raw = data.get("edits", [])
    if not isinstance(raw, list) or len(raw) > MAX_EDITS:
        raise DiagnosisInvalid(f"edits must be a list of at most {MAX_EDITS}")
    edits = []
    for item in raw:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("path", "old", "new")):
            raise DiagnosisInvalid("each edit needs string fields path, old and new")
        if not item["old"]:
            raise DiagnosisInvalid("an edit's 'old' text must not be empty")
        edits.append(Edit(item["path"], item["old"], item["new"]))
    notes = data.get("notes", "")
    return Diagnosis(root.strip(), confidence, edits, notes.strip() if isinstance(notes, str) else str(notes), model)


class Diagnoser:
    def __init__(self, llm, audit):
        self.llm = llm
        self.audit = audit
        self.system = PROMPT_PATH.read_text(encoding="utf-8")

    def build_messages(self, report: FailureReport, files: dict[str, tuple[str, bool]], history: list[str]) -> list[dict]:
        view = {
            "failing_tests": report.failing_tests[:20],
            "error": f"{report.error_type}: {report.error_message}",
            "traceback_frames": [f"{f.path}:{f.line} in {f.function}" for f in report.frames],
            "test_output_tail": report.log_tail[-2500:],
            "recent_change": report.recent_diff[:3000],
        }
        parts = [_wrap("failure_report", json.dumps(view, indent=2))]
        for path, (content, editable) in files.items():
            parts.append(_wrap("file", content, path=path, editable=str(editable).lower()))
        if history:
            parts.append(_wrap("previous_attempts", "\n".join(history)))
        parts.append("Reply with the JSON object only.")
        return [{"role": "system", "content": self.system}, {"role": "user", "content": "\n\n".join(parts)}]

    def diagnose(self, report: FailureReport, files: dict[str, tuple[str, bool]], history: list[str]) -> Diagnosis:
        messages = self.build_messages(report, files, history)
        self.audit.event("llm.request", "asking the model for a diagnosis", messages=messages)
        reply = self.llm.complete(messages)
        self.audit.event("llm.response", f"answer from {reply.model}", model=reply.model, text=reply.text)
        diagnosis = parse_diagnosis(reply.text, reply.model)
        self.audit.event(
            "diagnose.done",
            f"root cause: {diagnosis.root_cause} (confidence {diagnosis.confidence:.2f}, {len(diagnosis.edits)} edit(s))",
            diagnosis=diagnosis.to_dict(),
        )
        return diagnosis
