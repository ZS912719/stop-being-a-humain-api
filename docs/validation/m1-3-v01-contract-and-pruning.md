# M1.3: M1 Validation Report, Frozen v0.1 Peer-Bridge Contract, and M2 Pruning Inventory

- **Date:** 2026-12-16
- **Issue:** [#29 — Publish M1 validation report and freeze v0.1 lightweight Peer-Bridge contract](https://github.com/ZS912719/stop-being-a-humain-api/issues/29)
- **Milestone:** [M1: agy + codex Direct CLI-Forward Validation](https://github.com/ZS912719/stop-being-a-humain-api/milestone/2)
- **Base commit (`main`):** `c436e6e760e4fd4eb8e01cb5feb0c06172e09127`
- **Prerequisite docs:** [`m1-1-cli-baseline.md`](m1-1-cli-baseline.md), [`m1-2-smoke-validation.md`](m1-2-smoke-validation.md)
- **Integration branch:** `milestone/m1-cli-forward-validation`

---

## 1. Empirical Synthesis & Architecture Decision (AC-1)

### 1.1 Measured Evidence Summary
1. **Binary & Launch Reliability (M1.1):** Both `agy.exe` (`1.5.18`) and `codex.exe` (`codex-cli 0.172.0`) are native `.exe` binaries on Windows and launch reliably via Python `subprocess(..., shell=False)` without `.cmd` shim wrappers.
2. **Latency vs. MCP Timeout (M1.2):** Real calls took `24.641s` (`agy` read-only review) and `74.109s` (`codex` gated write fix). Synchronous blocking `tools/call` risks MCP host timeouts; a short bounded wait (`wait_seconds`, default `10s`) with background execution + `get_call(call_id)` polling is required.
3. **Read-Only Security Boundary (`agy` & `codex`):**
   - `agy -p` natively **auto-denied `write_file`** in headless mode (`denied_actions: [{"action": "write_file", "display_name": "Edit"}]`), leaving the workspace clean; note `--disable-slash-commands` neutralizes `--mode plan`, so M2's `agy` `read_only` template uses `--sandbox --output-format json` without `--dangerously-skip-permissions` (plus a post-run Git dirty-tree check when inside a Git repo).
   - `codex exec --ignore-user-config` stripped `[windows] sandbox = "elevated"` on Windows, blocking file reads/writes via policy. M2's `codex` template therefore **must NOT pass `--ignore-user-config`** on Windows; instead, it passes `-c windows.sandbox="elevated"` (or inherits user config), `-c mcp_servers.<bridge>.enabled=false` when applicable, and `AK_CALL_DEPTH=1` in child env.
4. **Process Cleanup & No-Retry Guard:** Windows `proc.terminate()` and post-spawn Job Objects left orphan grandchildren, whereas `taskkill /PID <pid> /T /F` killed the entire process tree cleanly. Failed/timed-out calls stayed terminal (`attempt_count = 1`, zero automatic retries), and `AK_CALL_DEPTH=1` blocked recursive dispatch pre-launch.

### 1.2 Formal Architecture Decision: **GO**
- **Decision:** Replace the legacy 30-tool bidirectional mailbox / polling scheduler / knowledge-proposal / multi-package stack (~5,676 LOC) with the **v0.1 Lightweight Peer-Bridge Core** (`3` MCP tools + `1` SQLite `calls` ledger table + single-line `ak-local` operator CLI) scoped strictly to local `agy` and `codex` peers.
- **Explicit Trade-off Accepted:** Dropping the bidirectional mailbox means forwarded calls launch fresh cold-start headless CLI processes rather than injecting messages into an open interactive GUI chat; callers must include concise context (paths, diff, or instructions) in `prompt`. In return, codebase complexity drops by >80% and eliminates manual JSON/SHA-256 notarization and spurious `team.version` contention.
