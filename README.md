# Stop Being a Human API (`ak-local`)

Stop acting as a manual copy-paste bridge between local AI coding agents. `ak-local` v0.1 is a lightweight local stdio MCP Peer-Bridge and SQLite Call Ledger for Antigravity (`agy`) and Codex CLI (`codex`): agents discover peers with `list_peers`, dispatch single-hop `read_only` queries or human-gated `write` tasks with `ask_peer`, and poll completion via `get_call`, while the human operator inspects and approves or rejects writes through a single-line CLI (`ak-local calls`, `ak-local approve`, `ak-local reject`).

## Installation

### Prerequisites

- **Python 3.12+** (with `pip`)
- **Git** (used for post-run `read_only` workspace integrity checks inside Git repositories)
- Local `agy` and/or `codex` CLIs installed and authenticated on your machine for live peer execution

### Install from Local Checkout or GitHub

```bash
git clone https://github.com/ZS912719/stop-being-a-humain-api.git
cd stop-being-a-humain-api
python -m pip install .
```

Or install directly from GitHub:

```bash
python -m pip install "git+https://github.com/ZS912719/stop-being-a-humain-api.git"
```

For an isolated offline install without build isolation (`setuptools>=68` required):

```bash
python -m pip install --no-build-isolation --no-deps .
```

Verify the CLI and starter peer configuration:

```bash
ak-local --help
ak-local --peers examples/peers.json peers
```

> [!NOTE]
> On Windows, configure MCP hosts to invoke your real Python executable (`python -m agent_knowledge_local ...`) directly for reliable stdio. The bridge requires permission to place the peer in a Windows Job Object and refuses to launch the peer if it cannot do so.

## How to Run

### 1. Configure Peers (`peers.json`)

Copy [examples/peers.json](examples/peers.json) to a local path (for example `.local/peers.json`) and adjust roles, timeouts, or executable paths if needed. Only `"agy"` and `"codex"` peer kinds are supported; session-attach and permission-bypass flags (`--resume`, `--continue`, `--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`, etc.) are rejected at load time.

### 2. Connect Your MCP Hosts

Point both hosts to the same SQLite ledger path (`--state .local/state.sqlite`) and peer config (`--peers .local/peers.json`):

#### Antigravity (`mcp_config.json`)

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
        "--peers",
        ".local/peers.json",
        "mcp"
      ]
    }
  }
}
```

#### Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.ak-local]
command = "<PYTHON_EXE>"
args = [
  "-m",
  "agent_knowledge_local",
  "--state",
  ".local/state.sqlite",
  "--peers",
  ".local/peers.json",
  "mcp",
]
```

> [!IMPORTANT]
> If your Codex MCP server name is `ak-local`, keep `"disable_mcp_servers": ["ak-local"]` on the `codex` entry in `peers.json`. Do not add `--ignore-user-config` on Windows because it strips `[windows] sandbox = "elevated"` from user config; child recursion is blocked by `AK_CALL_DEPTH=1` and per-server disable overrides.

### 3. Semi-Automated Collaboration Flow

1. **Discover peers:** Calling `list_peers()` returns peer metadata (`peer_id`, `kind`, `role`, `description`, `allow_direct_read_only`, `default_timeout_seconds`).
2. **Ask a peer (`read_only`):** Calling `ask_peer(peer_id, "read_only", prompt, cwd=..., wait_seconds=10)` creates a `running` row (`attempt_count=1`), executes a single-hop subprocess with `AK_CALL_DEPTH=1`, waits up to `min(wait_seconds, 30)` seconds, and returns either the completed record or `{"call_id": ..., "status": "running"}` for polling via `get_call(call_id)`.
3. **Queue and approve a `write` task:** Calling `ask_peer(peer_id, "write", prompt, cwd=...)` (or calling a peer with `allow_direct_read_only: false`) persists `status = "awaiting_approval"` (`attempt_count = 0`) without launching any child process.
4. **Operator review via single-line CLI:**
   ```bash
   ak-local --state .local/state.sqlite calls --status awaiting_approval
   ak-local --state .local/state.sqlite --peers .local/peers.json approve <call_id>
   ak-local --state .local/state.sqlite reject <call_id> --reason "Out of scope"
   ```
   Failed, timed-out, or uncertain calls stay terminal (`attempt_count = 1`) with strictly zero automatic retries.

## Architecture

