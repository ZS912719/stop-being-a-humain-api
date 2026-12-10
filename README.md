# Stop Being a Human API (`ak-local`)

Stop acting as a manual copy-paste bridge between multiple local AI coding agents. `ak-local` is a local stdio MCP plugin that gives independent coding-agent harnesses on your machine a shared SQLite/Git project memory, role onboarding, duplicate-work preflight checks, human-approved work leases, durable agent inboxes, completion broadcasts, an auto-generated `TEAM_KNOWLEDGE.md` summary, and an optional bounded local author/reviewer scheduler—all without requiring a cloud service or third-party runtime dependencies.

## What the MCP Plugin Does

When you connect two or more local AI coding harnesses (for example, Claude Code as developer, Codex CLI as reviewer, and OpenCode or DeepSeek Harness as verifier) to the same `ak-local` state database, the server exposes **30 stdio MCP tools** (`2025-06-18` protocol) backed by local SQLite and a dedicated Git knowledge repository:

- **Shared Project Knowledge & Context (`search`, `impact`, `evidence`, `propose`, `review_packet`)**: Agents retrieve versioned, evidence-linked project decisions and observations instead of relying on stale chat context.
- **Role Onboarding & Scope Boundaries (`team_status`, `request_membership`, `team_inbox`)**: Each connected agent registers a logical `--agent-id` (such as `claude-dev` or `codex-rev`) with explicit functional capabilities (`develop`, `review`, `test`) and allowed relative source paths—confirmed out-of-band by the human operator.
- **Duplicate-Work & Conflict Preflight (`preflight_work`, `begin_work`, `renew_work`, `finish_work`)**: Before modifying files, an agent runs `preflight_work` to inspect existing registered work, path/feature overlaps, inbox messages, and accepted knowledge. Work starts only after explicit human approval and an atomic compare-and-swap lease.
- **Agent-to-Agent Instructions & Completion Broadcasts (`send_team_instruction`, `acknowledge_team_message`, `TEAM_KNOWLEDGE.md`)**: Agents send inert, human-gated task requests to peers and automatically broadcast completion summaries and commit artifacts to every other confirmed participant, updating `team-records/<space-digest>/TEAM_KNOWLEDGE.md`.
- **Role Mailboxes, Local Scheduler & Execution Reconciliation (`list_mailbox_runs`, `list_mailbox`, `send_message`, `list_execution_receipts`, `get_execution_receipt`)**: Supports optional bounded serial author/reviewer runs across foreground provider CLIs, immutable execution receipts, and CLI + Python/Tk GUI human reconciliation (`ak-local configure`, `ak-local reconcile`).

## Problems It Solves

| Multi-Agent Pain Point | How `ak-local` Solves It |
| --- | --- |
| **Manual copy-paste ("human API")** | Agents read/write shared tasks, inbox messages, completion broadcasts, and `TEAM_KNOWLEDGE.md` directly via MCP. |
| **Duplicate or conflicting edits** | `preflight_work` checks registered `feature_key` and relative `scope` overlaps; `begin_work` enforces atomic CAS leases and workstation locks. |
| **Unapproved or runaway agent writes** | Agents cannot self-confirm membership, approve their own work, or publish accepted knowledge; MCP omits `confirm_membership`, `decide_work`, `review`, `grant`, `publish`, `execute`, and `reconcile`. |
| **Fragile context across tool restarts** | All state lives in local SQLite (`records` + FTS5) and immutable Git knowledge commits, surviving session restarts and offline work. |
| **Lock-in to a single AI vendor** | Standard newline-delimited stdio MCP (`2025-06-18`) lets Claude Code, Codex CLI, Antigravity, DeepSeek Harness, OpenCode, and other MCP hosts collaborate on the same project state. |

## Architecture

