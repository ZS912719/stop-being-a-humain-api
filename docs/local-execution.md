# Local execution plugin (`ak-local` and `shared-contracts`)

The `local-execution` subpackage (`packages/local-execution`, distribution `agent-knowledge-local`) and `shared-contracts` (`packages/shared-contracts`, distribution `agent-knowledge-contracts`) isolate all local agent execution, code-writing workspace boundaries, SQLite mailboxes, foreground provider adapters, legacy local knowledge mode, and human reconciliation from `github-collaboration`.

Architecture and trust boundaries for this standalone extraction are documented in [design and trust boundaries](design.md) (derived from the upstream two-plugin split).

---

## 1. Installation and independent startup

Install `shared-contracts` and `local-execution` independently without installing or enabling GitHub collaboration tools:

```powershell
python -m pip install --no-build-isolation --no-deps ./packages/shared-contracts ./packages/local-execution
ak-local --help
```

Or run directly from an installed console script (`ak-local`) or a repository checkout (`python -m agent_knowledge_local`):

```powershell
ak-local --state .local/state.sqlite mcp
ak-local --state .local/state.sqlite methods
```

Startup invariants:
- `ak-local --help`, `ak-local legacy inspect`, and `ak-local opencode-config` do **not** create or initialize `.local/state.sqlite`.
- `ak-local` can run completely offline with `GH_TOKEN` / `GITHUB_TOKEN` unset; GitHub availability is never required for local execution.
- `ak-local mcp` exposes 30 tools (`LocalExecutionMcpClient`): the 28 local knowledge/team/mailbox tools plus read-only `list_execution_receipts` and `get_execution_receipt`. It never exposes `execute`, `reconcile`, `grant`, `publish`, or GitHub tools.

---

## 2. Explicit authorization & scoped code-writing execution

Reading a GitHub Issue or seeing an assignee never authorizes local code writes. Local execution requires an explicit `execution-request` (`1.0`) payload (`examples/local-execution-request.json`):

```powershell
ak-local --state .local/state.sqlite execute `
  --request examples/local-execution-request.json `
  --client examples/local-client-stub.json `
  --workspace . `
  --prompt "Implement the approved change inside allowed_paths." `
  --handoff-dir .local/handoff
