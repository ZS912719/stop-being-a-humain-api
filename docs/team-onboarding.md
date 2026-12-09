# Human-approved local team collaboration

This workflow adds role onboarding, exact work approval, duplicate checks, completion broadcasts
and a generated Markdown progress record. It requires Python 3.12+, Git and local SQLite.
It does not deploy HTTP, cloud scheduling, remote authentication or desktop notifications.
Onboarding starts no model workers. Keep team data outside the plugin source repository.

## Prepare a project and identify each agent

Create a space using the existing [operator workflow](workflow.md), or choose an existing space.
Stop/cancel every legacy mailbox scheduler before enabling the team. Pausing preserves history;
managed spaces cannot resume that unattended scheduler. Back up important state first.

To allow newly reviewed unattended runs after onboarding, use the default-off switch in
[the plugin settings window](unattended-settings.md). Existing runs do not inherit that approval.

The local human operator enables collaboration using `configure_team`:

```json
{"space_id":"demo","goal":"Deliver the notification feature and validate its behavior"}
```

Save this as a local JSON file and run:

```powershell
python -m agent_knowledge_local --state .local/state.sqlite call configure_team --input .local/team.json
```

Configure each client's MCP process against this same SQLite location, with a distinct stable
`AK_AGENT_ID`, for example `developer-a`, `reviewer-b` and `tester-c`. Alternatively pass
`--agent-id developer-a` before `mcp` in the command arguments:

```powershell
python -m agent_knowledge_local --state .local/state.sqlite --agent-id developer-a mcp
```

An agent ID identifies a logical worker, independently of Codex/Antigravity/DeepSeek/Claude and
its functional role. It does not replace OS identity or provide same-account security isolation.
An ID cannot be registered by a different OS identity. Existing space ACLs still apply.
Use fresh isolated state to test this workflow before enabling an existing live project.

## Confirm a role and task boundary

The initialize response and tool descriptions instruct the agent to ask the user to define its
role and boundary. A host is not guaranteed to proactively display initialization instructions;
the first attempted mutation also returns an actionable onboarding error.

The agent first calls `team_status` without arguments to discover accessible project IDs, then
with a chosen `space_id` to restore its confirmed role. It only asks again if onboarding is missing
or its boundary needs changing, and submits `request_membership` when needed:

```json
{
  "space_id":"demo",
  "role":"Developer",
  "boundary":"Implement notifications in src; do not deploy or change credentials",
  "scope":["src"],
  "capabilities":["develop"]
}
```

Capabilities are `develop`, `review`, `test`. Scope entries are relative source paths or `*` for
the whole project; traversal, absolute paths and globs are rejected. Natural-language boundaries
remain user instructions; structured scopes/capabilities constrain work registration. This MCP
cannot sandbox arbitrary filesystem work performed outside it.

The operator inspects the returned role, boundary, scope and capabilities and submits
`confirm_membership` through `ak-local call` (or `python -m agent_knowledge_local call`), binding their exact `input_digest`:

```json
{"space_id":"demo","agent_id":"developer-a","input_digest":"DIGEST_FROM_REQUEST"}
```

The agent cannot confirm membership through MCP. A changed role or boundary requires another
confirmation and invalidates old execution leases. Reconcile unfinished work before starting
under the new role.

## Inspect before developing and approve the exact request

For each direct user development request, the agent calls `preflight_work`:

```json
{
  "space_id":"demo",
  "feature_key":"mailbox-notifications",
  "title":"Show incoming mailbox instructions to the user",
  "scope":["src/mailbox.py"],
  "acceptance":"Show the complete instruction and require explicit user approval",
  "capability":"develop"
}
```

The response contains the caller's full inbox, visible accepted knowledge and current evidence
validity, all registered team work, potential overlaps, a check ID, digest and expiration.
The check is valid for 15 minutes. There is no silent truncation of knowledge or work history.
These snapshots are local, bounded-team records; no large-scale queue/search performance is claimed.

The agent must show relevant existing implementations and external instructions to the user.
The exact feature key detects repeated work even across different paths. Path overlap also flags
possible conflicts. Comparing intent and locating unregistered existing code still require the
agent's inspection; text similarity alone never establishes that a feature is implemented.

The human operator displays the full request with:

```powershell
python -m agent_knowledge_local --state .local/state.sqlite team-review CHECK_ID
```

Then the operator submits `decide_work` through `ak-local call`:

```json
{
  "check_id":"CHECK_ID",
  "input_digest":"DIGEST_FROM_PREFLIGHT",
  "decision":"approve",
  "reason":"Reviewed the exact task, knowledge, inbox and boundary",
  "override_reason":""
}
```

Use `reject` to deny the request. Decisions are immutable. If any registered work has the same
feature key or overlapping paths, approval requires an explicit nonempty `override_reason`
explaining why parallel or repeated work is intentional. Completed, blocked and expired running
work remain visible and conflicting; cancelled work is excluded from duplicate blocking.

