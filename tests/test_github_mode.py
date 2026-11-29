"""GitHub mode against a local bare repo as `origin` and a fake GitHub API. No network."""

import json
import os
import shutil
import subprocess

import httpx
import pytest

from agent.config import PROJECT_ROOT, Config
from agent.errors import AgentStop
from agent.github import GitHubClient
from agent.orchestrator import run_github

GIT_ID = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(*args, cwd):
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ID})
    assert out.returncode == 0, out.stderr
    return out.stdout


class FakeGitHub:
    def __init__(self, open_prs=()):
        self.open_prs = list(open_prs)
        self.created = []
        self.audit = None

    def open_agent_pulls(self, base):
        return self.open_prs

    def create_pull(self, **kwargs):
        self.created.append(kwargs)
        return "https://github.com/owner/repo/pull/1"


@pytest.fixture
def checkout(tmp_path):
    remote = tmp_path / "remote.git"
    git("init", "-q", "--bare", str(remote), cwd=tmp_path)
    repo = tmp_path / "checkout"
    git("clone", "-q", str(remote), str(repo), cwd=tmp_path)
    git("switch", "-q", "-c", "demo/test", cwd=repo)
    shutil.copytree(PROJECT_ROOT / "demo-target", repo / "demo-target", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "README.md").write_text("repo root\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "add demo", cwd=repo)
    git("push", "-q", "-u", "origin", "demo/test", cwd=repo)
    return repo, remote


def _config(tmp_path):
    return Config.load(fake=True, runs_dir=tmp_path / "runs", workspace_dir=tmp_path / "workspace")


def test_pushes_the_fix_and_opens_a_pr(tmp_path, checkout):
    repo, remote = checkout
    github = FakeGitHub()
    result = run_github(repo, _config(tmp_path), github, subdir="demo-target")
    assert result.status == "fixed", result.reason
    assert result.pr_url.endswith("/pull/1")

    [pr] = github.created
    assert pr["base"] == "demo/test"
    assert pr["head"] == result.branch and pr["head"].startswith("agentic-fix/")
    assert pr["draft"] is False
    assert "## Root cause" in pr["body"]

    remote_branches = git("ls-remote", "--heads", str(remote), cwd=tmp_path)
    assert result.branch in remote_branches
    changed = git("diff", "--name-only", "demo/test", result.branch, cwd=remote)
    assert changed.split() == ["demo-target/src/invoice.py"]  # only the fix, inside the project folder


def test_pr_links_to_the_workflow_run(tmp_path, checkout, monkeypatch):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "12345")
    repo, _ = checkout
    github = FakeGitHub()
    run_github(repo, _config(tmp_path), github, subdir="demo-target")
    body = github.created[0]["body"]
    assert "(https://github.com/owner/repo/actions/runs/12345)" in body
    assert "audit.jsonl" not in body  # no local path that doesn't exist on GitHub


def test_pr_title_is_cut_at_a_word():
    from agent.models import Diagnosis
    from agent.orchestrator import TITLE_MAX, pr_title

    long = Diagnosis("src/invoice.py calls math.fsum in subtotal() but never imports the math module at all, sadly.", 0.9, [])
    title = pr_title(long)
    assert len(title) <= TITLE_MAX
    assert title.endswith("...") and not title.endswith(" ...")
    assert title[:-3].split()[-1] in long.root_cause.split()  # last word is whole
    assert pr_title(Diagnosis("Missing import.", 0.9, [])) == "fix: Missing import"


def test_stops_when_an_agent_pr_is_already_open(tmp_path, checkout):
    repo, remote = checkout
    github = FakeGitHub(open_prs=[{"html_url": "https://github.com/owner/repo/pull/9"}])
    result = run_github(repo, _config(tmp_path), github, subdir="demo-target")
    assert result.status == "stopped"
    assert "already open" in result.reason
    assert github.created == []
    assert "agentic-fix/" not in git("ls-remote", "--heads", str(remote), cwd=tmp_path)


def test_never_repairs_its_own_fix_branch(tmp_path, checkout):
    repo, _ = checkout
    git("switch", "-q", "-c", "agentic-fix/something", cwd=repo)
    result = run_github(repo, _config(tmp_path), FakeGitHub(), subdir="demo-target")
    assert result.status == "stopped"
    assert "own fix branch" in result.reason


def _client(handler):
    return GitHubClient("token", "owner/repo", client=httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)))


def test_client_opens_a_pr_with_the_right_payload():
    seen = {}

    def handler(request):
        seen["method"], seen["path"] = request.method, request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"html_url": "https://github.com/owner/repo/pull/2"})

    url = _client(handler).create_pull(head="agentic-fix/x-1", base="demo/a", title="fix: x", body="b", draft=True)
    assert url.endswith("/pull/2")
    assert seen == {"method": "POST", "path": "/repos/owner/repo/pulls",
                    "body": {"head": "agentic-fix/x-1", "base": "demo/a", "title": "fix: x", "body": "b", "draft": True}}


def test_client_refuses_non_agent_branches():
    client = _client(lambda request: httpx.Response(500))
    with pytest.raises(AgentStop):
        client.create_pull(head="main", base="demo/a", title="t", body="b", draft=False)


def test_client_has_no_merge_ability():
    assert not any("merge" in name for name in dir(GitHubClient))
