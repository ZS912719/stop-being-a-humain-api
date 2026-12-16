# M1.1: Local `agy` and `codex` Headless CLI Baseline (Windows)

- **Date:** 2026-12-16
- **Issue:** [#27 — Probe local agy and codex headless CLI baseline on Windows](https://github.com/ZS912719/stop-being-a-humain-api/issues/27)
- **Milestone:** [M1: agy + codex Direct CLI-Forward Validation](https://github.com/ZS912719/stop-being-a-humain-api/milestone/2)
- **Base commit (`main`):** `c436e6e760e4fd4eb8e01cb5feb0c06172e09127`
- **Integration branch:** `milestone/m1-cli-forward-validation`
- **Environment:** Windows, Python `3.12.10`, Git `2.56.1.windows.2`
- **Billing boundary:** Strictly non-billable probes only (`--version`, `--help`, subcommand `--help`, `codex login status`, `codex mcp list`, and synthetic Python subprocess/process-tree tests). Zero model calls were executed.

---

## 1. Executable & Shim Inventory

| Tool | Executable Type | Redacted Install Location | Version | `subprocess.run(..., shell=False)` (Bare & Resolved) | Notes |
| --- | --- | --- | --- | --- | --- |
| `agy` | Native `.exe` | `<LOCALAPPDATA>\agy\bin\agy.exe` | `1.5.18` | Pass (exit `0`, stdout `1.5.18`) | `agy --version` writes to `stdout`; `agy --help` and `agy mcp --help` write usage text to `stderr` while exiting `0`. |
| `codex` | Native `.exe` | `<LOCALAPPDATA>\Programs\OpenAI\Codex\bin\codex.exe` | `codex-cli 0.172.0` | Pass (exit `0`, stdout `codex-cli 0.172.0`) | Standard `--help` and `exec --help` write to `stdout`; `codex login status` writes to `stderr` with exit `0`. |

Both target harnesses resolve directly to native `.exe` binaries on `PATH` (no `.cmd`/`.ps1` launcher shim issues when invoked via Python `subprocess` with `shell=False`).

---

## 2. Audit Against `adapters.py`

Reference file: [`packages/local-execution/agent_knowledge_local/adapters.py`](../../packages/local-execution/agent_knowledge_local/adapters.py)

### 2.1 `antigravity` (`agy`)

| Aspect | `adapters.py` Expectation / Behavior | Real `agy --help` (`1.5.18`) | Verdict & Gap |
| --- | --- | --- | --- |
| `help_command` tokens | `["--output-format", "--model", "--print"]` | All three flags exist (`--output-format`, `--model`, `--print` / `-p`). | **Match (with stream caveat):** `agy --help` writes to `stderr`; inspecting only `stdout` misses the flags. |
| Headless invocation | `argv + args + ["--output-format", "json", "-p", prompt]` (empty stdin) | `-p` / `--print`, `--output-format (text, json, stream-json)` exist. | **Match** for basic headless JSON invocation. |
| Read-only / sandbox mode | **Ignored:** `write_mode` is not passed to `antigravity` at all. | `--mode (accept-edits, auto, plan)` and `--sandbox` ("Run in a sandbox with terminal restrictions enabled") exist. | **Critical gap:** `adapters.py` runs `agy` without any read-only or sandbox restriction; `--help` also does not guarantee that `--mode plan --sandbox` prevents all workspace file writes. |
| Timeout control | None (`--print-timeout` unused). | `--print-timeout` ("Optional time limit for print mode; 0 waits until the turn completes (default 0s)"). | **Gap:** Can be used alongside host-side subprocess timeout in M2. |
| Recursion / MCP guard | None. | `--disable-slash-commands`, `--settings` (session-only JSON), `agy mcp disable` subcommand. | **Gap:** No `--ignore-user-config` or `--no-mcp` CLI flag documented in `--help`; recursion prevention must be enforced via env/server guard (e.g., `AK_CALL_DEPTH=1` in the Peer-Bridge MCP server) unless `--settings` disables MCP reliably. |
| `reject_session_switches` | Blocks `-c`, `-r`, `--continue`, `--conversation`, `--resume`, `--remote-agent`, `--remote-control`, etc. | All blocked flags exist in `agy --help`. | **Partial match:** Should also evaluate rejecting `--mode auto` / `--mode accept-edits` in `read_only` mode, and `acp` / `remote-control` subcommands. |

### 2.2 `codex` (`codex-cli`)

| Aspect | `adapters.py` Expectation / Behavior | Real `codex exec --help` (`0.172.0`) | Verdict & Gap |
| --- | --- | --- | --- |
| `help_command` tokens | `codex exec --help` contains `["--json", "--sandbox", "--model"]` | All three flags exist (`--json`, `-s, --sandbox`, `-m, --model`). | **Match.** |
| Headless invocation | `exec` + `args` + `["--config", 'approval_policy="never"', "--sandbox", sandbox, "--json", "-"]` (prompt on stdin) | `-c, --config <key=value>`, `--sandbox (read-only\|workspace-write\|danger-full-access)`, `--json` (JSONL), and `-` (stdin prompt) all exist in `codex exec --help`. | **Match.** Note `-a, --ask-for-approval` is top-level only, so `-c approval_policy="never"` is the right form for `exec`. |
| Recursion / config isolation | Not isolated (`config.toml` MCP servers load by default). | `--ignore-user-config` ("Do not load `$CODEX_HOME/config.toml`; auth still uses `CODEX_HOME`") and `--ephemeral`. | **High-value improvement:** Passing `--ignore-user-config --ephemeral` prevents child `codex exec` runs from loading user MCP servers or polluting session history. |
| Output capture | Parses `--json` JSONL stream. | `-o, --output-last-message <FILE>` and `--output-schema <FILE>` exist. | **Improvement:** `-o <FILE>` gives a clean final response without fragile JSONL event scraping. |
| `reject_session_switches` | Blocks `--resume`, `--fork-session`, `--dangerously-bypass-approvals-and-sandbox`, `resume`/`fork`/`review`. | Matches `codex exec --help`, though `codex exec --help` also has `--approve-for-me`, `--dangerously-bypass-hook-trust`, `--trust`, `--remote`, `--worktree`. | **Partial match:** M2 should expand the deny-list to cover `--approve-for-me`, `--dangerously-bypass-hook-trust`, `--trust`, and `--remote`. |

---

## 3. Non-Billable Authentication & MCP State

- **`codex login status`:** Exited `0` and reported `Logged in using ChatGPT` (to `stderr`).
- **`agy` auth status:** `unknown` — `agy --help` and its subcommand list (`acp`, `agent`, `agents`, `changelog`, `help`, `install`, `mcp`, `mic-serve`, `models`, `plugin`, `plugins`, `remote-control`, `update`) expose no non-billable login/auth status check.
- **`codex mcp list` observation:** Codex user configuration currently has an enabled external MCP entry pointing to an older `ak.cjs` launcher alongside bundled tools, reinforcing why forwarded child invocations must disable/ignore MCP servers (`--ignore-user-config` for `codex`, and `AK_CALL_DEPTH=1` guard on our MCP server) to prevent recursion or unintended legacy tool calls.

---

## 4. Windows Subprocess & Process-Tree Termination Probe

Tested with a synthetic parent+grandchild tree (`cmd.exe /d /c` launching a sleeping Python grandchild under `subprocess.CREATE_NEW_PROCESS_GROUP`):

| Termination Method | Parent Exit Code | Grandchild Survived? | Conclusion |
| --- | --- | --- | --- |
| `proc.terminate()` only | `1` | **Yes (`true`)** | Unsafe: leaves orphan descendant processes running. |
| `taskkill /PID <pid> /T /F` | `1` (`taskkill` exit `0`) | **No (`false`)** | Reliable: kills parent and already-spawned descendants cleanly. |
| Post-spawn `AssignProcessToJobObject` (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) + `CloseHandle` | `0` | **Yes (`true`)** | Post-spawn assignment does not retroactively capture already-spawned grandchildren. |

**Recommendation for M2:** Keep `subprocess(..., shell=False)` with `CREATE_NEW_PROCESS_GROUP` and use `taskkill /PID <pid> /T /F` (plus `proc.wait()`) on Windows timeouts or cancellations.

---

## 5. Implications Before Issue 1.2 (`#28`)

1. **Candidate `codex` read-only template for M1.2 (cleanest isolation):**
   ```text
   codex exec --ephemeral --ignore-user-config --sandbox read-only -c approval_policy="never" --json -o <OUT_FILE> -
   ```
2. **Candidate `agy` read-only template for M1.2 (requires behavioral verification):**
   ```text
   agy --mode plan --sandbox --disable-slash-commands --output-format json --print-timeout <SEC> -p <PROMPT>
   ```
   **Open boundary question to verify/decide before relying on semi-automated `read_only` dispatch for `agy`:** `--help` alone does not prove whether `--mode plan --sandbox` blocks all workspace file edits in `-p` mode, nor whether `--settings` can disable MCP servers without relying solely on `AK_CALL_DEPTH=1` inside `ak-local`. M1.2 smoke validation (once explicitly authorized) should verify this in an isolated temporary directory/worktree.

---

## 6. Validation Boundaries

- **What this baseline proves:** Local Windows availability of `agy.exe` (`1.5.18`) and `codex.exe` (`0.172.0`), non-shell `subprocess` launchability, exact `--help` flag matches and gaps relative to `adapters.py`, non-billable `codex login status`, and synthetic Windows process-tree termination behavior (`taskkill /T /F` vs `proc.terminate()`).
- **What this baseline does not prove:** Live model execution, latency, JSON output schema stability, token consumption/entitlement, real `agy --mode plan --sandbox` write-blocking behavior, real MCP round-trips, or `macOS`/`Linux` behavior.
