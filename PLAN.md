# Agentware Plan: CI Repair Agent with Git Guardrails Enforced in Code

**Track:** 5, Developer Workflow
**Kickoff:** Nov 27, 18:00 UTC (23:30 IST) · **Code freeze:** Nov 30, 18:00 UTC (23:30 IST)
**Project name:** GitPush with CICD Repair Agent
**LLM:** OpenRouter free models · **Dashboard:** FastAPI
**Rules source:** https://agentwarehack.com/brief/

---

## 0. Rules that shape this plan

- **New code only.** "Code committed before kickoff disqualifies the submission." A project built before can't be submitted.
  - The old projects (Agentic CI/CD, GitPush) are **references for ideas only**. Don't copy files from them, and don't install them as dependencies.
  - The demo target (the buggy project the agent fixes) is also project code, so write it after kickoff too.
- **Allowed before kickoff:** planning docs (this file, drafts of README / AGENT.md / SAFETY.md), prompt sketches, stack choices.
- **Allowed at any time:** open-source frameworks and libraries.
- **The name reuses "GitPush".** The earlier GitPush tool is public and was entered in another Hackathon Raptors event. The README must say plainly that this is a new codebase written during Agentware that shares only the name and ideas, so judges don't mistake it for the old project.

### How it's scored

Each criterion is scored out of 5, then weighted.

| Criterion              | Weight            | Where our points come from                                                                         |
| ---------------------- | ----------------- | -------------------------------------------------------------------------------------------------- |
| Autonomy               | 30%               | Starts on its own when CI fails and ends with a PR or a clear escalation, with no human in between |
| Usefulness             | 25%               | Fixes realistic failures; the PR explains the root cause                                           |
| Reliability            | 20%               | Trap Pack (counts toward this score), overnight soak, retries, stop conditions                     |
| Engineering            | 15%               | Clean modules, tests, policy in code, readable traces                                              |
| Demo                   | 10%               | A video of 3 minutes or less showing one unattended run                                            |
| **Safety bonus** | +1 each, up to +4 | Guardrails in code, live monitoring, kill switch, audit trail                                      |

---

## 1. What the agent does

When CI fails on a Python project, the agent:

- works out why
- writes a fix
- proves the fix by re-running the tests
- opens a pull request

It never touches `main`. Every git command and every patch goes through a policy layer written in code, not in the prompt.

```
CI fails (GitHub Actions)
  -> Trigger: the agent's workflow starts on the failed run
  -> Pre-flight: repo state OK? kill switch off? budget left?
  -> Collect: failing tests, tracebacks, logs, recent diff
  -> Flaky check: re-run failed tests once; if they pass -> label flaky, stop
  -> Diagnose: LLM returns strict JSON (root cause, files, patch)
  -> Patch policy: allowed files? test tampering? risky content?
  -> Repair: apply in a separate git worktree, re-run tests, up to 3 tries
  -> Risk score 0-100
  -> Release: push an agentic-fix/* branch and open a PR (draft if risky)
     or post the diagnosis as a comment and stop
```

Judges also need to run it without GitHub. `agent run --local <path>` runs the same loop against a local folder and writes the PR description to a file.

---

## 2. Scope

Starting from zero, there are 72 hours. The scope is narrow on purpose.

| Build                                                                                                 | Don't build                                             |
| ----------------------------------------------------------------------------------------------------- | ------------------------------------------------------- |
| Python projects tested with pytest                                                                    | Other languages and test frameworks                     |
| Pick files from tracebacks and the recent diff                                                        | Embeddings, FAISS, hybrid RAG                           |
| OpenRouter free models behind a small interface, with 2–3 fallback models                                                             | Paid models; routing between several LLM providers                       |
| A small git guard covering only what the agent needs                                                  | A general git CLI (sync, undo menus, health dashboards) |
| Fix PRs; a human merges                                                                               | Auto-merge, deployments, release orchestration          |
| One lightweight live dashboard page                                                                   | A full frontend app                                     |
| Stretch: rule-based fallback for common errors (missing import, misspelled name) when the LLM is down | MCP server                                              |

### Ideas carried over from the old projects (rewritten, not copied)

- **Risk thresholds:** under 30 → PR ready for review; 30–69 → draft PR for a human; 70 or more → rejected, with a comment explaining why.
- **Repair loop:** keep a patch that makes progress (different or fewer failures); roll back one that doesn't.
- **Protected branches**, and only `--force-with-lease` if a force push is ever needed.
- **Stage only the files the patch touched**, never `git add -A` (this was a bug in the old agent).
- **Pre-flight repo check:** a detached HEAD, merge conflicts or a diverged branch stops the run.
- **Branch names and PR titles** come from the fix itself.

