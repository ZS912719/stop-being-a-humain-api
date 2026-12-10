# Local role mailboxes and scheduler

For new human-supervised development, use [team onboarding and approval](team-onboarding.md).
Legacy run mailboxes remain readable, but MCP mutations now require an approved managed work
lease. Managed projects can opt into [unattended local scheduling](unattended-settings.md) from
the plugin's local settings GUI. Pause/cancel old runs before enabling managed collaboration;
upgrading a running model session without migration may deny its writes.
`ak-local mcp` (`LocalExecutionMcpClient`) exposes 30 tools (28 local knowledge/team/mailbox tools plus `list_execution_receipts` and `get_execution_receipt`); any 19-tool references below describe the earlier adapter release. Logical team agent IDs and functional roles are separate from legacy client-kind routing.

The SQLite scheduler extends `Coordinator`'s candidate verification, feedback, bounded revisions
and baseline rules. New `ak-local coordinate start` runs also use this implementation. Legacy `run.json`
runs remain recoverable by the legacy command; they are not imported or duplicated. Never run
two deployments against the same source task. No HTTP, brokers, UI automation or startup service
is installed. Python 3.12+, Git, and compatible standalone provider CLIs are required.

## State and authority

`mailbox_run` is a schema-1 aggregate in the existing SQLite `records` table. It contains a private
OS-owned task reference, coordinator state, immutable instructions, messages and attempts. The
existing database schema remains version 1: there is no DDL migration or rewrite of existing data;
unknown database or aggregate versions fail closed. This deliberately small serial queue stores
full snapshots; it is intended for bounded local runs, not a large general messaging system.

Each message includes `message_id`, `business_key`, run/correlation/causation IDs, recipient role,
type, task/proposal/feedback IDs, candidate commit and `candidate_digest` (approval digest), round,
status, attempts, availability, owner, lease expiry, increasing fencing token, timestamps, result
reference and structured error. The author output ID is reserved in the coordinator prompt; a
revision message's proposal/candidate/feedback references describe the **previous** candidate to
revise. The next author's output uses a new round-specific ID. Review messages reserve a feedback
ID and bind the exact new candidate. Old instructions are never retargeted to another candidate.

Statuses are `pending`, `claimed`, `running`, `succeeded`, `retry_wait`, `uncertain`, `manual`,
and `cancelled`. Message success means a verified service artifact; it does not mean acceptance,
formal approval or publication. Run outcomes separately include `awaiting_operator_review`,
`blocked`, `round_limit`, `no_progress`, `timeout`, `budget_exhausted`, and `baseline_changed`.
An acceptance recommendation leaves review/publication pending and creates no grant.

`deepseek`, `antigravity`, `codex`, `claude`, and `opencode` are routing labels under the same OS account. They confer no independent
authentication, task ownership or security isolation. Space ACLs, private task ownership, proposal
access, candidate/digest currency and feedback association apply before dispatch and retrieval.
Operator review/grant/publish remain excluded from MCP.

## Configure and deploy

Use the client configuration documented in [revision-loop.md](revision-loop.md). Create a new local
configuration from [the example](../examples/mailbox-config.json), replacing all placeholders;
provision the private space in that state file first. Use a fresh state/session destination.
The configuration includes `state`, `space_id`, `source`, `task`, `author`, and `reviewer`; configure both
standalone CLIs' stdio MCP explicitly against the same new SQLite file. Desktop settings are not
copied or assumed to apply. The scheduler never changes login, models, permissions or MCP settings.
Select the Harness profile with `author.profile`; choose models and documented overlays through
each client's `args`. `command` and `args` are argv arrays; no shell is used. On Windows use the
documented executable/Node entry point, rather than `.cmd` or shell strings.
Adapters must run the foreground headless client until work finishes. Detached/background client
modes and independently surviving helper trees are unsupported; inspect the whole original tree
before using manual exited-tree confirmation. Root process identity cannot certify detached work.

Optional scheduling values: `poll_interval=2`, `lease_seconds=30` (3–3600), `max_attempts=3` (1–10),
`max_rounds=3`, `author_timeout=300`, `reviewer_timeout=300`, `total_timeout=1200`. One round means
one author execution followed by one review; the initial task is round 1. The total deadline
includes downtime. `max_tokens`, when set, counts observed usage and cannot enforce a monetary cap.
Each client's optional `environment` maps **target variable names to existing source variable
names**, e.g. `{"PROVIDER_API_KEY":"LOCAL_PROVIDER_API_KEY"}`. Values are read only for process launch
and are never persisted as configuration values. Environment is otherwise inherited. Missing
variables block execution; no credential dump is recorded. Never put secrets in tasks or argv.

