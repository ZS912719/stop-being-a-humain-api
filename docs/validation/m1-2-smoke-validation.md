# M1.2: Dual-Harness Single-Hop CLI-Forward Smoke Validation (`agy` <-> `codex`)

- **Date:** 2026-12-16
- **Issue:** [#28 — Run dual-harness single-hop CLI-forward smoke validation (agy <-> codex)](https://github.com/ZS912719/stop-being-a-humain-api/issues/28)
- **Milestone:** [M1: agy + codex Direct CLI-Forward Validation](https://github.com/ZS912719/stop-being-a-humain-api/milestone/2)
- **Base commit (`main`):** `c436e6e760e4fd4eb8e01cb5feb0c06172e09127`
- **Prerequisite (`#27`) commit:** `99eb714760e75dad9f71fcc6bd93ac9c2e34672b`
- **Integration branch:** `milestone/m1-cli-forward-validation`

---

## 1. Authorization & Isolated Smoke Harness Design (AC-1)

- **Authorization:** On 2026-12-16, the repository owner explicitly authorized autonomous execution of Milestone 1 and Milestone 2, including bounded live smoke validations on the local `agy` and `codex` CLIs, atomic commits per acceptance checkpoint, and remote GitHub updates.
- **Isolated Fixture Repository:** All live smoke runs target a dedicated, standalone Git repository created under the gitignored path `.local/m1-validation/smoke-repo/` so the main plugin repository working tree is never modified by test prompts:
  - `calculator.py`: minimal ~20-line module with `average(values)` containing intentional defects (`//` integer division instead of `/` float division, and missing `ValueError` on an empty sequence).
  - `test_calculator.py`: `unittest` suite asserting `average([1, 2]) == 1.5` and `average([])` raising `ValueError` (fails before the AC-3 fix).
- **Safety & No-Retry Boundaries:**
  - `timeout = 120s` per live invocation (`shell=False`, `CREATE_NEW_PROCESS_GROUP` on Windows).
  - `attempt_count = 1` maximum (strictly zero automatic retries on failure or timeout).
  - `AK_CALL_DEPTH=1` injected into every child process environment.
  - Windows timeout termination via `taskkill /PID <pid> /T /F`.
