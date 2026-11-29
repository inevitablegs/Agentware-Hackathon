"""A wrong-value bug: the traceback only shows the test, but the fix belongs in the imported code."""

import json

from agent.agents.collector import imported_sources
from agent.config import Config
from agent.orchestrator import run_local


def _project(tmp_path):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    (root / "src" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (root / "src" / "unrelated.py").write_text("X = 1\n", encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(
        "import pytest\nfrom src.calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8"
    )
    return root


def test_imported_sources_maps_imports_to_files(tmp_path):
    root = _project(tmp_path)
    assert imported_sources("tests/test_calc.py", root) == ["src/calc.py"]


def test_fixes_a_bug_that_only_the_test_points_to(tmp_path):
    root = _project(tmp_path)
    fixtures = tmp_path / "fake.json"
    fixtures.write_text(json.dumps([{
        "match": "assert -1 == 5",
        "response": {
            "root_cause": "add() subtracts instead of adding.",
            "confidence": 0.95,
            "edits": [{"path": "src/calc.py", "old": "return a - b", "new": "return a + b"}],
        },
    }]), encoding="utf-8")
    config = Config.load(fake=True, runs_dir=tmp_path / "runs", workspace_dir=tmp_path / "workspace", fake_llm_file=fixtures)
    result = run_local(root, config)
    assert result.status == "fixed", result.reason
    patch = (tmp_path / "runs" / result.run_id / "patch.diff").read_text(encoding="utf-8")
    assert "+    return a + b" in patch
