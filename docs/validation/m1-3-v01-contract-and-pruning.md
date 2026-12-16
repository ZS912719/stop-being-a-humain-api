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

---

## 2. Frozen v0.1 Lightweight Peer-Bridge Contract (AC-2)

### 2.1 MCP Transport & Tool Surface (3 Tools)
- **Transport:** Newline-delimited JSON-RPC 2.0 over stdio, protocol version `2025-06-18`, preserving strict `-32700` JSON parse error and `-32600` envelope validation.
- **Tool 1 — `list_peers()`**
  - Inputs: `{}` (none).
  - Output: `{ "peers": [{ "peer_id", "kind", "role", "description", "allow_direct_read_only", "default_timeout_seconds" }] }`.
- **Tool 2 — `ask_peer(peer_id, mode, prompt, cwd=None, timeout_seconds=None, wait_seconds=10)`**
  - `mode`: strictly `"read_only"` or `"write"`.
  - **Recursion guard:** If `int(os.environ.get("AK_CALL_DEPTH", "0")) >= 1`, fail closed immediately with `recursion_blocked` before inserting a run or spawning any child process.
  - **`mode == "write"` (or peer with `allow_direct_read_only == false`):** Persist row in `calls` with `status = "awaiting_approval"`, `attempt_count = 0`; return `{ "call_id", "status": "awaiting_approval", "approve_command": "ak-local approve <call_id>" }` without launching any child process.
  - **`mode == "read_only"` (when `allow_direct_read_only == true`):** Persist row with `status = "running"`, `attempt_count = 1`, spawn child in a background worker thread (`AK_CALL_DEPTH=1`, `shell=False`, `CREATE_NEW_PROCESS_GROUP` on Windows), wait up to `min(wait_seconds, 30)` seconds, and return the completed call record if finished in time or `{ "call_id", "status": "running" }` for polling via `get_call`.
- **Tool 3 — `get_call(call_id)`**
  - Output: full call record (`call_id`, `peer_id`, `mode`, `prompt`, `cwd`, `status`, `attempt_count`, `exit_code`, `output`, `error`, `denied_actions`, `created_at`, `approved_at`, `started_at`, `finished_at`, `elapsed_seconds`).

### 2.2 SQLite `calls` Ledger Schema (`schema_version = 1`)
- Single local SQLite database with `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;`.
- `meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)` storing `schema_version = "1"`.
- `calls` table:
  ```sql
  CREATE TABLE IF NOT EXISTS calls (
      call_id TEXT PRIMARY KEY,
      peer_id TEXT NOT NULL,
      kind TEXT NOT NULL CHECK (kind IN ('agy', 'codex')),
      mode TEXT NOT NULL CHECK (mode IN ('read_only', 'write')),
      prompt TEXT NOT NULL,
      cwd TEXT NOT NULL,
      timeout_seconds INTEGER NOT NULL,
      status TEXT NOT NULL CHECK (status IN (
          'awaiting_approval', 'running', 'completed', 'failed', 'timeout', 'uncertain', 'rejected'
      )),
      attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0 AND attempt_count <= 1),
      exit_code INTEGER,
      output TEXT,
      error TEXT,
      denied_actions_json TEXT,
      created_at REAL NOT NULL,
      approved_at REAL,
      started_at REAL,
      finished_at REAL
  );
  ```
- **State Machine & No-Retry Rule:**
  - `awaiting_approval -> running` (CAS `WHERE call_id=? AND status='awaiting_approval' AND attempt_count=0`, sets `attempt_count=1`) or `awaiting_approval -> rejected`.
  - `running -> completed | failed | timeout | uncertain` (terminal; strictly zero automatic retries).

### 2.3 Single-Line Operator CLI (`ak-local`)
- `ak-local --state <db> --peers <peers.json> mcp` — Start stdio MCP server.
- `ak-local --state <db> --peers <peers.json> peers` — Print configured peers and policy summary.
- `ak-local --state <db> calls [--status <status>] [--limit <n>]` — List recent ledger entries.
- `ak-local --state <db> --peers <peers.json> approve <call_id>` — Atomically transition `awaiting_approval -> running`, execute synchronously with timeout and tree kill, persist terminal state, and print summary.
- `ak-local --state <db> reject <call_id> [--reason <text>]` — Transition `awaiting_approval -> rejected`.

### 2.4 Peer Config (`examples/peers.json`) & Built-In CLI Templates
- **Supported `kind` values:** `"agy"` and `"codex"` only.
- **`codex` template:**
  - `read_only`: `codex exec --ephemeral --sandbox read-only -c approval_policy="never" --json -o <OUT_FILE> -` (stdin prompt).
  - `write`: `codex exec --ephemeral --sandbox workspace-write -c approval_policy="never" --json -o <OUT_FILE> -` (stdin prompt).
  - Note: Do **not** pass `--ignore-user-config` on Windows because it strips `[windows] sandbox = "elevated"`; rely on `AK_CALL_DEPTH=1` and optional per-peer `disable_mcp_servers` (`-c mcp_servers.<name>.enabled=false`).
- **`agy` template:**
  - `read_only`: `agy --sandbox --output-format json --print-timeout <SEC>s -p <PROMPT>` (omit `--disable-slash-commands` if `--mode plan` is configured; never pass `--dangerously-skip-permissions` in `read_only`; parse `denied_actions` from JSON).
  - `write`: human-approved `ak-local approve` run using configured write args (e.g., `--mode accept-edits` or operator-configured `--settings`).
- **Forbidden Flag Deny-List & Cleanup:** Reject session-attach/bypass switches (`--resume`, `--continue`, `-c`, `-r`, `--conversation`, `--fork-session`, `--remote`, `--remote-agent`, `--remote-control`, `--cloud`, `--bg`, `--background`, `--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`, `--dangerously-bypass-hook-trust`, `--approve-for-me`, `--trust`, `resume`, `fork`, `review`). On Windows timeout/cancel, terminate with `taskkill /PID <pid> /T /F`.