```mermaid
flowchart LR
    subgraph Harnesses["Local Agent Harnesses (distinct --agent-id per client)"]
        CC["Claude Code"]
        CX["Codex CLI"]
        AG["Antigravity"]
        DS["DeepSeek Harness"]
        OC["OpenCode / Cursor / Windsurf"]
    end

    MCP["ak-local mcp (stdio JSON-RPC 2025-06-18, 30 tools)"]
    CLI["Operator CLI & Tk GUI (ak-local call / team-review / configure / reconcile)"]
    SCHED["Optional Serial Scheduler (ak-local schedule / execute)"]

    subgraph State["Host-Local State & Knowledge"]
        DB[("SQLite + FTS5 (.local/state.sqlite)")]
        MD["TEAM_KNOWLEDGE.md (auto-generated summary)"]
        GIT["Local Knowledge Git Repo"]
    end

    CC & CX & AG & DS & OC -->|stdio MCP| MCP
    MCP --> DB
    CLI --> DB
    SCHED --> DB
    DB --> MD
    DB --> GIT
```

## Technology Choices & Rationale

- **Python 3.12+ standard library + SQLite/FTS5**: Zero third-party runtime dependencies; runs completely offline using built-in `sqlite3`, `json`, `hashlib`, and `tkinter` (optional PostgreSQL extra available via `.[postgres]`).
- **Stdio MCP (`2025-06-18`)**: Universal local transport supported by every modern coding-agent harness without opening network ports or managing background daemons.
- **Separate Python subpackages (`shared-contracts` + `local-execution`)**: Clean separation between pure v1 contracts/stdio framing (`agent_knowledge_contracts`) and local state/adapters (`agent_knowledge_local`), installable either together from the root or as individual subpackages.
- **Optional Node.js 22+ launcher (`bin/ak-local.cjs`)**: Provides an `npm` / `node` entry point that locates Python 3.12+ and boots the package cleanly across platforms.
- **OS workstation locks + compare-and-swap + Git snapshots**: Prevents concurrent preflight/lease races on the same machine while keeping accepted knowledge immutable and auditable.

---

## Installation

### Prerequisites

- **Python 3.12+** (with `pip`)
- **Git** (required for local knowledge repository and workspace snapshot checks)
- **Node.js 22+** *(optional, only needed if using `bin/ak-local.cjs` / `npm` launcher)*

### Option 1: CLI Installation

#### Install directly from GitHub into your Python environment

```bash
python -m pip install "git+https://github.com/ZS912719/stop-being-a-humain-api.git"
```

#### Or clone locally and install

```bash
git clone https://github.com/ZS912719/stop-being-a-humain-api.git
cd stop-being-a-humain-api
python -m pip install .
```

To install the two isolated subpackages directly without build isolation:

```bash
python -m pip install --no-build-isolation --no-deps ./packages/shared-contracts ./packages/local-execution
```

#### Verify the CLI and MCP tool schemas

```bash
ak-local --help
ak-local --state .local/state.sqlite methods
```

#### Optional Node.js launcher check (from a local clone)

```bash
node bin/ak-local.cjs --check-runtime
node bin/ak-local.cjs --help
```

> [!NOTE]
> On Windows, configure MCP hosts to launch your real Python executable (`python -m agent_knowledge_local ...`) or `node bin/ak-local.cjs ...` directly rather than a `.cmd` shim, so stdio pipes and process termination work reliably without shell wrapping.

---

### Option 2: Prompt-Based Installation (Any Harness)

Paste the prompt below into any MCP-capable coding agent harness (Claude Code, Codex CLI, Antigravity, DeepSeek Harness, OpenCode, Cursor, Windsurf, etc.) opened in your target workspace. It guides the agent to install `ak-local` and wire up the MCP connection without modifying application code or bypassing human approvals.

```text
Install and configure the local multi-agent collaboration MCP plugin `ak-local` from:
https://github.com/ZS912719/stop-being-a-humain-api.git

Boundaries:
- Configure only the `ak-local` MCP connection and run read-only verification.
- Do not modify existing project source code, unrelated MCP servers, model defaults, or credentials.
- Do not self-confirm membership, approve work, or execute code-writing tasks during setup.

Steps:
1. Verify Python 3.12+ and Git are installed. Resolve the exact Python executable path you will use for MCP.
2. Install the plugin into the active or project-local virtual environment:
   python -m pip install "git+https://github.com/ZS912719/stop-being-a-humain-api.git"
   Verify `ak-local --help` succeeds.
3. Ask me for:
   - The shared SQLite state path (default: `.local/state.sqlite` in the project root, kept git-ignored)
   - A unique `--agent-id` for this harness (for example: `claude-dev`, `codex-rev`, `agy-arch`, `dsh-verify`, `opencode-dev`)
4. Merge an `ak-local` stdio MCP server entry into this harness's local/project MCP configuration (preserving all unrelated servers and settings), using literal argv without shell wrappers or `.cmd` shims:
   Command: <REAL_PYTHON_EXECUTABLE>
   Args: ["-m", "agent_knowledge_local", "--state", "<SHARED_SQLITE_PATH>", "--agent-id", "<AGENT_ID>", "mcp"]
   Env: {"AK_DATABASE_URL": "<SHARED_SQLITE_PATH>"}
5. Reload/reconnect the MCP server (or give exact restart instructions if the client requires a manual reload).
6. Call `team_status` (with no arguments) to verify the 30-tool `agent-knowledge-local` MCP server is connected and responsive, then stop and report the Python path, config file updated, `--agent-id`, and tool count.
```