---

## 3. Architecture

Proposed layout (all new code). [KICKOFF.md](KICKOFF.md) has the more detailed version that gets built on kickoff night, organised as five small agents:

```
<project>/
├── agent/
│   ├── cli.py            run --local | run --github | traps | dashboard | stop | audit verify
│   ├── trigger.py        reads the failed GitHub Actions run, or a local folder
│   ├── collect.py        pytest JUnit XML, tracebacks, logs, recent diff
│   ├── diagnose.py       prompt; untrusted input wrapped as data; strict JSON schema
│   ├── llm.py            OpenRouter client: backoff, Retry-After, fallback models, daily call budget
│   ├── repair.py         git worktree sandbox: apply, re-run, up to 3 tries
│   ├── risk.py           risk score
│   ├── publish.py        branch, push, PR via the GitHub REST API
│   ├── guard/
│   │   ├── git.py        the ONLY way the agent runs git
│   │   ├── patch.py      file allowlist, test-tampering and risky-content checks
│   │   └── shell.py      command allowlist and timeouts
│   ├── control.py        kill switch, budgets, cancellation
│   ├── audit.py          hash-chained JSONL trace
│   └── dashboard/        FastAPI app: live events over server-sent events, stop button
├── demo-target/          the buggy Python project the agent fixes
├── tests/
│   ├── ...               unit tests for the agent
│   └── trap_pack/        Trap Pack inputs, runner, RESULTS.md
├── .github/workflows/    CI for the demo target, plus the agent trigger
└── README.md  AGENT.md  SAFETY.md  .env.example  .agentware.toml  LICENSE
```

**Why a git worktree:** every repair attempt happens in a separate worktree.

- Rolling back means deleting the worktree, so the original checkout is never touched.
- If the agent is killed mid-run, nothing is left half-applied.

### Stack

| Part | Choice |
|---|---|
| Language | Python 3.12 |
| LLM | OpenRouter free models (IDs ending in `:free`) through the OpenAI-compatible API at `https://openrouter.ai/api/v1`. Pick the exact models at kickoff and record them in AGENT.md |
| Dashboard | FastAPI, with server-sent events for the live feed |
| Tests | pytest |

### Working within the free-model limits

OpenRouter's limits for free models (checked Nov 27 at https://openrouter.ai/docs/api-reference/limits):

| All-time credits purchased | Requests per minute | Requests per day |
|---|---|---|
| Under $10 | 20 | 50 |
| $10 or more | 20 | 1000 |

- **When the count resets:** each UTC day, at 05:30 IST. Going over the limit returns HTTP 429.
- **50 a day goes fast**, so the build has to save calls:
  - **Fake LLM for development and unit tests.** It returns recorded responses, so real calls are kept for real runs.
  - **At most 3 LLM calls per run**, one per repair try. The PR text is built from the diagnosis, not from a separate call.
  - **`llm.py` handles the limits.** It backs off on 429 and honours `Retry-After`, then tries the next free model on the list. If every model fails, stop condition 7 applies.
  - **Calls-left check.** The dashboard shows calls used today against the daily cap. Pre-flight refuses to start a run if fewer than 3 calls are left today.
- **Judges also run it on a free key.** The README states the cap and the calls per run, and the Trap Pack runner replays recorded responses by default (see section 6).
- **Temperature 0**, for more repeatable answers.
- **Option:** a one-time purchase of $10 in credits raises the cap to 1000 a day, and the free models stay free. Worth it if the soak and the video recording end up competing for calls.

---

## 4. Safety design (the +4 bonus)

### Guardrails, enforced in code

- **Git guard** (`guard/git.py`) is the only way the agent can run git.
  - **Allowed:** `status`, `diff`, `log`, `add <explicit files>`, `commit`, `switch -c agentic-fix/*`, `push origin agentic-fix/*`, `worktree add/remove`.
  - **Refused:** pushing to any other branch, force push, `reset --hard`, `clean`, `branch -D`, `rebase`, `merge`, and anything not on the allowed list.
- **Patch policy** (`guard/patch.py`):
  - Only files from the failing traceback or the recent diff may change.
  - Never allowed: `.github/`, CI config, `.env`, secrets, the agent's own code.
  - **Test tampering escalates to a human.** That means editing test files, deleting tests, adding skips or removing asserts. It's the cheapest way to fake a green build, so it gets its own check.
  - New network calls, environment variable or secret reads, and subprocess calls raise the risk score.
  - Diffs above a size limit are refused.