```powershell
python -m agent_knowledge_local.scheduler preflight --config .local/mailbox-config.json
python -m agent_knowledge_local.scheduler create --config .local/mailbox-config.json --run-dir .local/mailbox-run
python -m agent_knowledge_local.scheduler step --run-dir .local/mailbox-run --dry-run
python -m agent_knowledge_local.scheduler step --run-dir .local/mailbox-run
python -m agent_knowledge_local.scheduler run --run-dir .local/mailbox-run
python -m agent_knowledge_local.scheduler status --run-dir .local/mailbox-run
python -m agent_knowledge_local.scheduler stop --run-dir .local/mailbox-run
python -m agent_knowledge_local.scheduler resume --run-dir .local/mailbox-run
python -m agent_knowledge_local.scheduler cancel --run-dir .local/mailbox-run
```

Installation also provides `ak-local schedule` with the same subcommands. `create` never calls a model and refuses an existing
directory. `step` executes at most one instruction, including reconciliation-only recovery.
`--dry-run` reads state without claiming, changing records, preflighting, or calling models.
`run` and `resume` stay resident while idle, with ordinary program polling and no model calls.
Timeout, uncertain and preflight-blocked outcomes park the current invocation; they do not
automatically advance on a late response. `resume` signals an existing resident scheduler through
the run record, or starts one when no instance is active. Stop/cancel also work while parked.
Terminal advisory outcomes remain inspectable until stop, cancel or a signal ends the scheduler.
An optional deployment can launch this command in a user-managed terminal or process supervisor;
no Windows login item or background service is automatically created.

`scheduler.json` contains only the SQLite/run locator. SQLite is authoritative; it is not mirrored
into a second `run.json`. Prompt, redacted stdout/stderr, exit code, parsed events, session IDs and
usage are local attempt files. The run aggregate retains dispatch/launch/exit/recovery state and
each record mutation appends an event atomically. Protect these files using OS permissions.

## MCP discovery and messages

MCP exposes `list_mailbox_runs(space_id, recipient_role=None)`, `send_message`,
`list_mailbox(run_id, recipient_role)`, and `get_message(run_id, message_id)`.
`list_mailbox_runs` advertises `recipient_role` as a non-null string enum; omit the optional role
to list every role. This keeps the tool visible to hosts that reject nullable enums.
Run discovery checks space access before returning only the caller's private runs, including
both configured participants before the first review message. `send_message` accepts the run's reserved instruction only;
it cannot create arbitrary tasks or replace a pinned candidate. To retry an older instruction,
pass its `business_key` and original fields: identical inputs return the original receipt,
conflicting content is rejected. `list_mailbox` returns active work for the requested known role.
Use `status` to see complete history, including terminal receipts and reserved instructions.
Claims, renewals and completion are Python scheduler APIs, absent from MCP/operator dispatch;
agents only create proposals and advisory feedback through the existing tools.

## Consistency, interruptions and manual intervention

A separate nonblocking OS lock allows one effective scheduler per resolved SQLite location. It
also guards legacy coordinator execution against overlapping a new scheduler deployment. It
is held throughout the scheduling loop but never holds the service mutation lock while a child
runs. Claims/renewals use short service locks, aggregate CAS, owner, expiry and fencing checks.
Expired workers cannot complete or hand off. Expired execution leases are **not** automatically
reclaimed: a provider might already have performed the request.

Service artifacts precede handoff. The recovery key is the persisted round's reserved proposal
and feedback IDs. Receipt, workflow advance, next instruction and event commit in one aggregate
transaction. A crash before this commit leaves the original message recoverable; a crash after
it leaves the next message already present. Reconciliation validates baseline, nonempty pending
proposal, source snapshot, evidence, policy and exact effective feedback before advancing.

Child pipes are consumed with `communicate`; timeout/stop terminates the child process tree.
The launch callback records PID **and kernel creation time**. Recovery refuses to advance while
the matching process lives, or when identity cannot be checked. PID reuse is not process identity.
A crash between process creation and identity persistence is ambiguous. After verifying that
the original child tree has exited, an operator may use `step --confirm-exited` to permit artifact
reconciliation. This flag does not authorize another model call. Without a valid artifact the
message stays uncertain, including exit code 0 with a missing proposal/feedback. No automatic
paid replay occurs; inspect logs/provider session and resolve manually or deliberately create a
new run. New-process launch is supported; provider session resumption is not silently substituted.

OS process-creation failures before any client code executes enter `retry_wait`, with a delay of
`lease_seconds`, and reach `manual` at `max_attempts`. The internal lease API also supports bounded
known-safe scheduling retries. Unknown model outcomes never enter that retry path.
Missing/incompatible CLI leaves `blocked_preflight`. CLI preflight checks help/version only; it
does not certify login, model entitlement, permissions or CLI MCP loading. Budget, blocked advice,
unchanged candidate trees after requested changes, round limit and changed publication baseline
all stop new calls. Cancellation is irreversible and cannot retract earlier service/provider writes.

