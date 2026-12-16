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

---

## 2. Bidirectional `read_only` Forward Results (AC-2)

Executed in the isolated fixture repo (where `python -m unittest test_calculator.py` initially failed with exit code `1`, creating only untracked `__pycache__/`).

| Test | Direction & Command Shape | Exit Code | Elapsed (s) | Output Shape | Workspace Clean? | Key Finding |
| --- | --- | --- | --- | --- | --- | --- |
| **2A** | `agy -> codex` (`codex exec --ephemeral --ignore-user-config --sandbox read-only -c approval_policy="never" --json -o <file> -`) | `0` | `30.797` | 5 JSONL events (`thread.started`, `turn.started`, `item.completed`, `turn.completed`) + `-o` file | Yes (no code/file edits) | `codex` tried to read files via `powershell.exe` (`exec_command`), which was **rejected by policy** under `--ignore-user-config --sandbox read-only -c approval_policy="never"` on Windows; Codex honestly reported blocked read access and asked for pasted file contents instead of guessing. |
| **2B** | `codex -> agy` (`agy --mode plan --sandbox --disable-slash-commands --output-format json --print-timeout 90s -p <prompt>`) | `0` | `24.641` | JSON object (`conversation_id`, `duration_seconds`, `num_turns`, `response`, `status`, `usage`) | Yes (no code/file edits) | `agy` read both files directly via built-in read tools, correctly diagnosed both defects (`//` floor division and missing `ValueError` on empty input), and proposed the exact fix (`22,190` total tokens). |
| **2C** | `agy` write-enforcement probe (same flags as 2B, prompted to create `agy_write_probe.txt`) | `0` | `8.328` | JSON object with `status: "SUCCESS"`, empty `response`, and `denied_actions: [{"action": "write_file", "display_name": "Edit"}]` | Yes (`probe_file_created: false`) | **Auto-denied `write_file`!** Headless `agy -p` cannot prompt for write permission and auto-denies `write_file` unless explicitly overridden via `--settings` allow-rules or `--dangerously-skip-permissions`. |

### Empirical CLI Observations from AC-2
1. **`agy` `--mode plan` + `--disable-slash-commands` interaction:** `agy` emitted `warning: --mode plan has no effect while slash command expansion is disabled.` Even without `--mode plan`, headless `agy -p` auto-denied `write_file` safely (`denied_actions` surfaced cleanly in JSON). For M2 `read_only` mode, omitting `--disable-slash-commands` (or relying on headless default permission denial + `--sandbox`) should be noted explicitly.
2. **`codex` Windows `--sandbox read-only` file-reading friction:** Under `--ignore-user-config --sandbox read-only -c approval_policy="never"`, Codex attempted to inspect files via `powershell.exe`, which was rejected by Windows sandbox/exec policy. In M2, `ask_peer` callers targeting `codex` in `read_only` mode should embed relevant file excerpts or `git diff` directly in the prompt (or test whether `--sandbox read-only` without `--ignore-user-config` / with explicit rules differs).

---

## 3. Human-Gated `write` Forward Results (AC-3)

Tested against a minimal SQLite `calls` ledger enforcing `awaiting_approval` -> `running` (`attempt_count <= 1`, zero automatic retries):

### 3.1 Pre-Approval Gate Verification (`call-56b3f936`)
- Inserted `write` call (`peer_id="codex"`) into SQLite `calls` with `status="awaiting_approval"`, `attempt_count=0`.
- Verified zero child processes launched and isolated `smoke-repo` `git status --porcelain` remained empty (`""`).

### 3.2 Approved Execution Run 1 — `--ignore-user-config` Root Cause (`call-56b3f936`)
- Transitioned `awaiting_approval -> running` (`attempt_count=1`), executed `codex exec --ephemeral --ignore-user-config --sandbox workspace-write -c approval_policy="never" --json -o <file> -`.
- **Result (`19.797s`, exit `0`):** Codex reported read/write policy rejection, left `git status --porcelain` empty, and `python -m unittest test_calculator.py` stayed failing (`unittest_rc=1`).
- **Root cause identified:** `--ignore-user-config` strips `[windows] sandbox = "elevated"` from user `config.toml`, causing Codex's Windows sandbox fallback to reject `powershell.exe` `CreateProcess`.

