# Optional unattended local scheduling

Unattended scheduling is an operator-controlled project option, **off by default**. It reuses
the existing serial author/reviewer scheduler and bounded advisory revision workflow. It does
not add a general N-agent parallel executor, a cloud service or automatic startup at login.

## Open the plugin settings GUI

Update the backend package/checkout used by **every** worker and reload/restart their MCP servers
before enabling this feature. Confirm that `team_status(space_id)` reports `unattended` and the
current revision. An already-running old implementation cannot enforce a newly added policy.
CLI preflight alone checks provider help/version and does not certify its loaded MCP backend.

After creating a space and [confirming the agents' roles](team-onboarding.md), run:

```powershell
python -m agent_knowledge_local --state .local/state.sqlite configure --space-id demo
```

The `ak-local` CLI / npm launcher also supports `ak-local --state .local/state.sqlite configure --space-id demo`.
The native window shows the database, project, **Allow unattended local scheduling** checkbox,
a reason field, Save settings and Reload. A successful save persists the option in the same
SQLite team aggregate used by the MCP server; no MCP restart is required for this policy change.
An open settings window rejects another operator's intervening policy change, but ordinary
task/progress updates do not prevent saving. A missing team must be initialized first.

The window requires Python's `tkinter` and a local graphical display. It starts no HTTP listener,
does not rewrite Codex/Antigravity/DeepSeek/Claude settings and does not start models on Save.
On systems without Tk/display, use the operator CLI fallback below.

The host's own MCP settings and this window have different responsibilities. OpenAI's
[desktop MCP settings](https://learn.chatgpt.com/docs/extend/mcp#configure-in-the-chatgpt-desktop-app)
manage connection command/URL and enabled status. This plugin supplies its own business settings
window; it does not claim an arbitrary checkbox can be inserted into every host's connection UI.

## Approve and start one bounded run

The toggle permits scheduling; the operator still reviews and starts a concrete configuration.
Copy [the managed example](../examples/mailbox-managed.json) into ignored local state and replace
placeholders. Keep the standard client authentication/MCP permissions and argv setup from
[mailbox deployment](mailboxes.md). Required managed fields are:

- `unattended_revision`: current consent revision shown in the settings window or `team_status`.
- `feature_key`, `scope`: the intended feature and relative source paths for duplicate checking.
- `author.agent_id`, `reviewer.agent_id`: distinct, confirmed agents under the operator's local
  OS identity. The author needs `develop`, the reviewer `review`; both boundaries must cover scope.
- Existing task/source/client arguments, round/time limits and optional observed-token threshold.

```powershell
python -m agent_knowledge_local.scheduler preflight --config .local/managed-run.json
python -m agent_knowledge_local.scheduler create --config .local/managed-run.json --run-dir .local/managed-run
python -m agent_knowledge_local.scheduler run --run-dir .local/managed-run
```

`create` is the trusted local operator authorization of the exact file, including participants,
task, source snapshot, scope and budget. It does not call a model. The full approved configuration
and its digest are recorded with the two registered work items. Existing overlapping work blocks
creation unless the operator provides an explicit `overlap_reason`. A participant with unresolved
running work must be finished/reconciled first. Creating a new run never silently imports old
file-state or mailbox permissions.

The scheduler keeps the registered leases current, dispatches each phase using that agent's
`AK_AGENT_ID`, and gates MCP writes by the current phase, immutable configuration, confirmed role,
policy revision and deadline. Actual CLI MCP configuration must allow the inherited agent ID;
a hardcoded conflicting ID will fail permission checks. The worker prompt restores membership
and explains that this exact run is already approved. It must not register another work item or
execute additional inbox tasks. Source auditing remains read-only, as in the original scheduler.

On verified terminal outcomes the two reported results and their informational broadcasts are
committed together to the team aggregate, and the Markdown progress file is refreshed. They remain
unreviewed advisory results; review, grant and publication are still separate operator actions.
Observed-token limits are not guaranteed monetary caps. Original timeout, fencing, process-tree
termination and uncertain-result/no-automatic-replay behavior remain in effect.

## Switch off, recover or change participants

Saving Off immediately revokes managed workers' MCP write permission. A running scheduler checks
revocation while polling and requests process-tree termination; already performed provider-side
effects cannot be undone. The setting is not a promise of instantaneous remote-provider cancellation.
No new dispatch is permitted after revocation. Pending/uncertain work and local changes are retained
for inspection rather than deleted or automatically reassigned.

Changing a role or boundary similarly invalidates that worker's old approval. Off then On advances
the policy revision, so an old run cannot regain permission by restarting. Inspect the old attempt,
stop/cancel it, reconcile unresolved work with the operator CLI, and create a newly reviewed run
using the current revision. `status`, `stop` and `cancel` remain usable even when scheduling is off.
The old `run.json` coordinator remains unsupported in managed spaces; new runs use `Scheduler`.

The switch authorizes only the concrete scheduler-created task group. External team instructions
still require their own exact human approval; reading or broadcasting messages grants no consent.
All of these controls retain the project's cooperative local-OS trust boundary. They do not isolate
an adversarial process sharing the operator's account.

## Operator CLI fallback

Read `team_status(space_id)` to obtain `unattended.revision`. Save a local input file:

```json
{"space_id":"demo","enabled":true,"expected":0,"reason":"Allow reviewed bounded local collaboration"}
```

```powershell
python -m agent_knowledge_local --state .local/state.sqlite call configure_unattended --input .local/unattended.json
```

`expected` is the current policy revision, not the team's progress version. A false value revokes
permission. Agent MCP discovery deliberately omits this operator method; `team_status` reports
the setting and current registered work without granting the right to change it.