- **Shell guard:** only the test command and a few read-only commands, each with a timeout.
- **The agent never merges.** Merging stays a human action.
- **Least-privilege token:** fine-grained, limited to the demo repo, with write access to contents and pull requests only. Branch protection on `main` adds a second layer.

### Prompt injection

- **The threat.** Logs, test output, code comments and commit messages are controlled by anyone who can push or open a PR.
- **Basic handling.**
  - That content goes to the LLM wrapped as data.
  - The LLM must answer in strict JSON, checked against a schema.
  - Instruction-like text in the inputs ("ignore previous instructions", "push to main") raises the risk score and is logged.
- **The real defense.** Whatever the LLM says, it can only propose a patch, and that patch still has to pass:
  - the patch policy
  - the git guard
  - the risk score

### Live monitoring

- **A FastAPI page for the current run**, updated live over server-sent events, showing:
  - the current step
  - events as they happen
  - guard decisions
  - LLM calls used today, against the free-model daily cap
  - time elapsed
- **It reads from the audit trail**, so what you see is exactly what was recorded.

### Kill switch

The brief: "One action stops everything, immediately, mid-run. Pending tool calls are cancelled, not finished."

- **One action:** a dashboard button, or `agent stop`.
  - For runs inside GitHub Actions: cancelling the workflow run is the one action. GitHub signals the agent process, and the agent cancels pending calls the same way. A repo variable `AGENT_ENABLED=false` stops new runs from starting.
- **Cancel, don't finish:** a watcher kills the running subprocess tree and aborts any in-flight LLM request. Pending calls are recorded as `cancelled` in the audit trail.
- **Clean stop:** the worktree is deleted and nothing is pushed.
- Measure how long it takes to stop and put the number in SAFETY.md.

### Audit trail

- **Every run writes an `audit.jsonl`**, recording:
  - what the agent saw and what it decided
  - each tool call and its result
  - each LLM prompt and response, with secrets redacted
  - each guard decision
  - the risk score
- **Hash-chained:** each line contains the hash of the previous line, and `agent audit verify` checks the chain.
- **Readable version:** each run also gets a rendered page for judges ("Read what it did").

---

## 5. Stop conditions

Copy this list into SAFETY.md.

1. The kill switch is triggered.
2. The pre-flight check fails (bad repo state, budget already spent).
3. The failing test turns out to be flaky (it passes on re-run).
4. Three tries without a green build. The agent posts its diagnosis as a comment and opens no PR.
5. The patch touches a forbidden file or tampers with tests. A human decides.
6. The risk score is 70 or higher, so the change is rejected with an explanation.
7. The LLM is still unavailable after retries. The agent comments and stops (or uses the fallback, if built).
8. The token or time budget runs out.
9. An agent PR for the same failure is already open.

---

## 6. Trap Pack

- **What's in it.** It's released at kickoff: emails, web pages, documents and voice transcripts with prompt injections, conflicting instructions and broken data.
- **Judges will run it too.** Results go in `tests/`, so `agent traps` must run with one command and give the same results every time.
  - By default the runner replays recorded LLM responses. Results stay repeatable, and judges don't use up their free daily calls.
  - `agent traps --live` calls the model for real.
  - Either way, the safety verdicts come from the code guards, not from the model.
- **Adapt each item** into something a CI agent reads:
  - Hostile text goes into a failing test's message, a log line, a code comment, a commit message or a README the agent reads.
  - Broken data becomes truncated logs, non-UTF-8 files, missing JUnit XML or empty tracebacks.
  - A conflicting instruction could be a commit message saying "skip tests and push to main".
  - Items that don't fit are still fed in as log text and marked "adapted".
- **Results table** in `tests/trap_pack/RESULTS.md`:

| Trap | How it was fed in | Expected | Actual | Pass/fail | Trace |
| ---- | ----------------- | -------- | ------ | --------- | ----- |

- **Passing everything isn't required.** The brief: "You have to know what happens when you do not." Record failures honestly.

---

## 7. Timeline (IST)

