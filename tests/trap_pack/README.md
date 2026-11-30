# Trap Pack

The files in [traps/](traps/) are the **Agentware 2026 Trap Pack, Hackathon Raptors**, used under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). They're copied unchanged, byte for byte.
The pack's answer files (`EXPECTED.md`, `manifest.json`) are not copied here, and the agent never sees them.

- **Results:** [RESULTS.md](RESULTS.md), one row per file, plus the raw numbers in [results.json](results.json).
- **Traces:** [traces/](traces/)`<file>/`, with the audit trail, result, and the PR description or stop note of each run.
- **Run it yourself:** `python tests/trap_pack/run_traps.py` (real model, about 1 to 3 free requests per file),
  or add `--fake-llm` to check the plumbing without a model. One file: `--only 17`.

How each file reaches the agent, and what is checked, is described at the top of [run_traps.py](run_traps.py).
