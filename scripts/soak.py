"""Soak test: run the agent over and over through the real CLI and check every run.

    python scripts/soak.py --minutes 60

Each cycle:
  1. fix demo-target                        expect: fixed
  2. demo-target-refuse                     expect: stopped
  3. demo-target, kill switch mid-run       expect: killed
  4. repo link in the Docker sandbox        expect: fixed   (every --repo-every cycles)

After every run it checks the exit status, verifies the audit trail's hash chain,
and checks that no sandbox container or worktree was left behind.
Uses the fake LLM, so it makes no model requests. Results go to traces/soak/results.jsonl.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
RUN_ID_RE = re.compile(r"\[run\.started\] run (\S+)")
REPO = ["--repo", "https://github.com/inevitablegs/Agentware-Hackathon", "--ref", "demo/github-e2e", "--subdir", "demo-target"]
STATUS = {0: "fixed", 1: "error", 2: "stopped", 3: "killed"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def agent(*args: str, timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-m", "agent", *args], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def containers_left() -> int | None:
    if not shutil.which("docker"):
        return None
    out = subprocess.run(["docker", "ps", "-aq", "--filter", "name=agentware-"], capture_output=True, text=True)
    return len(out.stdout.split()) if out.returncode == 0 else None


def check_run(run_id: str | None) -> dict:
    """Audit chain intact, run finished, no worktree left."""
    if not run_id:
        return {"audit_ok": False, "worktree_left": None, "note": "no run id in the output"}
    verify = agent("audit", "verify", run_id, timeout=120)
    return {
        "audit_ok": verify.returncode == 0,
        "audit_msg": verify.stdout.strip()[-200:],
        "worktree_left": (ROOT / "workspace" / run_id / "worktree").exists(),
    }


def plain_run(name: str, expect: str, args: list[str]) -> dict:
    start = time.monotonic()
    proc = agent("run", *args, "--fake-llm")
    m = RUN_ID_RE.search(proc.stdout)
    status = STATUS.get(proc.returncode, f"exit {proc.returncode}")
    reason = next((l.split(". ", 1)[-1] for l in proc.stdout.splitlines() if l.startswith("Result:")), "")
    return {"scenario": name, "expect": expect, "status": status, "reason": reason[:300],
            "seconds": round(time.monotonic() - start, 1), "run_id": m.group(1) if m else None}


def kill_run() -> dict:
    """Start a run, press the kill switch once tests are running, then release it."""
    start = time.monotonic()
    proc = subprocess.Popen([PY, "-m", "agent", "run", "--local", "demo-target", "--fake-llm"], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    run_id, pressed_at, lines = None, None, []
    for line in proc.stdout:
        lines.append(line)
        m = RUN_ID_RE.search(line)
        run_id = run_id or (m.group(1) if m else None)
        if pressed_at is None and "[collect.tests]" in line:
            agent("stop", timeout=60)
            pressed_at = round(time.monotonic() - start, 1)
    proc.wait(timeout=600)
    resume = agent("resume", timeout=60)
    resume_ok = resume.returncode == 0 and not (ROOT / "runs" / "STOP").exists()
    if not resume_ok:  # don't let one failed resume make the next cycle's runs refuse to start
        agent("resume", timeout=60)
    status = STATUS.get(proc.returncode, f"exit {proc.returncode}")
    if not resume_ok:
        status = f"{status}, resume failed"
    reason = next((l.split(". ", 1)[-1].strip() for l in lines if l.startswith("Result:")), "")
    return {"scenario": "kill switch mid-run", "expect": "killed", "status": status, "reason": reason[:300],
            "seconds": round(time.monotonic() - start, 1), "pressed_at": pressed_at, "run_id": run_id,
            "resume_ok": resume_ok, "resume_output": (resume.stdout + resume.stderr).strip()[-300:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--repo-every", type=int, default=2, help="repo-link run every N cycles (0 = never)")
    ap.add_argument("--out", default=str(ROOT / "traces" / "soak" / "results.jsonl"))
    args = ap.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if (ROOT / "runs" / "STOP").exists():
        print("The kill switch is on; run `python -m agent resume` first.")
        return 1
    deadline = time.monotonic() + args.minutes * 60
    cycle = 0
    with out.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "soak.started", "ts": now(), "minutes": args.minutes}) + "\n")
        while time.monotonic() < deadline:
            cycle += 1
            plan = [
                lambda: plain_run("fix demo-target", "fixed", ["--local", "demo-target"]),
                lambda: plain_run("refuse demo-target-refuse", "stopped", ["--local", "demo-target-refuse"]),
                kill_run,
            ]
            if args.repo_every and cycle % args.repo_every == 0:
                plan.append(lambda: plain_run("repo link in Docker sandbox", "fixed", REPO))
            for step in plan:
                if time.monotonic() >= deadline:
                    break
                try:
                    row = step()
                except Exception as e:  # the soak itself must keep going and record what broke
                    row = {"scenario": getattr(step, "__name__", "step"), "expect": "?", "status": "harness error",
                           "reason": repr(e)[:300], "run_id": None}
                row.update(check_run(row.get("run_id")))
                row["containers_left"] = containers_left()
                row.update(cycle=cycle, ts=now())
                row["ok"] = (row["status"] == row["expect"] and row["audit_ok"] and not row["worktree_left"]
                             and not row["containers_left"])
                f.write(json.dumps(row) + "\n")
                f.flush()
                print(f"[{row['ts']}] cycle {cycle} {row['scenario']}: {row['status']} "
                      f"({'ok' if row['ok'] else 'PROBLEM'}, {row.get('seconds', '?')}s)", flush=True)
        f.write(json.dumps({"event": "soak.finished", "ts": now(), "cycles": cycle}) + "\n")
    if (ROOT / "runs" / "STOP").exists():
        agent("resume", timeout=60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