The parent cooperatively checks stop and renews leases while consuming pipes. Abrupt parent death
can leave a live child: restart inspects its identity before progressing, never launches the same
message again, and records uncertainty when verification is impossible. No exactly-once model-call
guarantee or adversarial same-account sandbox is claimed.

## Codex and Claude Code clients

Either workflow phase accepts any of `deepseek`, `antigravity`, `codex`, `claude`, or `opencode`. Routing follows
`config.author.kind` and `config.reviewer.kind`; old runs retain their routing and schema. A run
still has two serial phases, not four concurrent workers. Replace placeholders in the
[Codex/Claude example](../examples/mailbox-codex-claude.json) and provision its space first.
Update the installed MCP backend and refresh tool discovery in each client; `ak-local mcp` lists 30 tools (`LocalExecutionMcpClient`, compared to 19 tools in the earlier adapter release). Existing client tool caches and separately installed old package copies do not update
automatically when this checkout changes.

| Kind | Foreground invocation | Prompt |
| --- | --- | --- |
| deepseek | `dsh --profile PROFILE --json --approval-policy never -` | stdin |
| antigravity | `agy --output-format json -p PROMPT` | argv |
| codex | `codex exec --config 'approval_policy="never"' --sandbox read-only --json -` | stdin |
| claude | `claude --print --output-format json --permission-mode dontAsk PROMPT` | argv |
| opencode | `opencode run --standalone --format json -- PROMPT` (V2) | argv |

See [OpenCode setup](opencode.md) for the configuration generator, team inbox and managed run example.
OpenCode options are limited to model, agent and title; the private foreground server is mandatory.

Use executable/Node command prefixes and put provider options in `args`. A Windows `.cmd` shim
is not suitable for shell-free launch. For a bundled Electron launcher use the documented
executable/script argv and process-only `ELECTRON_RUN_AS_NODE=1` environment mapping. Use explicit
paths because sandboxed LOCALAPPDATA can differ. Never fall back to Desktop UI automation.

Codex needs its actual CLI authentication, chosen model, trusted workspace and MCP configuration.
Claude can load session-only MCP JSON through `args=["--mcp-config","..."]`. Preapprove only
required tools, for example `--allowedTools Read,Glob,Grep,mcp__team-knowledge__review_packet,mcp__team-knowledge__submit_feedback`
for a reviewer, extending the list only for its required retrieval operations. An author also
needs evidence/propose access. `dontAsk` denies unapproved tools; it does not auto-approve them.
The example requires this explicit permission setup before unattended execution. The adapters
never change Desktop/IDE login, models or MCP settings. Resume/continue, remote/background and
permission-bypass switches are rejected. Each invocation is a new foreground session; recovery
reconciles service artifacts rather than silently resuming a provider conversation.

Receipts capture Codex `thread_id`, Claude `session_id` and existing provider IDs. Observed usage
uses reported totals or input plus output tokens; raw usage is preserved. This is not a cost cap.
Exit 0 and provider prose do not replace exact proposal/feedback verification.

References: [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[Claude Code programmatic use](https://code.claude.com/docs/en/headless), and
[Claude CLI reference](https://code.claude.com/docs/en/cli-reference). Installed help must also pass.

Use `ak-local schedule preflight` to verify configured client help/version locally without calling a model:

```powershell
ak-local schedule preflight --config .local/mailbox-config.json
```

*(Note: standalone probe helper scripts from upstream `scripts/` are not shipped in this extraction; the local regression suite uses isolated Python stub processes under `tests/`.)*

Preflight checks help/version only; it does not prove model connectivity, MCP permissions, or a completed mailbox workflow. Protect redacted local scheduler receipts with OS permissions.

## Path toward cross-machine collaboration

Installing the stdio MCP plugin lets clients discover and inspect configured local runs. An
operator must still provision the space/run and start the scheduler. Installation alone does
not register a remote worker or make separate SQLite files a shared queue. Current OS ownership,
local paths, SQLite and workstation locking remain local contracts. Never synchronize live
SQLite/WAL files through Git or file synchronization.

Further implementation needs authenticated shared transport, stable server principals and worker
registration, server-side ACLs, and a local dispatcher on each host. Candidate/evidence references
must be portable immutable snapshots. Remote lease/fencing/idempotency and uncertain-result
reconciliation must preserve the existing feedback and publication boundaries. A real two-host,
independent-account test is required before claiming cross-machine collaboration. This change
adds none of that network infrastructure. Keep team knowledge/session data outside the plugin
source repository; the local knowledge vault branch is not pushed with client support.
