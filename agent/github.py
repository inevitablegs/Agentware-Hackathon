"""GitHub client with exactly two abilities: list open agent PRs, and open a PR.

There is deliberately no merge, close, comment-delete or branch-delete method.
A human reviews and merges every PR.
"""

from __future__ import annotations

import os

import httpx

from agent.errors import AgentStop
from agent.guard.git import BRANCH_RE

API = "https://api.github.com"


class GitHubError(AgentStop):
    kind = "github"


class GitHubClient:
    def __init__(self, token: str, repo: str, audit=None, *, client: httpx.Client | None = None):
        if not token or not repo or "/" not in repo:
            raise ValueError("GitHub mode needs GITHUB_TOKEN and GITHUB_REPOSITORY (owner/name)")
        self.repo = repo
        self.audit = audit
        self.client = client or httpx.Client(
            base_url=API,
            timeout=30,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "gitpush-cicd-repair-agent",
            },
        )

    @classmethod
    def from_env(cls) -> "GitHubClient":
        return cls(os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", ""))

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        if self.audit:
            self.audit.event("tool.call", tool="github", method=method, path=path)
        try:
            resp = self.client.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise GitHubError(f"GitHub API unreachable: {type(e).__name__}") from None
        if self.audit:
            self.audit.event("tool.result", tool="github", status=resp.status_code)
        if resp.status_code >= 300:
            raise GitHubError(f"GitHub API {method} {path} failed: HTTP {resp.status_code} {resp.text[:200]}")
        return resp

    def open_agent_pulls(self, base: str) -> list[dict]:
        resp = self._request("GET", f"/repos/{self.repo}/pulls", params={"state": "open", "base": base, "per_page": 50})
        return [p for p in resp.json() if str(p.get("head", {}).get("ref", "")).startswith("agentic-fix/")]

    def create_pull(self, *, head: str, base: str, title: str, body: str, draft: bool) -> str:
        if not BRANCH_RE.match(head):
            raise GitHubError(f"refusing to open a PR from '{head}': not an agentic-fix/* branch")
        resp = self._request(
            "POST",
            f"/repos/{self.repo}/pulls",
            json={"head": head, "base": base, "title": title, "body": body, "draft": draft},
        )
        return resp.json().get("html_url", "")
