"""LLM clients: OpenRouter free models with fallbacks, and a fake LLM with recorded answers."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from agent.errors import BudgetExceeded, LLMUnavailable, StopRequested

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


@dataclass
class LLMReply:
    text: str
    model: str


class UsageTracker:
    """Counts free-model requests per UTC day, which is how OpenRouter's cap resets."""

    def __init__(self, path: Path, daily_cap: int):
        self.path = Path(path)
        self.daily_cap = daily_cap

    def _load(self) -> dict:
        today = datetime.now(timezone.utc).date().isoformat()
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("date") == today:
                    return data
            except (json.JSONDecodeError, OSError):
                pass
        return {"date": today, "requests": 0}

    def used_today(self) -> int:
        return int(self._load()["requests"])

    def left_today(self) -> int:
        return max(0, self.daily_cap - self.used_today())

    def record(self) -> None:
        data = self._load()
        data["requests"] += 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")


class FakeLLM:
    """Returns recorded answers. Used for tests, development and runs without an API key."""

    def __init__(self, fixtures_path: Path):
        path = Path(fixtures_path)
        self.entries = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def complete(self, messages: list[dict]) -> LLMReply:
        prompt = "\n".join(m["content"] for m in messages if m["role"] == "user")
        for entry in self.entries:
            if entry["match"] in prompt:
                return LLMReply(json.dumps(entry["response"]), "fake (recorded answer)")
        answer = {
            "root_cause": "The fake LLM has no recorded answer for this failure.",
            "confidence": 0.0,
            "edits": [],
            "notes": "Set OPENROUTER_API_KEY to use a real model.",
        }
        return LLMReply(json.dumps(answer), "fake (no recorded answer)")


def _content(data: dict) -> str:
    choices = data.get("choices") or []
    if not choices:
        return ""
    content = (choices[0].get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content).strip()


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    try:
        return float(value) if value else None
    except ValueError:
        return None


class OpenRouterLLM:
    """Tries each model in order. Backs off on 429/5xx, honours Retry-After, counts every request."""

    def __init__(self, api_key, models, *, usage, control, audit, timeout=90, max_requests=6, client=None):
        self.api_key = api_key
        self.models = list(models)
        self.usage = usage
        self.control = control
        self.audit = audit
        self.max_requests = max_requests
        self.requests = 0
        self.client = client or httpx.Client(timeout=timeout)

    def _post(self, model: str, messages: list[dict], json_mode: bool) -> httpx.Response:
        if self.requests >= self.max_requests:
            raise BudgetExceeded(f"LLM request budget for this run used up ({self.max_requests} requests)")
        if self.usage.left_today() <= 0:
            raise BudgetExceeded("free-model daily cap reached (resets at 00:00 UTC)")
        self.requests += 1
        self.usage.record()
        body = {"model": model, "messages": messages, "temperature": 0}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return self._send_cancellable(body)

    def _send_cancellable(self, body: dict) -> httpx.Response:
        """Send in a background thread so the kill switch can abandon a slow request mid-flight."""
        box: dict = {}

        def work() -> None:
            try:
                box["resp"] = self.client.post(
                    OPENROUTER_URL,
                    headers={"Authorization": f"Bearer {self.api_key}", "X-Title": "GitPush CICD Repair Agent"},
                    json=body,
                )
            except BaseException as e:  # handed back to the caller below
                box["err"] = e

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(0.25)
            if self.control.stop_requested():
                self.audit.event("llm.cancelled", "kill switch pressed during an LLM request; request abandoned, its answer will be ignored")
                raise StopRequested("kill switch pressed while waiting for the model; the request was cancelled")
        if "err" in box:
            raise box["err"]
        return box["resp"]

    def complete(self, messages: list[dict]) -> LLMReply:
        last = "no models configured"
        for model in self.models:
            json_mode = True
            attempt = 0
            while attempt < 2:
                self.control.check()
                try:
                    resp = self._post(model, messages, json_mode)
                except httpx.HTTPError as e:
                    last = f"{model}: {type(e).__name__}"
                    self.audit.event("llm.retry", f"{last}, retrying", model=model)
                    attempt += 1
                    self.control.sleep(2 * attempt)
                    continue
                if resp.status_code == 200:
                    try:
                        data = resp.json()
                    except ValueError:
                        data = {}
                    if "error" in data:
                        last = f"{model}: {str(data['error'])[:200]}"
                        break
                    text = _content(data)
                    if text:
                        return LLMReply(text, model)
                    last = f"{model}: empty answer"
                    break
                if resp.status_code == 400 and json_mode:
                    json_mode = False  # some models reject response_format; try once without it
                    continue
                if resp.status_code == 429 or resp.status_code >= 500:
                    wait = _retry_after(resp) or 2.0 * (attempt + 1)
                    last = f"{model}: HTTP {resp.status_code}"
                    attempt += 1
                    if attempt < 2 and wait <= 20:
                        self.audit.event("llm.retry", f"{last}, waiting {wait:.0f}s", model=model, status=resp.status_code)
                        self.control.sleep(wait)
                        continue
                    break
                last = f"{model}: HTTP {resp.status_code} {resp.text[:200]}"
                break
            self.audit.event("llm.fallback", f"{last}; giving up on {model}", model=model, error=last)
        raise LLMUnavailable(f"every model failed; last error: {last}")
