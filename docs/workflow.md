# Local workflow

For automatic author/reviewer handoff, use [role mailboxes and the local scheduler](mailboxes.md).
Message receipts, task delivery, advisory feedback, formal review and publication are separate
states; only explicit operator review and grant can authorize publication.

All operations use the same `Service`; the CLI accepts keyword arguments in a JSON file through `call METHOD --input FILE`. `methods` prints the agent methods and schemas. `ak-local --help` (or `python -m agent_knowledge_local --help`) lists operator commands. Calls fail with nonzero exit status on domain errors; records include their current `version` for the next `expected` compare-and-swap.

## Start and inspect

1. `create_space(space_id, repository, team, project)` creates an independent bare repository and an ACL for the OS identity. An operator may provision additional OS names with `members={name:["read","write"]}`. `connect=true` accepts an existing empty bare baseline. Existing knowledge must be imported as reviewed changes.
2. `start_task(space_id, title, task_id)` creates a private work record. Supplying a stable task ID enables idempotent retries. `task(task_id)` restores it after restarting the CLI. `claim_task(task_id, expected, seconds)` optionally grants an expiring lease and fencing token. `update_task(..., fence)` checks it.
3. `search(space_id, commit, query, limit)` reads an exact full Git SHA from accepted history. FTS5 supports lexical phrases and Boolean queries. An empty query lists accessible documents. `impact(space_id, commit, targets)` walks reverse source-path, evidence and explicit document relations.

## Evidence and proposals

`evidence(space_id, statement, reference, verification, limitations, evidence_id)` stores an observation. The reference must contain a SHA-256 digest plus either `{repository,commit,path}` or `{url,captured_at}`. The service records supplied provenance and scope; it does not execute arbitrary evidence commands. `invalidate(evidence_id, expected, reason)` preserves history and changes current validity. Dependent knowledge is then surfaced as needing review and old approval digests cannot authorize publication.

`propose(space_id, base, changes, rationale, proposal_id)` mechanically validates a full candidate Git tree. A change is `{action:"upsert",path:"topic/note.md",document:{...}}` or `{action:"delete",path:"topic/note.md"}`. Rename uses delete and upsert with the same stable ID. See `examples/` and `agent_knowledge_local.knowledge.validate` for the required document fields; applicability conditions currently support exact `branch`, `environment`, `commit` and `task_id`. Source implementation version and knowledge Git version are separate.

Knowledge types are `observation`, `interpretation`, `decision`, `proposal`; validity states are `valid`, `needs_review`, `invalid`. Relations use `type`, `target`, `origin` (`human`, `program`, `model`) and optional `confirmed`. Supported relation types are `supported_by`, `derived_from`, `depends_on`, `supersedes`, `contradicts`, `applies_to`. Model relations cannot be submitted as confirmed. Origin metadata is contributor provenance, not independent identity attestation.

Proposals retain an exact candidate, diff, rationale, input digest and evidence digest. Change any input by making a new proposal; there is no silent draft overwrite. A non-fast-forward base conflict needs a new proposal and new review.

## Review and publish

Agent authors and reviewers can exchange version-bound advisory feedback through
`submit_feedback` and `get_feedback` before operator review. Corrections append new records;
revisions create new proposals. See [the local revision loop](revision-loop.md) for the complete
contract, CLI configuration, bounded execution and recovery. An `accept` recommendation is
not formal approval and cannot grant publication or invalidate evidence.

```powershell
python -m agent_knowledge_local --state .local/state.sqlite review-show PROPOSAL_ID
```

This displays the exact base, candidate, diff, digest, evidence and policy. `review_packet(proposal_id)` returns the same information structurally for other clients. The operator then creates a concrete JSON review request containing `proposal_id`, `expected`, `approval_digest`, `decision` and `reason`, and calls `review`. Decisions are `approve`, `reject`, `narrow_scope`, `request_evidence`. Narrowing or adding evidence produces a new proposal; approving an older digest is refused. The reviewer is the local OS transport identity, not a JSON field and not a cryptographically verified human.

An accepted review still cannot publish. Call `grant(proposal_id, expected, target="local")`, then `publish(proposal_id, attempt_id)`. Retain the attempt ID across interruption or response loss. The service reconciles the actual Git ref, updates it with compare-and-swap, verifies ancestry and records the result. A changed evidence digest blocks publication.

Remote delivery is opt-in code. The operator must first configure a Git remote on the knowledge repository, inspect its destination, then issue a fresh `grant(...,target="remote:origin")`. The grant names the target; it is not a blanket remote authorization. Publication fetches the actual branch, refuses divergent updates, uses ordinary push, queries the remote ref after push and verifies ancestry. Local synthetic tests cover this without contacting an external server. Remote server credentials and transport configuration stay outside this repository.

An editor clone can be created with `git clone .local/knowledge.git .local/editor-vault`. Edit Markdown with any editor or Obsidian. Parse the edited front matter/body into an upsert proposal (the public Python `parse` function accepts document bytes); include deletions explicitly. Do not push editor changes directly into the authoritative branch. Candidate creation never edits the editor clone. V1 has no automatic file watcher or Obsidian-specific plugin.

## Announce, offer and actual model input

`announce(task_id, epoch, code_snapshot, scope, previous_commit, required_ids, offer_id)` pins current accepted knowledge. A code snapshot includes `repository` and full `commit`; uncommitted changes additionally need `uncommitted={base_commit,paths,content_digest}`. Required rules must exist, be valid, accessible and applicable. Unknown applicability predicates fail closed. Optional stale results are not offered.

`load_offer(offer_id)` verifies exact committed bytes and returns an offer plus document payloads. It records delivery to the caller, separately from observation and actual model input. This is not a model-load acknowledgement. Only the instrumented local Ollama adapter records the exact manifest in the request it constructed:

```powershell
python -m agent_knowledge_local --state .local/state.sqlite host --offer OFFER_ID --model YOUR_INSTALLED_MODEL --prompt "Explain the current storage rules"
```

The adapter stores hashes and metadata, not raw prompts or conversations. A model response is required before issuing a successful receipt. Lost responses remain `delivery_unknown`; retries are deliberate new model calls, not guaranteed exactly once. A receipt cannot prove comprehension or detect server-side truncation. `restart_task(task_id, expected)` changes the session epoch, invalidates old offers and requires reloading after restart, compaction or lost instrumentation. MCP clients only receive guidance-mode offers and cannot claim adapter load receipts.

Finally call `update_task(task_id, expected, status="delivered", handoff="...")` with an accurate delivery summary. Task delivery, accepted knowledge, validity and remote publication remain separately inspectable.
