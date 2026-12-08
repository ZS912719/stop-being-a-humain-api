# Design and trust boundaries

Managed team spaces additionally use [human-confirmed onboarding and exact work approval](team-onboarding.md).
One versioned team aggregate holds role requests, registered work and durable informational
broadcasts. Preflight snapshots include visible accepted knowledge and evidence, inbox and work
history; atomic registration rejects stale snapshots. Only the local operator confirms roles or
approves work. This is a cooperative same-OS boundary, not proof of human presence or remote
authentication. MCP mutations require managed work; legacy unattended coordinators refuse managed
spaces. Generated Markdown is a recoverable view, with reported results kept distinct from accepted
knowledge. An operator may opt into bounded managed scheduler runs through the default-off
[local settings GUI](unattended-settings.md); exact configurations and role-bound work groups
are recorded, and policy revision changes revoke old authority. Legacy file coordinators remain
excluded. No existing records are migrated or automatically enrolled.

The [SQLite role mailboxes](mailboxes.md) extend the revision coordinator with a single local
scheduler, independent message leases and atomic receipt/next-message transitions. Schema-v1
run aggregates use existing records/events; task ACLs and publication authority remain unchanged.

One adapter registry supplies DeepSeek, Antigravity, Codex and Claude argv contracts. Workflow
phases remain author/reviewer, and MCP run discovery preserves private task ownership. The
[cross-machine prerequisites](mailboxes.md#path-toward-cross-machine-collaboration) are future
authenticated transport and worker requirements, not a deployed network capability.

## Authority

The application repository contains code only. Each space points at a separate bare Git repository whose `knowledge` branch contains regular Markdown files only. An optional editor clone can be opened as an Obsidian vault. Editor changes must be submitted as proposals; saving or committing in that clone does not accept knowledge. V1 connects empty bare repositories; existing content must be imported through proposals. The database's `accepted_head` names the accepted, locally published Git history. Unreviewed candidate commits cannot be searched through the application.

Documents use JSON front matter (a YAML-compatible JSON mapping) and UTF-8 Markdown. Stable IDs survive renames. The source commit is an implementation version, separate from the knowledge commit. Uncommitted source descriptions include base commit, paths and content digest. Reference metadata is evidence provenance supplied by contributors, not a claim that the service independently ran that evidence. Mechanical checks validate shape, candidate tree, evidence availability, access, and evidence state. Review remains necessary for truth and relevance.

The state database stores tasks, evidence, proposals, review decisions, publication grants/attempts, offers, host runs, receipts and append-only update events. Each aggregate uses a version for compare-and-swap. Events and state update atomically. Current invalidation overlays can mark historical documents as needing review without rewriting Git history. Dependency propagation covers `supported_by`, `derived_from`, and `depends_on`. Other explicit relations remain queryable; inferred model relations must be unconfirmed.

## Local identity and permissions

An optional [two-device discovery endpoint](two-device-test.md) adds authenticated read-only
HTTPS access on one explicitly configured IPv4 address. Its bearer token maps to a fixed
non-operator, non-adapter principal with one allowed space, whose existing space/document ACLs
still apply. Only `server_info`, `search` and `impact` are exposed. TLS is required off loopback;
Origin-bearing and unexpected Host requests are rejected. The transport uses stateless JSON
responses for MCP 2025-06-18 and has no SSE stream, remote writes or worker scheduling. All Git
and state operations remain on this workstation.

This release is a **single-workstation, trusted OS account application**. CLI identity comes from the process OS account, never a reviewer/owner/project argument. Space ACLs are checked before reading Git or building an index. Document access is explicit, denies by default, and is intersected with the space ACL. Cross-space evidence is refused; V1 has no cross-project sharing approval workflow. Private source data must stay in separate spaces and repositories with OS file permissions.

The CLI operator transport can review and grant publication. The MCP transport cannot expose those operations or acknowledge actual model input. The built-in host adapter alone records request receipts through its service identity. These distinctions protect cooperative clients, **not malicious code running under the same OS account**: that code can invoke the CLI or read the database and Git files. There is no cryptographically authenticated human review or remote mutation service. Do not expose the local operator CLI as a shared server. A future write service needs independently provisioned reviewer/adapter capabilities and stronger multi-user policy.

## Concurrency and publication

Structured advisory feedback is an immutable schema-v1 record kind using the same serialized
mutations and atomic record/event writes. Exact candidate/approval digest, current evidence,
baseline and policy checks prevent stale recommendations from becoming effective. Proposal
access remains author-or-operator; same-account role assignments add no identity assurance.
Correction links preserve every earlier record. No schema migration or capability grant is needed.
The [local CLI coordinator](revision-loop.md) keeps its own versioned run file and reconciles
reserved artifact IDs after interrupted calls; it never invokes formal operator actions.

Database transactions contain only SQL. A workstation process lock serializes state mutations and Git publication, while aggregate versions catch stale clients. Network and Git work happen outside database transactions. Task leases have expiry and monotonically increasing fencing tokens, independent of publication. This conservative single-workstation lock is not a distributed lock. PostgreSQL does not enable multi-host operation.

Proposals are immutable; revisions create new proposals. Review binds candidate commit, input digest, and evidence version digest. `approve`, `reject`, `narrow_scope` and `request_evidence` are separate decisions; the latter two require a new narrowed/supplemented proposal. A separate grant names `local` or `remote:<configured-name>`. Remote targets require an explicit operator call; the application never grants them automatically. Broader scope is visible in the exact candidate diff and needs a fresh review.

Publication persists an idempotency key and attempt before changing Git. Local ref update uses compare-and-swap. Remote publication queries the remote branch, fetches its actual baseline, refuses concurrent divergence, uses an ordinary push, then queries/fetches again and verifies ancestry. Retries first reconcile Git, including a push that succeeded before the response or database receipt was lost. It never force pushes. Concurrent branch changes require a fresh proposal and review; automatic merge/review reuse is intentionally absent. Remote history retention and server policy remain the operator's responsibility.

`review_status`, document `validity`, and `publication_status` are independent. Published content can subsequently need revalidation. `reviewed_at` in an imported document may be null; authoritative review time and identity assurance live in the version-bound database review receipt. Keeping database backups is therefore required alongside Git.

## Context and hosts

Announce binds task, session epoch, immutable code snapshot, applicability scope and previous observed knowledge commit. Offers pin the accepted commit with whole-document manifests containing ID, version, path, fragment, SHA-256 and exact byte count. Canonical writes use UTF-8 without BOM and LF; loading hashes the exact committed bytes. Applicability supports exact branch, environment, code commit and task ID; unknown conditions fail closed. V1 does not infer commit ranges or semantic applicability.

The Ollama adapter constructs the actual HTTP request from that offer, records its request digest, sends to the loopback chat endpoint, and records the model-input manifest only after a successful response. It does not store user prompts or raw model conversations. Failed calls are `delivery_unknown`, with no successful receipt and no automatic model-call retry. Receipts prove only recorded request input, not model understanding, agreement, context-window retention, or internal server truncation. Restart/compaction requires a new task epoch and offer. The adapter gates only its own chat operation; it cannot intercept arbitrary Codex, editor, shell, or other-host actions. MCP is guidance mode and installs no automatic task interception.

## Search, backup, and evolution

FTS5 indexes are rebuilt in memory for each fixed-commit query after authorization; there is no second authoritative body or persistent stale search cache. This favors clarity over scale. Explicit reverse traversal answers source-path/evidence/knowledge impact questions. Full results include body, source, evidence and effective validity. Chinese tokenization and semantic recall need future evaluation; current FTS5 tokenization is lexical. Large spaces need a persisted commit-keyed index with the same authorization boundary.

Backup sets contain a consistent SQLite backup, Git bundles including pending proposal refs, and per-file checksums. Restore refuses existing destinations, verifies checksums, checks Git objects, and rewrites local repository locations. This is a local recovery mechanism, not an offsite backup policy. PostgreSQL backup requires separately operated `pg_dump`/restore; the CLI refuses to imply SQLite backup semantics apply to PostgreSQL.

PostgreSQL uses a separate psycopg connection path, placeholders and database transactions. Shared storage contract tests run only with an isolated `AK_TEST_POSTGRES` DSN; skipped tests mean unverified compatibility. Schema version 1 is explicit; unsupported schemas are rejected. Future migrations need backend-specific tests.

No graph database, embeddings, automatic relation extraction, notification system, Obsidian plugin, multi-host runtime, or formal proof is included. These are later stages after retrieval evaluation and authenticated service design.
