# Local advisory revision loop

New `ak-local coordinate start` deployments use the [SQLite mailbox scheduler](mailboxes.md), which
extends the workflow rules below. Use its `step`, resident `run`, `stop`, `cancel` and `resume`
commands for new runs. The file-state instructions below remain applicable to legacy `run.json`
runs only; existing histories are not migrated or overwritten.

## Feedback contract and authority

`submit_feedback(feedback_id, proposal_id, candidate_commit, approval_digest, recommendation,
issues, limitations, supersedes=None)` appends a collaboration record, available immediately
through `get_feedback(proposal_id)`. No knowledge publication is necessary. Proposal-scoped
retrieval is sufficient discovery for this workflow: the coordinator reserves and persists the
exact proposal/feedback IDs before a client runs. There is no global feedback/task discovery API.

Recommendations are `accept`, `request_changes`, or `blocked`. Each issue has exactly these
fields: `issue_id`, `location`, `problem`, `impact`, `suggested_fix`, and `evidence_refs` (an array
of existing evidence IDs in the proposal's space, possibly empty if no additional evidence is
claimed). Keep issue IDs stable through revisions. `request_changes` requires at least one issue.
`limitations` is an array of strings. The server supplies `created_at` and `caller`; client role
names never replace the actual OS account. Example tool arguments:

```json
{
  "feedback_id": "audit-r1-feedback",
  "proposal_id": "audit-r1-proposal",
  "candidate_commit": "COPY_FULL_CANDIDATE_FROM_REVIEW_PACKET",
  "approval_digest": "COPY_APPROVAL_DIGEST_FROM_REVIEW_PACKET",
  "recommendation": "request_changes",
  "issues": [{
    "issue_id": "omitted-png-count",
    "location": "audits/count.md:12",
    "problem": "The inclusive range 14 through 18 contains five files.",
    "impact": "The recorded file count is incorrect.",
    "suggested_fix": "Use five and create fresh supporting evidence.",
    "evidence_refs": []
  }],
  "limitations": ["Static inspection only; no solver experiment was run."]
}
```

Existing proposal access still requires the author or local operator, plus space read access;
submission additionally requires space write access. Another OS account with space membership
alone cannot read a proposal or its feedback. Two clients under the same OS account can cooperate
as author/reviewer, but these are work assignments, not separately authenticated identities.
Corrections use a new ID and `supersedes` naming the previous record for the same proposal and
caller. Branching corrections are rejected; correct the latest record. Existing records are never
updated. Identical ID/input/caller retries return the stored result; conflicting retries fail.

Candidate commit and approval digest must match exactly. New feedback also requires unchanged
accepted Git baseline, evidence digest and policy. Retrieval marks records with `superseded` and
`effective`; stale baseline/evidence/policy makes all records ineffective. A new proposal has its
own feedback list, even if it describes a revision. Historical records remain inspectable and an
exact idempotent retry can return an old receipt without making it effective again.

An `accept` recommendation does not modify proposal status or authorize anything. Formal
`review`, `grant`, `publish`, and `invalidate` remain operator-only and absent from MCP. Revisions
are new proposals with new digests. Feedback uses the existing generic `records`/`events`
transaction and mutation lock. Database schema version remains 1: adding a record kind needs no
DDL migration and old tasks/proposals/events remain intact. Coordinator files have a separate
explicit schema version and reject unknown versions.

## Prerequisites and client configuration

Use Python 3.12+, Git, a separately provisioned local space, and the supported **standalone**
DeepSeek Harness CLI and Antigravity CLI. The coordinator does not install CLIs, log in, change
existing models, or copy desktop credentials. Supply executable argv (for a Node CLI, use
`["node", "path/to/cli.js"]`); no shell interpolation is used. Windows batch launchers should be
replaced by their documented executable/Node entry point instead of wrapping a shell.

Check the selected installations locally:

