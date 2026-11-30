"""Settings, read from the environment and .env, with safe defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_MODELS = [
    "particle-ai/particle-1:free",
    "baidu/ernie-5.5-flash-preview:free",
    "google/gemma-4-31b-it:free",
]


def rel(path: str | Path) -> str:
    """Path relative to the project root when possible, so traces don't leak home folders."""
    p = Path(path)
    try:
        return p.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(p)


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(PROJECT_ROOT / ".env", override=False)


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


@dataclass
class Config:
    runs_dir: Path = PROJECT_ROOT / "runs"
    workspace_dir: Path = PROJECT_ROOT / "workspace"
    openrouter_api_key: str | None = None
    llm_models: list[str] = field(default_factory=lambda: list(DEFAULT_MODELS))
    llm_daily_cap: int = 50
    llm_max_requests_per_run: int = 6
    llm_timeout: int = 90
    max_tries: int = 3
    test_timeout: int = 120
    run_timeout: int = 900
    max_changed_lines: int = 40
    fake_llm_file: Path = PROJECT_ROOT / "tests" / "fixtures" / "fake_llm.json"
    use_fake_llm: bool = False
    sandbox_image: str = "python:3.12-slim"  # repo links: the Docker image the tests run in
    install_timeout: int = 600  # repo links: seconds for each dependency install step

    @property
    def stop_file(self) -> Path:
        """The kill switch. While this file exists, no run starts and running ones stop."""
        return self.runs_dir / "STOP"

    @classmethod
    def load(cls, *, fake: bool = False, **overrides) -> "Config":
        _load_dotenv()
        key = os.environ.get("OPENROUTER_API_KEY", "").strip() or None
        models = [m.strip() for m in os.environ.get("LLM_MODELS", "").split(",") if m.strip()]
        cfg = cls(
            openrouter_api_key=key,
            llm_models=models or list(DEFAULT_MODELS),
            llm_daily_cap=_int("LLM_DAILY_CAP", 50),
            llm_max_requests_per_run=_int("LLM_MAX_REQUESTS_PER_RUN", 6),
            max_tries=_int("MAX_TRIES", 3),
            test_timeout=_int("TEST_TIMEOUT_SEC", 120),
            run_timeout=_int("RUN_TIMEOUT_SEC", 900),
            use_fake_llm=fake or key is None,
            sandbox_image=os.environ.get("SANDBOX_IMAGE", "").strip() or "python:3.12-slim",
            install_timeout=_int("INSTALL_TIMEOUT_SEC", 600),
        )
        for name, value in overrides.items():
            if not hasattr(cfg, name):
                raise TypeError(f"unknown setting: {name}")
            setattr(cfg, name, value)
        return cfg
