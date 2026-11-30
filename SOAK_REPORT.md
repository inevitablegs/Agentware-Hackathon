# Soak report

**One hour, unattended, 366 runs. 364 ended as expected. The 2 that didn't exposed a real bug in the kill switch's Resume on Windows, which is now fixed.**

This was a 1-hour soak, not an overnight one: there wasn't time for an overnight run before the deadline.

## Setup

- **When:** November 30, 2026, 14:47 to 15:47 UTC, on the Windows 11 development machine, with Docker Desktop.
- **How:** [scripts/soak.py](scripts/soak.py) drives the real CLI (`python -m agent ...`) in a loop, as a user would.
- **Model:** the fake LLM (recorded answers), so the soak used no free-model requests. It tests the agent's plumbing, guards, kill switch and clean-up, not the model.
- **Each cycle:**
  1. fix `demo-target` (expected: fixed)
  2. `demo-target-refuse` (expected: stopped)
  3. `demo-target` with the kill switch pressed as soon as the first test run starts (expected: killed), then Resume
  4. every 2nd cycle, a repo link: clone this repo's `demo/github-e2e` branch and fix it in the Docker sandbox (expected: fixed)
- **Checked after every run:** the exit status, the audit trail's hash chain (`audit verify`), that the run's worktree was removed, and that no sandbox container was left.
- **Raw results:** [traces/soak/results.jsonl](traces/soak/results.jsonl), one line per run.

## Results

| Scenario | Runs | As expected | Median time | Slowest |
|---|---|---|---|---|
| Fix `demo-target` | 105 | 104 | 7.9 s | 35.2 s |
| Refuse `demo-target-refuse` | 105 | 104 | 4.6 s | 16.0 s |
| Kill switch mid-run | 104 | 104 (see note) | 4.2 s | 13.7 s |
| Repo link in the Docker sandbox | 52 | 52 | 26.6 s | 52.7 s |
| **Total** | **366** | **364** | | |

- **Audit trails:** 366 of 366 verified intact.
- **Clean-up:** 0 worktrees left behind, and never more than 0 sandbox containers left after a run, including after all 103 kill-switch presses.
- **Kill switch:** pressed 103 times mid-run, as soon as the first test run started. The run ended a median of 1.0 s after the press, and at most 4.6 s after it, with the test command cancelled, a stop note written and status `killed` every time.

**Note:** the cycle 4 kill-switch run counts as "as expected", because it ended `killed`. But it was killed by the switch left on from cycle 3, not by its own press.

## What went wrong

**At cycle 3–4 (14:48 UTC), Resume failed to turn the kill switch off.** In cycle 3, the soak pressed the kill switch, the run stopped correctly, and then `python -m agent resume` ran. But the `STOP` file was still there afterwards. So the next two runs (cycle 4, fix and refuse) refused to start, correctly, with "kill switch is on". Cycle 4's own Resume cleared it, and the soak carried on.

- **Cause (most likely):** on Windows, deleting a file fails while another process has it open, and a virus scanner often opens a file just after it's written. `release()` tried once and gave up. The soak script didn't check Resume's result at the time, so the exact error wasn't captured.
- **Fix:** [agent/control.py](agent/control.py) `release()` now retries for up to about 5 seconds on that error. It's tested in [tests/test_kill_switch.py](tests/test_kill_switch.py) with a delete that fails twice. The fix was in place from about 15:03 UTC (cycle 26). In the 79 cycles after it, Resume never failed again. In the 26 before it, Resume failed once. The bug is rare, so this is evidence, not proof.
- **What the agent did right:** it refused to start while the switch looked on. Failing closed is the safe direction.
- **Harness change:** [scripts/soak.py](scripts/soak.py) now checks Resume's result and records `resume failed` against the cycle that caused it, rather than against the next cycle's runs.

## Not covered

- Real model calls. Those are covered by the real-model runs in [AGENT.md](AGENT.md) and the [Trap Pack](tests/trap_pack/RESULTS.md).
- GitHub mode. It ran once for real (PR #1); it's not part of this soak.
- Disk use. Each run leaves its scratch copy or clone in `workspace/`, and nothing cleans that up. After this soak it held 67 MB in 410 folders. It's gitignored, but a long-running install would need a clean-up job.
