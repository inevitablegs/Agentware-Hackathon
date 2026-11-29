from agent.audit import AuditLog, verify


def _log(tmp_path, n=3):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, echo=False)
    for i in range(n):
        log.event("step", f"event {i}", n=i)
    log.event("run.finished", "done")
    return path


def test_intact_chain_verifies(tmp_path):
    ok, line, message = verify(_log(tmp_path))
    assert ok, message
    assert line is None


def test_edited_line_is_detected(tmp_path):
    path = _log(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace("event 1", "event X")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, line, _ = verify(path)
    assert not ok
    assert line == 2


def test_deleted_line_is_detected(tmp_path):
    path = _log(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    del lines[1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, line, _ = verify(path)
    assert not ok
    assert line == 2


def test_home_and_project_paths_are_hidden(tmp_path):
    from pathlib import Path

    from agent.config import PROJECT_ROOT

    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, echo=False)
    project = str(PROJECT_ROOT / "workspace" / "run" / "worktree")
    home = str(Path.home() / "secret-folder" / "x.txt")
    log.event("x", "", args=["worktree", "add", project], forward=project.replace("\\", "/"), other=home)
    text = path.read_text(encoding="utf-8")
    assert str(Path.home().name) not in text
    assert "workspace" in text  # the useful, relative part is kept


def test_secrets_are_redacted(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, secrets=["my-secret-value"], echo=False)
    log.event("x", "key is my-secret-value", header="Bearer sk-or-v1-" + "a" * 40)
    text = path.read_text(encoding="utf-8")
    assert "my-secret-value" not in text
    assert "sk-or-v1-aaaa" not in text
    assert "[REDACTED]" in text
