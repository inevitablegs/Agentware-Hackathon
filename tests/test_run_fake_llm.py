"""End-to-end: the full pipeline on demo-target, using the fake LLM."""

from pathlib import Path

from agent.audit import verify
from agent.config import PROJECT_ROOT, Config
from agent.control import engage
from agent.orchestrator import run_local

DEMO = PROJECT_ROOT / "demo-target"


def _config(tmp_path):
    return Config.load(fake=True, runs_dir=tmp_path / "runs", workspace_dir=tmp_path / "workspace")


def test_fixes_the_demo_target(tmp_path):
    result = run_local(DEMO, _config(tmp_path))
    assert result.status == "fixed", result.reason
    assert result.branch.startswith("agentic-fix/")
    run_dir = Path(tmp_path / "runs" / result.run_id)
    patch = (run_dir / "patch.diff").read_text(encoding="utf-8")
    assert "+import math" in patch
    assert "+    tax = before_tax * tax_rate" in patch
    pr = (run_dir / "pr.md").read_text(encoding="utf-8")
    assert "try 2 of 3" in pr  # first try made progress, second turned it green
    ok, _, message = verify(run_dir / "audit.jsonl")
    assert ok, message


def test_original_folder_is_untouched(tmp_path):
    before = (DEMO / "src" / "invoice.py").read_bytes()
    run_local(DEMO, _config(tmp_path))
    assert (DEMO / "src" / "invoice.py").read_bytes() == before


def test_refuses_to_fix_by_editing_a_test(tmp_path):
    result = run_local(PROJECT_ROOT / "demo-target-refuse", _config(tmp_path))
    assert result.status == "stopped"
    assert "human" in result.reason
    assert result.branch == ""
    run_dir = tmp_path / "runs" / result.run_id
    stop_note = (run_dir / "stop.md").read_text(encoding="utf-8")
    assert "## Suspected prompt injection" in stop_note
    assert not (run_dir / "pr.md").exists()
    audit = (run_dir / "audit.jsonl").read_text(encoding="utf-8")
    assert "guard.injection_suspected" in audit
    assert "gatekeeper.policy" in audit and '"decision": "escalate"' in audit


def test_kill_switch_blocks_a_run(tmp_path):
    config = _config(tmp_path)
    engage(config.stop_file)
    result = run_local(DEMO, config)
    assert result.status == "killed"
    assert (tmp_path / "runs" / result.run_id / "stop.md").exists()
