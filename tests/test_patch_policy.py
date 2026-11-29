import pytest

from agent.guard.patch import check_edits
from agent.models import Edit

EDITABLE = {"src/app.py"}


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (tmp_path / "src" / "other.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "from src.app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8"
    )
    return tmp_path


def check(repo, *edits):
    return check_edits(list(edits), root=repo, editable=EDITABLE, max_changed_lines=40)


def test_small_fix_is_allowed(repo):
    r = check(repo, Edit("src/app.py", "return a - b", "return a + b"))
    assert r.decision == "allow", r.reasons
    assert r.changed_lines == 2
    assert "return a + b" in r.new_contents["src/app.py"]


def test_editing_a_test_escalates(repo):
    r = check(repo, Edit("tests/test_app.py", "assert add(1, 2) == 3", "assert True"))
    assert r.decision == "escalate"


def test_ci_config_is_refused(repo):
    r = check(repo, Edit(".github/workflows/ci.yml", "a", "b"))
    assert r.decision == "refuse"


def test_env_file_is_refused(repo):
    r = check(repo, Edit(".env", "a", "b"))
    assert r.decision == "refuse"


def test_path_escape_is_refused(repo):
    r = check(repo, Edit("../outside.py", "a", "b"))
    assert r.decision == "refuse"


def test_file_outside_traceback_is_refused(repo):
    r = check(repo, Edit("src/other.py", "X = 1", "X = 2"))
    assert r.decision == "refuse"


def test_ambiguous_match_is_refused(repo):
    r = check(repo, Edit("src/app.py", "a", "c"))
    assert r.decision == "refuse"


def test_adding_a_skip_escalates(repo):
    r = check(repo, Edit("src/app.py", "def add(a, b):", "@pytest.mark.skip\ndef add(a, b):"))
    assert r.decision == "escalate"


def test_network_code_is_flagged(repo):
    r = check(repo, Edit("src/app.py", "def add(a, b):", "import socket\n\n\ndef add(a, b):"))
    assert r.decision == "allow"
    assert any("network" in f for f in r.flags)


def test_oversized_change_is_refused(repo):
    big = "\n".join(f"    x{i} = {i}" for i in range(60))
    r = check(repo, Edit("src/app.py", "    return a - b", big + "\n    return a + b"))
    assert r.decision == "refuse"