---

### Harness-Specific Configuration

Replace `<PYTHON_EXE>` with your real Python 3.12+ executable path (e.g., `.venv/Scripts/python.exe` on Windows or `.venv/bin/python` on macOS/Linux), `<STATE_PATH>` with your shared SQLite path (e.g., `.local/state.sqlite`), and `<AGENT_ID>` with a unique worker ID per harness.

#### 1. Claude Code

Add via the Claude Code CLI (project scope):

```bash
claude mcp add --scope project --transport stdio ak-local \
  --env AK_DATABASE_URL=.local/state.sqlite \
  -- <PYTHON_EXE> -m agent_knowledge_local --state .local/state.sqlite --agent-id claude-dev mcp
```

Or merge into `.mcp.json`:

```json
{
  "mcpServers": {
    "ak-local": {
      "command": "<PYTHON_EXE>",
      "args": [
        "-m",
        "agent_knowledge_local",
        "--state",
        ".local/state.sqlite",
        "--agent-id",
        "claude-dev",
        "mcp"
      ],
      "env": {
        "AK_DATABASE_URL": ".local/state.sqlite"
      }
    }
  }
}
```

#### 2. Codex CLI

Add via the Codex CLI:

```bash
codex mcp add ak-local \
  --env AK_DATABASE_URL=.local/state.sqlite \
  -- <PYTHON_EXE> -m agent_knowledge_local --state .local/state.sqlite --agent-id codex-rev mcp
```

Or add to `~/.codex/config.toml`:

```toml
[mcp_servers.ak-local]
command = "<PYTHON_EXE>"
args = [
  "-m",
  "agent_knowledge_local",
  "--state",
  ".local/state.sqlite",
  "--agent-id",
  "codex-rev",
  "mcp",
]

[mcp_servers.ak-local.env]
AK_DATABASE_URL = ".local/state.sqlite"
```

#### 3. Antigravity

Merge into your Antigravity MCP configuration (`mcp_config.json`):

```json
{
  "mcpServers": {
    "ak-local": {
      "command": "<PYTHON_EXE>",
      "args": [
        "-m",
        "agent_knowledge_local",
        "--state",
        ".local/state.sqlite",
        "--agent-id",
        "agy-arch",
        "mcp"
      ],
      "env": {
        "AK_DATABASE_URL": ".local/state.sqlite"
      }
    }
  }
}
```

#### 4. DeepSeek Harness

Add to your DeepSeek Harness `cordis.patch.yml`:

```yaml
- id: mcp-ak-local
  name: "@deepseek-ai/dsh-mcp-client"
  config:
    serverName: ak-local
    transport: stdio
    command: "<PYTHON_EXE>"
    args:
      - "-m"
      - "agent_knowledge_local"
      - "--state"
      - ".local/state.sqlite"
      - "--agent-id"
      - "dsh-verify"
      - "mcp"
    env:
      AK_DATABASE_URL: ".local/state.sqlite"
```

#### 5. OpenCode (V2 & V1)

Generate a ready-to-merge config fragment without modifying existing settings or creating the database:

```bash
ak-local --state .local/state.sqlite --agent-id opencode-dev opencode-config --server-name ak-local --config-version 2
```

For OpenCode V2 (`opencode.json` / `opencode.jsonc`):

