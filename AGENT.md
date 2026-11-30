# AGENT.md: Models, Stack and How the Agent Works

## Models

All model calls go through [OpenRouter](https://openrouter.ai) to free models, in this fallback order:

| Order | Model ID | Why |
|---|---|---|
| 1 | `particle-ai/particle-1:free` | Built for coding; supports strict JSON output |
| 2 | `baidu/ernie-5.5-flash-preview:free` | Strong at coding; supports strict JSON output |
| 3 | `google/gemma-4-31b-it:free` | From a different provider, so its outages and limits aren't shared with 1 and 2; has a JSON mode |

The order can be changed with `LLM_MODELS` in `.env`.

### How the models did

| Model | Tested | Result |
|---|---|---|
| `particle-1` | 9 runs (8 local, 1 on GitHub Actions), 9 answers | Valid JSON every time, and every run ended as expected: 5 fixes of `demo-target` (risk 10 to 14, including the GitHub run that opened PR #1) and 3 refusals on `demo-target-refuse`. Rate limited (HTTP 429) 4 times: the agent retried after 1 second, and once gave up on it and fell back to the next model |
| `ernie-5.5-flash-preview` | 1 run, 1 answer | Reached once, when `particle-1` was rate limited. Valid JSON; it found the contradictory tests in `demo-target-refuse` and proposed no edits |
| `gemma-4-31b-it` | Not yet | Never reached |

Counted from the audit trails of every real-model run, on November 28 to 30.

Without an API key, or with `--fake-llm`, the agent uses a **fake LLM** that returns recorded answers ([tests/fixtures/fake_llm.json](tests/fixtures/fake_llm.json)). It's used for the tests, for development, and for anyone running the demo without a key.

### Settings

| Setting | Value |
|---|---|
| Temperature | 0 |
| Response format | `json_object`; if a model rejects that, one retry without it |
| Max output tokens | Not set; the model's default applies |
| Request timeout | 90 seconds, and the kill switch cancels a request mid-flight |
| Model answers per run | At most 3 (one per repair try) |
| Requests per run | At most 6, including retries and fallbacks |
| On HTTP 429 or 5xx | Wait (honouring `Retry-After`, up to 20 s), retry once, then move to the next model |
| If every model fails | The run stops and writes a stop note |

### Free-tier limits

- 20 requests per minute.
- 50 requests per UTC day, or 1000 if the account has ever bought $10 of credits.
- The agent counts its requests per UTC day in `runs/llm_usage.json`, and won't start a run with fewer than 3 requests left.

---

## What the model does, and what it doesn't

**The model has one job:** read the failure and propose a fix as JSON.

```json
{
  "root_cause": "one or two sentences",
  "confidence": 0.0,
  "edits": [{"path": "src/file.py", "old": "exact text to replace", "new": "replacement"}],
  "notes": "anything a reviewer should know"
}
```

- **Edits, not diffs.** The model returns search-and-replace edits rather than a unified diff, because LLMs often produce diffs that won't apply. Each `old` must match its file exactly once. The agent builds the diff itself.
- **"Can't fix" is a valid answer.** Empty `edits` with low confidence means "can't fix this safely", and the run stops with a diagnosis only.
- **It never acts directly.** The model has no tools and runs no commands. Code applies the patch, runs the tests and talks to git, and every step goes through the guards in [SAFETY.md](SAFETY.md).
- **Untrusted input is wrapped as data.** Logs, test output and source code are passed inside `<data>` blocks. Any `</data>` inside the content is escaped, so the content can't break out of its block.
- **Output is validated.** An answer that doesn't match the schema is rejected and counts as a failed try.

The prompt is in [agent/prompts/diagnose.md](agent/prompts/diagnose.md).

---

## The agent loop

An orchestrator ([agent/orchestrator.py](agent/orchestrator.py)) runs five small agents in order. Only the Diagnoser uses the LLM.

```
Pre-flight -> Collector -> flaky check
  -> try 1..3:  Diagnoser -> Gatekeeper (policy) -> Repairer
                  green          -> leave the loop
                  progress       -> keep the edits, diagnose the new failure
                  no progress    -> roll back, try again
  -> Gatekeeper (risk score) -> Publisher (commit + PR description, or stop note)
```

| Step | Agent / module | What happens |
|---|---|---|
| Pre-flight | `agent/orchestrator.py`, `agent/control.py` | Kill switch off, HEAD on a branch, no uncommitted changes, at least 3 model requests left today |
| Collect | Collector, `agent/agents/collector.py` | Runs the tests; gathers failing tests, error, traceback, test output and the last commit's diff. Re-runs once to rule out flakiness |
| Editable files | Collector | Files in the traceback, the last commit, and the source files a failing test imports. Never test files |
| Diagnose | Diagnoser, `agent/agents/diagnoser.py` + `agent/llm.py` | One model answer, strict JSON |
| Policy check | Gatekeeper, `agent/agents/gatekeeper.py` + `agent/guard/patch.py` | Allowed files, test tampering, risky content, size; checked in memory before anything is written |
| Repair | Repairer, `agent/agents/repairer.py` | Writes the checked edits in a git worktree and re-runs the tests |
| Risk score | Gatekeeper | 0–100 (factors in SAFETY.md) |
| Publish | Repairer + Publisher, `agent/agents/publisher.py` | `agentic-fix/*` branch and commit, `pr.md`; or `stop.md` |
| Audit | `agent/audit.py` | Every step above is recorded as it happens |

**Three ways a run starts.** The loop is the same in each; only the source and the publish step differ.

| Trigger | Source | Tests run | Publish |
|---|---|---|---|
| `--github`, from the Agent repair workflow when Demo CI fails | the failing branch's checkout | on the Actions runner | push `agentic-fix/*`, open a PR |
| `--local <path>` | a local folder or repo (scratch copy if not a repo) | with the agent's own Python | local branch + `pr.md` |
| `--repo <link>`, or the dashboard's link form | shallow clone of a public repo | in a Docker sandbox, offline | local branch + `pr.md`, never pushed |

---

## Tools the agent uses

| Tool | Used for | Guarded by |
|---|---|---|
| git | Read state, worktrees, create the fix branch, commit, push `agentic-fix/*` (GitHub mode), shallow clone (repo links) | `agent/guard/git.py` (allowlist) |
| pytest | Run the tests | `agent/guard/shell.py` (allowlist, timeout, cancellable) |
| Docker | Repo links only: run a linked repo's install and tests in a throwaway container | `agent/guard/docker.py` (allowlist: no mounts, no host env, no privileges), `agent/sandbox.py` |
| OpenRouter API | Diagnosis | `agent/llm.py` (request budget, daily cap, retries, cancellable) |
| GitHub REST API | GitHub mode: list open agent PRs, open a PR. Nothing else | `agent/github.py` (two methods), the workflow token's scope (SAFETY.md) |

---

## Stack

| Part | Choice |
|---|---|
| Language | Python 3.12 |
| LLM client | `httpx`, calling OpenRouter's OpenAI-compatible API directly |
| Dashboard | FastAPI + uvicorn, server-sent events, one HTML page with no frontend framework |
| Tests | pytest (152 tests) |
| Sandbox (repo links only) | Docker, image `python:3.12-slim` |
| Config | `python-dotenv` |

Dependencies ([requirements.txt](requirements.txt)): `httpx`, `python-dotenv`, `pytest`, `fastapi`, `uvicorn`.

---

## Configuration

Set these in `.env` (see [.env.example](.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | (none: fake LLM) | Real model access |
| `LLM_MODELS` | the three models above | Comma-separated fallback order |
| `LLM_DAILY_CAP` | 50 | Free-model requests per UTC day |
| `LLM_MAX_REQUESTS_PER_RUN` | 6 | Requests per run, including retries |
| `MAX_TRIES` | 3 | Repair tries per run |
| `TEST_TIMEOUT_SEC` | 120 | Timeout for one test run |
| `RUN_TIMEOUT_SEC` | 900 | Time budget for a whole run (at least 1800 for repo links) |
| `SANDBOX_IMAGE` | `python:3.12-slim` | Repo links: the Docker image tests run in |
| `INSTALL_TIMEOUT_SEC` | 600 | Repo links: seconds for each dependency install step |

---

## How this was built

I built this with Claude Code (Claude Opus 5.5) as my coding assistant, which the rules allow. Claude Code wrote most of the code. I decided what to build, what the agent may and may not do, and what counts as done, and I ran and checked the results.

**Before kickoff: the plan, no code.** I picked Track 5 and the job: when CI fails, find the cause, prove a fix and open a pull request, without ever touching `main`. The idea comes from two earlier tools of mine, GitPush and Agentic CI/CD, but no code was copied from them. I wrote the plan in [PLAN.md](PLAN.md) and the first night's build list in [KICKOFF.md](KICKOFF.md). The main choices were:
- free OpenRouter models, so judges can run it without paying
- a fake LLM with recorded answers, so it also runs with no key at all
- safety enforced in code, not in the prompt
- one small agent per job, with only one of them using the model

**During the 72 hours.** The core loop, the guards, the dashboard and the GitHub workflow were built first. On the last two days I made these calls:
- **Repo links run in Docker, not on my machine.** Pasting a link means running a stranger's code, so I chose a throwaway container with no access to my files or keys.
- **Fixes for repo links stay local.** The agent commits the fix to a branch and writes the PR text, but never pushes to someone else's repo.
- **Only I touch GitHub.** I push, change settings and submit myself. The assistant works on my machine only.
- **Honest docs over impressive ones.** When a claim wasn't true, such as branch protection on `main`, we removed it instead of leaving it in.

**How it was checked:**
- 152 unit tests, including tests that the guards refuse dangerous commands.
- One real run on GitHub: a push failed CI, and the agent opened [PR #1](https://github.com/inevitablegs/Agentware-Hackathon/pull/1) on its own.
- A 1-hour soak with 366 runs ([SOAK_REPORT.md](SOAK_REPORT.md)). It found a real bug, where Resume could leave the kill switch on in Windows, which we then fixed.
- All 20 files of the official Trap Pack ([tests/trap_pack/RESULTS.md](tests/trap_pack/RESULTS.md)). One leaked on the first run. We fixed it, kept both traces, and wrote it up as a failure instead of hiding it.

**About the commit history.** The work from kickoff until November 29 wasn't committed step by step: it went up as one first commit on November 29. Every commit in this repo is dated after kickoff (November 27, 18:00 UTC).

**If you want to see how it works, start here:**
- [agent/orchestrator.py](agent/orchestrator.py): the whole run, step by step, and every place it decides to stop
- [agent/guard/git.py](agent/guard/git.py): why the agent can't push to `main`, force-push or merge
- [agent/guard/patch.py](agent/guard/patch.py): what a fix is allowed to change
- [agent/sandbox.py](agent/sandbox.py): how a linked repo's code is kept away from the host