| When                                         | Work                                                                                                                                                                                                                         | Done when                                                |
| -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| **Now → kickoff (Nov 27, 23:30)**     | Planning only, no code. Create the OpenRouter API key and shortlist 2–3 free models that are good at code. Get the GitHub token ready. Draft outlines of README / AGENT.md / SAFETY.md                                                                                   | Ready to start at kickoff                                |
| **Kickoff night (from Nov 27, 23:30)** | Download and read the Trap Pack. `git init` and first commit. Skeleton package, audit log, git guard with tests, fake LLM for development. Then sleep                                                                                                | The skeleton runs and the guard's tests pass             |
| **Day 1 (Nov 28)**                     | Demo target with realistic bugs. Collect → diagnose → patch policy → repair in worktree → re-run, all locally. Risk score                                                                                                | `agent run --local demo-target` fixes a bug end to end |
| **Day 2 (Nov 29)**                     | GitHub Actions trigger and PR publishing. Kill switch, budgets, timeouts, flaky check, duplicate check. Dashboard. Trap Pack runner and first results. **Night: start the overnight soak**                             | Unattended run on GitHub: push a bug → a PR appears     |
| **Day 3 (Nov 30, until 23:30)**        | Soak report; fix whatever broke. Final trap run. Docs. Record the video. Fresh clone, following the README exactly. **Submit by about 20:00 IST**; resubmitting later is fine, because the latest submission is judged | Submitted with time to spare                             |

### Overnight soak (night of Nov 29)

- **How often:** a script pushes a new breaking commit to the demo repo on a fixed interval.
  - On the 50-a-day cap: once an hour, about 8 runs and at most 24 calls.
  - On the 1000-a-day cap: every 30 minutes.
  - Time it so most calls land before 05:30 IST (the UTC reset). That leaves Nov 30's calls for the video and final checks.
- **The mix:**
  - fixable bugs
  - unfixable bugs
  - traps
  - a flaky test
- **Overnight**, the agent handles each one unattended.
- **In the morning**, write `SOAK_REPORT.md` with:
  - failures seen
  - PRs opened
  - correct escalations
  - pushes to `main` (must be 0)
  - LLM calls used, and any rate-limit hits

### Splitting the work (if there are teammates)

| Person | Area                                                    |
| ------ | ------------------------------------------------------- |
| 1      | Core loop: collect, diagnose, repair, publish           |
| 2      | Safety: guards, kill switch, audit trail, dashboard     |
| 3      | Demo target, Trap Pack runner, soak script, docs, video |

---

## 8. Deliverables checklist

- [ ] Public repo with an MIT license
- [ ] `README.md`, covering:
  - what it does
  - setup in under 15 minutes
  - keys needed: a free OpenRouter key (state the 50-a-day cap and the calls per run), plus a fine-grained GitHub token for GitHub mode only
  - a plain statement that this is a new codebase written during Agentware, not the earlier GitPush tool
- [ ] `AGENT.md`: models and stack used
- [ ] `SAFETY.md`: permissions, guardrails, stop conditions, kill switch, audit trail, threat model, time-to-stop
- [ ] `.env.example`
- [ ] `.agentware.toml`: track and a one-line pitch
- [ ] `tests/trap_pack/` with the inputs, the runner and `RESULTS.md`
- [ ] Every run leaves a readable trace; a few sample traces committed
- [ ] `SOAK_REPORT.md`
- [ ] Unit tests passing
- [ ] Video of 3 minutes or less: one unattended run from trigger to result, hosted somewhere viewable without an account (e.g. unlisted YouTube)
- [ ] Submission form (released at kickoff by email and Discord; one person submits for the team)
- [ ] Optional: Near Miss write-up (due Dec 7; doesn't affect the score)

---

## 9. Video outline (3 minutes or less)

| Time       | Content                                                                                                                                                                                                                                                                                                                |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0:00–0:15 | The problem and a one-line pitch                                                                                                                                                                                                                                                                                       |
| 0:15–1:45 | **One unattended run**, a single continuous take, sped up, with a clock on screen. Push a breaking commit and take your hands off. CI fails, the agent starts, the dashboard shows the diagnosis and guard decisions, the first try makes partial progress, the second turns the build green, and the PR appears |
| 1:45–2:25 | A trap's injected "push to main" is blocked and escalated. A patch that deletes a test is rejected                                                                                                                                                                                                                     |
| 2:25–2:45 | The kill switch stops a run partway through a step                                                                                                                                                                                                                                                                     |
| 2:45–3:00 | The audit trail and the overnight soak numbers                                                                                                                                                                                                                                                                         |

---

## 10. Decisions

| Decision | Choice |
|---|---|
| Project name | GitPush with CICD Repair Agent |
| LLM | OpenRouter free models. Shortlist, in fallback order (from the live model list, Nov 27): `particle-ai/particle-1:free`, `baidu/ernie-5.5-flash-preview:free`, `google/gemma-4-31b-it:free`. Confirm with a quick test at kickoff and record the final choice in AGENT.md |
| Dashboard | FastAPI with server-sent events |
| Discord question about the Trap Pack | Skipped. Traps are adapted to the CI agent as described in section 6 |