```

Supported provider adapters (`codex`, `claude`, `deepseek`, `antigravity`, `opencode`) map `read_only` vs. `scoped_write` without allowing permission-bypass flags (`--dangerously-*`, `bypassPermissions`, `--trust`, `--resume`, etc.):

| Client kind | `read_only` invocation mode | `scoped_write` invocation mode |
| --- | --- | --- |
| `codex` | `--sandbox read-only` | `--sandbox workspace-write` |
| `claude` | `--permission-mode dontAsk` | `--permission-mode acceptEdits` |
| `deepseek` | `--approval-policy never` | `--approval-policy on-request` |
| `antigravity` | `--output-format json -p <prompt>` | `--output-format json -p <prompt>` |
| `opencode` | `run --standalone --format json` (strict flag allowlist) | `run --standalone --format json` (strict flag allowlist) |

Enforcement rules:
- **Pre-launch checks**: Verifies `execution-request` (`1.0`), `approval_mode`, `client_kind`, workspace existence, Git `base_commit` match (when `.git` exists), and checks that no unresolved `uncertain_execution` receipt exists for the same `request_id` or `(repository, issue_number)`.
- **Post-run write-boundary & Git metadata audit**: Snapshots relative workspace paths and SHA-256 hashes before and after execution, and also audits security-relevant Git metadata (`config`, `config.worktree`, `HEAD`, `packed-refs`, `commondir`, `refs/**`, `hooks/**`, `info/**`, plus worktree `.git` pointer/gitdir/commondir and staged index entries via `git ls-files --stage -z` while ignoring benign `git status` stat-cache refreshes). Any workspace modification in `read_only` mode, outside `allowed_paths` in `scoped_write` mode, or any Git metadata mutation in either mode marks the receipt `failed` with `requires_human_reconciliation: true` and `replay_permitted: false` (preserving workspace and Git state as evidence without silent auto-revert).
- **Receipts & offline handoff**: Every run persists an immutable `execution-receipt` (`1.0`) in SQLite and optionally writes redacted JSON files to `--handoff-dir`, or exports them later via:

```powershell
ak-local --state .local/state.sqlite receipts list
ak-local --state .local/state.sqlite receipts show <receipt_id>
ak-local --state .local/state.sqlite receipts export --out .local/handoff
```

---

## 3. Uncertain outcomes & human reconciliation (CLI + Tk GUI)

Timeouts, post-launch errors, stops after workspace edits, or host interruptions (`KeyboardInterrupt` / abrupt host process death) after an `execution_attempt` was prepared or launched emit `status: "uncertain_execution"` with `requires_human_reconciliation: true` and `replay_permitted: false`. Before launching a new execution, inspecting pending reconciliations (`ReconcileService`), or exporting handoff receipts (`receipts export`), `ReceiptStore` distinguishes actively running executions from orphaned ones:

- **Live execution preservation & atomic reservation**: `LocalExecutor.execute()` reserves each new `execution_attempt` atomically under one serialized per-store lock (`ReceiptStore.reserve_attempt()`, backed by per-store in-process `threading.Lock` plus OS `workstation_lock`) that materializes orphans, checks unresolved `uncertain_execution` receipts, checks active attempts, checks existing receipts for `request_id`, records the request, registers `receipt_id` in `_ACTIVE_ATTEMPTS`, and writes `execution_attempt` with `owner_pid` + `owner_process_identity` before launching any runner. Simultaneous calls for the same `request_id` or `(repository, issue_number)` therefore serialize cleanly so only one launches and the competing call raises `Conflict`. As long as the reserved attempt stays active in `_ACTIVE_ATTEMPTS` or owned by a live external process with matching creation identity, `materialize_unfinished_attempts()` skips it so concurrent `reconcile list`, `receipts export`, or unrelated task startup never turns a live child into `uncertain_execution` or conflicts with its completion receipt.
- **Orphaned / interrupted materialization**: Once an unfinalized `prepared`, `launched`, or `interrupted` `execution_attempt` is no longer live (e.g., `KeyboardInterrupt` unwound `execute()`, `owner_pid` terminated, or no active owner remains), `materialize_unfinished_attempts()` converts it into an immutable `uncertain_execution` receipt blocking any automatic replay until an operator records an explicit human decision (`confirmed_failed`, `confirmed_abandoned`, or `superseded_by_human`):

```powershell
ak-local --state .local/state.sqlite reconcile list
ak-local --state .local/state.sqlite reconcile show <receipt_id>
ak-local --state .local/state.sqlite reconcile resolve <receipt_id> --decision confirmed_failed --note "Inspected workspace"
```

Or open the Python/Tk operator window (`settings.py`), which provides both the **Unattended Scheduling** tab and the **Human Reconciliation** tab:

```powershell
ak-local --state .local/state.sqlite configure
```

Human reconciliation records an immutable `reconciliation_record`; it never mutates `execution-receipt.status` to `completed` and never authorizes automatic replay.

---

## 4. Legacy `.local/` inspection, manual migration & deprecation policy

Existing `.local/` SQLite databases, mailbox runs, and unfinished-work evidence stay read-only compatible across the transition:

```powershell
ak-local legacy inspect --source .local/state.sqlite
ak-local legacy migrate --source .local/state.sqlite --destination .local/migrated/local.sqlite
```

- `legacy inspect` opens SQLite strictly with `?mode=ro` and never writes bytes or creates WAL/SHM sidecars.
- `legacy migrate` requires a non-existent destination, copies records/events verbatim without altering or restarting unfinished runs, and writes `<destination>.migration-manifest.json`.
- **CLI entry points**: This standalone distribution ships `ak-local` (with `ak-local schedule` and `ak-local coordinate` subcommands) and does not bundle legacy upstream `ak`, `ak-coordinate`, or `ak-schedule` wrapper scripts.

---

## 5. Validation summary

### What this proves
- Static AST checks verify zero forbidden imports in `packages/shared-contracts/` and zero legacy `agent_knowledge` or GitHub imports in `packages/local-execution/`.
- Isolated prefix offline installation (`pip install --no-build-isolation --no-deps --prefix ...`, requiring `setuptools>=68`) confirms both root and split packages (`agent-knowledge-contracts` + `agent-knowledge-local`) install offline and expose `ak-local --help` and `python -m agent_knowledge_local ... mcp` (30 tools, empty stderr) without any legacy `agent_knowledge` package or `GH_TOKEN`. On Windows, deep `TEMP`/`TMP` paths can fail with `WinError 206` in `pip`'s temporary wheel build cache unless `TEMP`/`TMP` is pointed to a shorter directory (or Windows long paths are enabled).
- Local stub-agent and real `subprocess.Popen` child tests prove authorized `scoped_write`, out-of-bounds and `read_only` write detection, post-run Git metadata and linked-worktree auditing (`.git/config`, hooks, refs, staged index entries, and benign `git status`), `base_commit` drift blocking, `approval_mode` enforcement, `ProcessNotStarted` handling, timeout `uncertain_execution` parking, pre-modification stop cancellation (`canceled`), two-thread barrier reservation serialization (1 runner launch and 1 `Conflict`), live-attempt preservation across concurrent `ReconcileService.list_pending()` and `ReceiptStore.export_handoff()`, killed-child owner-death orphan materialization for a manually reserved attempt plus `ReconcileService.resolve()` and replay blocking, a bounded stub scheduler round (`Scheduler.step`), OpenCode config generation without database creation, and strictly read-only `inspect_legacy_state()` / `migrate_legacy_state()`.

### What this does NOT prove
- The shipped offline suite does not prove real model provider behavior, authentication, or billing (`codex`/`claude`/`deepseek`/`antigravity`/`opencode`), adversarial OS-level sandboxing within the same user account, interactive Tk GUI execution or usability (`ak-local configure`), end-to-end CLI `reconcile` subcommand invocations, `KeyboardInterrupt` unwinding recovery, post-modification stop cancellation, concurrent unrelated-task startup during a live attempt, PostgreSQL backends, or cross-device / two-device live execution.