After approval the agent calls `begin_work(check_id, seconds=300)`. A workstation lock and
aggregate compare-and-swap make checking freshness and registering work atomic. Concurrent
preflights cannot both start against the same snapshot. Any team mutation, accepted-head change
or visible evidence/knowledge change requires a fresh check and approval before starting.
This conservatively includes unrelated team changes; it favors correctness over throughput.

Each agent can have only one unresolved running work item. `renew_work` extends its lease and
returns an increasing fence; `finish_work` requires the latest fence. Expired or interrupted work
is never automatically reassigned. The human uses `reconcile_work` with an inspection reason to
cancel the unresolved registration, preserving its history and any local changes.

## External instructions and informational broadcasts

A confirmed participant can call `send_team_instruction` with a recipient agent ID, stable sender
`business_key`, feature key, title, scope and acceptance criteria. Repeating identical inputs
returns the same message; conflicting reuse fails. This first version sends development requests.
The record is initially `awaiting_approval`; it cannot execute merely because it was received.

The recipient calls `team_inbox`, explicitly shows the complete sender/task/boundary to the user,
and calls `preflight_work` with `message_id` plus the exact instruction fields. The human operator
of the recipient approves the resulting check. Rejecting it invalidates checks for the message.
Reading or acknowledging a message never grants execution permission.

At completion the agent calls `finish_work` with:

```json
{
  "space_id":"demo",
  "work_id":"CHECK_ID",
  "fence":1,
  "outcome":"delivered",
  "summary":"Notification handling implemented; review is pending",
  "artifact":{"repository":"https://example.invalid/team/project.git","commit":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
  "checks":["Focused regression passed; include its actual command and result"],
  "limitations":["Desktop notifications are not implemented"]
}
```

Use the real repository and immutable commit. The service validates reference structure; it does
not verify an arbitrary remote repository or independently run reported checks. Other outcomes
are `blocked` and `cancelled`; they also require explicit checks and limitations, and may use an
empty artifact object. Never invent an artifact or test result.

Completion saves the reported result and informational messages for every other confirmed current
team member in one aggregate transaction/event. The sender is excluded. Repeating the identical
completion does not rebroadcast. Offline recipients read the persisted messages after reconnecting.
`acknowledge_team_message` marks informational messages read, but refuses instructions.
Broadcast results are `reported_unreviewed`; they never imply merged code, accepted knowledge,
publication grants or authorization to begin another task. Continue to use the existing evidence,
proposal, human review and publication workflow for accepted knowledge.

## Human-readable project record

The service maintains `team-records/<space-digest>/TEAM_KNOWLEDGE.md` beside the SQLite database.
It contains the project goal, roles/boundaries, tasks/progress, reported results and artifacts,
pending instruction history, and accepted knowledge shared with every space member. Restricted
documents are excluded. Operational team records are shared project data; use a separate space
for confidential work rather than placing secrets in tasks, summaries or role requests.

Team mutations and accepted publication attempt an atomic Markdown replacement. Mutation responses
include `record.current`; a failed write leaves the database authoritative and preserves the last
valid file. Calling `team_status` retries generation after a crash or failed write. Existing files
without the generated marker and symbolic-link targets are not overwritten. Store manual notes
separately: this file is generated and will be replaced. No daemon refreshes it while all clients
are offline. Backup/restore retains the aggregate in SQLite; call `team_status` after restore to
regenerate the file beside the restored database.

## Compatibility, authority and notifications

`ak-local mcp` (`LocalExecutionMcpClient`) exposes 30 tools (the 28 local knowledge/team/mailbox tools plus read-only `list_execution_receipts` and `get_execution_receipt`). Membership confirmation, setup, inspection, work decisions and recovery
are operator-only, absent from agent discovery. All legacy MCP mutations require managed onboarding
and a current approved work lease. Legacy reads remain available. Existing Python/CLI local workflows
remain compatible in spaces that have not enabled managed collaboration. Managed spaces now
support an [optional unattended scheduler](unattended-settings.md) through explicit project
consent and exact operator-approved task groups. Old run permissions are not reused; history
and stop/cancel remain available. Do not upgrade live model runs without arranging migration.
No historical records are rewritten.

The operator CLI follows the existing trusted-local-OS contract. Approval is not a cryptographic
proof of human presence: an adversarial process under the same OS account can invoke the CLI or
edit the database. Configure agent hosts so operator commands require human approval. Independent
identities and a separate authenticated approval UI are work for the remote-service stage.

This implementation uses reliable inbox pull, full-context operator review and next-call catch-up.
It does not claim to wake idle chats, show desktop popups or implement elicitation. Those need
per-host capability detection and real client tests. Protocol versions differ; a future notification
adapter must negotiate support instead of assuming notifications are a user-visible consent UI.

No model settings, credentials, installed package copies or client configurations are changed.
Reload the updated MCP implementation and configure agent IDs explicitly before using these tools.