```powershell
dsh --version
dsh --profile headless --help
agy --version
agy --help
```

Official references checked on 2026-11-27:
[Harness CLI help](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/cli-help.md),
[Harness headless configuration and credentials](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/bundle/headless/README.md),
[Antigravity headless](https://antigravity.google/docs/cli/headless/), and
[Antigravity CLI MCP configuration](https://antigravity.google/docs/mcp?tab=cli).
Local `preflight` requires compatible installed help rather than inferring capabilities from a
desktop version. Help/version checks do not verify login, model entitlement or loaded MCP tools.

Configure **both CLI surfaces**, not just Desktop/IDE, with the same stdio MCP command:

```json
{
  "mcpServers": {
    "revision-knowledge": {
      "command": "ABSOLUTE_PYTHON_EXECUTABLE",
      "args": ["-m", "agent_knowledge_local", "--state", "ABSOLUTE_SESSION_STATE", "mcp"],
      "cwd": "ABSOLUTE_APPLICATION_CHECKOUT",
      "env": {"AK_DATABASE_URL": "ABSOLUTE_SESSION_STATE"}
    }
  }
}
```

Alternatively invoke the installed `ak-local` console script directly (or `python -m agent_knowledge_local`).
Pin both `--state` and `AK_DATABASE_URL` so inherited database configuration cannot redirect MCP.
For Harness, create a dedicated profile based on its shipped headless profile; configure its model
and MCP client/manager using that installed version's schema and plugin instructions. Select it
with `author.profile`; pass an explicit overlay with `author.args=["--patch", "..."]` when needed.
The shipped headless profile can use different credential routes from Desktop; the upstream
headless documentation explains its disabled credential-store defaults. Do not dump composed
configuration into logs because it may contain secrets. For Antigravity, use the CLI's MCP manager
or documented workspace configuration in the isolated reviewer cwd; select a model with
`reviewer.args=["--model", "YOUR_MODEL"]`. Authenticate the standalone CLI separately if required.
Check both CLI tool lists for `submit_feedback` and `get_feedback`. The old desktop installer is
not a headless configuration installer. Version-specific permissions must permit the MCP calls;
the coordinator does not add bypass flags or automate approval dialogs.

Create an ignored local configuration. State, source and client cwd paths are resolved relative to
the invoking process and persisted as absolute paths; executable/script paths should also be
absolute for durable runs. Example `loop.json`, with deployment-specific values replaced:

```json
{
  "state": "ABSOLUTE_NEW_SESSION/state.sqlite",
  "space_id": "opt-population-reconstruct",
  "source": "ABSOLUTE_SOURCE_GIT_REPOSITORY",
  "task": "Read-only audit: count omitted PNG files and submit a pending knowledge proposal. Do not run solve/experiment or edit source/results.",
  "max_rounds": 2,
  "author_timeout": 180,
  "reviewer_timeout": 180,
  "total_timeout": 600,
  "author": {
    "kind": "deepseek", "command": ["dsh"], "profile": "revision-headless",
    "args": [], "cwd": "ABSOLUTE_ISOLATED_SOURCE_SNAPSHOT"
  },
  "reviewer": {
    "kind": "antigravity", "command": ["agy"],
    "args": ["--model", "YOUR_MODEL"], "cwd": "ABSOLUTE_ISOLATED_SOURCE_SNAPSHOT"
  }
}
```

Use a fresh session destination created via `ak-local --state ... call create_space --input examples/create-space.json` (upstream helper `scripts/setup_local_team.py` is not shipped in this standalone extraction) so seed and audit proposals remain pending and the accepted baseline stays empty. This avoids publishing anything for a smoke test. Do not point this test at an existing historical state database. `source` binds the actual Git checkout, while client cwd can
be the independent exported snapshot. Read-only task instructions are cooperative policy,
not an OS sandbox: configure client permissions appropriately. Same-account code can still
read files or invoke operator commands; there is no adversarial isolation guarantee.

## Start, inspect, stop and recover

Run from the installed package environment or application checkout:

```powershell
python -m agent_knowledge_local.coordinator preflight --config .local/loop.json
python -m agent_knowledge_local.coordinator start --config .local/loop.json --run-dir .local/loop-run
python -m agent_knowledge_local.coordinator status --run-dir .local/loop-run
python -m agent_knowledge_local.coordinator stop --run-dir .local/loop-run
python -m agent_knowledge_local.coordinator resume --run-dir .local/loop-run
```

Python installation also exposes `ak-local coordinate` with the same arguments. Start refuses existing
run directories. Failed CLI preflight leaves `blocked_preflight`, configuration, baseline and
checks in the new run directory; resume rechecks the CLI. Remove `STOP` deliberately before
resuming a stopped run. The running process checks STOP about every 0.2 seconds and terminates
the client process tree; it does not revoke already completed MCP writes or provider requests.

One round means **one author execution followed by one reviewer execution**. Initial author work
counts as round 1; revisions consume another round. Default `max_rounds=3`; the real smoke
configuration is limited to 2. Author and reviewer have independent timeouts. The persisted total
deadline includes downtime and is never reset on resume; process cleanup and local validation
may add a small amount of wall time. Exhausted runs do not launch further model calls.

The coordinator writes `run.json` atomically before launching each process. Attempt IDs and
expected proposal/feedback IDs are deterministic within that run. A local lock prevents concurrent
resume from launching duplicate calls. Each attempt saves a prompt, stdout/stderr/exit-code/PID
receipt, and parsed JSON/NDJSON events with client session IDs and available usage. Logs stay
local; no environment dump is saved. Known environment credential values and common credential
fields are redacted. Never put credentials in argv, task text, source documents or model replies;
protect the local logs with OS permissions.

Harness uses `--json --approval-policy never -` with stdin; Antigravity uses `--output-format json
-p PROMPT`. The latter prompt is visible in the local process command line and must not contain
secrets. The reviewer prompt contains the candidate binding; review material is fetched through
MCP instead of embedding the full diff in the command line. Exit code 0 and an answer claiming
completion are insufficient. The coordinator reads the
reserved proposal/feedback IDs from the service, checks exact candidate/digest, nonempty diff,
source commit, baseline, current evidence, pending status and absence of publication grants.
Invalid structured output is recorded; a verified service artifact can still reconcile a lost or
malformed final answer. Reviewer feedback is read from the service, never inferred from prose.

`request_changes` supplies the exact feedback to the next author, which also queries it through
MCP. Identical candidate trees after requested changes stop as `no_progress` (including a new
commit with the same tree). `accept` stops as `awaiting_operator_review`; `blocked`, `round_limit`,
timeouts, STOP, budget exhaustion and baseline changes stop separately. Source HEAD, tracked
diff/status, nonignored untracked bytes, accepted knowledge head and actual knowledge Git head
are checked before calls and after responses. Changed baselines require a new run and fresh review.

An interrupted/failed/timed-out call with no verified artifact remains `uncertain` on resume.
Resume first reconciles the reserved IDs against the service, including feedback saved before
a response was lost. It never automatically repeats an already recorded attempt. If the client
is still finishing, resume again after it has stopped. If no artifact exists, inspect the saved
client session and logs; completing that existing session or deliberately creating a new run is
an explicit operator decision that may incur new charges. Do not change IDs or edit the state file
to disguise a retry. A valid artifact allows progress to the next unattempted step without replay.

Available usage fields are retained without inventing missing data. Optional `max_tokens` stops
new steps once the observed token total reaches a threshold; provider events can overlap and
the threshold cannot cap an in-flight call. Unknown usage cannot enforce a token budget. There
is **no enforced monetary cost cap**. Approval/grant/publication remain a later explicit operator
workflow, even when every agent recommends acceptance.