```json
{
  "mcp": {
    "servers": {
      "ak-local": {
        "type": "local",
        "command": [
          "<PYTHON_EXE>",
          "-m",
          "agent_knowledge_local",
          "--state",
          ".local/state.sqlite",
          "--agent-id",
          "opencode-dev",
          "mcp"
        ],
        "environment": {
          "AK_DATABASE_URL": ".local/state.sqlite"
        },
        "disabled": false,
        "codemode": false
      }
    }
  }
}
```

Use `--config-version 1` for OpenCode V1 (`mcp.<name>` + `"enabled": true`). Verify inside the project with `opencode mcp list --standalone`. See [OpenCode setup](docs/opencode.md) for details.

#### 6. Generic stdio MCP Clients (Cursor, Windsurf, etc.)

Any stdio MCP host that reads standard `mcpServers` JSON can connect with:

```json
{
  "mcpServers": {
    "ak-local": {
      "command": "<PYTHON_EXE>",
      "args": [
        "-m",
        "agent_knowledge_local",
        "--state",
        ".local/state.sqlite",
        "--agent-id",
        "worker-1",
        "mcp"
      ],
      "env": {
        "AK_DATABASE_URL": ".local/state.sqlite"
      }
    }
  }
}
```

---

## How to Run the Multi-Agent Workflow

### 1. Provision a local knowledge space and enable team collaboration (Operator CLI)

Update placeholders in [examples/create-space.json](examples/create-space.json), then initialize the space and enable managed collaboration:

```bash
ak-local --state .local/state.sqlite call create_space --input examples/create-space.json
```

Create a JSON file `.local/team.json` with `{"space_id":"demo","goal":"Coordinate feature work safely"}` and run:

```bash
ak-local --state .local/state.sqlite call configure_team --input .local/team.json
```

### 2. Connect your harnesses and confirm roles

Each connected harness runs with the **same** `--state` database and a **distinct** `--agent-id`:

1. Agent calls `team_status()` to discover spaces, then `request_membership(space_id, role, boundary, scope, capabilities)`.
2. Human operator inspects the request and confirms it via CLI:
   ```bash
   ak-local --state .local/state.sqlite call confirm_membership --input .local/confirm-member.json
   ```
   *(Binding the exact `input_digest` returned by `request_membership`.)*

### 3. Preflight, approve, execute, and broadcast

1. Before editing code, the agent calls `preflight_work(...)` to surface inbox items, existing work, path/feature overlaps, and accepted knowledge.
2. Operator inspects the exact check and approves or rejects it:
   ```bash
   ak-local --state .local/state.sqlite team-review <CHECK_ID>
   ak-local --state .local/state.sqlite call decide_work --input .local/decide-work.json
   ```
3. Agent calls `begin_work(check_id)`, optionally `renew_work(...)`, and completes with `finish_work(...)`.
4. `finish_work` atomically persists the result, broadcasts notifications to other confirmed agents' inboxes (`team_inbox`), and refreshes `team-records/<space-digest>/TEAM_KNOWLEDGE.md`.

### 4. Optional Tk GUI, Local Scheduler & Execution Reconciliation

- Open the Python/Tk operator window for unattended scheduling toggles and pending human reconciliations:
  ```bash
  ak-local --state .local/state.sqlite configure
  ```
- Inspect or resolve interrupted/uncertain runs from CLI:
  ```bash
  ak-local --state .local/state.sqlite reconcile list
  ak-local --state .local/state.sqlite receipts list
  ```
- Run optional bounded serial author/reviewer mailboxes (see [docs/mailboxes.md](docs/mailboxes.md) and [docs/unattended-settings.md](docs/unattended-settings.md)):
  ```bash
  ak-local schedule preflight --config .local/mailbox-config.json
  ak-local schedule create --config .local/mailbox-config.json --run-dir .local/mailbox-run
  ak-local schedule run --run-dir .local/mailbox-run
  ```

---

## Structure