```mermaid
flowchart LR
    HostA["Host CLI / IDE (agy or codex)"] -->|stdio JSON-RPC 2025-06-18| MCP["ak-local mcp (list_peers, ask_peer, get_call)"]
    Op["Human Operator CLI (ak-local calls / approve / reject)"] --> Ledger
    MCP -->|AK_CALL_DEPTH=0 check| Ledger[("SQLite WAL calls Ledger (schema_version=1, attempt_count<=1)")]
    MCP -->|read_only direct dispatch| Runner["Subprocess Runner (shell=False, AK_CALL_DEPTH=1)"]
    Op -->|CAS awaiting_approval -> running| Runner
    Runner -->|Windows Job Object or POSIX process group| Child["Single-Hop Child CLI (agy / codex)"]
    Child -->|read_only Git audit & output redaction| Ledger
```

- Package layout: single root package [agent_knowledge_local](agent_knowledge_local/__init__.py) configured in [pyproject.toml](pyproject.toml) with zero third-party runtime dependencies.
- Modules: `errors.py`, `peers.py`, `ledger.py`, `runner.py`, `bridge.py`, `mcp.py`, `cli.py`, `__init__.py`, `__main__.py`.

## Technology Choices & Rationale

- **Python 3.12+ standard library + SQLite WAL (`PRAGMA busy_timeout=5000`)**: Zero runtime dependencies, fast offline setup, and atomic compare-and-swap transitions (`awaiting_approval -> running`) enforcing at most one execution attempt (`attempt_count <= 1`).
- **Newline-delimited stdio MCP (`2025-06-18`) with 3 tools (`list_peers`, `ask_peer`, `get_call`)**: Enforces strict `-32700`/`-32600` JSON-RPC framing while keeping approval/rejection exclusively on the out-of-band `ak-local` operator CLI. Bounded `wait_seconds` (max `30s`) + `get_call` polling prevents host MCP `tools/call` timeouts observed during live M1 runs (`24.641s`–`74.109s`).
- **Single-hop cold-start CLI forwarding (`agy` & `codex` only) via `subprocess(..., shell=False)`**: Windows launches the peer inside a Job Object. On POSIX, the runner starts a new process group. Both mechanisms allow timeout and shutdown cleanup after the immediate peer exits. Keeping Codex user config without `--ignore-user-config` preserves `[windows] sandbox = "elevated"`. See [M1.1 CLI baseline](docs/validation/m1-1-cli-baseline.md), [M1.2 smoke validation](docs/validation/m1-2-smoke-validation.md), and [M1.3 v0.1 frozen contract](docs/validation/m1-3-v01-contract-and-pruning.md).

## Testing & Validation Boundaries

### Running the Offline Test Suite

All automated tests run completely offline using temporary SQLite databases, temporary Git repositories, and local Python stub executables—no network access, API keys, or GitHub tokens are required:

```bash
python -m pip install pytest setuptools PyYAML
python -m pytest -v tests -p no:cacheprovider
```

> [!NOTE]
> On Windows, deep `TEMP`/`TMP` paths can cause `pip` wheel build checks in `tests/test_packaging_and_cli.py` to fail with `WinError 206`. Set process-local `TEMP` and `TMP` to a short directory before running `pytest` if encountered.

### Validation Boundaries

- **What automated tests and M1 probes prove:**
  - Offline deterministic behavior on the [CI workflow matrix](.github/workflows/ci.yml) (`ubuntu-latest` and `windows-latest` across Python `3.12` and `3.13`): JSON-RPC `2025-06-18` stdio framing, `-32700`/`-32600` validation, 3-tool MCP exposure, `read_only` direct dispatch, `write` `awaiting_approval` gating, `AK_CALL_DEPTH=1` recursion guard, post-run `read_only` Git dirty-tree detection, child/grandchild process-tree termination on timeout, terminal no-retry invariants (`attempt_count <= 1`), secret redaction, and isolated `pip install --no-build-isolation --no-deps .` startup.
  - Prior Windows live smoke validation (M1.2) on `agy` (`1.5.18`) and `codex-cli` (`0.172.0`): single-hop `read_only` `agy` review (`24.641s`), `agy` headless `write_file` auto-denial (`8.328s`), and operator-approved `codex` `workspace-write` fix (`74.109s`).
- **What this does NOT prove:**
  - Live or paid LLM calls in CI (CI uses local Python stubs only).
  - Live `agy` or `codex` CLI behavior on `macOS` or `Linux`.
  - Live `agy` `write` mode (`--mode accept-edits` or custom `--settings` allow-rules), multi-turn unattended loops, or high-concurrency multi-host stress.
  - OS-level adversarial sandboxing against malicious peers running under the same OS user account.

## License

See [LICENSE](LICENSE).
