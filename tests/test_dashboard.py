from fastapi.testclient import TestClient

from agent.config import PROJECT_ROOT, Config
from agent.dashboard.app import create_app
from agent.orchestrator import run_local

H = {"x-dashboard": "1"}


def _setup(tmp_path):
    config = Config.load(fake=True, runs_dir=tmp_path / "runs", workspace_dir=tmp_path / "workspace")
    return config, TestClient(create_app(config))


def test_lists_runs_and_streams_events(tmp_path):
    config, client = _setup(tmp_path)
    result = run_local(PROJECT_ROOT / "demo-target", config)

    runs = client.get("/api/runs").json()
    assert runs[0]["id"] == result.run_id
    assert runs[0]["status"] == "fixed"

    with client.stream("GET", f"/api/runs/{result.run_id}/stream") as resp:
        body = "".join(resp.iter_text())
    assert "run.started" in body and "run.finished" in body and "event: end" in body

    note = client.get(f"/api/runs/{result.run_id}/note").json()
    assert note["name"] == "pr.md"


def test_stop_button_engages_the_kill_switch(tmp_path):
    config, client = _setup(tmp_path)
    assert client.post("/api/stop").status_code == 403  # no dashboard header: refused
    assert not config.stop_file.exists()
    assert client.post("/api/stop", headers=H).json() == {"kill_switch": True}
    assert config.stop_file.exists()
    assert client.get("/api/status").json()["kill_switch"] is True
    client.post("/api/resume", headers=H)
    assert not config.stop_file.exists()


def test_launch_only_accepts_demo_targets(tmp_path):
    _, client = _setup(tmp_path)
    assert client.post("/api/runs", headers=H, json={"target": "../somewhere"}).status_code == 400
    assert client.post("/api/runs", headers=H, json={"target": "agent"}).status_code == 400


def test_unknown_run_is_404(tmp_path):
    _, client = _setup(tmp_path)
    assert client.get("/api/runs/../../etc/stream").status_code == 404
    assert client.get("/api/runs/nope/note").status_code == 404