- `packages/shared-contracts/agent_knowledge_contracts/`: pure Python stdlib v1 schemas, validators, canonical digests, error hierarchy, and stdio MCP framing (`serve_client`).
- `packages/local-execution/agent_knowledge_local/`: `ak-local` CLI/MCP server, team onboarding/preflight/inbox (`team.py`), provider CLI adapters (`adapters.py`, `opencode.py`), local mailboxes and scheduler (`mailbox.py`, `scheduler.py`, `automation.py`, `coordinator.py`), scoped executor & receipts (`executor.py`, `receipts.py`, `reconcile.py`), Tk operator GUI (`settings.py`), SQLite/Git knowledge store (`store.py`, `service.py`, `knowledge.py`, `backup.py`, `locking.py`), and legacy helpers (`remote.py`, `host.py`, `legacy.py`).
- `bin/`: optional Node.js 22+ launcher (`ak-local.cjs`, `runtime.cjs`).
- `examples/`: starter JSON configs for spaces, tasks, execution requests, and multi-client mailboxes.
- `tests/`: offline regression, packaging, and contract boundary suite (`pytest`).
- `.github/workflows/ci.yml`: cross-platform CI matrix (`ubuntu-latest`, `windows-latest`) covering source tests, isolated installs, and `npm pack` startup.
- `docs/`: detailed guides for [local execution](docs/local-execution.md), [team onboarding](docs/team-onboarding.md), [mailboxes](docs/mailboxes.md), [unattended settings](docs/unattended-settings.md), [OpenCode](docs/opencode.md), [revision loop](docs/revision-loop.md), [workflow](docs/workflow.md), [design](docs/design.md), and [two-device discovery](docs/two-device-test.md).

---

## Testing & CI

### Prerequisites & Running Offline

The regression suite runs completely offline using temporary directories, SQLite databases, local Git repositories, and Python stub processes—no model API keys, network access, or GitHub tokens are required.

Install explicit test and build prerequisites (`pytest>=8,<10`, `setuptools>=68` for `--no-build-isolation` packaging checks):

```bash
python -m pip install pytest setuptools
python -m pytest -v tests
```

`pyproject.toml` configures `pythonpath = ["packages/shared-contracts", "packages/local-execution"]`, so a clean clone runs directly against the repository packages without requiring an editable install first.

> **Windows `TEMP`/`TMP` note:** On Windows, deep `TEMP`/`TMP` paths can cause `pip` offline packaging checks (`test_isolated_offline_pip_installs`) to fail with `WinError 206` in `pip`'s temporary wheel build cache. Set process-local `TEMP` and `TMP` to a short directory (or enable OS long paths) before running those checks if encountered.

### Packaging & Environment Boundaries

The test suite and [CI workflow](.github/workflows/ci.yml) (which runs on `ubuntu-latest` and `windows-latest` across Python `3.12`/`3.13` and Node.js `22`) distinguish four distinct verification targets:

- **Source checkout (`pytest tests`)**: exercises MCP stdio framing/envelope validation, 30-tool discovery and privilege separation, team onboarding/preflight/case-alias overlap/lease/broadcast contracts, knowledge lifecycle, backup/restore and strictly read-only legacy inspection, `LocalExecutor` write-boundary & Git metadata/worktree auditing, bounded stub scheduler rounds, and static AST import boundaries.
- **Isolated root-package install (`pip install --no-build-isolation --no-deps .`)**: verifies combined distribution metadata and installed `ak-local` entrypoint startup outside the checkout.
- **Isolated split-package install (`pip install --no-build-isolation --no-deps ./packages/shared-contracts ./packages/local-execution`)**: verifies independent two-package installation and 30-tool MCP handshake outside the checkout.
- **Node launcher & `npm pack` archive**: packs the tarball offline, extracts it to an isolated directory, and verifies `node bin/ak-local.cjs` completes `initialize` + `tools/list` (30 tools, empty stderr).

### Validation Scope

- **What the tests prove**: Local deterministic contracts at the tested commit—offline packaging and startup across source/wheel/npm-archive boundaries, JSON-RPC 2.0 stdio framing and `-32700`/`-32600` error handling, operator-vs-MCP privilege separation, team preflight/lease/idempotency/broadcast invariants (including Windows case-alias overlap while preserving strict `covers` boundaries), post-run workspace and Git metadata/worktree audit enforcement, reconcile-before-replay recovery, and bounded stub scheduler handoff.
- **What the tests do NOT prove**: Real LLM behavior, provider authentication/billing (`codex`, `claude`, `deepseek`, `antigravity`, `opencode`), OS-level adversarial process isolation under the same user account, complete JSON-RPC/MCP fuzzing, interactive Tk GUI usability, PostgreSQL backends, or live two-device network execution.
