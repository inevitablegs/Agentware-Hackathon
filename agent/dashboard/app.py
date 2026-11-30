"""FastAPI dashboard. Local only (127.0.0.1).

It reads the same audit.jsonl files the agent writes, so what you see is
exactly what was recorded. The Stop button engages the same kill switch as
`python -m agent stop`.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from agent.config import PROJECT_ROOT, Config
from agent.control import engage, release
from agent.errors import GuardRefused
from agent.guard.git import check_ref, check_repo_url
from agent.guard.patch import normalize_path
from agent.llm import UsageTracker

STATIC = Path(__file__).resolve().parent / "static"
HEADER = "x-dashboard"  # custom header: browsers can't send it cross-site without a CORS preflight, which we never allow


def _first_and_last(path: Path) -> tuple[dict | None, dict | None]:
    first = last = None
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                first = first or entry
                last = entry
    except OSError:
        pass
    return first, last


def _run_summary(run_dir: Path) -> dict | None:
    audit = run_dir / "audit.jsonl"
    if not audit.exists():
        return None
    first, last = _first_and_last(audit)
    summary = {
        "id": run_dir.name,
        "started": first["ts"] if first else None,
        "target": (first or {}).get("data", {}).get("target", ""),
        "llm": (first or {}).get("data", {}).get("llm", ""),
        "status": "running",
        "reason": (last or {}).get("msg", ""),
        "risk": None,
        "branch": "",
    }
    result = run_dir / "result.json"
    if result.exists():
        try:
            data = json.loads(result.read_text(encoding="utf-8"))
            summary.update(status=data.get("status"), reason=data.get("reason"), risk=data.get("risk"), branch=data.get("branch", ""))
        except (json.JSONDecodeError, OSError):
            pass
    summary["finished"] = last["ts"] if summary["status"] != "running" and last else None
    return summary


class LaunchRequest(BaseModel):
    target: str = ""  # one of the demo-target folders, or
    repo_url: str = ""  # a public repo link (cloned and tested in a Docker sandbox)
    ref: str = ""
    subdir: str = ""
    fake_llm: bool = False


def create_app(config: Config | None = None) -> FastAPI:
    config = config or Config.load()
    app = FastAPI(title="GitPush with CICD Repair Agent", docs_url=None, redoc_url=None)
    state: dict = {"proc": None}

    def require_header(request: Request) -> None:
        if request.headers.get(HEADER) != "1":
            raise HTTPException(403, "missing dashboard header")

    def run_dir(run_id: str) -> Path:
        path = (config.runs_dir / run_id).resolve()
        if path.parent != config.runs_dir.resolve() or not (path / "audit.jsonl").exists():
            raise HTTPException(404, "no such run")
        return path

    def launch_targets() -> list[str]:
        return sorted(p.name for p in PROJECT_ROOT.iterdir() if p.is_dir() and p.name.startswith("demo-target"))

    def active_launch() -> bool:
        proc = state["proc"]
        return proc is not None and proc.poll() is None

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/status")
    def status():
        usage = UsageTracker(config.runs_dir / "llm_usage.json", config.llm_daily_cap)
        stop = config.stop_file
        return {
            "kill_switch": stop.exists(),
            "kill_switch_note": stop.read_text(encoding="utf-8").strip() if stop.exists() else "",
            "llm": {
                "mode": "fake" if config.use_fake_llm else "openrouter",
                "models": config.llm_models,
                "used_today": usage.used_today(),
                "daily_cap": config.llm_daily_cap,
            },
            "launch_targets": launch_targets(),
            "launch_running": active_launch(),
        }

    @app.get("/api/runs")
    def runs():
        if not config.runs_dir.exists():
            return []
        found = [s for d in config.runs_dir.iterdir() if d.is_dir() and (s := _run_summary(d))]
        return sorted(found, key=lambda s: s["id"], reverse=True)[:50]

    @app.get("/api/runs/{run_id}/note")
    def note(run_id: str):
        path = run_dir(run_id)
        for name in ("pr.md", "stop.md"):
            if (path / name).exists():
                return {"name": name, "text": (path / name).read_text(encoding="utf-8")}
        return {"name": "", "text": ""}

    @app.get("/api/runs/{run_id}/stream")
    async def stream(run_id: str, request: Request):
        audit = run_dir(run_id) / "audit.jsonl"

        async def events():
            pos, idle = 0, 0
            while not await request.is_disconnected():
                with audit.open("rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                end = chunk.rfind(b"\n")
                if end >= 0:
                    pos += end + 1
                    idle = 0
                    for raw in chunk[: end + 1].splitlines():
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        yield f"data: {line}\n\n"
                        if '"type": "run.finished"' in line:
                            yield "event: end\ndata: {}\n\n"
                            return
                else:
                    idle += 1
                    if idle % 50 == 0:
                        yield ": keep-alive\n\n"
                await asyncio.sleep(0.3)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.post("/api/stop")
    def stop(request: Request):
        require_header(request)
        engage(config.stop_file, "via the dashboard")
        return {"kill_switch": True}

    @app.post("/api/resume")
    def resume(request: Request):
        require_header(request)
        release(config.stop_file)
        return {"kill_switch": False}

    @app.post("/api/runs")
    def launch(body: LaunchRequest, request: Request):
        require_header(request)
        if body.repo_url:
            try:
                url, ref = check_repo_url(body.repo_url), check_ref(body.ref)
            except GuardRefused as e:
                raise HTTPException(400, e.reason) from None
            subdir = body.subdir.strip().strip("/\\")
            if subdir and normalize_path(subdir) is None:
                raise HTTPException(400, "the subfolder must be a path inside the repo")
            # `--opt=value` form: values can never be read as options of their own
            extra = [f"--repo={url}"] + ([f"--ref={ref}"] if ref else []) + ([f"--subdir={subdir}"] if subdir else [])
            label = url
        elif body.target in launch_targets():
            extra, label = ["--local", body.target], body.target
        else:
            raise HTTPException(400, "give a repo link, or a target that is one of the demo-target folders")
        if active_launch():
            raise HTTPException(409, "a run started from the dashboard is still going")
        if config.stop_file.exists():
            raise HTTPException(409, "the kill switch is on; resume first")
        argv = [sys.executable, "-m", "agent", "run", *extra]
        if body.fake_llm:
            argv.append("--fake-llm")
        state["proc"] = subprocess.Popen(argv, cwd=str(PROJECT_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"started": True, "target": label}

    return app


def serve(port: int = 8000) -> None:
    import uvicorn

    print(f"Dashboard: http://127.0.0.1:{port}  (Ctrl+C to quit)")
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