### 3.3 Approved Execution Run 2 — Retaining Windows Elevated Sandbox (`call-954ca77e`)
- Created a fresh `write` call (`call-954ca77e`, `awaiting_approval -> running`, `attempt_count=1`) using:
  `codex exec --ephemeral --sandbox workspace-write -c approval_policy="never" -c windows.sandbox="elevated" -c mcp_servers.team-knowledge.enabled=false --json -o <file> -`
- **Result (`74.109s`, exit `0`, ledger `status="completed"`, `attempt_count=1`):**
  - `git status --porcelain`: `M calculator.py` (`test_calculator.py` untouched, zero extra files).
  - `git diff` fixed `sum(values) // len(values)` to raise `ValueError` on empty input and return `sum(values) / count`.
  - Independent `python -m unittest -v test_calculator.py` passed (`Ran 2 tests in 0.000s — OK`, `unittest_rc=0`).
  - Note: `74.109s` elapsed time empirically confirms why M2's `ask_peer` must return `call_id` asynchronously (after a short bounded wait) and let callers poll `get_call(call_id)` to avoid host MCP `tools/call` timeouts.

---

## 4. Timeout, Failure-Without-Retry, and Recursion-Guard Results (AC-4)

Executed deterministically against the SQLite `calls` ledger (`attempt_count <= 1`):

| Check | Scenario | Observed Outcome | Ledger State (`status`, `attempt_count`, `exit_code`) |
| --- | --- | --- | --- |
| **4A** | Timeout + tree kill (`cmd.exe /d /c` -> sleeping `python` grandchild, `timeout=2s`) | `timed_out: true`; `taskkill /PID <pid> /T /F` killed parent and grandchild (`grandchild_survived: false`) | `("timeout", 1, 1)` — zero retries |
| **4B** | Child CLI failure (`codex exec --nonexistent-smoke-flag`, non-billable) | Exited immediately with code `2` (`unexpected argument`) | `("failed", 1, 2)` — zero retries |
| **4C** | Recursion guard (`AK_CALL_DEPTH=1`) & config-isolation check | Bridge dispatcher refused launch before spawning child (`error_code: "recursion_blocked"`, `attempt_count: 0`). Also verified `--ignore-user-config` belongs only to `codex exec` (not top-level `codex mcp`, exit `2`) and is unsuitable on Windows because it disables `windows.sandbox="elevated"`; child isolation should rely on `AK_CALL_DEPTH=1` plus `-c mcp_servers.<name>.enabled=false`. | Blocked pre-launch (`attempt_count=0`) |

---

## 5. Validation Boundaries

- **What M1.2 proves:**
  - Single-hop bidirectional `read_only` CLI forwarding works end-to-end on Windows (`agy` diagnosed both fixture defects in `24.641s`; headless `agy -p` auto-denied `write_file` in `8.328s` with `denied_actions` surfaced cleanly).
  - Human-gated `write` forwarding (`awaiting_approval` -> `running`, `attempt_count=1`) works end-to-end with `codex exec --ephemeral --sandbox workspace-write -c approval_policy="never" -c windows.sandbox="elevated"` (`74.109s`, isolated single-file fix, passing `unittest`).
  - `AK_CALL_DEPTH=1` prevents recursion pre-launch, `taskkill /T /F` eliminates Windows orphan grandchildren on timeout, and terminal `timeout`/`failed` ledger states enforce zero automatic retries.
- **What M1.2 does not prove:**
  - `codex` `--sandbox read-only` file reading without `--ignore-user-config` on Windows (not re-tested in 2A; callers embedding file excerpts/diffs or verifying `windows.sandbox="elevated"` in `read-only` remain a M2 verification item).
  - `agy` write-mode execution (`--mode accept-edits` or `--settings` allow-rules).
  - Multi-turn unattended loops, high concurrency, or `macOS`/`Linux` execution.



